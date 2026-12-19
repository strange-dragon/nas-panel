import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('birth profile API normalizes date, validates input and binds saves to the loaded user', async (t) => {
  const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => server.close());
  const { loadBirthProfile, saveBirthProfile } = await server.ssrLoadModule('/src/profile-api.ts');
  const user = 'a'.repeat(64), fields = { date: '1994-08-07', hour: 7, gender: '男', sihua: 'feixing' };
  const headers = { 'X-NAS-User-ID': user };
  const signal = new AbortController().signal;
  t.mock.method(globalThis, 'fetch', async (path, init) => {
    assert.equal(path, '/api/profile/birth');
    if (init.method === 'PUT') {
      assert.equal(init.headers['X-NAS-User-ID'], user);
      assert.deepEqual(JSON.parse(init.body), fields);
      return Response.json({ error: 'profile_user_mismatch' }, { status: 409 });
    }
    assert.equal(init.signal, signal);
    return Response.json({ ...fields, date: '1994-8-7', configured: true }, { headers });
  });
  const result = await loadBirthProfile(signal);
  assert.deepEqual(result, { userId: user, fields });
  await assert.rejects(saveBirthProfile(result.userId, result.fields), /登录账号已变化/);

  const otherHeaders = { 'X-NAS-User-ID': 'b'.repeat(64) };
  globalThis.fetch = async () => Response.json({ ...fields, configured: false }, { headers: otherHeaders });
  assert.deepEqual(await loadBirthProfile(signal), { userId: 'b'.repeat(64), fields: null });

  for (const [body, responseHeaders] of [[fields, {}], [{ ...fields, configured: true, hour: '7' }, headers], [[fields], headers]]) {
    globalThis.fetch = async () => Response.json(body, { headers: responseHeaders });
    await assert.rejects(loadBirthProfile(signal), /生辰配置格式无效/);
  }
});
