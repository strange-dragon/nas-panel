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

const chrome = [process.env.NAS_TEST_CHROME, '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(p => p && existsSync(p));
const id = 'a'.repeat(32), other = 'b'.repeat(32);
const image = (n) => '/api/services/' + id + '/media/wm-' + n.repeat(64);
const jpeg = Buffer.from('/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAACAAIDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAj/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFAEBAAAAAAAAAAAAAAAAAAAAAP/EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/AJ/AB//Z', 'base64'); // synthetic 2x2 JPEG, no upstream network

// Runs in the actual #music page. Only the HTTP responses are fixtures.
async function verify() {
  const group = id => document.querySelector('[data-group-id="' + id + '"]');
  const player = () => group('mu-player'), queue = () => group('mu-queue');
  const label = (get, text) => get()?.textContent.includes(text);
  const tabs = text => [...queue().querySelectorAll('button')].find(b => b.textContent === text);
  const select = () => document.querySelector('select[aria-label="服务实例"]');
  const choose = id => { select().value = id; select().dispatchEvent(new Event('change', { bubbles: true })); };
  const wait = async (fn, msg) => {
    const start = performance.now();
    while (performance.now() - start < 12000) {
      if (fn()) return;
      await new Promise(r => setTimeout(r, 50));
    }
    throw Error(msg);
  };
  const check = (ok, msg) => { if (!ok) throw Error(msg); };
  await wait(() => select()?.options.length === 3 && player() && queue(), 'music page / source chooser');
  check(!label(player, 'Fixture A') && !label(player, 'Fixture B'), 'selected a provider without consent');
  choose('a'.repeat(32));
  await wait(() => label(player, 'Fixture A1') && label(queue, 'Queued A'), 'A playing + queue');
  check(label(player, '正在播放') && label(queue, '3:05'), 'playing status or queue duration');
  tabs('歌词').click();
  await wait(() => label(queue, '当前曲目的歌词暂不可用'), 'independent lyrics failure not shown');
  check(label(player, 'Fixture A1') && !label(queue, 'New lyric'), 'failed lyrics leaked stale content or hid current track');
  await wait(() => !player().querySelector('img[data-local-cover]'), 'broken artwork did not fall back');
  await fetch('/__music_stage', { method: 'POST' });
  await wait(() => label(player, 'Fixture A2') && label(player, '已暂停') && label(queue, 'New lyric'),
    'live poll failed to replace track/paused/lyrics without a reload');
  tabs('队列').click();
  await wait(() => label(queue, '暂无播放队列') && !label(queue, 'Queued A'), 'stale queue after poll');
  await wait(() => {
    const img = player().querySelector('img[data-local-cover]');
    return img?.complete && img.naturalWidth === 2;
  }, 'new local JPEG did not decode after previous art failed');
  const playerButton = name => [...player().querySelectorAll('button')].find(b=>b.textContent===name&&!b.disabled);
  playerButton('原生账号播放器').click();
  await wait(()=>label(player,'Native B song')&&label(queue,'已隐藏 MCP 数据'),'native source not applied across cards');
  check(!label(player,'Fixture A2') && !label(queue,'New lyric') && !playerButton('读取播放控制'), 'MCP display/control visible beside native account');
  playerButton('MCP 播放器').click();
  await wait(()=>label(player,'Fixture A2')&&!label(player,'Native B song')&&label(queue,'暂无播放队列'),'return failed');
  choose('b'.repeat(32));
  await wait(() => label(player, '服务凭据无效'), 'invalid credential source shown as ready or empty');
  check(!label(player, 'Fixture A2') && !player().querySelector('img[data-local-cover]'), 'previous provider data or art remained');
  choose('a'.repeat(32));
  await wait(() => label(player, 'Fixture A2'), 'restoring working source failed');
}

test('live music page switches states and sources without stale track, queue, lyrics or cover', {
  skip: !chrome, timeout: 200000,
}, async t => {
  const profile = await mkdtemp(join(tmpdir(), 'nas-music-state-'));
  let vite, child, exited, settle, stage = 1;
  const result = new Promise(resolve => { settle = resolve; });
  const seen = new Set();
  let diagnostics = '';
  t.after(async () => {
    child?.kill();
    if (exited) await exited;
    await vite?.close();
    // Chromium helpers may still release or write profile files after the browser exits.
    await rm(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  });
  const middleware = {
    name: 'local-music-state-fixture',
    transformIndexHtml(html) {
      return { html: html.replace(/<link\b[^>]*https:\/\/fonts\.[^>]+>\n?/g, ''),
        tags: [{ tag: 'script', attrs: { type: 'module', src: '/__music_browser' }, injectTo: 'body' }] };
    },
    configureServer(server) {
      server.httpServer.on('upgrade', (req, socket) => {
        if (req.url === '/api/ws') socket.end('HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n\r\n');
      });
      server.middlewares.use(async (req, res, next) => {
        const path = new URL(req.url, 'http://127.0.0.1').pathname;
        if (!path.startsWith('/api/') && !path.startsWith('/__music_')) return next();
        const json = body => { res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify(body)); };
        if (path === '/__music_browser') {
          res.setHeader('Content-Type', 'text/javascript');
          return res.end('(' + verify.toString() + ')().then(()=>"passed",e=>String(e)).then(body=>fetch("/__music_result",{method:"POST",body}));');
        }
        if (path === '/__music_result') {
          const chunks = []; for await (const c of req) chunks.push(c);
          res.writeHead(204).end(); settle(Buffer.concat(chunks).toString()); return;
        }
        if (path === '/__music_stage' && req.method === 'POST') { stage = 2; return res.writeHead(204).end(); }
        if (path === image('1')) { seen.add('missing'); return res.writeHead(404).end(); }
        if (path === image('2')) { seen.add('decoded'); return res.writeHead(200, {'Content-Type': 'image/jpeg'}).end(jpeg); }
        if (path === '/api/auth/me') return json({ configured: true, authenticated: true,
          user: { id: 'music-ui', role: 'member', username: 'fixture', name: 'Fixture', groups: [], email: null } });
        if (path === '/api/layout') {
          res.setHeader('X-NAS-User-ID', 'music-ui'); res.setHeader('ETag', '"layout-unconfigured"');
          return json({ groups: null, services: null });
        }
        if (path==='/api/services/'+id+'/music-control/native/queue' && req.method==='GET')return json({state:'ready',account:'Other account',accountId:7,libraryGranted:false,currentTitle:'Native B song',playing:true,count:1,page:0,index:0,shuffle:false,targetKey:'b'.repeat(64),ticket:'test',rows:[{title:'Native B song',index:0}]});
        if (path === '/api/panel') return json({ services: [], music: { instances: [
          { id, name: 'Music A', adapter_id:'webmusic',revision:1,state: stage === 1 ? 'partial' : 'ready', now_state: 'ready',
            now: { title: 'Fixture A' + stage, artist: 'Artist', playing: stage === 1, img: image(String(stage)) },
            queue_state: 'ready', queue: stage === 1 ? [{ title: 'Queued A', duration: 185 }] : [],
            lyrics_state: stage === 1 ? 'unreachable' : 'ready', lyrics: [{ text: 'New lyric' }],
            albums_state: 'ready', albums: [] },
          { id: other, name: 'Music B', state: 'invalid_credentials', now_state: 'invalid_credentials',
            queue_state: 'invalid_credentials', lyrics_state: 'invalid_credentials', albums_state: 'invalid_credentials' },
        ] } });
        res.writeHead(404).end();
      });
    },
  };
  vite = await createServer({cacheDir:join(profile,'vite-fixture'),configFile: false, plugins: [react(), middleware], server: { host: '127.0.0.1', port: 0, hmr: false }});
  await vite.listen();
  const url = 'http://127.0.0.1:' + vite.httpServer.address().port + '/#music';
  child = spawn(chrome, ['--headless', '--disable-gpu', '--disable-dev-shm-usage', '--disable-sync',
    '--disable-background-networking', '--disable-component-update', '--no-first-run', '--no-proxy-server',
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1', '--window-size=1200,900',
    '--user-data-dir=' + profile, url], { stdio: ['ignore', 'ignore', 'pipe'] });
  child.stderr.on('data', chunk => { diagnostics = (diagnostics + chunk).slice(-2000); });
  exited = once(child, 'close').catch(() => []);
  const timer = setTimeout(() => settle('browser did not report'), 170000);
  const actual = await Promise.race([result, exited]).finally(() => clearTimeout(timer));
  assert.equal(actual, 'passed', String(actual) + '\n' + diagnostics);
  assert.deepEqual([...seen].sort(), ['decoded', 'missing']);
});
