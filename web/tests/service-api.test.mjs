import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('typed service endpoints handle member projection, registration, discovery, and invalid responses', async (t) => {
  const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => server.close());
  const api = await server.ssrLoadModule('/src/service-api.ts');
  const publicFields = { id: 'svc', revision: 1, name: 'Music', icon: 'notes', adapter_id: 'webmusic',
    url: 'https://music.test', public_url: 'https://music.test', visibility: 'members',
    credential_mode: 'per-user', credentials_configured: false,
    health: { state: 'unknown', checked_at: null, status_code: null, error: null } };
  const draft = { name: 'Music', adapter_id: 'webmusic', base_url: 'https://music.internal.test',
    public_url: 'https://music.test', visibility: 'members', credential_mode: 'per-user',
    settings: {}, allowed_groups: [], icon: 'notes', revision: 1, confirm_credentials_reset: false };
  const discovery = { reachable: true, matched: true, requires_confirmation: false,
    adapter_id: 'webmusic', version: null, title: null };
  const docker = { available: true, services: [{container_id: 'ct', name: 'Music',
    adapter_id: 'webmusic', base_url: 'http://music.internal.test', public_url: 'https://music.test'}] };
  const fetchMock = t.mock.method(globalThis, 'fetch', async (path, init) => {
    if (path === '/api/services' && !init.method) return Response.json({services: [publicFields]});
    if (path === '/api/services/discover' && init.method === 'POST') {
      assert.deepEqual(JSON.parse(init.body), {url: draft.base_url, adapter_id: draft.adapter_id});
      return Response.json(discovery);
    }
    if (path === '/api/services/discover/docker') return Response.json(docker);
    assert.equal(path, '/api/services/s%2Fv');
    assert.equal(init.method, 'PATCH');
    assert.equal(init.headers.get('X-NAS-User-ID'), 'current');
    assert.deepEqual(JSON.parse(init.body), draft);
    return Response.json({ok: true, service: {...publicFields, base_url: draft.base_url}});
  });
  assert.deepEqual(await api.listRegisteredServices(), [publicFields]);
  assert.deepEqual(await api.discoverHttpService(draft.base_url, draft.adapter_id), discovery);

  assert.deepEqual((await api.discoverLocalDocker()).services, docker.services);
  fetchMock.mock.mockImplementation(async () => Response.json({available: true, services: [{...docker.services[0], public_url: 42}]}));
  await assert.rejects(api.discoverLocalDocker(), /服务接口返回的格式无效/);

  // The invalid Docker fixture above is intentionally scoped to that assertion.
  // Restore the registration response before testing saveRegisteredService.
  fetchMock.mock.mockImplementation(async (path, init) => {
    assert.equal(path, '/api/services/s%2Fv');
    assert.equal(init.method, 'PATCH');
    assert.equal(init.headers.get('X-NAS-User-ID'), 'current');
    assert.deepEqual(JSON.parse(init.body), draft);
    return Response.json({ok: true, service: {...publicFields, base_url: draft.base_url}});
  });
  assert.equal((await api.saveRegisteredService('current', 's/v', draft)).base_url, draft.base_url);

  fetchMock.mock.mockImplementation(async () => Response.json({services: [{...publicFields, revision: '1'}]}));
  await assert.rejects(api.listRegisteredServices(), /服务接口返回的格式无效/);
  fetchMock.mock.mockImplementation(async () => Response.json({error: 'service_changed', message: '请刷新'}, {status: 409}));
  await assert.rejects(api.saveRegisteredService('current', 's/v', draft), /请刷新/);
  fetchMock.mock.mockImplementation(async () => Response.json({available: true, services: [null]}));
  await assert.rejects(api.discoverLocalDocker(), /服务接口返回的格式无效/);
  fetchMock.mock.mockImplementation(async () => Response.json({reachable: 'yes'}));

  await assert.rejects(api.discoverHttpService(draft.base_url, draft.adapter_id), /服务接口返回的格式无效/);

  const refreshController = new AbortController();
  fetchMock.mock.mockImplementation(async (path, init) => {
    assert.equal(path, '/api/services');
    assert.equal(init.signal, refreshController.signal);
    return Response.json({services: []});
  });
  assert.deepEqual(await api.listRegisteredServices(refreshController.signal), []);
  refreshController.abort();
});
