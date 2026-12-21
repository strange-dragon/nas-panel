import { createContext, useCallback, useContext, useEffect, useState, useSyncExternalStore } from 'react';
import { CONFIG, MOCK } from './config';
import { normalizeMusicPanel } from './music-panel';
import type { LiveConfig } from './types';

type LiveOptions = Pick<LiveConfig, 'mode'> &
  Partial<Pick<LiveConfig, 'ws' | 'poll' | 'pollInterval' | 'coalesce' | 'mockInterval'>>;
type Timer = ReturnType<typeof setTimeout>;
export type LiveStatus = Readonly<{
  mode: LiveConfig['mode'];
  phase: 'idle' | 'connecting' | 'live' | 'retrying' | 'paused' | 'offline';
  lastUpdated: number | null;
}>;

const MAX_RETRY = 30_000;
const WS_RETRY_BASE = 750;
const WS_STABLE_MS = 15_000;
const WS_CONNECT_TIMEOUT = 8_000;
const WS_FIRST_SNAPSHOT_TIMEOUT = 12_000;
const POLL_TIMEOUT = 10_000;

function createLiveStore(cfg: LiveOptions, random = Math.random) {
  const state = new Map<string, any>();
  const snap = new Map<string, any>();
  const subs = new Map<string, Set<() => void>>();
  const pending = new Map<string, any>();
  let flushTimer: Timer | null = null;
  let mockTimer: Timer | null = null;
  let pollTimer: Timer | null = null;
  let pollDeadline: Timer | null = null;
  let wsDeadline: Timer | null = null;
  let reconnectTimer: Timer | null = null;
  let ws: WebSocket | null = null;
  let wsLive = false;
  let pollController: AbortController | null = null;
  let visible = true, pageActive = true, online = true, started = false, generation = 0;
  let owner: string | null = null;
  let wsFailures = 0, pollFailures = 0;
  const listeners = new Set<() => void>();
  let status: LiveStatus = { mode: cfg.mode, phase: 'idle', lastUpdated: null };

  function setStatus(patch: Partial<LiveStatus>) {
    const next = { ...status, ...patch };
    if (next.mode === status.mode && next.phase === status.phase && next.lastUpdated === status.lastUpdated) return;
    status = next;
    listeners.forEach((fn) => fn());
  }

  const active = (epoch: number) => started && visible && online && generation === epoch;
  const retryDelay = (base: number, failures: number) =>
    Math.round(Math.min(base * 2 ** failures, MAX_RETRY) * (0.8 + random() * 0.2));

  function emit(key: string) {
    const set = subs.get(key);
    if (set) set.forEach((fn) => fn());
  }

  function flush() {
    flushTimer = null;
    if (!pending.size || !visible) return;
    const keys = [...pending.keys()];
    keys.forEach((k) => {
      state.set(k, pending.get(k));
      snap.delete(k);           // 让 getSnapshot 产出新引用，触发订阅者渲染
    });
    pending.clear();
    keys.forEach(emit);
    setStatus({ lastUpdated: Date.now() });
  }

  // coalesce 内的多次推送合并成一次提交
  function push(key: string, data: any, merge = false) {
    const prev = pending.has(key) ? pending.get(key) : state.get(key);
    const candidate = merge && prev && typeof prev === 'object' && !Array.isArray(prev)
      ? { ...prev, ...data }
      : data;
    // Mock data intentionally keeps its legacy flat shape.  Live music data is
    // normalized at this boundary for both polling and WebSocket updates, so
    // queue/lyrics widgets never consume an untrusted or stale-shaped payload.
    const next = cfg.mode !== 'mock' && key === 'music'
      ? normalizeMusicPanel(candidate)
      : candidate;
    pending.set(key, next);
    if (visible && flushTimer === null) flushTimer = setTimeout(flush, cfg.coalesce || 180);
  }

  function get(key: string) {
    if (!snap.has(key)) snap.set(key, state.get(key));
    return snap.get(key);
  }

  function subscribe(key: string, fn: () => void) {
    if (!subs.has(key)) subs.set(key, new Set());
    const subscribers = subs.get(key)!;
    subscribers.add(fn);
    return () => {
      subscribers.delete(fn);
      if (!subscribers.size && subs.get(key) === subscribers) subs.delete(key);
    };
  }

  /* ---- mock ---- */
  function startMock(epoch: number) {
    if (!state.size) {
      Object.entries(MOCK).forEach(([k, v]) => push(k, Array.isArray(v) ? [...v] : { ...v }));
      if (flushTimer !== null) clearTimeout(flushTimer);
      flush();
    }
    setStatus({ mode: 'mock', phase: 'live' });
    mockTimer = setInterval(() => {
      if (!active(epoch)) return;
      const s = state.get('system');
      const cpu = Math.max(12, Math.min(86, Math.round(s.cpu + (Math.random() * 8 - 4))));
      const down = Math.max(0.4, Number((s.net.down + (Math.random() * 5 - 2.5)).toFixed(1)));
      const up = Math.max(0.2, Number((s.net.up + (Math.random() * 1.6 - 0.8)).toFixed(1)));

      const cpuHist = state.get('monitor').cpu.slice(-59).concat(cpu);
      const netHist = state.get('monitor').net.slice(-59).concat(down);

      const clients = state.get('transfers').clients.map((c) => ({
        ...c,
        items: c.items.map((t) => {
          const progress = t.progress >= 99 ? 99 : Math.min(99, Number((t.progress + Math.random() * 0.8).toFixed(1)));
          return { ...t, progress, speed: Math.max(0.3, Number((t.speed + (Math.random() * 3 - 1.5)).toFixed(1))) };
        }),
      }));

      push('system', { cpu, net: { down, up }, temp: Math.max(42, Math.min(62, s.temp + (Math.random() < 0.3 ? 1 : 0))) }, true);
      push('monitor', { cpu: cpuHist, net: netHist });
      push('transfers', { clients });
    }, cfg.mockInterval || 1200);
  }

  function websocketUrl() {
    if (cfg.ws) return cfg.ws;
    if (typeof location === 'undefined' || !location.host) return null;
    if (!['http:', 'https:'].includes(location.protocol)) return null;
    return `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/ws`;
  }

  function cancelPoll() {
    if (pollTimer !== null) clearTimeout(pollTimer);
    if (pollDeadline !== null) clearTimeout(pollDeadline);
    pollTimer = pollDeadline = null;
    const controller = pollController;
    pollController = null;
    controller?.abort();
  }

  function disconnectSocket() {
    if (wsDeadline !== null) clearTimeout(wsDeadline);
    wsDeadline = null;
    const socket = ws;
    ws = null;
    wsLive = false;
    if (!socket) return;
    socket.onopen = socket.onmessage = socket.onclose = socket.onerror = null;
    try { socket.close(); } catch { /* Already closed or failed to connect. */ }
  }

  function expireSession() {
    stop(); // Stop now, not after React unmounts the authenticated panel.
    window.dispatchEvent(new Event('nas:auth-expired'));
  }

  function startSocket(epoch: number, url: string) {
    if (!active(epoch) || ws) return;
    let socket: WebSocket;
    let readySince: number | null = null;
    let opened = false;

    const failed = () => {
      if (!active(epoch)) return;
      if (readySince !== null && Date.now() - readySince >= WS_STABLE_MS) wsFailures = 0;
      if (cfg.poll) startPoll(epoch);
      else setStatus({ mode: 'ws', phase: 'retrying' });
      const delay = retryDelay(WS_RETRY_BASE, wsFailures);
      wsFailures = Math.min(wsFailures + 1, 8);
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        startSocket(epoch, url);
      }, delay);
    };

    try {
      socket = new WebSocket(url);
      ws = socket;
    } catch {
      failed();
      return;
    }

    const current = () => active(epoch) && ws === socket;
    const timedOut = () => {
      if (!current() || wsLive) return;
      disconnectSocket();
      failed();
    };
    wsDeadline = setTimeout(timedOut, WS_CONNECT_TIMEOUT);

    socket.onopen = () => {
      if (!current()) return;
      opened = true;
      if (wsDeadline !== null) clearTimeout(wsDeadline);
      wsDeadline = setTimeout(timedOut, WS_FIRST_SNAPSHOT_TIMEOUT);
    };
    socket.onmessage = (event) => {
      if (!current() || !opened) return;
      try {
        const message = JSON.parse(event.data);
        if (!message || !Object.prototype.hasOwnProperty.call(message, 'data')) return;
        const keys = (Array.isArray(message.keys) ? message.keys : [message.key])
          .filter((key): key is string => typeof key === 'string' && key.length > 0);
        if (!keys.length) return;
        if (!wsLive) {
          wsLive = true;
          readySince = Date.now();
          if (wsDeadline !== null) clearTimeout(wsDeadline);
          wsDeadline = null;
          cancelPoll();
          pollFailures = 0;
          setStatus({ mode: 'ws', phase: 'live' });
        }
        for (const key of keys) push(key, message.data, message.patch === true);
      } catch { /* A malformed message must not stop the stream. */ }
    };
    socket.onclose = (event) => {
      if (!current()) return;
      if (event.code === 4401 || event.code === 4403) {
        expireSession();
        return;
      }
      disconnectSocket();
      failed();
    };
    // Browsers dispatch close after a WebSocket error. Let close carry the
    // original status instead of overwriting it with a client-initiated close.

  }

  function startPoll(epoch: number) {
    const url = cfg.poll;
    if (!url || !active(epoch) || wsLive || pollController || pollTimer !== null) return;
    setStatus({ mode: 'poll', phase: status.phase === 'live' && status.mode === 'poll' ? 'live' : 'connecting' });
    void tick();

    async function tick() {
      if (!active(epoch) || wsLive || pollController) return;
      const controller = new AbortController();
      pollController = controller;
      let timedOut = false;
      const current = () => active(epoch) && !wsLive && pollController === controller;
      pollDeadline = setTimeout(() => {
        if (!current()) return;
        timedOut = true;
        pollFailures = Math.min(pollFailures + 1, 8);
        setStatus({ mode: 'poll', phase: 'retrying' });
        controller.abort();
      }, POLL_TIMEOUT);
      try {
        const response = await fetch(url!, {
          headers: { Accept: 'application/json' },
          credentials: 'same-origin',
          cache: 'no-store',
          signal: controller.signal,
        });
        if (!current() || controller.signal.aborted) return;
        if (response.status === 401) {
          expireSession();
          return;
        }
        if (!response.ok) throw new Error('Panel API request failed: ' + response.status);
        const payload = await response.json();
        if (!current() || controller.signal.aborted) return;
        if (!payload || typeof payload !== 'object' || Array.isArray(payload)) throw new Error('Invalid panel snapshot');
        pollFailures = 0;
        setStatus({ mode: 'poll', phase: 'live' });
        for (const [key, value] of Object.entries(payload)) push(key, value);
      } catch {
        if (current() && !timedOut && !controller.signal.aborted) {
          pollFailures = Math.min(pollFailures + 1, 8);
          setStatus({ mode: 'poll', phase: 'retrying' });
        }
      } finally {
        if (current()) {
          if (pollDeadline !== null) clearTimeout(pollDeadline);
          pollDeadline = null;
          pollController = null;
          const base = Math.min(MAX_RETRY, Math.max(250, cfg.pollInterval ?? 3000));
          const delay = pollFailures ? retryDelay(base, pollFailures) : base;
          pollTimer = setTimeout(() => {
            pollTimer = null;
            void tick();
          }, delay);
        }
      }
    }
  }

  function suspendTransport() {
    generation++; // Reject already-dispatched callbacks and late HTTP bodies.
    disconnectSocket();
    cancelPoll();
    if (reconnectTimer !== null) clearTimeout(reconnectTimer);
    if (mockTimer !== null) clearInterval(mockTimer);
    if (flushTimer !== null) clearTimeout(flushTimer);
    reconnectTimer = mockTimer = flushTimer = null;
    pending.clear();
  }

  function resumeTransport() {
    if (!started) return;
    if (!visible || !online) {
      setStatus({ phase: !visible ? 'paused' : 'offline' });
      return;
    }
    wsFailures = pollFailures = 0;
    const epoch = generation;
    if (cfg.mode === 'mock') startMock(epoch);
    else if (cfg.mode === 'poll') startPoll(epoch);
    else {
      const url = websocketUrl();
      if (url) {
        setStatus({ mode: 'ws', phase: 'connecting' });
        startSocket(epoch, url);
      } else if (cfg.poll) startPoll(epoch);
      else setStatus({ phase: 'retrying' });
    }
  }

  function onVisibility() {
    const next = pageActive && document.visibilityState === 'visible';
    if (!started || next === visible) return;
    visible = next;
    suspendTransport();
    resumeTransport();
  }

  function onPageHide() {
    pageActive = false;
    onVisibility();
  }

  function onPageShow() {
    pageActive = true;
    onVisibility();
  }

  function onNetwork(event: Event) {
    const next = event.type === 'online';
    if (!started || next === online || cfg.mode === 'mock') return;
    online = next;
    suspendTransport();
    resumeTransport();
  }

  function start(account: string | null = null) {
    if (started) {
      if (owner === account) return;
      stop();
    }
    owner = account;
    started = true;
    generation++;
    pageActive = true;
    visible = document.visibilityState === 'visible';
    online = cfg.mode === 'mock' || typeof navigator === 'undefined' || navigator.onLine !== false;
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('online', onNetwork);
    window.addEventListener('offline', onNetwork);
    window.addEventListener('pagehide', onPageHide);
    window.addEventListener('pageshow', onPageShow);
    resumeTransport();
  }

  function stop() {
    if (!started) return;
    started = false;
    owner = null;
    suspendTransport();
    document.removeEventListener('visibilitychange', onVisibility);
    window.removeEventListener('online', onNetwork);
    window.removeEventListener('offline', onNetwork);
    window.removeEventListener('pagehide', onPageHide);
    window.removeEventListener('pageshow', onPageShow);
    state.clear();
    snap.clear();
    subs.forEach((_set, key) => emit(key));
    setStatus({ mode: cfg.mode, phase: 'idle', lastUpdated: null });
  }

  return {
    start, stop, push, get, subscribe,
    onMode: (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; },
    getStatus: () => status,
    get owner() { return owner; },
    get mode() { return status.mode; },
  };
}

const store = createLiveStore(CONFIG.live);
const LiveOwnerContext = createContext<string | null>(null);
const signedOutStatus: LiveStatus = { mode: CONFIG.live.mode, phase: 'idle', lastUpdated: null };

function useLive(key) {
  const owner = useContext(LiveOwnerContext);
  return useSyncExternalStore(
    useCallback((fn) => store.subscribe(key, fn), [key]),
    useCallback(() => store.owner === owner ? store.get(key) : undefined, [key, owner]),
    useCallback(() => null, [key])
  );
}

function useBreakpoint() {
  const [w, setW] = useState(typeof window === 'undefined' ? 1440 : window.innerWidth);
  useEffect(() => {
    let raf = 0;
    const on = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(() => setW(window.innerWidth)); };
    window.addEventListener('resize', on, { passive: true });
    return () => { window.removeEventListener('resize', on); cancelAnimationFrame(raf); };
  }, []);
  return w >= 1280 ? 'xl' : w >= 768 ? 'md' : 'sm';
}

function useLiveStatus() {
  const owner = useContext(LiveOwnerContext);
  return useSyncExternalStore(
    store.onMode,
    useCallback(() => store.owner === owner ? store.getStatus() : signedOutStatus, [owner]),
    () => signedOutStatus,
  );
}

function useMode() {
  const owner = useContext(LiveOwnerContext);
  return useSyncExternalStore(
    store.onMode,
    useCallback(() => store.owner === owner ? store.mode : CONFIG.live.mode, [owner]),
    () => CONFIG.live.mode,
  );
}

export { createLiveStore, LiveOwnerContext, store, useLive, useBreakpoint, useLiveStatus, useMode };
