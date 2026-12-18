import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('a carry preview leaves the saved layout untouched and shares confirmed placement rules', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { applyGroupPlacement, compactGroups } = await server.ssrLoadModule('/src/layout.tsx');
  const card = (id, zone, order, span = 4, view = 'home') =>
    Object.freeze({ id, name: id, view, zone, kind: 'widget', widget: 'resource', rows: 1, span, order });
  const layout = Object.freeze({
    rev: 5, services: Object.freeze([]),
    groups: Object.freeze([card('a','primary',0), card('b','primary',100), card('rail','side',0,1),
      card('other-page','primary',0,4,'games')]),
  });
  const preview = applyGroupPlacement(layout, 'a', 'primary', 1);
  const orderedIds = groups => compactGroups([...groups].sort((a, b) => a.order - b.order)).map(g => g.id);
  assert.deepEqual(orderedIds(preview.groups).slice(0, 2), ['b','a']);
  assert.deepEqual(orderedIds(layout.groups).slice(0, 2), ['a','b']);
  assert.deepEqual(applyGroupPlacement(layout, 'a', 'primary', 1), preview);
  assert.equal(applyGroupPlacement(layout, 'a', 'primary', 0), layout);
  assert.equal(applyGroupPlacement(layout, 'missing', 'primary', 0), layout);

  const moved = applyGroupPlacement(layout, 'rail', 'primary', 2);
  assert.equal(moved.groups.find(g => g.id === 'rail').span, 1);
  assert.equal(moved.groups.find(g => g.id === 'rail').zone, 'primary');
  assert.equal(layout.groups.find(g => g.id === 'rail').span, 1);
  assert.equal(layout.groups.find(g => g.id === 'rail').zone, 'side');
  assert.equal(moved.groups.find(g => g.id === 'other-page'), layout.groups.find(g => g.id === 'other-page'));
});
