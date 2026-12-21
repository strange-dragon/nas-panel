import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

test('selected business instance is always one of the current authorized instances', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  try {
    const { resolveInstance, businessEmpty, resolveWidgetState, serviceStatusLabel, WIDGET_STATES } = await server.ssrLoadModule('/src/business-data.tsx');
    const a = {id:'a',name:'A',url:'',state:'ready'};
    const b = {id:'b',name:'B',url:'',state:'credentials_required'};
    assert.equal(resolveInstance([a,b], 'b'), b);
    assert.equal(resolveInstance([a,b], null), null);
    assert.equal(resolveInstance([a], null), a);
    assert.equal(resolveInstance([a], 'b'), null);
    assert.equal(resolveInstance([], 'b'), null);
    assert.deepEqual(WIDGET_STATES, ['loading','ready','empty','stale','unauthorized','credential_required','error']);
    assert.equal(resolveWidgetState(a, 'ready'), 'ready');
    assert.equal(resolveWidgetState(b, 'credentials_required'), 'credential_required');
    assert.equal(resolveWidgetState(a, 'auth_required'), 'unauthorized');
    assert.equal(resolveWidgetState(null), 'unauthorized');
    assert.equal(businessEmpty(b, 'empty'), '尚未配置服务凭据');
    assert.equal(businessEmpty(a, 'empty'), 'empty');
    assert.equal(serviceStatusLabel('auth', 'credentials_required'), '需要凭据');
    assert.equal(serviceStatusLabel('auth', 'invalid_credentials'), '凭据无效');
    assert.equal(serviceStatusLabel('up', 'ready'), '正常');
    assert.equal(serviceStatusLabel('down', 'unreachable'), '离线');
    assert.equal(serviceStatusLabel('unknown', 'partial'), '状态待确认');
    const partial = {id:'p',name:'P',url:'',state:'partial'};
    assert.equal(resolveWidgetState(partial, 'partial'), 'stale');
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
  const { canSubmitWidgetBinding, widgetServiceOptions, resolveWidgetService } = await server.ssrLoadModule('/src/business-data.tsx');
  const a = { id: 'a', name: 'Library A', url: '', state: 'ready' };
  const b = { id: 'b', name: 'Library B', url: '', state: 'ready' };
  const ad = { id: 'a', widgets: ['media-grid'] };
  const bd = { id: 'b', widgets: ['continue-watching'] };
  const before = widgetServiceOptions([a, b], [ad, bd], 'media-grid');
  assert.deepEqual(before, [a]);
  assert.equal(canSubmitWidgetBinding('', 'media-grid', before), true);
  assert.equal(canSubmitWidgetBinding('a', 'media-grid', before), true);
  assert.equal(canSubmitWidgetBinding('b', 'media-grid', before), false);
  assert.equal(canSubmitWidgetBinding('a', null, before), false);

  // The dialog can stay open while the current service snapshot changes.
  const after = widgetServiceOptions([a, b], [bd], 'media-grid');
  assert.deepEqual(after, []);
  assert.equal(canSubmitWidgetBinding('a', 'media-grid', after), false);
  assert.equal(canSubmitWidgetBinding('', 'media-grid', after), true);
  // An existing pinned personal card goes unavailable, not to another library.
  assert.equal(resolveWidgetService(b, after, 'a'), null);
  assert.equal(resolveWidgetService(b, after, ''), b);
});

test('album and game-library cards bind only to a matching authorized instance, without changing default behavior', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { widgetServiceCapability, widgetServiceOptions, widgetServicePin, resolveWidgetService,
    canSubmitWidgetBinding, WIDGET_SOURCE_UNAVAILABLE } = await server.ssrLoadModule('/src/business-data.tsx');
  const { WIDGETS } = await server.ssrLoadModule('/src/widgets.tsx');
  const tagged = (id, cap) => ({ id, widgets: [cap] });
  const instance = (id) => ({ id, name: id, url: '', state: 'healthy' });
  const a = instance('Navidrome');
  const w = instance('webMusic');
  const e = instance('ES-DE primary');
  const f = instance('ES-DE second');
  const manifests = [tagged(a.id, 'album-grid'), tagged(w.id, 'now-playing'), tagged(e.id, 'game-library'), tagged(f.id, 'game-library')];

  const albumCard = { kind: 'widget', widget: 'albums', dataKey: 'music' };
  const playerCard = { kind: 'widget', widget: 'musicPlayer', dataKey: 'music' };
  const gameCard = { kind: 'widget', widget: 'gameLibrary', dataKey: 'games' };
  const mc = widgetServiceCapability(albumCard), gc = widgetServiceCapability(gameCard), pc = widgetServiceCapability(playerCard);
  assert.equal(mc, 'album-grid');
  assert.equal(gc, 'game-library');
  assert.equal(pc, 'now-playing');
  assert.equal(widgetServiceCapability({ ...albumCard, dataKey: 'games' }), null);
  assert.equal(widgetServiceCapability({ ...gameCard, widget: 'constructor' }), null);

  const musicOptions = widgetServiceOptions([a, w], manifests, mc);
  const playerOptions = widgetServiceOptions([a, w], manifests, pc);
  const gameOptions = widgetServiceOptions([e, f], manifests, gc);
  assert.deepEqual(musicOptions, [a]);
  assert.deepEqual(playerOptions, [w]);
  assert.deepEqual(gameOptions, [e, f]);
  assert.equal(canSubmitWidgetBinding(w.id, mc, musicOptions), false);
  assert.equal(canSubmitWidgetBinding(a.id, mc, musicOptions), true);
  assert.equal(resolveWidgetService(w, musicOptions, widgetServicePin(albumCard)), w);
  assert.equal(resolveWidgetService(e, gameOptions, widgetServicePin(gameCard)), e);

  const pinnedAlbum = { ...albumCard, serviceInstanceId: a.id };
  const pinnedGame = { ...gameCard, serviceInstanceId: f.id };
  assert.equal(resolveWidgetService(w, musicOptions, widgetServicePin(pinnedAlbum)), a);
  assert.equal(resolveWidgetService(e, gameOptions, widgetServicePin(pinnedGame)), f);

  // A still-cached data item is not a grant, and a manifest alone is not a visible instance.
  assert.equal(resolveWidgetService(w, widgetServiceOptions([a, w], manifests.slice(1), mc), widgetServicePin(pinnedAlbum)), null);
  assert.equal(resolveWidgetService(e, widgetServiceOptions([e], manifests, gc), widgetServicePin(pinnedGame)), null);
  for (const [name, group] of [['albums', pinnedAlbum], ['gameLibrary', pinnedGame]]) {
    const html = renderToStaticMarkup(React.createElement(WIDGETS[name], { group }));
    assert.ok(html.includes(WIDGET_SOURCE_UNAVAILABLE));
    assert.ok(!html.includes(group.serviceInstanceId), 'a revoked service name must not leak');
  }
});
