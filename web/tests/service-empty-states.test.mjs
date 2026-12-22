import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('service summary renders explicit empty states for healthy collection widgets', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { ManifestWidgetRenderer } = await server.ssrLoadModule('/src/services.tsx');
  const html = renderToStaticMarkup(React.createElement(ManifestWidgetRenderer, {
    instanceId: 'empty-fixture',
    widgets: ['game-library', 'media-grid', 'continue-watching', 'transfer-list', 'container-list'],
    data: {
      state: 'healthy',
      games: [],
      recent: [],
      continue: null,
      containers: [],
      counts: {},
      server: {},
    },
  }));
  assert.match(html, /当前游戏库没有内容/);
  assert.match(html, /当前媒体库没有内容/);
  assert.match(html, /暂无继续观看内容/);
  assert.match(html, /当前没有传输任务/);
  assert.match(html, /当前没有容器/);
});

test('generic service summaries do not hide non-empty rows behind an empty earlier array', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { ManifestWidgetRenderer } = await server.ssrLoadModule('/src/services.tsx');
  const html = renderToStaticMarkup(React.createElement(ManifestWidgetRenderer, {
    instanceId: 'fallback-fixture',
    widgets: [],
    data: {
      state: 'healthy',
      games: [],
      recent: [{ title: '可见内容' }],
      counts: {},
      server: {},
    },
  }));
  assert.match(html, /可见内容/);
});

test('partial album summaries remain visible and explain incomplete data', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { ManifestWidgetRenderer } = await server.ssrLoadModule('/src/services.tsx');
  const html = renderToStaticMarkup(React.createElement(ManifestWidgetRenderer, {
    instanceId: 'partial-album-fixture',
    widgets: ['album-grid'],
    data: {
      state: 'partial',
      albums_state: 'partial',
      recent_albums: [],
      counts: {},
      server: {},
    },
  }));
  assert.match(html, /部分专辑数据不可用/);
});

test('Docker discovery explains an available but empty label scan and resets URL drafts', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { dockerDiscoveryMessage, dockerCandidateDraft } = await server.ssrLoadModule('/src/services.tsx');
  assert.equal(
    dockerDiscoveryMessage('ready', 0),
    '未发现可关联的运行中服务。可以手动填写服务地址。',
  );
  assert.equal(dockerDiscoveryMessage('ready', 1), null);
  assert.equal(dockerDiscoveryMessage('unavailable', 0), null);

  const current = {
    name: '旧服务', base_url: 'https://old.internal', public_url: 'https://old.example',
    adapter_id: 'generic-http', visibility: 'members', allowed_groups: 'family',
    authelia_groups: 'family', library_subdir: '.', credential_mode: 'per-user', settings: {},
  };
  const candidate = {
    container_id: 'abc', name: '新服务', adapter_id: 'generic-http',
    base_url: 'http://nas.local:8080', public_url: 'https://music.example',
  };
  const next = dockerCandidateDraft(current, candidate, 'generic-http', 'shared');
  assert.equal(next.name, '新服务');
  assert.equal(next.base_url, candidate.base_url);
  assert.equal(next.public_url, candidate.public_url);
  assert.equal(next.dockerWebUiUrl, undefined);
  assert.equal(next.credential_mode, 'shared');

  const withoutPublicUrl = { ...candidate, public_url: null };
  const fallback = dockerCandidateDraft(current, withoutPublicUrl, 'generic-http', 'per-user');
  assert.equal(fallback.public_url, '');
  assert.equal(fallback.dockerWebUiUrl, withoutPublicUrl.base_url);
});

test('Docker inventory stays available to admins after services are registered', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { shouldRenderDockerInventory, createdServiceNoticeAfterOpen, wrappedFocusIndex } = await server.ssrLoadModule('/src/services.tsx');
  assert.equal(shouldRenderDockerInventory(true), true);
  assert.equal(shouldRenderDockerInventory(false), false);
  assert.equal(createdServiceNoticeAfterOpen('stale-service-id'), null);
  assert.equal(createdServiceNoticeAfterOpen(null), null);
  assert.equal(wrappedFocusIndex(3, 0, true), 2);
  assert.equal(wrappedFocusIndex(3, 2, false), 0);
  assert.equal(wrappedFocusIndex(0, 0, false), null);
});


test('service transfer details label queued paused checking and error states', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { ManifestWidgetRenderer } = await server.ssrLoadModule('/src/services.tsx');
  const html = renderToStaticMarkup(React.createElement(ManifestWidgetRenderer, {
    instanceId: 'transfer-state-fixture',
    widgets: ['transfer-list'],
    data: {
      state: 'healthy',
      recent: [
        { id: 'queued', name: 'queued', status: 'queuedDL', progress: 1 },
        { id: 'paused', name: 'paused', status: 'pausedDL', progress: 2 },
        { id: 'checking', name: 'checking', status: 'checkingDL', progress: 3 },
        { id: 'missing', name: 'missing', status: 'missingFiles', progress: 4 },
        { id: 'uploading', name: 'uploading', status: 'uploading', progress: 100 },
        { id: 'stop-dl', name: 'stopped download', status: 'stoppedDL', progress: 15 },
        { id: 'stop-up', name: 'stopped seed', status: 'stoppedUP', progress: 100 },
        { id: 'error', name: 'error', status: 'error', progress: 5 },
      ],
      counts: {},
      server: {},
    },
  }));
  for (const label of ['排队中', '已暂停', '检查中', '缺少文件', '做种中', '已停止下载', '已停止做种', '错误']) assert.match(html, new RegExp(label));
});


test('Jellyfin cards retain available rows and show only the relevant partial or empty state', async (t) => {
  // Replace only the live snapshot source. The production bindings, widgets,
  // conditional rendering, service instance selection and text stay unchanged.
  const fixtureId = '\0nas-panel:fixture-store';
  const server = await createServer({
    plugins: [{
      name: 'fixture-live-snapshot',
      enforce: 'pre',
      resolveId(id) { return id === './store' || id === '/fixture-live-snapshot' ? fixtureId : null; },
      load(id) {
        if (id !== fixtureId) return null;
        return `export * from '/src/store.ts';
          let snapshot = {};
          export function setSnapshot(value) { snapshot = value; }
          export function useLive(key) { return snapshot[key]; }`;
      },
    }],
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom',
  });
  t.after(() => server.close());
  const { setSnapshot } = await server.ssrLoadModule('/fixture-live-snapshot');
  const { WIDGETS } = await server.ssrLoadModule('/src/widgets.tsx');
  const featured = { id: 'recent', title: '入库样片' };
  const watching = { title: '观看样片', progress: 22 };
  function fixture(patch) {
    setSnapshot({ media: { instances: [{
      id: 'fixture', name: 'Jellyfin', url: 'https://media.example.test', state: 'partial',
      featured: [featured], recent: [featured], continue: watching, ...patch,
    }] } });
  }
  const render = widget => renderToStaticMarkup(React.createElement(WIDGETS[widget], {
    group: { kind: 'widget', widget, dataKey: 'media' },
  }));
  fixture({ recent_state: 'partial', continue_state: 'ready' });
  {
    const html = render('posters');
    assert.match(html, /入库样片/);
    assert.match(html, /部分媒体库数据无法读取/);
  }
  assert.doesNotMatch(render('carousel'), /入库样片/);
  const ready = render('continue');
  assert.match(ready, /观看样片/);
  assert.doesNotMatch(ready, /部分媒体库数据无法读取/);

  fixture({ recent_state: 'ready', continue_state: 'auth_required', continue: null });
  assert.match(render('continue'), /服务需要认证/);
  assert.doesNotMatch(render('posters'), /部分媒体库数据无法读取/);

  fixture({ recent_state: 'ready', recent: [], featured: [], continue_state: 'partial' });
  assert.match(render('posters'), /没有最近入库内容/);
  assert.doesNotMatch(render('carousel'), /入库样片/); // Recommendations cannot fall back to recent additions.
  assert.match(render('continue'), /部分媒体库数据无法读取/);
});
