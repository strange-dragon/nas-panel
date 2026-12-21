import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('first-use link and auth status distinguish explicit from fallback', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom' });
  t.after(() => server.close());
  const { serviceBrowserTarget, firstUseAuthStatus } = await server.ssrLoadModule('/src/first-use.ts');
  const form = { adapter_id: 'jellyfin', visibility: 'admin', public_url: '', base_url: 'http://nas.test:8096' };
  assert.equal(serviceBrowserTarget(form).source, 'server-fallback');
  assert.equal(serviceBrowserTarget({ ...form, public_url: 'https://watch.test/web/' }).source, 'explicit');
  for (const public_url of ['https://user:password@nas.test', 'javascript:alert(1)', '//nas.test']) {
    assert.equal(serviceBrowserTarget({ ...form, public_url }), null);
  }
  assert.equal(serviceBrowserTarget({ ...form, visibility: 'members' }), null);
  assert.equal(serviceBrowserTarget({ ...form, adapter_id: 'metax' }), null);
  assert.equal(serviceBrowserTarget({ ...form, adapter_id: 'es-de' }), null);
  assert.equal(serviceBrowserTarget({ ...form, adapter_id: 'es-de', public_url: 'https://games.test' }).source, 'explicit');
  const auth = { autoLoginSuppressed: false, configured: false, configurationError: null, error: null };
  assert.equal(firstUseAuthStatus(auth), 'status-unavailable');
  assert.equal(firstUseAuthStatus({ ...auth, error: 'Failed to fetch' }), 'status-unavailable');
  assert.equal(firstUseAuthStatus({ ...auth, configurationError: 'missing' }), 'unconfigured');
  assert.equal(firstUseAuthStatus({ ...auth, configured: true }), 'login-failed');
  assert.equal(firstUseAuthStatus({ ...auth, configured: true, autoLoginSuppressed: true }), 'signed-out');
});
