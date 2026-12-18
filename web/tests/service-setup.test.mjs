import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('setup validation rejects incomplete or ambiguous credentials and non-HTTP routes', async () => {
  const server = await createServer({server:{middlewareMode:true,hmr:false},optimizeDeps:{noDiscovery:true,include:[]},appType:'custom'});
  try {
    const {credentialProblem,routeModes,verificationLabel} = await server.ssrLoadModule('/src/service-setup-state.ts');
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
    assert.match(verificationLabel.invalid_credentials,/未保存/);
  } finally { await server.close(); }
});
