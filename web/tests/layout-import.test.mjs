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

test('v6 clock upgrade preserves old edits and only auto-adds when absence is unambiguous', async t => {
  const vite=await createServer({server:{middlewareMode:true,hmr:false},appType:'custom',optimizeDeps:{noDiscovery:true,include:[]}});
  t.after(()=>vite.close());
  const {normalizeLayout,withDefaultClock,DEFAULT_LAYOUT}=await vite.ssrLoadModule('/src/layout.tsx');
  const old={rev:4,services:[],groups:[{id:'clock',view:'home',name:'私有天气',widget:'weather',kind:'widget',zone:'side',span:1,rows:2,order:751}]};
  const newLayout=normalizeLayout(old);
  assert.equal(newLayout.rev,6);assert.deepEqual(newLayout.groups[0],old.groups[0]);
  assert.equal(newLayout.groups[1].widget,'localClock');assert.notEqual(newLayout.groups[1].id,'clock');assert.ok(newLayout.groups[1].order>751);
  assert.deepEqual(normalizeLayout(newLayout),newLayout);assert.equal(withDefaultClock(newLayout),newLayout);
  assert.equal(normalizeLayout({...old,rev:5}).groups.length,1,'v5 could have intentionally removed the clock');
  assert.equal(withDefaultClock(normalizeLayout({...old,rev:5})).groups.length,2);
  assert.equal(normalizeLayout({...old,groups:[]}).groups.length,0);
  assert.equal(normalizeLayout({...old,groups:Array(256).fill(old.groups[0])}).groups.length,256);
  const nearLimit={...old,services:[{name:'x'.repeat(256*1024)}]};
  assert.equal(withDefaultClock(nearLimit),nearLimit);
  assert.equal(DEFAULT_LAYOUT.groups.some(g=>g.widget==='musicOutput'),false);
});
