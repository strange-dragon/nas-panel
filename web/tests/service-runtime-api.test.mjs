import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('service detail clients validate summaries, bind cancellation and handle non-success health', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => vite.close());
  const { checkServiceHealth, getServiceSummary } = await vite.ssrLoadModule('/src/service-runtime-api.ts');
  const controller = new AbortController();
  const mock = t.mock.method(globalThis, 'fetch', async (path, init) => {
    if (path.endsWith('/test')) {
      assert.equal(init.headers.get('X-NAS-Service-Revision'), '3');
      return Response.json({ ok: false, result: { reachable: false, health_state: 'unhealthy' } });
    }
    assert.equal(path, '/api/services/abc/data?refresh=1');
    assert.equal(init.signal, controller.signal);
    return Response.json({ data: { state: 'healthy', recent: [{ id: '1', title: 'Fixture', progress: 12 }],
      now: [{ title: 'Current', artist: 'Artist', album: 'Album' }],
      queue_state: 'ready', queue: [{ title: 'Next', artist: 'Artist', current: true, duration: 180000 }],
      lyrics_state: 'ready', lyrics: [{ text: '第一句', translation: 'First line', startMs: 1000 }],
      server: { version: '1.0', unused: [] }, data: { disk: 638, online:false, enabled:true, unused: [], nested:{bad:true} }, compose_projects: [{ name: 'media', running: 1, total: 2 }] } });
  });
  const data = await getServiceSummary('abc', true, controller.signal);
  assert.equal(data.state, 'healthy');
  assert.equal(data.recent[0].title, 'Fixture');
  assert.equal(data.queue_state, 'ready');
  assert.equal(data.queue[0].duration, 180000);
  assert.equal(data.lyrics_state, 'ready');
  assert.equal(data.lyrics[0].translation, 'First line');
  assert.deepEqual(data.server, { version: '1.0' });
  assert.deepEqual(data.data, { disk: 638, online: false, enabled: true });
  const { ManifestWidgetRenderer } = await vite.ssrLoadModule('/src/services.tsx');
  const { createElement } = await import('react');
  const { renderToStaticMarkup } = await import('react-dom/server');
  const rendered = renderToStaticMarkup(createElement(ManifestWidgetRenderer, { instanceId:'abc', widgets:['metrics'], data }));
  for(const value of ['disk','638','online','false','enabled','true']) assert.ok(rendered.includes('>'+value+'<'));
  assert.doesNotMatch(rendered,/nested|unused/);
  assert.deepEqual(data.compose_projects, [{ name: 'media', running: 1, total: 2 }]);
  assert.equal(await checkServiceHealth('current', { id: 'abc', revision: 3 }), 'unhealthy');

  mock.mock.mockImplementation(async () => Response.json({ data: { state: 'healthy', now: {} } }));
  await assert.rejects(getServiceSummary('abc', false), /服务数据返回的格式无效/);
  mock.mock.mockImplementation(async () => Response.json({ data: { state: 'healthy', containers: [null] } }));
  await assert.rejects(getServiceSummary('abc', false), /服务数据返回的格式无效/);
  mock.mock.mockImplementation(async (_, init) => {
    assert.equal(init.signal, controller.signal);
    return new Promise((resolve, reject) => init.signal.addEventListener('abort', () => reject(init.signal.reason)));
  });
  const request = getServiceSummary('abc', false, controller.signal);
  controller.abort();
  await assert.rejects(request, { name: 'AbortError' });
});
