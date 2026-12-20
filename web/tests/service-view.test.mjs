import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('service search and category/favorite filters compose without mutating source', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  try {
    const { filterServices, dockcgEntry } = await server.ssrLoadModule('/src/service-view.ts');
    const services = [{name:'Jellyfin', adapter_id:'jellyfin'}, {name:'Family Music', adapter_id:'music', favorite:true}, {name:'Cinema', adapter_id:'jellyfin', favorite:true}];
    const manifests = new Map([['jellyfin', {category:'media',name:'Jellyfin'}],['music',{category:'music', name:'Music'}]]);
    assert.deepEqual(filterServices(services,manifests,' jellyFIN ','media',true).map(s=>s.name), ['Cinema']);
    assert.deepEqual(filterServices(services,manifests,'影视','',false).map(s=>s.name), ['Cinema','Jellyfin']);
    assert.deepEqual(filterServices(services,manifests,'','music',false).map(s=>s.name), ['Family Music']);
    assert.deepEqual(filterServices(services,manifests,'unknown','',false), []);
    assert.equal(services[0].name,'Jellyfin');
    assert.equal(dockcgEntry(services), null);
    assert.equal(dockcgEntry([{adapter_id:'dockcg',url:''}]), null);
    assert.deepEqual(dockcgEntry([{adapter_id:'dockcg',url:'https://dock.test'}]),{href:'https://dock.test',external:true,label:'打开 Dockcg'});
    assert.deepEqual(dockcgEntry([{adapter_id:'dockcg',url:'https://a.test'},{adapter_id:'dockcg',url:'https://b.test'}]),{href:'#services',external:false,label:'选择 Dockcg'});
  } finally { await server.close(); }
});

test('service cards distinguish current collection account scope from supported browser login', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { serviceCardAuth } = await server.ssrLoadModule('/src/service-view.ts');
  const manifest = { credential_fields: [{ key: 'token' }], auth: { modes: ['oidc', 'forward_auth', 'local'] } };
  const memberRecord = { url: 'https://public.example.test', credential_mode: 'per-user', credentials_configured: true };
  const otherMemberRecord = { ...memberRecord, credentials_configured: false };
  const shared = { ...memberRecord, credential_mode: 'shared' };
  const sharedAfterModeChange = { ...shared, credentials_configured: false };

  assert.deepEqual(serviceCardAuth(memberRecord, manifest), {
    collection: '个人采集账号已配置', credentialConfigured: true, browser: '入口登录方式未确认',
    supported: ['OIDC', 'ForwardAuth', '应用登录'],
  });
  assert.equal(serviceCardAuth(otherMemberRecord, manifest).collection, '个人采集账号未配置');
  assert.equal(serviceCardAuth(shared, manifest).collection, '共享采集账号已配置');
  assert.equal(serviceCardAuth(sharedAfterModeChange, manifest).collection, '共享采集账号未配置');
  assert.equal(serviceCardAuth(sharedAfterModeChange, manifest).browser, '入口登录方式未确认');
});

test('service card does not infer an active login or credential status from missing capabilities', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { serviceCardAuth } = await server.ssrLoadModule('/src/service-view.ts');
  const record = { url: '', credential_mode: 'shared', credentials_configured: true };
  assert.deepEqual(serviceCardAuth(record, { credential_fields: [], auth: { modes: ['unknown', 'none'] } }), {
    collection: '无采集账号', credentialConfigured: false, browser: '无浏览器入口', supported: ['无认证'],
  });
  assert.deepEqual(serviceCardAuth({ ...record, url: 'https://public.example.test' }), {
    collection: '采集账号状态未知', credentialConfigured: false, browser: '入口登录方式未确认', supported: [],
  });
});

test('collection health is shown separately from manual probe evidence', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { serviceCollectionHealth } = await server.ssrLoadModule('/src/service-view.ts');
  const previous = 946684800;
  const checked = previous + 60;
  const healthy = serviceCollectionHealth({
    last_collection: { state: 'healthy', status_code: 200, checked_at: checked, last_success_at: previous, error: null },
  });
  assert.equal(healthy.label, '最近采集正常');
  assert.equal(healthy.checkedAt.getTime(), checked * 1000);
  assert.equal(healthy.lastSuccessAt.getTime(), previous * 1000);
  const failed = serviceCollectionHealth({
    last_collection: { state: 'unavailable', status_code: null, checked_at: checked, last_success_at: previous, error: 'unavailable' },
  });
  assert.equal(failed.label, '最近采集不可用');
  assert.equal(serviceCollectionHealth({ last_collection: null }), null);
  assert.equal(serviceCollectionHealth({}), null);
});

test('manual service health reports historical evidence, not current availability', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { serviceManualHealth } = await server.ssrLoadModule('/src/service-view.ts');
  const previous = 946684800; // 2000-01-01 UTC; deliberately old, but still valid history.
  const failed = previous + 60;

  const oldSuccess = serviceManualHealth({ state: 'healthy', checked_at: previous, last_success_at: previous });
  assert.equal(oldSuccess.label, '上次手动检查正常');
  assert.equal(oldSuccess.checkedAt.toISOString(), '2000-01-01T00:00:00.000Z');
  assert.equal(oldSuccess.lastSuccessAt.getTime(), previous * 1000);

  const laterFailure = serviceManualHealth({ state: 'unhealthy', checked_at: failed, last_success_at: previous });
  assert.equal(laterFailure.label, '上次手动检查异常');
  assert.equal(laterFailure.checkedAt.getTime(), failed * 1000);
  assert.equal(laterFailure.lastSuccessAt.getTime(), previous * 1000);

  assert.equal(serviceManualHealth({ state: 'unknown', checked_at: failed }).label, '上次手动检查结果未知');
  assert.equal(serviceManualHealth({ state: 'auth_required', checked_at: failed }).label, '上次手动检查需要认证');
  assert.equal(serviceManualHealth({ state: 'redirect', checked_at: failed }).label, '上次手动检查返回重定向');
  for (const timestamp of [null, undefined, 0, NaN, 1.5, Number.MAX_SAFE_INTEGER]) {
    assert.deepEqual(serviceManualHealth({ state: 'healthy', checked_at: timestamp, last_success_at: previous }),
      { label: '尚无手动检查记录', checkedAt: null, lastSuccessAt: null });
  }
});
