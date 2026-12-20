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
