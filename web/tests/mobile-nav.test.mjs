import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('mobile navigation keeps its safe area and one active route with settings in the header', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { BottomNav, MobileHeader, SIZE_GRID } = await server.ssrLoadModule('/src/shell.tsx');
  const render = (Component, view) => renderToStaticMarkup(React.createElement(Component, {
    mode: 'live', view, user: { name: 'Fixture' }, onView() {}, onSearch() {},
  }));
  const services = render(BottomNav, 'services');
  assert.match(services, /<nav aria-label="主导航"/);
  assert.match(services, /\bshrink-0\b/);
  assert.doesNotMatch(services, /\bfixed\b/);
  assert.match(services, /pb-\[env\(safe-area-inset-bottom\)\]/);
  assert.match(services, /lg:hidden/);
  assert.equal((services.match(/<button /g) ?? []).length, 5);
  assert.equal((services.match(/aria-current="page"/g) ?? []).length, 1);
  assert.match(services, /aria-current="page"[^>]*>[\s\S]*?服务中心<\/span><\/button>/);
  assert.doesNotMatch(render(BottomNav, 'settings'), /aria-current/);
  assert.match(render(MobileHeader, 'settings'), /aria-label="系统设置：Fixture" aria-current="page"/);
  assert.equal(SIZE_GRID.flat().filter(Boolean).length, 9);
});
