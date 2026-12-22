import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('service actions never report saving or applying a malformed result', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => vite.close());
  const api = await vite.ssrLoadModule('/src/service-actions-api.ts');
  const service = { id: 'abc', revision: 7 };
  const credential = { token: 'draft-fixture' };
  const preview = { service_id: 'abc', auth_mode: 'oidc', requires_manual_merge: true, applied: false,
    required_runtime: { applied: false, managed_by: 'deployment_operator', required_files: [], mounts: [],
      haproxy: { minimum_version: '2.2', required_features: ['http'] },
      authelia: { required: true, forward_auth_endpoint: null, config_managed_externally: true },
      reload: { manual_only: true, validate: 'haproxy -c -f <haproxy-config>',
        reload: 'systemctl reload haproxy', note: 'manual' } },
    warnings: [], haproxy_global: '', haproxy_common: '', haproxy_frontend: '', haproxy_backend: '',
    haproxy_authelia_backend: '', authelia_access_control: '', authelia_oidc_client: '' };
  const mocks = t.mock.method(globalThis, 'fetch', async (path, init) => {
    assert.equal(init.headers.get('X-NAS-User-ID'), 'same-user');
    if (path.endsWith('/credentials/verify-and-save')) {
      assert.deepEqual(JSON.parse(init.body), { credentials: credential, revision: 7 });
      return Response.json({ ok: false, saved: false, verification: 'invalid_credentials' });
    }
    if (path.endsWith('/credentials')) {
      assert.equal(init.method, 'PUT');
      return Response.json({ ok: true, credentials_configured: true });
    }
    assert.equal(path, '/api/services/abc/provision/preview');
    assert.equal(init.headers.get('X-NAS-Service-Revision'), '7');
    return Response.json({ preview });
  });
  assert.deepEqual(await api.verifyServiceCredentials('same-user', service, credential),
    { saved: false, verification: 'invalid_credentials' });
  await api.saveServiceCredentials('same-user', service, credential);
  assert.deepEqual(await api.previewServiceConfig('same-user', service, 'oidc'), preview);
  const before = mocks.mock.callCount();
  await assert.rejects(api.previewServiceConfig('same-user', service, 'other'), /有效的认证模式/);
  assert.equal(mocks.mock.callCount(), before);
  const bridgeRuntime={activation:'deployment_operator_only',shared_gateway_once:true,requires_native_validation:true,
    service_revision:7,strategy:'qbittorrent_native_basic',panel_environment:{NASP_BRIDGE_ENABLED:'1'},
    haproxy_environment:{},private_backend:'backend be_nasp_broker',panel_access_rule:'policy: two_factor',note:'review only'};
  const bridgePreview={...preview,auth_mode:'session_bridge',required_runtime:{...preview.required_runtime,bridge:bridgeRuntime}};
  mocks.mock.mockImplementation(async () => Response.json({preview:bridgePreview}));
  assert.deepEqual(await api.previewServiceConfig('same-user',service,'session_bridge'),bridgePreview);
  mocks.mock.mockImplementation(async () => Response.json({preview:{...bridgePreview,required_runtime:{
    ...bridgePreview.required_runtime,bridge:{...bridgeRuntime,service_revision:8}}}}));
  await assert.rejects(api.previewServiceConfig('same-user',service,'session_bridge'),/操作返回的格式无效/);
  mocks.mock.mockImplementation(async () => Response.json({preview:{...bridgePreview,required_runtime:preview.required_runtime}}));
  await assert.rejects(api.previewServiceConfig('same-user',service,'session_bridge'),/操作返回的格式无效/);
  mocks.mock.mockImplementation(async () => Response.json({ preview: { ...preview, applied: true } }));
  await assert.rejects(api.previewServiceConfig('same-user', service, 'oidc'), /操作返回的格式无效/);
  mocks.mock.mockImplementation(async () => Response.json({ ok: true, saved: true, verification: 'verified' }));
  await assert.rejects(api.verifyServiceCredentials('same-user', service, credential), /操作返回的格式无效/);

  const updated = { id: 'abc', revision: 8, adapter_id: 'jellyfin', name: 'Media', icon: 'film',
    url: 'https://media.test', public_url: 'https://media.test', visibility: 'members',
    credential_mode: 'per-user', credentials_configured: true,
    health: {state: 'unknown', status_code: null, checked_at: null, error: null} };
  mocks.mock.mockImplementation(async () => Response.json({ ok: true, saved: true, verification: 'verified', service: updated }));
  assert.deepEqual(await api.verifyServiceCredentials('same-user', service, credential),
    { saved: true, verification: 'verified', service: updated });
});
