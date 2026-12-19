import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('newly registered service is identified only within the authorized list when filters would hide it', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { filterServices, hiddenCreatedService } = await server.ssrLoadModule('/src/service-view.ts');
  const entry = { id: 'new', name: 'Movies', adapter_id: 'jellyfin', favorite: false };
  const older = { id: 'older', name: 'Older', adapter_id: 'dockcg', favorite: true };
  const authorized = [entry, older];
  const adapters = new Map([['jellyfin', { name: 'Jellyfin', category: 'media' }],
    ['dockcg', { name: 'Dockcg', category: 'infrastructure' }]]);
  for (const args of [['Older', '', false], ['', 'infrastructure', false], ['', '', true]]) {
    const visible = filterServices(authorized, adapters, ...args);
    assert.deepEqual(visible, [older]);
    assert.equal(hiddenCreatedService('new', authorized, visible), entry);
    assert.equal(hiddenCreatedService(null, authorized, visible), undefined);
    assert.equal(hiddenCreatedService('new', [older], visible), undefined);
  }
  const cleared = filterServices(authorized, adapters, '', '', false);
  assert.ok(cleared.includes(entry));
  assert.equal(hiddenCreatedService('new', authorized, cleared), undefined);
  assert.equal(entry.favorite, false);
  assert.equal(older.favorite, true);
});
