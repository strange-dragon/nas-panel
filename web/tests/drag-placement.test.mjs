import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

const card = (id, top) => ({
  dataset: { groupId: id },
  getBoundingClientRect: () => ({ left: 0, right: 300, top, bottom: top + 100, height: 100 }),
});
const zone = (...cards) => ({ querySelectorAll: () => cards });

test('drag marker and insertion index reference the same order without the dragged card', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { dropInsertionOf } = await server.ssrLoadModule('/src/sort.tsx');

  const a = card('a', 0), b = card('b', 120), c = card('c', 240);
  assert.deepEqual(dropInsertionOf(zone(a, b, c), 150, 130, 'a'),
    { index: 0, markerId: 'b', markerSide: 'before' });
  assert.deepEqual(dropInsertionOf(zone(a, b, c), 150, 208, 'a'),
    { index: 1, markerId: 'c', markerSide: 'before' });
  assert.deepEqual(dropInsertionOf(zone(a, b, c), 150, 338, 'a'),
    { index: 2, markerId: 'c', markerSide: 'after' });
  assert.deepEqual(dropInsertionOf(zone(a, b, c), 150, 10, 'c'),
    { index: 0, markerId: 'a', markerSide: 'before' });
  assert.deepEqual(dropInsertionOf(zone(a), 150, 40, 'a'),
    { index: 0, markerId: null, markerSide: 'before' });
  assert.deepEqual(dropInsertionOf(zone(b, c), 150, 140, 'unrelated-source'),
    { index: 0, markerId: 'b', markerSide: 'before' });
});
