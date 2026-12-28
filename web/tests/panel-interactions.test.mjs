import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { existsSync } from 'node:fs';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import react from '@vitejs/plugin-react';
import { createServer } from 'vite';

const chrome = [process.env.NAS_TEST_CHROME, '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser']
  .find(path => path && existsSync(path));

// Runs inside the real signed-in application, including the global input handlers.
async function checkWorkspace() {
  const find = selector => document.querySelector(selector);
  const check = (ok, label) => { if (!ok) throw Error(label); };
  const wait = async (fn, label) => {
    for (let i = 0; i < 200; i++) {
      const result = fn();
      if (result) return result;
      await new Promise(resolve => setTimeout(resolve, 40));
    }
    throw Error(label);
  };
  const key = (name, extra = {}) => document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {
    key: name, bubbles: true, cancelable: true, ...extra,
  }));
  const monitor = await wait(() => find('[data-group-id="monitor"]'), 'dashboard missing');
  const main = find('main');
  const nav = find('.nas-tab').closest('nav');
  const visible = el => el.getBoundingClientRect().height > 0 && el.getBoundingClientRect().bottom <= innerHeight + 1;
  check(innerWidth < 1024 && visible(nav), 'bottom navigation outside viewport');
  check(main.scrollWidth <= main.clientWidth + 1, 'horizontal overflow');
  main.scrollTop = main.scrollHeight;
  check(main.scrollTop > 0 && visible(nav) && window.scrollY === 0, 'document scrolled instead of workspace');
  main.scrollTop = 0;

  const trigger = [...document.querySelectorAll('button[aria-label="搜索服务"]')].find(visible);
  trigger.focus();
  trigger.click();
  const input = await wait(() => find('dialog[open] input[role="combobox"]'), 'missing search');
  check(document.activeElement === input, 'search did not take focus');
  key('Backspace');
  key('Enter', { isComposing: true });
  await new Promise(resolve => requestAnimationFrame(resolve));
  check(document.activeElement === input && input.isConnected, 'typing closed search');
  const first = input.getAttribute('aria-activedescendant');
  key('ArrowDown');
  await wait(() => input.getAttribute('aria-activedescendant') !== first, 'arrow navigation');
  key('Escape');
  await wait(() => !input.isConnected && document.activeElement === trigger, 'focus after Escape');

  const order = () => [...main.querySelectorAll('[data-group-id]')].map(c => c.dataset.groupId).join(',');
  const initial = order();
  monitor.focus();
  key('Enter');
  const hint = await wait(() => find('[data-move-hint]'), 'no move controls');
  key('ArrowDown');
  await wait(() => order() !== initial, 'no position preview');
  const cancel = [...hint.querySelectorAll('button')].find(b => b.textContent === '取消');
  cancel.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
  cancel.click();
  await wait(() => !hint.isConnected && order() === initial, 'cancel persisted position');
  main.scrollTop = main.scrollHeight;
  [...nav.querySelectorAll('button')].find(button => button.textContent === '游戏').click();
  await wait(() => find('[data-group-id="game-library"]'), 'missing game library');
  check(main.scrollTop === 0 && visible(nav), 'navigation did not reset scroll position');
  [...nav.querySelectorAll('button')].find(button => button.textContent === '服务中心').click();
  const search = await wait(() => find('input[aria-label="搜索服务"]'), 'service center failed to load');
  const favorite = [...main.querySelectorAll('button')].find(button => button.textContent.includes('收藏 ('));
  favorite.click();
  const reset = await wait(() => [...main.querySelectorAll('button')].find(button => button.textContent === '清除筛选'), 'no filter reset');
  reset.click();
  await wait(() => document.activeElement === search && favorite.getAttribute('aria-pressed') === 'false', 'filter reset');
  check(main.scrollWidth <= main.clientWidth + 1, 'service center overflow');
}

test('small screen navigation, search input, focus and cancellation of keyboard moves', {
  skip: !chrome, timeout: 90000,
}, async t => {
  const profile = await mkdtemp(join(tmpdir(), 'nas-panel-ui-'));
  let browser, server, exit, finish, timer;
  const done = new Promise(resolve => { finish = resolve; });
  t.after(async () => {
    clearTimeout(timer);
    browser?.kill();
    if (exit) await exit;
    await server?.close();
    await rm(profile, { recursive: true, force: true, maxRetries: 8, retryDelay: 100 });
  });
  const fixture = {
    name: 'panel-interactions',
    transformIndexHtml() {
      return [{ tag: 'script', attrs: { type: 'module', src: '/__check' }, injectTo: 'body' }];
    },
    configureServer(vite) {
      vite.httpServer.on('upgrade', (req, socket) => {
        if (req.url === '/api/ws') socket.end('HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n\r\n');
      });
      vite.middlewares.use(async (req, res, next) => {
        const path = new URL(req.url, 'http://127.0.0.1').pathname;
        if (path === '/__check') {
          res.setHeader('Content-Type', 'text/javascript');
          return res.end('(' + checkWorkspace.toString() + ')().then(()=>"ok",String).then(body=>fetch("/__done",{method:"POST",body}))');
        }
        if (path === '/__done') {
          let result = '';
          for await (const chunk of req) result += chunk;
          res.end();
          finish(result);
          return;
        }
        if (!path.startsWith('/api/')) return next();
        res.setHeader('Content-Type', 'application/json');
        if (path === '/api/auth/me') return res.end(JSON.stringify({
          configured: true, authenticated: true, user: { id: 'u', name: 'u', username: 'u', role: 'admin', groups: [] },
        }));
        if (path === '/api/layout') {
          if (req.method !== 'GET') finish('cancel wrote layout');
          res.setHeader('X-NAS-User-ID', 'u');
          res.setHeader('ETag', '"layout-unconfigured"');
          return res.end(JSON.stringify({ groups: null, services: null }));
        }
        if (path === '/api/services') return res.end(JSON.stringify({ services: [] }));
        if (path === '/api/integrations') return res.end(JSON.stringify({ integrations: [] }));
        if (path === '/api/panel') return res.end(JSON.stringify({ services: [], alerts: [] }));
        res.writeHead(404).end('{}');
      });
    },
  };
  server = await createServer({
    configFile: false, cacheDir: join(profile, 'vite-cache'), plugins: [react(), fixture],
    optimizeDeps: { noDiscovery: true, include: ['react', 'react-dom', 'react-dom/client', 'react/jsx-runtime', 'react/jsx-dev-runtime'] },
    server: { host: '127.0.0.1', port: 0, hmr: false },
  });
  await server.listen();
  browser = spawn(chrome, [
    '--headless', '--disable-gpu', '--no-first-run', '--no-proxy-server', '--disable-background-networking',
    '--disable-dev-shm-usage', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
    '--window-size=390,720', '--user-data-dir=' + profile, 'http://127.0.0.1:' + server.httpServer.address().port,
  ], { stdio: ['ignore', 'ignore', 'pipe'] });
  let log = '';
  browser.stderr.on('data', chunk => { log = (log + chunk).slice(-900); });
  exit = once(browser, 'exit');
  timer = setTimeout(() => finish('timeout'), 70000);
  const result = await Promise.race([done, exit]);
  assert.equal(result, 'ok', String(result) + ' ' + log);
});
