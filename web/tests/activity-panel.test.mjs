import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

let server, Group, ActivityCard, CONFIG, MOCK, PanelCtx, ACT_ROWS;
before(async () => {
  server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  ({ Group } = await server.ssrLoadModule('/src/shell.tsx'));
  ({ ActivityCard } = await server.ssrLoadModule('/src/widgets.tsx'));
  ({ CONFIG, MOCK } = await server.ssrLoadModule('/src/config.ts'));
  ({ PanelCtx } = await server.ssrLoadModule('/src/sort.tsx'));
  ({ ACT_ROWS } = await server.ssrLoadModule('/src/primitives.tsx'));
});
after(async () => { await server?.close(); });

test('a missing feed never claims there were no events', () => {
  for (const list of [undefined, null, [], {}]) {
    const html = renderToStaticMarkup(React.createElement(ActivityCard, { list }));
    assert.match(html, /暂无活动记录/);
    assert.doesNotMatch(html, /还没有事件|备份、更新、登录|<ol/);
  }
});

test('home and persisted activity layouts have no dead action or admin shortcut', () => {
  const group = CONFIG.groups.find(g => g.widget === 'activity');
  assert.equal(group.action, undefined);
  for (const isAdmin of [false, true]) {
    const legacy = { ...group, action: { label: '全部' } };
    const html = renderToStaticMarkup(React.createElement(PanelCtx.Provider, { value: { canManageServices: isAdmin } },
      React.createElement(Group, { group: legacy, index: 0, total: 1 })));
    assert.match(html, /最近活动/);
    assert.match(html, /暂无活动记录/);
    assert.doesNotMatch(html, /全部|审计|href=|Hyper Backup/);
  }
});

test('explicit sample entries still render in supplied order with the original row limit', () => {
  const rows = MOCK.activity;
  const html = renderToStaticMarkup(React.createElement(ActivityCard, { list: rows }));
  const visible = rows.slice(0, ACT_ROWS);
  assert.equal((html.match(/<li /g) || []).length, visible.length);
  let last = -1;
  for (const row of visible) {
    const position = html.indexOf(row.title);
    assert.ok(position > last);
    last = position;
  }
  for (const row of rows.slice(ACT_ROWS)) assert.ok(!html.includes(row.title));
  assert.doesNotMatch(html, /暂无活动记录/);
});

test('event timestamp follows browser timezone, including local day rollover', () => {
  const prior=process.env.TZ;
  try {
    process.env.TZ='Asia/Shanghai';
    const html=renderToStaticMarkup(React.createElement(ActivityCard,{list:[{id:'local',title:'Fixture',tone:'ok',time:'12-26 22:30',at:Date.parse('2026-12-26T22:30:00Z')/1000}]}));
    assert.match(html,/12\/27 06:30/);
    assert.doesNotMatch(html,/12-26 22:30/);
  } finally {if(prior===undefined)delete process.env.TZ;else process.env.TZ=prior;}
});
