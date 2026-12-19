import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('selected business instance is always one of the current authorized instances', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  try {
    const { resolveInstance, businessEmpty } = await server.ssrLoadModule('/src/business-data.tsx');
    const a = {id:'a',name:'A',url:'',state:'ready'};
    const b = {id:'b',name:'B',url:'',state:'credentials_required'};
    assert.equal(resolveInstance([a,b], 'b'), b);
    assert.equal(resolveInstance([a], 'b'), a);
    assert.equal(resolveInstance([], 'b'), null);
    assert.equal(businessEmpty(b, 'empty'), '尚未配置服务凭据');
    assert.equal(businessEmpty(a, 'empty'), 'empty');
    const partial = {id:'p',name:'P',url:'',state:'partial'};
    assert.equal(businessEmpty(partial, '没有最近入库内容', 'ready'), '没有最近入库内容');
    assert.equal(businessEmpty(partial, '没有播放记录', 'unreachable'), '服务无法连接');
    assert.equal(businessEmpty(partial, '没有播放记录', 'auth_required'), '服务需要认证');
    assert.equal(businessEmpty(partial, '没有播放记录'), '部分数据获取失败');
    assert.equal(businessEmpty(null, 'empty', 'ready'), '没有已授权或已配置的服务');
    assert.equal(businessEmpty(a, '没有专辑', 'manifest_only'), '当前集成尚未提供此能力');
    assert.equal(businessEmpty(a, '没有专辑', 'unavailable'), '数据暂不可用');
    assert.equal(businessEmpty(partial, '没有专辑', 'ready'), '没有专辑');
  } finally { await server.close(); }
});

test('add-card selected service is rechecked against the current account and capability', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { canSubmitMediaBinding, mediaServiceOptions, resolveMediaService } = await server.ssrLoadModule('/src/business-data.tsx');
  const a = { id: 'a', name: 'Library A', url: '', state: 'ready' };
  const b = { id: 'b', name: 'Library B', url: '', state: 'ready' };
  const ad = { id: 'a', widgets: ['media-grid'] };
  const bd = { id: 'b', widgets: ['continue-watching'] };
  const before = mediaServiceOptions([a, b], [ad, bd], 'media-grid');
  assert.deepEqual(before, [a]);
  assert.equal(canSubmitMediaBinding('', 'media-grid', before), true);
  assert.equal(canSubmitMediaBinding('a', 'media-grid', before), true);
  assert.equal(canSubmitMediaBinding('b', 'media-grid', before), false);
  assert.equal(canSubmitMediaBinding('a', null, before), false);

  // The dialog can stay open while the current service snapshot changes.
  const after = mediaServiceOptions([a, b], [bd], 'media-grid');
  assert.deepEqual(after, []);
  assert.equal(canSubmitMediaBinding('a', 'media-grid', after), false);
  assert.equal(canSubmitMediaBinding('', 'media-grid', after), true);
  // An existing pinned personal card goes unavailable, not to another library.
  assert.equal(resolveMediaService(b, after, 'a'), null);
  assert.equal(resolveMediaService(b, after, ''), b);
});
