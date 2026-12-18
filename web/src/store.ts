import { useCallback, useEffect, useState, useSyncExternalStore } from 'react';
import { CONFIG, MOCK } from './config';
import type { LiveConfig } from './types';

function createLiveStore(cfg) {
  const state = new Map();
  const snap = new Map();
  const subs = new Map();
  const pending = new Map();
  let flushTimer = null, ws = null, pollTimer = null, mockTimer = null, retry = 0;
  let visible = true, started = false, generation = 0;
  let pollController: AbortController | null = null;
  const listeners = new Set<() => void>();
  let currentMode = cfg.mode;

  const notifyMode = () => listeners.forEach((fn) => fn());

  function emit(key) {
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
  }

  // coalesce 内的多次推送合并成一次提交
  function push(key, data, merge = false) {
    const prev = state.get(key);
    const next = merge && prev && typeof prev === 'object' && !Array.isArray(prev)
      ? { ...prev, ...data }
      : data;
    pending.set(key, next);
    if (!flushTimer) flushTimer = setTimeout(flush, cfg.coalesce || 180);
  }

  function get(key) {
    if (!snap.has(key)) snap.set(key, state.get(key));
    return snap.get(key);
  }

  function subscribe(key, fn) {
    if (!subs.has(key)) subs.set(key, new Set());
    subs.get(key).add(fn);
    return () => { subs.get(key).delete(fn); };
  }

  /* ---- mock ---- */
  function startMock() {
    Object.entries(MOCK).forEach(([k, v]) => {
      state.set(k, Array.isArray(v) ? [...v] : { ...v });
    });
    notifyMode();
    mockTimer = setInterval(() => {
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

  /* ---- ws ---- */
  function startWs() {
    // ws 留空时按当前页面协议推导同源地址（https→wss），部署免配置；file:// 下推导失败则降级
    let url = cfg.ws;
    if (!url && typeof location !== 'undefined' && location.host) {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      url = `${proto}//${location.host}/api/ws`;
    }
    if (!url) { startPoll(); return; }
    const epoch = generation;
    let socket: WebSocket;
    try { socket = new WebSocket(url); ws = socket; } catch (e) { startPoll(); return; }
    const active = () => started && generation === epoch && ws === socket;
    notifyMode();
    socket.onmessage = (ev) => {
      if (!active()) return;
      try {
        const msg = JSON.parse(ev.data);
        const keys = Array.isArray(msg.keys) ? msg.keys : [msg.key];
        keys.forEach((k) => push(k, msg.patch ? msg.data : msg.data, !!msg.patch));
      } catch (e) { /* 忽略脏包，不断流 */ }
    };
    socket.onopen = () => { if (active()) retry = 0; };
    socket.onclose = (event) => {
      if (!active()) return;
      ws = null;
      if (event.code === 4401 || event.code === 4403) {
        window.dispatchEvent(new Event('nas:auth-expired'));
        return;
      }
      startPoll();
      notifyMode();
    };
    socket.onerror = () => { if (active()) try { socket.close(); } catch (e) {} };
  }

  /* ---- poll（homepage 式兜底）---- */
  function startPoll() {
    if (!started || pollTimer) return;
    if (!cfg.poll) return;
    currentMode = 'poll';
    const epoch = generation;
    const tick = async () => {
      if (!visible || !started || generation !== epoch || pollController) return;
      const controller = new AbortController();
      pollController = controller;
      const active = () => started && generation === epoch && !controller.signal.aborted;
      try {
        const res = await fetch(cfg.poll, { headers: { Accept: 'application/json' }, credentials: 'same-origin', signal: controller.signal });
        if (!active()) return;
        if (res.status === 401) {
          window.dispatchEvent(new Event('nas:auth-expired'));
          return;
        }
        if (!res.ok) throw new Error('Panel API request failed: ' + res.status);
        const json = await res.json();
        if (!active()) return;
        retry = 0;
        Object.entries(json).forEach(([k, v]) => push(k, v));
      } catch (e) {
        // 连续失败则退避，避免请求风暴
        if (active()) retry = Math.min(retry + 1, 5);
      } finally {
        if (pollController === controller) pollController = null;
      }
    };
    tick();
    pollTimer = setInterval(tick, Math.min(cfg.pollInterval * Math.pow(1.4, retry), 30000));
  }

  function onVisibility() {
    if (!started) return;
    visible = document.visibilityState === 'visible';
    if (!visible) return;
    // 回到前台立刻补一次，避免看到过期数字
    if (currentMode === 'poll') { clearInterval(pollTimer); pollTimer = null; startPoll(); }
  }

  function start() {
    if (started) return;
    started = true;
    generation++;
    visible = document.visibilityState === 'visible';
    document.addEventListener('visibilitychange', onVisibility);
    if (cfg.mode === 'ws') startWs();
    else if (cfg.mode === 'poll') startPoll();
    else startMock();
  }

  function stop() {
    if (!started) return;
    started = false;
    generation++;
    pollController?.abort();
    pollController = null;
    document.removeEventListener('visibilitychange', onVisibility);
    if (ws) {
      ws.onmessage = null;
      ws.onopen = null;
      ws.onclose = null;
      ws.onerror = null;
      try { ws.close(); } catch (e) {}
    }
    ws = null;
    if (pollTimer) clearInterval(pollTimer);
    if (mockTimer) clearInterval(mockTimer);
    if (flushTimer) clearTimeout(flushTimer);
    pollTimer = mockTimer = flushTimer = null;
    pending.clear();
    state.clear();
    snap.clear();
    subs.forEach((_set, key) => emit(key));
    retry = 0;
    currentMode = cfg.mode;
    notifyMode();
  }

  return { start, stop, push, get, subscribe, onMode: (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; },
           get mode() { return currentMode; } };
}

const store = createLiveStore(CONFIG.live);

function useLive(key) {
  return useSyncExternalStore(
    useCallback((fn) => store.subscribe(key, fn), [key]),
    useCallback(() => store.get(key), [key]),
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

const useMode = () => {
  const [mode, setMode] = useState(store.mode);
  useEffect(() => store.onMode(() => setMode(store.mode)), []);
  return mode;
};

export { createLiveStore, store, useLive, useBreakpoint, useMode };
