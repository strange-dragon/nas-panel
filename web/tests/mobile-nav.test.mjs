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

test('mobile Settings → Service Center navigation preserves Back and Forward entries', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => vite.close());
  const { navigatePanel, panelView } = await vite.ssrLoadModule('/src/panel-navigation.ts');
  const urls = [new URL('https://panel.test/ui/?keep=1#settings')];
  let index = 0;
  const browser = {
    get location() { return urls[index]; },
    history: {
      pushState(_state, _unused, url) {
        urls.splice(index + 1, Infinity, new URL(url, urls[index]));
        index++;
      },
      replaceState(_state, _unused, url) { urls[index] = new URL(url, urls[index]); },
      back() { index = Math.max(0, index - 1); },
      forward() { index = Math.min(urls.length - 1, index + 1); },
    },
  };
  assert.equal(panelView(browser.location.hash), 'settings');
  assert.equal(navigatePanel(browser, 'services'), 'services');
  assert.equal(navigatePanel(browser, 'services'), 'services');
  assert.equal(browser.location.href, 'https://panel.test/ui/?keep=1#services');
  browser.history.back();
  assert.equal(panelView(browser.location.hash), 'settings');
  browser.history.forward();
  assert.equal(panelView(browser.location.hash), 'services');
  assert.equal(urls.length, 2, 'clicking the current route does not add another entry');
  assert.equal(panelView('#unknown'), 'home');
  assert.equal(panelView('#media'), 'media', 'a loaded deep link is recognized without creating another entry');
  assert.equal(navigatePanel(browser, 'https://other.test/settings'), 'home');
  assert.equal(browser.location.href, 'https://panel.test/ui/?keep=1#home', 'even an invalid choice stays on the same origin');
});
