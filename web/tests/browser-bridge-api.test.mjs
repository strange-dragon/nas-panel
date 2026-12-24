import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createServer} from 'vite';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';

test('bridge API validates opaque revision and exact service target; never follows redirects or saves passwords',async t=>{
  const v=await createServer({server:{middlewareMode:true},appType:'custom'}); t.after(()=>v.close());
  const api=await v.ssrLoadModule('/src/browser-bridge-api.ts');
  const svc={id:'fixture',revision:9,config_revision:8,sso_revision:5,adapter_id:'webmusic',public_url:'https://music.test'};
  const rev='9007199254740993';
  const status={supported:true,bound:true,binding_revision:rev,service_revision:5,shared_instance:false};
  const mock=t.mock.method(globalThis,'fetch',async(path,init)=>{
    assert.equal(init.credentials,'same-origin');assert.equal(init.redirect,'error');assert.equal(init.cache,'no-store');
    assert.equal(init.headers['X-NAS-User-ID'],'user-a');
    if(path.includes('/status/'))return Response.json(status);
    if(path.endsWith('/start')){
      assert.deepEqual(JSON.parse(init.body),{service_id:'fixture',service_revision:5});
      return Response.json({action:'https://music.test/.nas-panel-bridge/redeem',ticket:'a'.repeat(43)});
    }
    if(path.endsWith('/unbind')){
      assert.equal(JSON.parse(init.body).binding_revision,rev);return Response.json({bound:false});
    }
    assert.equal(JSON.parse(init.body).binding_revision,rev);
    return Response.json({bound:true,binding_revision:rev,verification_logout_confirmed:true});
  });
  assert.deepEqual(await api.bridgeStatus('user-a',svc),status);
  await api.bindBrowserAccount('user-a',svc,status,{username:'fixture',password:'fixture-secret',shared_instance_confirmed:false});
  await api.unbindBrowserAccount('user-a',svc,status);
  assert.equal((await api.prepareBrowserLaunch('user-a',svc)).action,'https://music.test/.nas-panel-bridge/redeem');
  for(const action of ['https://evil.test/.nas-panel-bridge/redeem','http://music.test/.nas-panel-bridge/redeem','https://music.test/other']){
    mock.mock.mockImplementation(async()=>Response.json({action,ticket:'a'.repeat(43)}));
    await assert.rejects(api.prepareBrowserLaunch('user-a',svc),/响应格式无效/);
  }
  mock.mock.mockImplementation(async()=>Response.json({...status,binding_revision:Number(rev)}));
  await assert.rejects(api.bridgeStatus('user-a',svc),/响应格式无效/);
  assert.throws(()=>api.submitBrowserLaunch({action:'https://evil.test/.nas-panel-bridge/redeem',ticket:'a'.repeat(43)},svc),/响应格式无效/);
  mock.mock.mockImplementation(async()=>Response.json({error:'upstream_auth_bypassed'},{status:403}));
  await assert.rejects(api.bindBrowserAccount('user-a',svc,status,{username:'fixture',password:'fixture-secret',shared_instance_confirmed:false}),/绕过了原生认证/);
  const {BrowserBridgePanel}=await v.ssrLoadModule('/src/browser-bridge-panel.tsx');
  assert.equal(renderToStaticMarkup(React.createElement(BrowserBridgePanel,{enabled:false,userId:'user-a',service:svc})),'');
  assert.equal(renderToStaticMarkup(React.createElement(BrowserBridgePanel,{enabled:true,userId:'user-a',service:{...svc,adapter_id:'unknown'}})),'');
});
