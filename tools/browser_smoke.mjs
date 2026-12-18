/** Release-build browser smoke. Uses only local fixtures and an existing Playwright installation. */
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const [engine, executablePath, playwrightPath, dist] = process.argv.slice(2);
assert.ok(engine === 'chromium' || engine === 'firefox');
assert.ok(executablePath && playwrightPath && dist);
const playwright = await import(pathToFileURL(playwrightPath).href);
const browserType = (playwright.default ?? playwright)[engine];
const adminId = 'a'.repeat(64);
const memberId = 'b'.repeat(64);
const auditCalls = [];
const types = { js: 'text/javascript', css: 'text/css', html: 'text/html; charset=utf-8' };
let authority;

const server = createServer(async (request, response) => {
  // If the browser uses this listener as a proxy, never forward the request.
  if (request.headers.host !== authority || request.method !== 'GET' || !/^\/(?!\/)/u.test(request.url || '')) {
    response.writeHead(403).end();
    return;
  }
  const url = new URL(request.url, 'http://' + authority);
  // Separate synthetic identities for the admin and member browser contexts.
  const admin = (request.headers.cookie || '').split(/;\s*/u).includes('panel_fixture=admin');
  const user = { id: admin ? adminId : memberId, role: admin ? 'admin' : 'member',
    name: admin ? 'Fixture admin' : 'Fixture member', username: 'fixture', groups: [] };
  function json(data, status = 200) {
    response.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(JSON.stringify(data));
  }
  if (url.pathname === '/api/auth/me') return json({ configured: true, authenticated: true, user });
  if (url.pathname === '/api/layout') return json({ groups: null, services: null });
  if (url.pathname === '/api/panel') return json({});
  if (url.pathname === '/api/admin/audit') {
    auditCalls.push({ admin, userId: request.headers['x-nas-user-id'], limit: url.searchParams.get('limit') });
    if (!admin) return json({ error: 'admin_required' }, 403);
    if (request.headers['x-nas-user-id'] !== user.id) return json({ error: 'audit_user_mismatch' }, 409);
    return json({ events: [{
      id: '1', action: 'service.update', actor_id: adminId, service_id: 'c'.repeat(32), created_at: 1700000000,
    }], count: 1, next_before: null });
  }
  const relative = url.pathname === '/' ? 'index.html' : url.pathname.slice(1);
  if (relative !== 'index.html' && !/^assets\/[a-zA-Z0-9_.-]+\.(?:js|css)$/u.test(relative)) {
    response.writeHead(404).end();
    return;
  }
  try {
    const type = types[relative.split('.').pop()];
    const body = await readFile(join(dist, relative));
    response.writeHead(200, { 'content-type': type }).end(body);
  } catch {
    response.writeHead(404).end();
  }
});
// No TLS tunnel or websocket proxy; the app's fixture uses the local poll fallback.
server.on('connect', (_request, socket) => socket.destroy());
server.on('upgrade', (_request, socket) => socket.destroy());

let browser;
const deadline = setTimeout(() => {
  console.error('Local browser deadline exceeded');
  process.exitCode = 1;
  void browser?.close().catch(() => {});
  server.close();
  server.closeAllConnections();
}, 45000);
try {
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  authority = '127.0.0.1:' + server.address().port;
  const origin = 'http://' + authority;
  browser = await browserType.launch({
    headless: true, executablePath, timeout: 12000,
    proxy: { server: origin, bypass: '127.0.0.1' },
  });
  for (const { width, role } of [{width: 390, role: 'member'}, {width: 1440, role: 'admin'}, {width: 2560, role: 'admin'}]) {
    const context = await browser.newContext({ viewport: { width, height: 820 }, serviceWorkers: 'block' });
    try {
      // No application request may reach an external URL. The local rejecting
      // proxy above also prevents forwarded HTTP/CONNECT outside the fixture.
      await context.route('**/*', route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
      await context.addCookies([{ name: 'panel_fixture', value: role, url: origin }]);
      const page = await context.newPage();
      page.setDefaultTimeout(7000);
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      const previous = auditCalls.length;
      await page.goto(origin + '/#settings', { waitUntil: 'domcontentloaded' });
      await page.getByRole('heading', { name: '系统设置', exact: true }).waitFor();
      await page.getByRole('heading', { name: '我的账号', exact: true }).waitFor();
      const open = page.getByRole('button', { name: '查看服务审计', exact: true });
      assert.equal(auditCalls.length, previous, 'opening Settings must not request audit events');
      if (role === 'member') {
        assert.equal(await open.count(), 0, 'members must not have the audit entry');
      } else {
        await open.focus();
        await page.keyboard.press('Enter');
        await page.getByText('更新服务配置', { exact: true }).waitFor();
        assert.deepEqual(auditCalls.slice(previous), [{admin: true, userId: adminId, limit: '20'}]);
        const close = page.getByRole('button', { name: '收起服务审计', exact: true });
        await close.focus();
        await page.keyboard.press('Enter');
        await page.getByRole('list', { name: '服务审计事件' }).waitFor({ state: 'detached' });
      }
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Settings overflowed the viewport');
      assert.deepEqual(errors, [], 'unhandled errors in the release UI');
      console.log(`${engine} ${browser.version()} ${width}px ${role}: local Settings fixture passed`);
    } finally { await context.close(); }
  }
} finally {
  try { await browser?.close(); }
  finally { clearTimeout(deadline); server.close(); server.closeAllConnections(); }
}
