import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('inventory search narrows only inventory rows and can be reset', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom' });
  t.after(() => server.close());
  const { filterDockerInventory } = await server.ssrLoadModule('/src/docker-inventory.tsx');
  const web = { host_port: 7654, container_port: 80 };
  const internal = { host_port: 8096, container_port: 8096 };
  const row = { project: 'MEDIA', service: 'Music', name: 'music_1', ports: [web, internal] };
  const raw = [row, { project: null, service: null, name: 'other', ports: [] }];
  assert.deepEqual(filterDockerInventory(raw, '  media '), [row]);
  assert.deepEqual(filterDockerInventory(raw, '7654'), [{ ...row, ports: [web] }]);
  assert.deepEqual(filterDockerInventory(raw, 'missing'), []);
  assert.equal(filterDockerInventory(raw, ''), raw);
  assert.equal(row.ports.length, 2);
});
