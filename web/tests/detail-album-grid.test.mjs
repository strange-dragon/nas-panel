import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('service detail album-grid renders only same-service issued covers and distinguishes data states', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => vite.close());
  const { getServiceSummary } = await vite.ssrLoadModule('/src/service-runtime-api.ts');
  const { ManifestWidgetRenderer } = await vite.ssrLoadModule('/src/services.tsx');
  const id = 'a'.repeat(32), image = '/api/services/' + id + '/media/os-' + 'b'.repeat(64);
  let response;
  t.mock.method(globalThis, 'fetch', async (path) => {
    assert.equal(path, '/api/services/' + id + '/data');
    return Response.json({ data: response });
  });
  async function render(payload, widgets = ['album-grid']) {
    response = { state: 'healthy', ...payload };
    const data = await getServiceSummary(id, false);
    return renderToStaticMarkup(React.createElement(ManifestWidgetRenderer, { widgets, instanceId: id, data }));
  }
  const albums = [{ title: 'Own', artist: 'Artist', img: image }, { title: 'No art' },
    { title: 'Different instance', img: image.replace(id, 'd'.repeat(32)) },
    { title: 'Not an issued cover', img: 'https://external.invalid/raw.jpg' },
    { title: 'Wrong field', image_url: 'https://external.invalid/leak' }];
  const html = await render({ albums_state: 'ready', recent_albums: albums });
  assert.equal((html.match(/<img\b/g) || []).length, 1);
  assert.ok(html.includes('src="' + image + '"'));
  assert.match(html, /loading="lazy"/);
  assert.match(html, /data-local-cover="1"/);
  assert.doesNotMatch(html, /external\.invalid|暂不可用/);
  for (const row of albums) assert.ok(html.includes(row.title));
  assert.ok(!(await render({ albums_state: 'ready', recent_albums: albums }, ['status'])).includes('<img'));
  assert.match(await render({ albums_state: 'ready', recent_albums: [] }), /当前账号没有最近专辑/);
  const partial = await render({ albums_state: 'partial', recent_albums: albums });
  assert.match(partial, /部分专辑数据不可用/);
  assert.match(partial, /data-local-cover="1"/);
  for (const payload of [
    { albums_state: 'ready' }, { recent_albums: [] }, { albums_state: 'unreachable', recent_albums: albums },
    { albums_state: 'unavailable', recent_albums: [] }, { albums_state: 'unexpected', recent_albums: albums },
  ]) {
    const unavailable = await render(payload);
    assert.match(unavailable, /最近专辑暂不可用/);
    assert.doesNotMatch(unavailable, /当前账号没有最近专辑|<img/);
  }
  assert.match(await render({ recent_albums: albums }), /data-local-cover="1"/);
  assert.doesNotMatch(await render({ state: 'credentials_required', albums_state: 'ready', recent_albums: albums }), /<img|当前账号没有最近专辑/);
});
