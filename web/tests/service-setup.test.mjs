import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('setup validation rejects incomplete or ambiguous credentials and non-HTTP routes', async () => {
  const server = await createServer({server:{middlewareMode:true,hmr:false},optimizeDeps:{noDiscovery:true,include:[]},appType:'custom'});
  try {
    const {credentialProblem,routeModes,singleRouteModes,verificationLabel} = await server.ssrLoadModule('/src/service-setup-state.ts');
    assert.equal(credentialProblem('jellyfin',{token:'draft',api_key:''}),'');
    assert.notEqual(credentialProblem('jellyfin',{token:'draft',api_key:'other'}),'');
    assert.notEqual(credentialProblem('qbittorrent',{password:'draft'}),'');
    assert.equal(credentialProblem('qbittorrent',{username:'a',password:'b'}),'');
    assert.equal(credentialProblem('opensubsonic',{api_key:'draft'}),'');
    assert.notEqual(credentialProblem('opensubsonic',{api_key:'draft',username:'a',password:'b'}),'');
    assert.equal(credentialProblem('aria2',{token:'secret'}),'');
    assert.notEqual(credentialProblem('aria2',{token:'token:secret'}),'');
    assert.equal(credentialProblem('webmusic',{token:'draft'}),'');
    assert.notEqual(credentialProblem('webmusic',{token:'draft',password:'other'}),'');
    assert.deepEqual(routeModes('metax',['local','forward_auth']),[]);
    assert.notEqual(credentialProblem('metax',{token:'secret'}),'');
    assert.deepEqual(routeModes('dockcg',['local','forward_auth']),[]);
    assert.deepEqual(routeModes('aria2',['local','forward_auth']),[]);
    assert.deepEqual(routeModes('docker',['local','forward_auth']),[]);
    assert.deepEqual(routeModes('jellyfin',['oidc','none','local']),['oidc','local']);
    assert.deepEqual(singleRouteModes('webmusic',['local','oidc'],'members'),['session_bridge','local','oidc']);
    assert.deepEqual(singleRouteModes('qbittorrent',['local'],'admin'),['session_bridge','local']);
    assert.deepEqual(singleRouteModes('qbittorrent',['local'],'members'),['local']);
    assert.deepEqual(routeModes('webmusic',['session_bridge','local']),['local']);
    assert.match(verificationLabel.invalid_credentials,/未保存/);
  } finally { await server.close(); }
});

test('credential choices follow the declared complete field sets and isolate their submissions', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { credentialChoices, credentialProblem, selectedCredentials } = await server.ssrLoadModule('/src/service-setup-state.ts');
  const fields = [
    { key: 'token', label: '兼容令牌', secret: true },
    { key: 'api_key', label: 'API Key', secret: true },
    { key: 'username', label: '用户名', secret: false },
    { key: 'password', label: '密码', secret: true },
  ];
  const choices = credentialChoices('opensubsonic', fields, [
    ['api_key'], ['username', 'password'], ['password', 'username'], ['not_declared'], ['token', 'token'],
  ]);
  assert.deepEqual(choices.map(choice => [choice.id, choice.label]), [
    ['api_key', 'API Key'], ['password,username', '用户名 + 密码'],
  ]);
  assert.deepEqual(selectedCredentials(choices[0], { api_key: 'canned-next', token: 'canned-old', username: 'canned-old' }),
    { api_key: 'canned-next' });
  assert.deepEqual(selectedCredentials(undefined, { api_key: 'canned-old' }), {});
  assert.notEqual(credentialProblem('opensubsonic', { username: 'canned-partial' }, [['username', 'password']]), '');
  assert.equal(credentialProblem('future-adapter', { api_key: 'canned-value' }, [['api_key']]), '');
  assert.deepEqual(credentialChoices('jellyfin', fields, undefined).map(choice => choice.id), ['token', 'api_key']);
  assert.deepEqual(credentialChoices('jellyfin', fields, []), []);
  assert.notEqual(credentialProblem('webmusic', { token: '  ' }), '');
});
