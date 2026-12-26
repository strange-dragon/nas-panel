import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { existsSync } from 'node:fs';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

let vite, TransferCard;
before(async () => {
  vite = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  ({ TransferCard } = await vite.ssrLoadModule('/src/widgets.tsx'));
});
after(async () => { await vite?.close(); });

const sources = [
  { id: 'q', adapter_id: 'qbittorrent', widgets: ['transfer-list'] },
  { id: 'a', adapter_id: 'aria2', widgets: ['transfer-list'] },
];
function client(id, statuses) {
  return {
    id, name: id === 'q' ? 'qBittorrent' : 'Aria2', tone: 'info',
    items: statuses.map(([status, progress], i) => ({
      id: id + i, name: 'Fixture ' + id + i, status, progress, speed: 0, size: '1 MiB',
    })),
  };
}
const qbit = client('q', [['downloading', 21], ['queuedDL', 0], ['stoppedDL', 35], ['stoppedUP', 100], ['error', 17]]);
const aria = client('a', [['active', 8], ['waiting', 0], ['paused', 30], ['complete', 100], ['error', 50]]);
const render = (clients, services = sources, pin = '') => renderToStaticMarkup(
  React.createElement(TransferCard, { sample: { clients }, services, pin }));

test('truncated downloads expose full count without calling the sample complete', () => {
  const html = render([{ ...qbit, total_count: 42 }], [sources[0]]);
  assert.match(html, /42 条记录/);
  assert.match(html, /展开 5 条（共 42 条）/);
  assert.doesNotMatch(html, /查看全部/);
});

test('real transfer card renders every sampled row with its own name, progress and state; only active rows count', () => {
  const html = render([qbit, aria]);
  assert.match(html, /2 进行中 · 10 条记录/);
  const rows = html.match(/<li>.*?<\/li>/gs) || [];
  assert.equal(rows.length, 10);
  const expected = [['下载中', '排队中', '已停止下载', '已停止做种', '错误'], ['进行中', '等待中', '已暂停', '已完成', '错误']];
  for (const [i, source] of [qbit, aria].entries()) {
    for (const [j, task] of source.items.entries()) {
      const row = rows.find(r => r.includes('>' + task.name + '<'));
      assert.ok(row, task.name);
      assert.ok(row.includes('>' + expected[i][j] + '<'), task.status);
      assert.ok(row.includes('>' + task.progress + '%<'), task.name);
    }
  }
  const disclosures = html.match(/<details\b[^>]*>.*?<\/details>/gs) || [];
  assert.equal(disclosures.length, 2);
  for (const [i, source] of [qbit, aria].entries()) {
    assert.match(disclosures[i], /<summary\b[^>]*>.*?查看全部 5 条.*?<\/summary>/s);
    assert.ok(!disclosures[i].includes(source.items[0].name));
    assert.ok(disclosures[i].includes(source.items[4].name));
  }
});

test('history-only, real empty, upstream failure, partial and pinned views have distinct outcomes', () => {
  const history = client('q', [['stoppedDL', 19], ['stoppedUP', 100], ['error', 40]]);
  const historyView = render([history], sources.slice(0, 1));
  assert.match(historyView, /0 进行中 · 3 条记录/);
  assert.match(historyView, /已停止做种/);
  assert.doesNotMatch(historyView, /没有活动传输任务/);
  const empty = render([client('q', [])], sources.slice(0, 1));
  assert.match(empty, /当前没有活动传输任务/);
  assert.doesNotMatch(empty, /暂不可用|<details/);
  assert.match(render([]), /下载数据暂不可用/);
  assert.match(render([], [{ ...sources[0], data_state: 'credentials_required' }]), /缺少的服务凭据/);
  const partial = render([aria]);
  assert.match(partial, /部分下载数据暂不可用/);
  assert.match(partial, /已采集 1 进行中 · 5 条记录/);
  assert.match(partial, /Fixture a4/);
  const pinned = render([qbit, aria], sources, 'a');
  assert.match(pinned, /Fixture a4/);
  assert.doesNotMatch(pinned, /Fixture q|部分下载数据/);
  const single = render([client('a', [['complete', 100]])], [sources[1]]);
  assert.match(single, /已完成/);
  assert.doesNotMatch(single, /<details|查看全部/);
});

test('partial Aria2 still renders checked tasks and never reports synthetic zero totals',()=>{
  const checked={...client('a',[['complete',100]]),statistics_state:'partial',active_count:null,download_speed:null};
  const html=render([checked],[{...sources[1],data_state:'partial'}]);
  assert.match(html,/Fixture a0/);assert.match(html,/已完成/);
  assert.match(html,/活动任务数暂缺/);assert.match(html,/统计暂缺/);
  assert.doesNotMatch(html,/0 进行中/);
  const mixed=render([checked,{...qbit,active_count:9,download_speed:1024}],sources);
  assert.match(mixed,/已采集 9 进行中/);assert.match(mixed,/Fixture a0/);
});

// Run against the React-rendered card and its actual Tailwind CSS. A Chromium
// binary is optional locally; the hosted Ubuntu runner provides Google Chrome.
const chrome = [process.env.NAS_TEST_CHROME, '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(p => p && existsSync(p));
test('narrow-browser disclosure reveals the last status, scrolls into view, and collapses again', { skip: !chrome }, async t => {
  const dir = await mkdtemp(join(tmpdir(), 'nas-panel-transfer-ui-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const { default: css } = await vite.ssrLoadModule('/src/styles.css?inline');
  const html = render([qbit, aria]);
  const file = join(dir, 'index.html');
  const interaction = '(' + function () {
    try {
      const cards = [...document.querySelectorAll('details')];
      if (cards.length !== 2) throw Error('two disclosures required');
      for (const d of cards) {
        const summary = d.querySelector('summary'), list = d.querySelector('ul');
        const tail = list.lastElementChild, label = summary.querySelector('span'), close = summary.lastElementChild;
        const visible = node => node.checkVisibility({ visibilityProperty: true }) && node.getBoundingClientRect().height > 0;
        if (d.open || visible(tail) || !visible(label) || visible(close)) throw Error('initial visibility');
        summary.click();
        if (!d.open || !visible(tail) || visible(label) || !visible(close) || !tail.textContent.includes('错误')) throw Error('open state');
        tail.scrollIntoView({ block: 'center' });
        const box = tail.getBoundingClientRect(), scroller = document.querySelector('.nas-split').getBoundingClientRect();
        if (box.bottom <= scroller.top || box.top >= scroller.bottom) throw Error('last row clipped');
        summary.click();
        if (d.open || visible(tail) || !visible(label) || visible(close)) throw Error('closing');
      }
      document.body.dataset.result = 'pass';
    } catch (error) { document.body.dataset.result = 'fail: ' + error.message; }
  }.toString() + ')()';
  await writeFile(file, '<!doctype html><meta name="viewport" content="width=device-width"><style>' + css +
    '</style><body><main class="nas-card flex flex-col" data-size="sm" style="width:300px;height:260px">' +
    html + '</main><script>' + interaction + '</script></body>');
  const { stdout } = await promisify(execFile)(chrome, [
    '--headless', '--disable-gpu', '--disable-background-networking', '--disable-component-update',
    '--disable-sync', '--no-first-run', '--disable-dev-shm-usage', '--window-size=390,720',
    '--user-data-dir=' + join(dir, 'profile'), '--dump-dom', pathToFileURL(file).href,
  ], { timeout: 25000, maxBuffer: 4 * 1024 * 1024 });
  const observed = stdout.match(/<body[^>]*data-result="([^"]*)"/)?.[1];
  assert.equal(observed, 'pass');
});

test('large Aria2 overview labels known total and displays 99.6% without premature completion', () => {
 const row=client('a', Array.from({length:8},()=>['active',99.6]));
 const html=render([{...row, active_count:12, total_count:112, download_speed:1024}], [sources[1]]);
 assert.match(html,/12 进行中 · 112 条记录/);
 assert.match(html,/展开 8 条（共 112 条）/);
 assert.match(html,/99\.6%/);
 assert.doesNotMatch(html,/>100%<|查看全部 8 条/);
 const partial=render([{...row,statistics_state:'partial',active_count:null,total_count:null}], [sources[1]]);
 assert.match(partial,/至少 8 条记录/);
 assert.match(partial,/展开已采集 8 条/);
 assert.doesNotMatch(partial,/查看全部 8 条/);
});
