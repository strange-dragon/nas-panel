import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('exported cards round trip; old service URLs, unsafe actions and untrusted bindings are not restored', async t => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false }, appType:'custom',
    optimizeDeps: { noDiscovery: true, include: [] } });
  t.after(() => vite.close());
  const { planLayoutImport: parse } = await vite.ssrLoadModule('/src/layout-transfer.ts');
  const { DEFAULT_LAYOUT, CONFIG_REV } = await vite.ssrLoadModule('/src/layout.tsx');
  const base = { ...DEFAULT_LAYOUT, services: [{id:'mine'}] };
  const json = (groups, extra={}) => JSON.stringify({rev:CONFIG_REV,groups,services:[{url:'https://outside.invalid'}],...extra});
  const plan = (s, pin=()=>false) => parse(s,base,CONFIG_REV,pin);
  assert.deepEqual(plan(JSON.stringify(DEFAULT_LAYOUT)).layout.groups, DEFAULT_LAYOUT.groups);
  assert.equal(plan(json([])).layout.services, base.services);
  const empty = plan(json([])); assert.equal(empty.removed,base.groups.length); assert.equal(empty.skipped,1);
  const card = { ...base.groups.find(g=>g.widget==='posters'), serviceInstanceId:'one' };
  assert.throws(()=>plan(json([card])),/权限/);
  assert.equal(plan(json([card]),g=>g.widget==='posters' && g.serviceInstanceId==='one').layout.groups[0].serviceInstanceId,'one');
  for (const [key,value] of Object.entries({id:'constructor', view:{}, widget:'toString', dataKey:'weather', span:0,
      rows:100, action:{label:'Open',href:'https://outside.invalid'}, owner:'other', src:'url', order:null})) {
    assert.throws(()=>plan(json([{...card,[key]:value}]),()=>true), Error, key);
  }
  assert.throws(()=>plan(json([card,card]),()=>true),/重复/);
  assert.throws(()=>plan(json([], {rev:999})),/版本/);
  assert.throws(()=>plan(json([], {account:'other'})),/布局/);
  assert.throws(()=>plan(' '.repeat(1024*1024+1)),/1 MiB/);
  assert.throws(()=>plan('{'),/JSON/);
  assert.deepEqual(base.groups,DEFAULT_LAYOUT.groups);
});
