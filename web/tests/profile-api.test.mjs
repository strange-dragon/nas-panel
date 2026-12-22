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

test('registered provider is scoped to current user and exact reviewed revision',async t=>{
  const server=await createServer({server:{middlewareMode:true,hmr:false},appType:'custom'});
  t.after(()=>server.close());
  const {loadBirthProfile,loadZiweiProviders,saveBirthProfile}=await server.ssrLoadModule('/src/profile-api.ts');
  const user='a'.repeat(64),id='b'.repeat(32),signal=new AbortController().signal;
  const fields={date:'2000-02-29',hour:4,gender:'女',sihua:'feixing'};
  const provider={provider_mode:'registered',provider_id:id,provider_revision:7};
  const headers={'X-NAS-User-ID':user};
  const f=t.mock.method(globalThis,'fetch',async(path,init)=>{
    if(path.endsWith('ziwei-providers'))return Response.json({providers:[{id,revision:7,name:'Chart'}],deployment_available:false},{headers});
    if(init.method==='PUT'){
      assert.deepEqual(JSON.parse(init.body),{...fields,...provider});
      return Response.json({ok:true});
    }
    return Response.json({...fields,configured:true,...provider},{headers});
  });
  assert.deepEqual(await loadZiweiProviders(user,signal),{providers:[{id,revision:7,name:'Chart'}],deploymentAvailable:false});
  assert.deepEqual((await loadBirthProfile(signal)).provider,provider);
  await saveBirthProfile(user,fields,provider);
  f.mock.mockImplementation(async()=>Response.json({providers:[{id,revision:7,name:'Chart'}],deployment_available:false},{headers:{'X-NAS-User-ID':'c'.repeat(64)}}));
  await assert.rejects(loadZiweiProviders(user,signal),/读取紫微服务列表失败/);
});
