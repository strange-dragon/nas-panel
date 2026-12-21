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
    '未发现带 nas-panel.enable=true 且带 nas-panel.port 的运行中容器。',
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


test('media cards expose partial library state without hiding available items', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { MediaPartialNotice } = await server.ssrLoadModule('/src/widgets.tsx');
  const partial = renderToStaticMarkup(React.createElement(MediaPartialNotice, { state: 'partial' }));
  assert.match(partial, /role="status"/);
  assert.match(partial, /部分媒体库数据无法读取/);
  assert.equal(renderToStaticMarkup(React.createElement(MediaPartialNotice, { state: 'ready' })), '');
});
