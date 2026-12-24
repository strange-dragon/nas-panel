import assert from 'node:assert/strict';
import { once } from 'node:events';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import react from '@vitejs/plugin-react';
import { createServer } from 'vite';

const chrome = [process.env.NAS_TEST_CHROME, '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(p => p && existsSync(p));
const browser = new URL('./fixtures/docker-association.browser.mjs', import.meta.url);
const userId = 'docker-ui-fixture';
const root = '/api/services/discover/docker';

const candidates = [
  { container_id: 'old', name: 'Fixture existing', adapter_id: 'generic-http', base_url: 'http://nas.example.test:8000' },
  { container_id: 'missing', name: 'Fixture missing', adapter_id: 'generic-http', base_url: '' },
  { container_id: 'music', name: 'Fixture music', source: 'docker-image', adapter_id: 'webmusic',
    port: 7654, published: true, base_url: 'https://nas.example.test:7654',
    network_note: '根据已知镜像和已发布的应用 TCP 端口建议；尚未测试连通性。' },
  { container_id: 'qbit-unknown', name: 'Fixture nonstandard qB', source: 'docker-image', adapter_id: 'qbittorrent',
    published: true, base_url: '',
    network_note: '识别到 qBittorrent，但无法确定 WebUI 端口。请填写 Panel 可达的 WebUI 地址，不要填写 BT 端口。' },
];
function record(candidate) {
  return { id: candidate.container_id, revision: 1, name: candidate.name, icon: 'box', adapter_id: candidate.adapter_id,
    url: candidate.base_url, base_url: candidate.base_url, public_url: null, visibility: 'admin', credential_mode: 'per-user',
    credentials_configured: false, health: { state: 'unknown', status_code: null, checked_at: null, error: null } };
}
async function consume(request) {
  const chunks = [];
  for await (const chunk of request) chunks.push(chunk);
  return Buffer.concat(chunks).toString();
}

test('real Service Center can preview, confirm and display Docker links through synthetic endpoints', {
  skip: !chrome, timeout: 55000,
}, async t => {
  const profile = await mkdtemp(join(tmpdir(), 'nas-panel-docker-browser-'));
  const records = new Map([['old', record(candidates[0])]]);
  const parseErrors = [];
  let scans = 0, registers = 0, browserProcess, browserExit, vite;
  const requests = [];
  let browserLog = '';
  let complete;
  const browserResult = new Promise(resolve => { complete = resolve; });
  t.after(async () => {
    browserProcess?.kill();
    if (browserExit) await browserExit;
    await vite?.close();
    // Chromium helpers may still release or write profile files after the browser exits.
    await rm(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  });

  // Fixture boundary: only localhost HTTP. The real FastAPI registration and
  // idempotency rules are covered separately in server/tests/test_service_routes.py.
  const fixture = {
    name: 'test-docker-association-transport',
    transformIndexHtml(html) {
      const localHtml = html.replace(/<link\b[^>]*https:\/\/fonts\.[^>]+>\n?/g, '');
      return { html: localHtml, tags: [{ tag: 'script', attrs: { type: 'module', src: '/__docker_test.mjs' }, injectTo: 'body' }] };
    },
    configureServer(server) {
      server.httpServer.on('upgrade', (request, socket) => {
        if (request.url === '/api/ws') socket.end('HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n\r\n');
      });
      server.middlewares.use((req, res, next) => {
        const path = new URL(req.url, 'http://127.0.0.1').pathname;
        if (requests.length < 100) requests.push(path);
        if (!path.startsWith('/api/') && !path.startsWith('/__docker_test')) return next();
        const json = (body, code = 200) => {
          res.writeHead(code, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify(body));
        };
        void (async () => {
          if (path === '/__docker_test.mjs') {
            res.writeHead(200, { 'Content-Type': 'text/javascript' });
            return res.end(await readFile(browser, 'utf8'));
          }
          if (path === '/__docker_test_result') {
            const report = await consume(req);
            res.writeHead(204).end();
            complete(report);
            return;
          }
          if (path === '/__docker_test_enable_music' && req.method === 'POST') {
            const music = records.get('music');
            if (!music || music.credentials_configured) return json({}, 409);
            music.credentials_configured = true;
            return json({ ok: true });
          }
          if (path === '/__docker_test_state') return json({ registers, services: records.size });
          if (path === '/api/auth/me') return json({
            configured: true, authenticated: true,
            user: { id: userId, role: 'admin', username: 'fixture', name: 'Fixture', groups: [], email: null },
          });
          if (path === '/api/layout') {
            res.setHeader('X-NAS-User-ID', userId);
            res.setHeader('ETag', '"layout-unconfigured"');
            return json({ groups: null, services: null });
          }
          if (path === '/api/panel') {
            const services = [...records.values()];
            const instances = services.filter(service => service.adapter_id === 'webmusic').map(service => !service.credentials_configured ? {
              id: service.id, name: service.name, url: service.url, state: 'credentials_required',
              now_state: 'unavailable', queue_state: 'unavailable', lyrics_state: 'unavailable', albums_state: 'manifest_only',
            } : ({
              id: service.id, name: service.name, url: service.url, state: 'healthy',
              now_state: 'ready', now: { title: 'Track from associated Docker service', playing: true },
              queue_state: 'ready', queue: [{ title: 'Next from associated Docker service', duration: 185 }],
              lyrics_state: 'unavailable', albums_state: 'manifest_only',
            }));
            return json({
              services: services.map(service => ({
                ...service, group: service.adapter_id === 'webmusic' ? 'music' : 'apps', widgets: [], status: 'unknown',
              })),
              music: instances.length ? { instances } : null,
            });
          }
          if (path === '/api/services') return json({ services: [...records.values()] });
          if (path === '/api/integrations') return json({ integrations: [] });
          if (path === root + '/inventory') return json({ state: 'ready', truncated: false, containers: [] });
          if (path === root) {
            assert.equal(req.method, 'GET');
            scans++;
            if (scans === 3) return json({ error: 'Docker fixture unavailable' }, 503);
            return json({ available: true, services: scans === 4 ? [] : candidates });
          }
          if (path === root + '/plan' || path === root + '/register') {
            assert.equal(req.method, 'POST');
            assert.equal(req.headers['x-nas-user-id'], userId);
            const { container_ids: ids, overrides, confirm, ...rest } = JSON.parse(await consume(req));
            const apply = path.endsWith('/register');
            assert.deepEqual(rest, {});
            assert.equal(confirm, apply ? true : undefined);
            assert.equal(new Set(ids).size, ids.length);
            if (apply) {
              registers++;
              assert.deepEqual(new Set(ids), new Set(['music', 'missing', 'old']));
              assert.deepEqual(overrides, {});
            }
            if (overrides.missing) assert.deepEqual(overrides, { missing: { base_url: 'http://nas.example.test:9000' } });
            const plans = ids.map(id => {
              const candidate = candidates.find(item => item.container_id === id);
              assert.ok(candidate);
              const baseUrl = overrides[id]?.base_url ?? candidate.base_url;
              const exists = records.has(id);
              const group = id === 'music' ? 'music' : 'general';
              const state = exists ? 'matched' : baseUrl ? 'ready' : 'needs_address';
              const plan = { container_id: id, container_name: candidate.name, adapter_id: candidate.adapter_id,
                base_url: baseUrl, state, can_register: state === 'ready', draft: record(candidate),
                layout: { view: group === 'music' ? 'music' : 'home', category: group, recommendation: 'fixture' } };
              if (!apply) return plan;
              if (state === 'ready') records.set(id, record(candidate));
              return { ...plan, result: exists ? 'already_registered' : baseUrl ? 'created' : 'needs_address' };
            });
            return json({ applied: apply, requires_confirmation: !apply, plans });
          }
          json({ error: 'Fixture endpoint not provided' }, 404);
        })().catch(error => { parseErrors.push(error.message); json({ error: 'Fixture request assertion' }, 500); });
      });
    },
  };
  vite = await createServer({ configFile: false, plugins: [react(), fixture],
    server: { host: '127.0.0.1', port: 0, hmr: false } });
  await vite.listen();
  const port = vite.httpServer.address().port;
  const url = 'http://127.0.0.1:' + port + '/';
  const page = await fetch(url);
  assert.equal(page.status, 200);
  assert.match(await page.text(), /__docker_test\.mjs/);

  browserProcess = spawn(chrome, [
    '--headless', '--disable-gpu', '--disable-background-networking', '--disable-component-update',
    '--disable-sync', '--no-first-run', '--disable-dev-shm-usage', '--no-proxy-server',
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1', '--window-size=1200,900',
    '--user-data-dir=' + profile, url + '#services',
  ], { stdio: ['ignore', 'ignore', 'pipe'] });
  browserProcess.stderr.on('data', chunk => { browserLog = (browserLog + chunk).slice(-1500); });
  browserExit = once(browserProcess, 'close').catch(() => []);
  const deadline = setTimeout(() => complete('browser did not report completion'), 45000);
  const result = await Promise.race([browserResult, browserExit]).finally(() => clearTimeout(deadline));
  assert.deepEqual(parseErrors, []);
  assert.equal(result, 'passed', String(result) + '\nloaded: ' + requests.join(', ') + '\n' + browserLog);
  assert.equal(registers, 1);
});
