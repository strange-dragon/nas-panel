import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('stopped polling and websocket callbacks cannot publish data in a new session', async () => {
  const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  const oldFetch = globalThis.fetch;
  const oldDocument = globalThis.document;
  const oldWindow = globalThis.window;
  const oldLocation = globalThis.location;
  const oldWebSocket = globalThis.WebSocket;
  const requests = [];
  const sockets = [];
  const wait = () => new Promise(resolve => setTimeout(resolve, 15));
  const response = value => ({ ok: true, status: 200, json: async () => ({ services: [value] }) });
  let panel;
  try {
    globalThis.document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} };
    globalThis.window = new EventTarget();
    globalThis.location = { host: 'panel.test', protocol: 'https:' };
    globalThis.fetch = (_url, options) => new Promise(resolve => requests.push({ resolve, signal: options.signal }));
    globalThis.WebSocket = class {
      constructor() { sockets.push(this); }
      close() {}
    };
    const { createLiveStore } = await server.ssrLoadModule('/src/store.ts');
    panel = createLiveStore({ mode: 'poll', poll: '/api/panel', pollInterval: 60000, coalesce: 1 });
    panel.start();
    const old = requests[0];
    panel.stop();
    assert.equal(old.signal.aborted, true);
    panel.start();
    const current = requests[1];
    current.resolve(response('new-user'));
    await wait();
    assert.deepEqual(panel.get('services'), ['new-user']);
    old.resolve(response('old-user'));
    await wait();
    assert.deepEqual(panel.get('services'), ['new-user']);
    panel.stop();
    panel = createLiveStore({ mode: 'ws', ws: 'wss://panel.test/api/ws', coalesce: 1 });
    panel.start();
    const staleCallback = sockets[0].onmessage;
    panel.stop();
    panel.start();
    sockets[1].onopen({});
    sockets[1].onmessage({ data: JSON.stringify({ key: 'services', data: ['new-user'] }) });
    staleCallback({ data: JSON.stringify({ key: 'services', data: ['old-user'] }) });
    await wait();
    assert.deepEqual(panel.get('services'), ['new-user']);
  } finally {
    panel?.stop();
    globalThis.fetch = oldFetch;
    globalThis.document = oldDocument;
    globalThis.window = oldWindow;
    globalThis.location = oldLocation;
    globalThis.WebSocket = oldWebSocket;
    await server.close();
  }
});

async function withClock(t, run) {
  const vite = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  const original = { fetch: globalThis.fetch, document: globalThis.document,
    window: globalThis.window, location: globalThis.location, WebSocket: globalThis.WebSocket };
  const sockets = [];
  const requests = [];
  const doc = new EventTarget();
  doc.visibilityState = 'visible';
  const win = new EventTarget();
  let panel;
  try {
    const { createLiveStore } = await vite.ssrLoadModule('/src/store.ts');
    globalThis.document = doc;
    globalThis.window = win;
    globalThis.location = { host: 'panel.test', protocol: 'https:' };
    globalThis.WebSocket = class {
      closed = false;
      constructor(url) { this.url = url; sockets.push(this); }
      open() { this.onopen?.({}); }
      message(key, data, patch = false) { this.onmessage?.({ data: JSON.stringify({ key, data, patch }) }); }
      drop(code = 1006) { this.onclose?.({ code }); }
      close() { this.closed = true; }
    };
    globalThis.fetch = (url, options) => new Promise((resolve, reject) => {
      requests.push({ url, resolve, reject, signal: options.signal });
    });
    t.mock.timers.enable({ apis: ['setTimeout', 'setInterval', 'Date'], now: 1000 });
    const tick = async (ms) => {
      t.mock.timers.tick(ms);
      for (let i = 0; i < 5; i++) await Promise.resolve();
    };
    const reply = async (request, data, status = 200) => {
      request.resolve({ ok: status >= 200 && status < 300, status, json: async () => data });
      for (let i = 0; i < 5; i++) await Promise.resolve();
    };
    await run({
      sockets, requests, doc, win, tick, reply,
      create: (cfg) => (panel = createLiveStore({ coalesce: 1, ...cfg }, () => 1)),
    });
  } finally {
    panel?.stop();
    t.mock.timers.reset();
    Object.assign(globalThis, original);
    await vite.close();
  }
}

test('live panel normalizes music queue and lyrics before widgets consume it', async (t) => {
  await withClock(t, async ({ create, requests, tick, reply }) => {
    const panel = create({ mode: 'poll', poll: '/api/panel', pollInterval: 60_000 });
    panel.start();
    await reply(requests[0], {
      music: {
        instances: [{
          id: 'music-1', name: 'webMusic', url: 'https://music.test', state: 'healthy',
          now_state: 'ready', now: { title: 'Current', artist: 'Artist' },
          queue_state: 'ready', queue: [{ title: 'Current', current: true, duration: 180000 }],
          lyrics_state: 'ready', lyrics: [{ text: '第一句', translation: 'First line' }],
          albums_state: 'ready', albums: [],
        }],
      },
    });
    await tick(1);
    const music = panel.get('music');
    assert.equal(music.instances[0].now.title, 'Current');
    assert.equal(music.instances[0].queue[0].current, true);
    assert.equal(music.instances[0].lyrics[0].translation, 'First line');

    // A later malformed/unready payload clears the stale sections rather than
    // allowing the previous queue/lyrics to remain displayed as live.
    await tick(60_000);
    const second = requests[1];
    await reply(second, {
      music: {
        instances: [{
          id: 'music-1', name: 'webMusic', url: 'https://music.test', state: 'healthy',
          now_state: 'unavailable', now: { title: 'stale' },
          queue_state: 'error', queue: [{ title: 'stale' }],
          lyrics_state: 'unavailable', lyrics: [{ text: 'stale' }],
          albums_state: 'ready', albums: [],
        }],
      },
    });
    await tick(1);
    assert.equal(panel.get('music').instances[0].now, null);
    assert.deepEqual(panel.get('music').instances[0].queue, []);
    assert.deepEqual(panel.get('music').instances[0].lyrics, []);
  });
});

test('socket resumes after a failed proxy and cancels a slow polling fallback without a stale write', async (t) => {
  await withClock(t, async ({ create, sockets, requests, tick, reply }) => {
    const panel = create({ mode: 'ws', poll: '/api/panel', pollInterval: 3000 });
    panel.start('one');
    assert.equal(sockets[0].url, 'wss://panel.test/api/ws');
    sockets[0].open();
    sockets[0].message('system', { a: 1, b: 2 });
    await tick(1);
    assert.deepEqual(panel.get('system'), { a: 1, b: 2 });
    sockets[0].drop();
    assert.equal(requests.length, 1);
    assert.equal(panel.mode, 'poll');
    await tick(749);
    assert.equal(sockets.length, 1);
    await tick(1);
    assert.equal(sockets.length, 2);
    sockets[1].open();
    assert.equal(requests[0].signal.aborted, false, 'a handshake is not a usable feed');
    sockets[1].message('system', { a: 3 }, true);
    assert.equal(requests[0].signal.aborted, true);
    assert.equal(panel.getStatus().phase, 'live');
    assert.equal(panel.mode, 'ws');
    sockets[1].message('system', { b: 4 }, true);
    await reply(requests[0], { system: { stale: true } });
    await tick(1);
    assert.deepEqual(panel.get('system'), { a: 3, b: 4 });
    assert.ok(panel.getStatus().lastUpdated > 1000);
    await tick(60_000);
    assert.equal(requests.length, 1, 'healthy WebSocket must not keep polling');
  });
});

test('polling waits for the full response, backs off on failure, and returns to the configured cadence', async (t) => {
  await withClock(t, async ({ create, requests, tick, reply }) => {
    const panel = create({ mode: 'poll', poll: '/api/panel', pollInterval: 500 });
    panel.start();
    await tick(1900);
    assert.equal(requests.length, 1, 'a slow request must not overlap');
    await reply(requests[0], {}, 503);
    assert.equal(panel.getStatus().phase, 'retrying');
    await tick(999);
    assert.equal(requests.length, 1);
    await tick(1);
    await reply(requests[1], {}, 503);
    await tick(1999);
    assert.equal(requests.length, 2);
    await tick(1);
    await reply(requests[2], { services: ['current'] });
    await tick(1);
    assert.deepEqual(panel.get('services'), ['current']);
    assert.equal(panel.getStatus().phase, 'live');
    await tick(499);
    assert.equal(requests.length, 4);
    await tick(10_000);
    assert.equal(requests[3].signal.aborted, true);
    assert.equal(panel.getStatus().phase, 'retrying');
    await reply(requests[3], { services: ['timed out'] });
    await tick(1000);
    assert.equal(requests.length, 5);
    assert.deepEqual(panel.get('services'), ['current']);
  });
});

test('socket attempts are capped and a stable socket resets the retry delay', async (t) => {
  await withClock(t, async ({ create, sockets, tick }) => {
    const panel = create({ mode: 'ws', ws: 'wss://panel.test/api/ws' });
    panel.start();
    for (const delay of [750, 1500, 3000, 6000, 12000, 24000, 30000, 30000]) {
      const before = sockets.length;
      sockets.at(-1).open();
      sockets.at(-1).drop();
      await tick(delay - 1);
      assert.equal(sockets.length, before);
      await tick(1);
      assert.equal(sockets.length, before + 1);
    }
    sockets.at(-1).open();
    sockets.at(-1).message('system', {});
    await tick(15_000);
    sockets.at(-1).drop();
    const before = sockets.length;
    await tick(750);
    assert.equal(sockets.length, before + 1);
  });
});

test('hang, hidden tab, offline and auth loss are independently cleaned up', async (t) => {
  await withClock(t, async ({ create, doc, win, sockets, requests, tick, reply }) => {
    const panel = create({ mode: 'ws', poll: '/api/panel', pollInterval: 500 });
    let expired = 0;
    win.addEventListener('nas:auth-expired', () => expired++);
    panel.start('one');
    await tick(8000);
    assert.equal(sockets[0].closed, true, 'hanging handshake is abandoned');
    assert.equal(requests.length, 1);
    doc.visibilityState = 'hidden';
    doc.dispatchEvent(new Event('visibilitychange'));
    assert.equal(requests[0].signal.aborted, true);
    assert.equal(panel.getStatus().phase, 'paused');
    await tick(60_000);
    assert.equal(sockets.length, 1);
    assert.equal(requests.length, 1);
    await reply(requests[0], { services: ['paused request'] });
    doc.visibilityState = 'visible';
    doc.dispatchEvent(new Event('visibilitychange'));
    assert.equal(sockets.length, 2);
    sockets[1].open();
    sockets[1].message('services', ['visible']);
    await tick(1);
    assert.deepEqual(panel.get('services'), ['visible']);
    win.dispatchEvent(new Event('pagehide'));
    assert.equal(sockets[1].closed, true);
    win.dispatchEvent(new Event('pageshow'));
    assert.equal(sockets.length, 3);
    win.dispatchEvent(new Event('offline'));
    assert.equal(sockets[2].closed, true);
    assert.equal(panel.getStatus().phase, 'offline');
    await tick(60_000);
    assert.equal(sockets.length, 3);
    win.dispatchEvent(new Event('online'));
    sockets[3].drop(4401);
    assert.equal(expired, 1);
    assert.equal(panel.get('services'), undefined);
    assert.equal(panel.owner, null);
    await tick(60_000);
    assert.equal(sockets.length, 4);
    assert.equal(requests.length, 1);
  });
});

test('an open socket that does not deliver a usable snapshot falls back', async (t) => {
  await withClock(t, async ({ create, sockets, requests, tick }) => {
    const panel = create({ mode: 'ws', poll: '/api/panel' });
    panel.start();
    sockets[0].open();
    sockets[0].onmessage({ data: '{"data":"garbled snapshot"}' });
    assert.equal(panel.getStatus().phase, 'connecting');
    await tick(11_999);
    assert.equal(requests.length, 0);
    await tick(1);
    assert.equal(sockets[0].closed, true);
    assert.equal(panel.mode, 'poll');
    assert.equal(requests.length, 1);
  });
});
