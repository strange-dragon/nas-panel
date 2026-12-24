import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { test } from 'node:test';
import { createServer } from 'vite';

test('batch preview sends only explicit scoped selectors and never accepts an applied or stale batch', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => vite.close());
  const { loadBatchPreview } = await vite.ssrLoadModule('/src/batch-provision-preview.tsx');
  const controller = new AbortController();
  const services = [{ service_id: 'b', revision: 5, auth_mode: 'local' }, { service_id: 'a', revision: 2, auth_mode: 'oidc' }];
  const record = (service_id, auth_mode) => ({ service_id, auth_mode, applied: false, requires_manual_merge: true,
    required_runtime: { applied: false, managed_by: 'deployment_operator', required_files: [], mounts: [],
      haproxy: { minimum_version: '2.2', required_features: ['http'] },
      authelia: { required: true, forward_auth_endpoint: null, config_managed_externally: true },
      reload: { manual_only: true, validate: 'haproxy -c -f <haproxy-config>',
        reload: 'systemctl reload haproxy', note: 'manual' } },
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

test('batch review download is a deterministic receipt of checked revisions, not a config export', async t => {
  const vite = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => vite.close());
  const { batchReviewText, loadBatchPreview, BatchReviewDownload } = await vite.ssrLoadModule('/src/batch-provision-preview.tsx');
  const a = 'a'.repeat(32), b = 'b'.repeat(32);
  const choices = [{ service_id: b, auth_mode: 'oidc', revision: 10 }, { service_id: a, auth_mode: 'local', revision: 2 }];
  const records = choices.map(({ service_id, auth_mode }) => ({
    service_id, auth_mode, applied: false, requires_manual_merge: true,
    required_runtime: { applied: false, managed_by: 'deployment_operator', required_files: [], mounts: [],
      haproxy: { minimum_version: '2.2', required_features: ['http'] },
      authelia: { required: true, forward_auth_endpoint: null, config_managed_externally: true },
      reload: { manual_only: true, validate: 'haproxy -c -f <haproxy-config>',
        reload: 'systemctl reload haproxy', note: 'manual' } },
    warnings: ['administrator supplied text'], haproxy_global: 'global', haproxy_common: 'http-request',
    haproxy_frontend: 'private-route', haproxy_backend: 'internal.example', haproxy_authelia_backend: 'sensitive',
    authelia_access_control: 'private-rule', authelia_oidc_client: 'client_secret: example',
  }));
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({
    applied: false, requires_manual_merge: true, previews: records,
  }));
  const previews = await loadBatchPreview('admin-a', choices, new AbortController().signal);
  const review = batchReviewText(choices, previews);
  assert.equal(review, batchReviewText([...choices].reverse(), [...previews].reverse()));
  assert.deepEqual(review.trimEnd().split('\n').slice(4), [
    `服务 ID：${a} ｜ 预览版本：2 ｜ 认证：保留应用本地登录 ｜ 提示：1 条`,
    `服务 ID：${b} ｜ 预览版本：10 ｜ 认证：原生 OIDC ｜ 提示：1 条`,
  ]);
  for (const value of [...records[0].warnings, ...Object.entries(records[0]).filter(([k]) => /^(haproxy|authelia)_/.test(k)).map(([, v]) => v)]) {
    assert.ok(!review.includes(value));
  }
  for (const [selected, returned] of [
    [[], []], [choices, [previews[0]]], [[choices[0], choices[0]], previews],
    [[{ ...choices[0], revision: Infinity }, choices[1]], previews],
    [[{ ...choices[0], auth_mode: 'local' }, choices[1]], previews],
    [choices, [{ ...previews[0], applied: true }, previews[1]]],
    [[{ ...choices[0], service_id: 'x\nexternal-address' }, choices[1]], [{ ...previews[0], service_id: 'x\nexternal-address' }, previews[1]]],
  ]) assert.equal(batchReviewText(selected, returned), null);
  const post = { ...choices[0], oidc_client_auth_method: 'client_secret_post' };
  const confirmed = { ...previews[0], oidc_client_auth_method: post.oidc_client_auth_method };
  assert.equal(batchReviewText([post], [previews[0]]), null, 'reject implicit Basic for a selected Post profile');
  assert.match(batchReviewText([post], [confirmed]), /client_secret_post/);
  assert.equal(batchReviewText([{ ...post, oidc_client_auth_method: 'bad\\nentry' }],
    [{ ...confirmed, oidc_client_auth_method: 'bad\\nentry' }]), null);
  const markup = renderToStaticMarkup(React.createElement(BatchReviewDownload, { review }));
  assert.match(markup, /download="nas-panel-proxy-review.txt"/);
  const [, data] = markup.match(/href="data:text\/plain;charset=utf-8,([^"]+)"/);
  assert.equal(decodeURIComponent(data), review);
  assert.doesNotMatch(renderToStaticMarkup(React.createElement(BatchReviewDownload, { review: null })), /href=/);
  assert.equal(fetch.mock.callCount(), 1, 'preparing the handoff has no request of its own');
});

test('deployment separates preflight from reviewed writes and refuses raw secrets', async t => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom' });
  t.after(() => vite.close());
  const { checkBundle } = await vite.ssrLoadModule('/src/batch-provision-preview.tsx');
  const signal = new AbortController().signal;
  const choice = { service_id: 'a'.repeat(32), revision: 1, auth_mode: 'oidc', oidc_client_auth_method: 'client_secret_post', redirect_uri: 'https://media.test/callback' };
  const plan = '1'.repeat(64);
  const fetch = t.mock.method(globalThis, 'fetch', async (url, init) => {
    const body = JSON.parse(init.body);
    assert.equal(init.headers.get('X-NAS-User-ID'), 'admin');
    assert.equal(body.services[0].oidc_client_auth_method, 'client_secret_post');
    const apply = url.endsWith('/apply');
    assert.equal(body.confirm, apply ? 'APPLY' : undefined);
    assert.equal(body.plan_id, apply ? plan : undefined);
    return Response.json({ ready: true, dry_run: !apply, applied: apply, can_apply: true, plan_id: plan,
      files: [{ path: 'haproxy.cfg', changed: true }], retained_service_ids: ['b'.repeat(32)], service_ids: [choice.service_id] });
  });
  await assert.rejects(checkBundle('admin', [{ ...choice, client_secret_hash: 'plain' }], signal), /哈希/);
  assert.equal(fetch.mock.callCount(), 0);
  const items = [{ ...choice, client_secret_hash: '$pbkdf2-sha512$310000$' + 'A'.repeat(24) + '$' + 'B'.repeat(86) }];
  const result = await checkBundle('admin', items, signal);
  assert.equal(result.applied, false);
  assert.equal(result.retained, 1);
  assert.deepEqual(result.changed, ['haproxy.cfg']);
  assert.equal((await checkBundle('admin', items, signal, result.id)).applied, true);
  fetch.mock.mockImplementation(async () => Response.json({ ready: false, errors: [{ message: '旧管理区' }] }));
  await assert.rejects(checkBundle('admin', items, signal), /旧管理区/);
});

test('bridge batch requires exact combined revisions and cannot use the legacy apply writer',async t=>{
  const vite=await createServer({server:{middlewareMode:true,hmr:false},appType:'custom'});
  t.after(()=>vite.close());
  const {loadBatchPlan,checkBundle}=await vite.ssrLoadModule('/src/batch-provision-preview.tsx');
  const service_id='a'.repeat(32),revision=4;
  const choices=[{service_id,revision:11,sso_revision:revision,auth_mode:'session_bridge'}];
  const runtime={activation:'deployment_operator_only',shared_gateway_once:true,requires_native_validation:true,
    service_revision:revision,strategy:'webmusic_personal_session',panel_environment:{},haproxy_environment:{},
    private_backend:'backend be_nasp_broker',panel_access_rule:'policy: two_factor',note:'review'};
  const preview={service_id,auth_mode:'session_bridge',applied:false,requires_manual_merge:true,
    warnings:[],haproxy_global:'',haproxy_common:'',haproxy_frontend:'',haproxy_backend:'',
    haproxy_authelia_backend:'',authelia_access_control:'',authelia_oidc_client:'',
    required_runtime:{applied:false,managed_by:'deployment_operator',required_files:[],mounts:[],
      haproxy:{required_features:[]},authelia:{},reload:{manual_only:true,validate:'validate',reload:'reload'},bridge:runtime}};
  const combined={applied:false,requires_manual_merge:true,service_revisions:{[service_id]:revision},
    haproxy_global:'global',haproxy_frontend:'frontend rules',haproxy_backends:'backend rules',
    authelia_access_control:'rules',panel_environment:{},haproxy_environment:{}};
  const payload={previews:[preview],applied:false,requires_manual_merge:true,combined_bridge:combined};
  const fetch=t.mock.method(globalThis,'fetch',async(_url,init)=>{
    // Admin edit CAS stays the full config revision, but the deployed login grant is scoped.
    assert.deepEqual(JSON.parse(init.body).services,[{service_id,revision:11,auth_mode:'session_bridge'}]);
    return Response.json(payload);
  });
  const signal=new AbortController().signal;
  assert.deepEqual(await loadBatchPlan('admin',choices,signal),{previews:[preview],combined});
  await assert.rejects(checkBundle('admin',choices,signal),/旧部署写入器/);
  assert.equal(fetch.mock.callCount(),1);
  fetch.mock.mockImplementation(async()=>Response.json({...payload,combined_bridge:{...combined,service_revisions:{[service_id]:5}}}));
  await assert.rejects(loadBatchPlan('admin',choices,signal),/格式无效/);
});
