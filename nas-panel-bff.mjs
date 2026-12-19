#!/usr/bin/env node
/**
 * NAS Panel BFF —— 零依赖聚合层
 * ---------------------------------------------------------------------------
 * 作用：把 NAS 上散落的指标聚成一份 JSON，前端只认 /api/panel。
 *
 *   node nas-panel-bff.mjs                 # 默认 http://0.0.0.0:8787
 *   PORT=9000 DOCKER_SOCK=/var/run/docker.sock node nas-panel-bff.mjs
 *
 * 环境变量：
 *   PORT        监听端口，默认 8787
 *   DOCKER_SOCK docker socket 路径，置空则跳过容器采集
 *   QBIT_URL    qBittorrent 地址，例如 http://127.0.0.1:8080
 *   QBIT_USER / QBIT_PASS
 *   JELLYFIN_URL / JELLYFIN_KEY   可选，用于影视页
 *   PANEL_TOKEN 若设置，所有 /api/* 需带 Authorization: Bearer <token>
 *
 * 前端只需把 CONFIG.live 改成：
 *   mode: 'poll', poll: 'http://<nas>:8787/api/panel'
 *   layoutEndpoint: 'http://<nas>:8787/api/layout'
 */
import http from 'node:http';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env.PORT || 8787);
const socketSetting = (process.env.DOCKER_SOCK ?? '').trim();
const DOCKER_SOCK = ['', 'none', '0'].includes(socketSetting.toLowerCase()) ? '' : socketSetting;
const QBIT_URL = (process.env.QBIT_URL || '').replace(/\/$/, '');
const QBIT_USER = process.env.QBIT_USER || '';
const QBIT_PASS = process.env.QBIT_PASS || '';
const JELLYFIN_URL = (process.env.JELLYFIN_URL || '').replace(/\/$/, '');
const JELLYFIN_KEY = process.env.JELLYFIN_KEY || '';
const TOKEN = process.env.PANEL_TOKEN || '';
const NET_CAP = Number(process.env.NET_CAP || 125);
const DATA_DIR = path.join(ROOT, 'data');

const MB = 1024 * 1024;

/* ------------------------------------------------------------------ 系统指标 */
let prevCpu = null;
let prevNet = null;
const cpuHist = [];
const netHist = [];
const HIST = 40;

const readCpu = async () => {
  let t;
  try { t = await fsp.readFile('/proc/stat', 'utf8'); } catch (e) { return null; }
  const p = t.split('\n')[0].trim().split(/\s+/).slice(1).map(Number);
  const idle = p[3] + (p[4] || 0);
  const total = p.reduce((a, b) => a + b, 0);
  const cur = { idle, total };
  if (!prevCpu) { prevCpu = cur; return null; }
  const dIdle = cur.idle - prevCpu.idle;
  const dTotal = cur.total - prevCpu.total;
  prevCpu = cur;
  if (dTotal <= 0) return null;
  return Math.round((1 - dIdle / dTotal) * 100);
};

const readMem = async () => {
  let t;
  try { t = await fsp.readFile('/proc/meminfo', 'utf8'); }
  catch (e) { const total = os.totalmem() / 1024 / 1024 / 1024; const free = os.freemem() / 1024 / 1024 / 1024; return { used: Number((total - free).toFixed(1)), total: Number(total.toFixed(1)) }; }
  const g = (k) => Number((t.match(new RegExp(`^${k}:\\s+(\\d+)`, 'm')) || [])[1] || 0);
  const total = g('MemTotal');
  const avail = g('MemAvailable') || g('MemFree');
  return {
    used: Number(((total - avail) / 1024 / 1024).toFixed(1)),
    total: Number((total / 1024 / 1024).toFixed(1)),
  };
};

const readNet = async () => {
  let t;
  try { t = await fsp.readFile('/proc/net/dev', 'utf8'); } catch (e) { return null; }
  let rx = 0, tx = 0;
  for (const line of t.split('\n').slice(2)) {
    const m = line.trim().match(/^([^:]+):\s*(.*)$/);
    if (!m || m[1].trim() === 'lo') continue;
    const c = m[2].trim().split(/\s+/).map(Number);
    rx += c[0]; tx += c[8];
  }
  const now = Date.now();
  if (!prevNet) { prevNet = { rx, tx, now }; return null; }
  const dt = (now - prevNet.now) / 1000;
  const down = Math.max(0, (rx - prevNet.rx) / MB / dt);
  const up = Math.max(0, (tx - prevNet.tx) / MB / dt);
  prevNet = { rx, tx, now };
  return { down: Number(down.toFixed(1)), up: Number(up.toFixed(1)) };
};

const readStorage = async () => {
  let t = '';
  try { t = await fsp.readFile('/proc/mounts', 'utf8'); } catch (e) { t = ''; }
  const seen = new Set();
  const pools = [];
  for (const line of t.split('\n')) {
    const [dev, mnt, fstype] = line.trim().split(/\s+/);
    if (!dev || !mnt) continue;
    if (!/^(ext4|btrfs|xfs|zfs|f2fs)$/.test(fstype || '')) continue;
    if (seen.has(dev)) continue;
    seen.add(dev);
    if (mnt.startsWith('/snap') || mnt.startsWith('/var/lib/docker')) continue;
    try {
      const s = await fsp.statfs(mnt);
      const total = (s.blocks * s.bsize) / 1e12;
      const free = (s.bfree * s.bsize) / 1e12;
      const used = total - free;
      if (total < 0.05) continue;
      const pct = Math.round((used / total) * 100);
      pools.push({
        id: mnt.replace(/\//g, '_') || 'root',
        name: mnt === '/' ? '系统盘' : path.basename(mnt),
        used: Number(used.toFixed(1)),
        total: Number(total.toFixed(1)),
        unit: 'TB',
        warn: pct >= 80,
      });
    } catch (e) { /* 无权限或已卸载 */ }
  }
  if (!pools.length) {
    const s = await fsp.statfs('/');
    const total = (s.blocks * s.bsize) / 1e12;
    const used = total - (s.bfree * s.bsize) / 1e12;
    pools.push({ id: 'root', name: '系统盘', used: Number(used.toFixed(1)), total: Number(total.toFixed(1)), unit: 'TB', warn: Math.round(used / total * 100) >= 80 });
  }
  return { raid: process.env.RAID_LABEL || '', pools };
};

/* ------------------------------------------------------------------- Docker */
const dockerGet = (p) => new Promise((resolve, reject) => {
  const req = http.request({ socketPath: DOCKER_SOCK, path: p, method: 'GET' }, (res) => {
    let b = '';
    res.on('data', (c) => (b += c));
    res.on('end', () => { try { resolve(JSON.parse(b || 'null')); } catch (e) { resolve(null); } });
  });
  req.on('error', reject);
  req.setTimeout(1500, () => req.destroy(new Error('timeout')));
  req.end();
});

const readDocker = async () => {
  if (!DOCKER_SOCK) return [];
  const list = await dockerGet('/containers/json?all=1').catch(() => null);
  if (!Array.isArray(list)) return [];
  const rows = await Promise.all(list.slice(0, 24).map(async (c) => {
    let cpu = null, mem = null;
    try {
      const st = await dockerGet(`/containers/${c.Id}/stats?stream=false&one-shot=true`);
      if (st) {
        const cd = st.cpu_stats, pd = st.precpu_stats;
        const cpuDelta = cd.cpu_usage.total_usage - pd.cpu_usage.total_usage;
        const sysDelta = cd.system_cpu_usage - pd.system_cpu_usage;
        const cores = cd.online_cpus || (cd.cpu_usage.percpu_usage || []).length || 1;
        if (sysDelta > 0 && cpuDelta > 0) cpu = Number(((cpuDelta / sysDelta) * cores * 100).toFixed(1));
        if (st.memory_stats && st.memory_stats.usage) mem = Math.round(st.memory_stats.usage / MB);
      }
    } catch (e) { /* 单容器失败不影响整体 */ }
    const port = (c.Ports || [])[0];
    return {
      id: c.Id.slice(0, 12),
      name: (c.Names && c.Names[0] || '').replace(/^\//, ''),
      port: port ? port.PublicPort || port.PrivatePort : null,
      cpu, mem,
      state: c.State === 'running' ? 'running' : 'stopped',
    };
  }));
  return rows;
};

/* -------------------------------------------------------------- qBittorrent */
let qbitSid = null;
const qbitFetch = async (p) => {
  const res = await fetch(`${QBIT_URL}${p}`, {
    headers: qbitSid ? { Cookie: `SID=${qbitSid}` } : {},
  });
  if (res.status === 403) { qbitSid = null; throw new Error('qbit auth'); }
  return res;
};
const qbitLogin = async () => {
  const body = new URLSearchParams({ username: QBIT_USER, password: QBIT_PASS });
  const res = await fetch(`${QBIT_URL}/api/v2/auth/login`, { method: 'POST', body, headers: { Referer: QBIT_URL } });
  const setCookie = res.headers.get('set-cookie') || '';
  qbitSid = (setCookie.match(/SID=([^;]+)/) || [])[1] || null;
  if (!qbitSid) throw new Error('qbit login failed');
};

const readTransfers = async () => {
  if (!QBIT_URL) return { clients: [] };
  try {
    if (!qbitSid) await qbitLogin();
    const res = await qbitFetch('/api/v2/torrents/info?filter=active');
    const arr = await res.json();
    const items = (arr || []).slice(0, 8).map((t) => ({
      id: t.hash,
      name: t.name,
      progress: Math.round((t.progress || 0) * 100),
      speed: Number(((t.dlspeed || 0) / MB).toFixed(1)),
      size: `${((t.size || 0) / 1e9).toFixed(1)} GB`,
    }));
    return { clients: [{ id: 'qbit', name: 'qBittorrent', tone: 'info', items }] };
  } catch (e) {
    qbitSid = null;
    return { clients: [] };
  }
};

/* ------------------------------------------------------------------- Jellyfin */
const readMedia = async () => {
  if (!JELLYFIN_URL || !JELLYFIN_KEY) return null;
  const h = { 'X-Emby-Token': JELLYFIN_KEY };
  const j = async (p) => (await fetch(`${JELLYFIN_URL}${p}`, { headers: h })).json();
  const latest = await j('/Items?SortBy=DateCreated&SortOrder=Descending&IncludeItemTypes=Movie,Series&Recursive=true&Limit=6&Fields=PrimaryImageAspectRatio').catch(() => null);
  const cur = await j('/Items?Filters=IsResumable&Recursive=true&Limit=1&Fields=UserData').catch(() => null);
  const pick = (it, size) => (it && it.ImageTags && it.ImageTags.Primary
    ? `${JELLYFIN_URL}/Items/${it.Id}/Images/Primary?fillHeight=${size}&quality=80&api_key=${JELLYFIN_KEY}`
    : '');
  const c = cur && cur.Items && cur.Items[0];
  return {
    featured: ((latest && latest.Items) || []).slice(0, 3).map((it) => ({
      id: it.Id, title: it.Name, tag: '来自媒体库', rating: (it.CommunityRating || 0).toFixed(1),
      meta: `${it.ProductionYear || ''}`, desc: it.Overview || '', img: pick(it, 800),
    })),
    continue: c ? {
      title: c.Name, sub: '继续观看', progress: Math.round((c.UserData && c.UserData.PlayedPercentage) || 0), img: pick(c, 600),
    } : null,
    recent: ((latest && latest.Items) || []).map((it) => pick(it, 450)).filter(Boolean),
  };
};

/* --------------------------------------------------------------- 快照与缓存 */
let cache = null;
let cacheAt = 0;
const CACHE_MS = 1200;

const buildSnapshot = async () => {
  const [cpu, mem, net, storage, docker, transfers, media] = await Promise.all([
    readCpu(), readMem(), readNet(), readStorage(), readDocker(), readTransfers(), readMedia(),
  ]);
  if (cpu != null) { cpuHist.push(cpu); if (cpuHist.length > HIST) cpuHist.shift(); }
  if (net) { netHist.push(net.down); if (netHist.length > HIST) netHist.shift(); }

  const content = await readContent();
  const pools = storage.pools;
  const totalTB = pools.reduce((s, p) => s + p.total, 0);
  const usedTB = pools.reduce((s, p) => s + p.used, 0);

  return {
    system: {
      host: os.hostname(), uptime: `${Math.floor(os.uptime() / 86400)}d ${Math.floor((os.uptime() % 86400) / 3600)}h`,
      online: true,
      cpu: cpu == null ? (cpuHist[cpuHist.length - 1] ?? 0) : cpu,
      cores: os.cpus().length,
      temp: Number(process.env.SOC_TEMP || 0) || undefined,
      ram: mem,
      storage: { used: Number(usedTB.toFixed(1)), total: Number(totalTB.toFixed(1)) },
      net: net || { down: netHist[netHist.length - 1] || 0, up: 0 },
      netCap: NET_CAP,
    },
    monitor: { cpu: cpuHist.slice(), net: netHist.slice() },
    storage,
    docker,
    transfers,
    activity: content.activity || [],
    alerts: buildAlerts({ pools, docker, content }),
    weather: content.weather || null,
    ziwei: content.ziwei || null,
    media: media || content.media || null,
    games: content.games || null,
    music: content.music || null,
    services: content.services || null,
    generatedAt: new Date().toISOString(),
  };
};

// 告警只写「要人做什么」，由数据派生，不手写
const buildAlerts = ({ pools, docker, content }) => {
  const out = [];
  for (const p of pools) {
    const pct = Math.round((p.used / p.total) * 100);
    if (pct >= 80) out.push({ id: `pool-${p.id}`, tone: 'warn', key: '存储', title: `${p.name} 已用 ${pct}%，过 90% 会停写入`, act: '清理' });
  }
  const bad = docker.filter((d) => d.state !== 'running');
  for (const d of bad) out.push({ id: `ct-${d.id}`, tone: 'warn', key: '容器', title: `${d.name} 不在运行状态`, act: '看日志' });
  for (const a of content.alerts || []) out.push(a);
  return out;
};

const readContent = async () => {
  try { return JSON.parse(await fsp.readFile(path.join(DATA_DIR, 'content.json'), 'utf8')); }
  catch (e) { return {}; }
};

const snapshot = async (force) => {
  const now = Date.now();
  if (!force && cache && now - cacheAt < CACHE_MS) return cache;
  cache = await buildSnapshot();
  cacheAt = now;
  return cache;
};

/* --------------------------------------------------------------------- 布局 */
const layoutFile = path.join(DATA_DIR, 'layout.json');

const readBody = (req) => new Promise((resolve, reject) => {
  let b = '';
  req.on('data', (c) => { b += c; if (b.length > 2e6) req.destroy(); });
  req.on('end', () => resolve(b));
  req.on('error', reject);
});

/* --------------------------------------------------------------------- 服务 */
const MIME = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8', '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.webp': 'image/webp',
};

const json = (res, code, data) => {
  const b = JSON.stringify(data);
  res.writeHead(code, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  res.end(b);
};

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://x');
  const p = url.pathname;

  res.setHeader('access-control-allow-origin', req.headers.origin || '*');
  res.setHeader('access-control-allow-headers', 'content-type, authorization');
  res.setHeader('access-control-allow-methods', 'GET, PUT, OPTIONS');
  if (req.method === 'OPTIONS') { res.writeHead(204); res.end(); return; }

  if (p.startsWith('/api/')) {
    if (TOKEN && req.headers.authorization !== `Bearer ${TOKEN}`) return json(res, 401, { error: 'unauthorized' });
    try {
      if (p === '/api/panel' && req.method === 'GET') return json(res, 200, await snapshot(url.searchParams.has('fresh')));
      if (p === '/api/layout' && req.method === 'GET') {
        try { return json(res, 200, JSON.parse(await fsp.readFile(layoutFile, 'utf8'))); }
        catch (e) { return json(res, 200, { groups: null, services: null }); }
      }
      if (p === '/api/layout' && req.method === 'PUT') {
        const body = await readBody(req);
        const data = JSON.parse(body || '{}');
        if (!Array.isArray(data.groups) || !Array.isArray(data.services)) return json(res, 400, { error: 'groups/services required' });
        await fsp.mkdir(DATA_DIR, { recursive: true });
        await fsp.writeFile(layoutFile, JSON.stringify(data, null, 2));
        return json(res, 200, { ok: true, groups: data.groups.length, services: data.services.length });
      }
      if (p === '/api/stream') {
        // SSE：前端 polling 之外的另一种接法，事件名与 store 的 key 对齐
        res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache', connection: 'keep-alive' });
        const send = async () => {
          const s = await snapshot(true);
          for (const k of ['system', 'monitor', 'docker', 'transfers']) {
            res.write(`event: ${k}\ndata: ${JSON.stringify(s[k])}\n\n`);
          }
        };
        await send();
        const t = setInterval(send, 1500);
        req.on('close', () => clearInterval(t));
        return;
      }
      if (p === '/api/health') return json(res, 200, { ok: true, host: os.hostname(), node: process.version });
      return json(res, 404, { error: 'not found' });
    } catch (e) {
      return json(res, 500, { error: String(e && e.message || e) });
    }
  }

  /* 静态文件 */
  const file = p === '/' ? '/nas-panel-framework.html' : p;
  const full = path.join(ROOT, decodeURIComponent(file));
  if (!full.startsWith(ROOT)) { res.writeHead(403); res.end('forbidden'); return; }
  try {
    const buf = await fsp.readFile(full);
    res.writeHead(200, { 'content-type': MIME[path.extname(full)] || 'application/octet-stream' });
    res.end(buf);
  } catch (e) {
    res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' });
    res.end('404');
  }
});

server.listen(PORT, () => {
  console.log(`NAS Panel BFF → http://0.0.0.0:${PORT}`);
  console.log(`  GET  /api/panel        聚合快照`);
  console.log(`  GET  /api/stream       SSE 推送`);
  console.log(`  GET  /api/layout       读取布局`);
  console.log(`  PUT  /api/layout       保存布局`);
  console.log(`  docker: ${DOCKER_SOCK || '关闭'} | qbit: ${QBIT_URL || '关闭'} | jellyfin: ${JELLYFIN_URL || '关闭'}`);
  if (!fs.existsSync(path.join(ROOT, 'nas-panel-framework.html'))) console.warn('  提示：同目录下没找到 nas-panel-framework.html');
});
