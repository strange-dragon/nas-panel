import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('batch preview sends only explicit scoped selectors and never accepts an applied or stale batch', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => vite.close());
  const { loadBatchPreview } = await vite.ssrLoadModule('/src/batch-provision-preview.tsx');
  const controller = new AbortController();
  const services = [{ service_id: 'b', revision: 5, auth_mode: 'local' }, { service_id: 'a', revision: 2, auth_mode: 'oidc' }];
  const record = (service_id, auth_mode) => ({ service_id, auth_mode, applied: false, requires_manual_merge: true,
    warnings: [], haproxy_global: '', haproxy_common: '', haproxy_frontend: '', haproxy_backend: '',
    haproxy_authelia_backend: '', authelia_access_control: '', authelia_oidc_client: '' });
  const body = { applied: false, requires_manual_merge: true, previews: [record('a', 'oidc'), record('b', 'local')] };
  const fetch = t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(url, '/api/services/provision/batch-preview');
    assert.equal(init.method, 'POST');
    assert.equal(init.signal, controller.signal);
    assert.equal(init.headers.get('X-NAS-User-ID'), 'admin-a');
    assert.deepEqual(JSON.parse(init.body), { services });
    return Response.json(body);
  });
  assert.deepEqual(await loadBatchPreview('admin-a', services, controller.signal), body.previews);
  await assert.rejects(loadBatchPreview('admin-a', [], controller.signal), /请选择/);
  assert.equal(fetch.mock.callCount(), 1);
  for (const invalid of [{ ...body, applied: true }, { ...body, previews: [record('a', 'oidc'), record('a', 'oidc')] },
    { ...body, previews: [record('a', 'local'), record('b', 'local')] }]) {
    fetch.mock.mockImplementation(async () => Response.json(invalid));
    await assert.rejects(loadBatchPreview('admin-a', services, controller.signal), /格式无效/);
  }
  fetch.mock.mockImplementation(async () => Response.json({ message: '服务配置已变更，请刷新' }, { status: 409 }));
  await assert.rejects(loadBatchPreview('admin-a', services, controller.signal), /请刷新/);
});
