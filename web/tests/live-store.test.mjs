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
