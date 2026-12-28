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
// Keep a specimen for every supported CARD-SPEC.md size, independent of factory defaults.
const cardFixtures = [
  { id: '1x1', rows: 1, span: 1, widget: 'weather', zone: 'primary' },
  { id: '1x2', rows: 1, span: 2, widget: 'resource', zone: 'primary' },
  { id: '1x3', rows: 1, span: 3, widget: 'docker', zone: 'primary' },
  { id: '1x4', rows: 1, span: 4, widget: 'carousel', zone: 'full' },
  { id: '2x1', rows: 2, span: 1, widget: 'posters', zone: 'side' },
  { id: '2x2', rows: 2, span: 2, widget: 'posters', zone: 'primary' },
  { id: '2x4', rows: 2, span: 4, widget: 'gameHero', zone: 'full' },
  { id: '4x1', rows: 4, span: 1, widget: 'musicQueue', zone: 'side' },
  { id: '4x4', rows: 4, span: 4, widget: 'posters', zone: 'primary' },
  // Also assert that a preexisting oversized preference cannot overrun its card's content limits.
  { id: 'capped', rows: 4, span: 4, widget: 'weather', zone: 'primary', effective: [1, 3] },
];
const cardGroups = cardFixtures.map(({ id, rows, span, widget, zone }, order) => ({
  id: 'grid-' + id, kind: 'widget', name: 'Grid ' + id, view: 'home', dataKey: 'fixture',
  rows, span, widget, zone, order,
}));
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
  const cookies = (request.headers.cookie || '').split(/;\s*/u);
  const admin = cookies.includes('panel_fixture=admin');
  const user = { id: admin ? adminId : memberId, role: admin ? 'admin' : 'member',
    name: admin ? 'Fixture admin' : 'Fixture member', username: 'fixture', groups: [] };
  function json(data, status = 200, extraHeaders = {}) {
    response.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store', ...extraHeaders }).end(JSON.stringify(data));
  }
  if (url.pathname === '/api/auth/me') return json({ configured: true, authenticated: true, user });
  if (url.pathname === '/api/layout') {
    const configured = cookies.includes('panel_fixture_layout=cards');
    return json(configured ? { groups: cardGroups, services: [], rev: 5 } : { groups: null, services: null }, 200, {
      etag: '"layout-' + (configured ? 'f'.repeat(64) : 'unconfigured') + '"', 'x-nas-user-id': user.id,
    });
  }
  if (url.pathname === '/api/panel') return json(cookies.includes('panel_fixture=admin') ? {
    services: [{ id: 'fixture-downloader', name: 'Fixture downloader', adapter_id: 'aria2', widgets: ['transfer-list'] }],
  } : {});
  if (url.pathname === '/api/services') return json({ services: [] });
  if (url.pathname === '/api/integrations') return json({ integrations: [] });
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

const tierAt = width => width >= 740 ? 'xl' : width >= 510 ? 'lg' : width >= 360 ? 'md' : 'sm';
const settleLayout = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(resolve))));

async function checkCardGrid(browser, origin) {
  const context = await browser.newContext({
    viewport: { width: 390, height: 820 }, serviceWorkers: 'block', reducedMotion: 'reduce',
  });
  try {
    await context.route('**/*', route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
    await context.addCookies([{ name: 'panel_fixture_layout', value: 'cards', url: origin }]);
    await context.addInitScript(() => {
      window.__fixtureResizeErrors = [];
      window.addEventListener('error', event => {
        if (event.message?.includes('ResizeObserver loop')) window.__fixtureResizeErrors.push(event.message);
      });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(7000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(origin + '/#home', { waitUntil: 'domcontentloaded' });
    await page.locator('[data-group-id="grid-4x4"]').waitFor();

    for (const width of [390, 768, 1023, 1024, 1440, 2560]) {
      await page.setViewportSize({ width, height: 820 });
      await page.evaluate(settleLayout);
      const actual = await page.evaluate(() => {
        const main = document.querySelector('main');
        // Check the actual unconfigured cards and their occupied grid geometry
        // independently. A text sample uses the same card wrappers, spans and CSS.
        const workspace = main.querySelector('.nas-workspace');
        const filled = workspace.cloneNode(true);
        filled.setAttribute('aria-hidden', 'true');
        filled.inert = true;
        for (const card of filled.querySelectorAll('[data-group-id^="grid-"]')) {
          card.lastElementChild.textContent = 'Fixture content';
        }
        workspace.after(filled);
        const heights = Object.fromEntries([...filled.querySelectorAll('[data-group-id^="grid-"]')].map(card =>
          [card.dataset.groupId, card.getBoundingClientRect().height]));
        filled.remove();
        return {
          heights,
          overflow: Math.max(main.scrollWidth - main.clientWidth, document.documentElement.scrollWidth - innerWidth),
          cards: Array.from(main.querySelectorAll('[data-group-id^="grid-"]'), card => {
            const zone = card.closest('[data-dropzone]');
            const rect = card.getBoundingClientRect();
            const style = getComputedStyle(zone);
            return { id: card.dataset.groupId, zone: zone.dataset.dropzone,
              rows: Number(card.dataset.rows), tier: card.dataset.size, tabIndex: card.tabIndex,
              empty: Boolean(card.querySelector('.nas-empty')), radius: parseFloat(getComputedStyle(card).borderTopLeftRadius),
              rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
              tracks: style.gridTemplateColumns.trim().split(/\s+/u).length, gap: parseFloat(style.columnGap),
              zoneWidth: zone.getBoundingClientRect().width };
          }),
        };
      });
      assert.ok(actual.overflow <= 1, `horizontal viewport overflow at ${width}px: ${actual.overflow}px`);
      assert.equal(actual.cards.length, cardFixtures.length, `card count at ${width}px`);
      for (const fixture of cardFixtures) {
        const card = actual.cards.find(item => item.id === 'grid-' + fixture.id);
        assert.ok(card, `missing ${fixture.id} at ${width}px`);
        const item = `${fixture.id} at ${width}px`;
        const [rows, span] = fixture.effective ?? [fixture.rows, fixture.span];
        const tracks = fixture.zone === 'side' ? 1 : width >= 1024 ? 4 : width >= 640 ? 2 : 1;
        const visibleSpan = Math.min(span, tracks);
        assert.equal(card.zone, fixture.zone, item);
        assert.equal(card.rows, rows, item);
        assert.equal(card.tracks, tracks, item);
        assert.equal(card.gap, 16, item);
        assert.equal(card.radius, 16, item);
        const expectedWidth = ((card.zoneWidth - (tracks - 1) * card.gap) / tracks) * visibleSpan + (visibleSpan - 1) * card.gap;
        assert.ok(Math.abs(card.rect.width - expectedWidth) <= 1, `${item}: measured ${card.rect.width}px vs ${expectedWidth}px`);
        if (width >= 1024) {
          const nominal = rows * 300 + (rows - 1) * card.gap;
          assert.ok(Math.abs(actual.heights[card.id] - nominal) <= 1, `${item}: occupied ${actual.heights[card.id]}px`);
          assert.ok(card.rect.height <= nominal + 1, `${item}: empty height ${card.rect.height}px`);
          if (fixture.id === '4x4') {
            assert.ok(card.empty && card.rect.height < 300, `${item}: unconfigured gallery should collapse`);
          }
        }
        assert.ok(card.rect.height > 0, item);
        assert.equal(card.tier, tierAt(card.rect.width), `${item}: tier for ${card.rect.width}px border box`);
        assert.equal(card.tabIndex, 0, `${item}: card focus target lost`);
      }
      for (const [i, a] of actual.cards.entries()) {
        for (const b of actual.cards.slice(i + 1)) {
          const horizontal = Math.min(a.rect.x + a.rect.width, b.rect.x + b.rect.width) - Math.max(a.rect.x, b.rect.x);
          const vertical = Math.min(a.rect.y + a.rect.height, b.rect.y + b.rect.height) - Math.max(a.rect.y, b.rect.y);
          assert.ok(horizontal <= 1 || vertical <= 1, `${a.id} overlaps ${b.id} at ${width}px`);
        }
      }
    }

    // Test both sides of each exact threshold after ResizeObserver has delivered.
    // Change the specimen width rather than assuming one scrollbar width per engine.
    const sample = page.locator('[data-group-id="grid-1x4"]');
    for (const width of [359, 360, 361, 509, 510, 511, 739, 740, 741]) {
      await sample.evaluate((card, width) => { card.style.width = width + 'px'; }, width);
      await page.evaluate(settleLayout);
      const [measuredWidth, measuredTier] = await sample.evaluate(card => [card.getBoundingClientRect().width, card.dataset.size]);
      assert.equal(measuredWidth, width, 'threshold specimen did not render at the requested width');
      assert.equal(measuredTier, tierAt(measuredWidth), `ResizeObserver tier at exact ${width}px border-box width`);
    }
    assert.deepEqual(await page.evaluate(() => window.__fixtureResizeErrors), [], 'ResizeObserver errors while changing viewport or width');

    // Reopen with exact sizes applied before the card elements first mount.
    const initial = [['grid-1x4', 360], ['grid-2x4', 510], ['grid-4x4', 740]];
    await page.addInitScript(initial => {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(initial.map(([id, width]) => `[data-group-id="${id}"] { width: ${width}px; }`).join(' '));
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
    }, initial);
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator('[data-group-id="grid-4x4"]').waitFor();
    await page.evaluate(settleLayout);
    for (const [id, width] of initial) {
      const [measuredWidth, measuredTier] = await page.locator(`[data-group-id="${id}"]`).evaluate(card =>
        [card.getBoundingClientRect().width, card.dataset.size]);
      assert.equal(measuredWidth, width, `${id}: initial measured width`);
      assert.equal(measuredTier, tierAt(width), `${id}: initial ResizeObserver tier at ${width}px`);
    }
    assert.deepEqual(await page.evaluate(() => window.__fixtureResizeErrors), [], 'ResizeObserver errors at initial layout');
    assert.deepEqual(errors, [], 'unhandled errors in card layout fixture');
    console.log(`${engine} ${browser.version()}: nine card sizes passed at 390/768/1023/1024/1440/2560px and exact width tiers`);
  } finally { await context.close(); }
}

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
      if (width === 390) {
        await page.getByRole('button', { name: '打开服务中心', exact: true }).click();
        await page.getByRole('heading', { name: '服务中心', exact: true }).waitFor();
        await page.getByRole('navigation', { name: '主导航' }).getByRole('button', { name: '服务中心' }).click();
        assert.equal(new URL(page.url()).hash, '#services');
        await page.goBack();
        await page.getByRole('heading', { name: '系统设置', exact: true }).waitFor();
        assert.equal(new URL(page.url()).hash, '#settings', 'Back must stay in the panel');
        await page.goForward();
        await page.getByRole('heading', { name: '服务中心', exact: true }).waitFor();
        assert.equal(new URL(page.url()).hash, '#services');
      }
      if (width === 1440) {
        await page.getByRole('button', { name: '首页', exact: true }).click();
        await page.getByRole('button', { name: '编辑面板', exact: true }).click();
        const source = page.getByRole('combobox', { name: '来源：下载入库', exact: true });
        await source.locator('option[value="fixture-downloader"]').waitFor({ state: 'attached' });
        await source.focus();
        for (const key of ['PageUp', 'PageDown']) {
          // A cancelable event tests the actual select/window event path, without changing a real binding.
          assert.equal(await source.evaluate((field, key) => field.dispatchEvent(
            new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
          ), key), true, key + ' must leave native select behavior enabled');
          assert.equal(new URL(page.url()).hash, '#home', key + ' must not change the panel view');
          assert.equal(await source.evaluate(field => document.activeElement === field), true);
        }
        await page.getByRole('button', { name: '退出编辑', exact: true }).focus();
        await page.keyboard.press('PageDown');
        await page.waitForURL('**/#media');
        await page.keyboard.press('PageUp');
        await page.waitForURL('**/#home');
      }
      assert.deepEqual(errors, [], 'unhandled errors in the release UI');
      console.log(`${engine} ${browser.version()} ${width}px ${role}: local Settings fixture passed`);
    } finally { await context.close(); }
  }
  await checkCardGrid(browser, origin);
} finally {
  try { await browser?.close(); }
  finally { clearTimeout(deadline); server.close(); server.closeAllConnections(); }
}
