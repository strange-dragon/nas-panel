import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('recent posters can pin an eligible live instance without migrating old layouts', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());

  const { canPinPosterService, posterServicePin, posterServiceOptions, resolvePosterService } =
    await server.ssrLoadModule('/src/business-data.tsx');
  const { applyGroupPlacement, CONFIG_REV } = await server.ssrLoadModule('/src/layout.tsx');
  const first = { id: 'first', name: 'Primary library', url: 'https://first.test/', state: 'healthy' };
  const second = { id: 'second', name: 'Other library', url: 'https://second.test/', state: 'healthy' };
  const a = { id: 'first', widgets: ['status', 'media-grid'] };
  const b = { id: 'second', widgets: ['media-grid'] };
  const old = { id: 'old', name: 'Recently added', kind: 'widget', widget: 'posters',
    view: 'media', zone: 'primary', span: 2, rows: 2, order: 100 };

  assert.ok(canPinPosterService(old));
  assert.equal(posterServicePin(old), '');
  assert.equal(resolvePosterService(first, [], posterServicePin(old)), first);
  assert.deepEqual(old, { id: 'old', name: 'Recently added', kind: 'widget', widget: 'posters',
    view: 'media', zone: 'primary', span: 2, rows: 2, order: 100 });
  assert.equal(CONFIG_REV, 5);
  assert.equal(posterServicePin({ ...old, serviceInstanceId: 5 }), '');
  assert.equal(posterServicePin({ ...old, widget: 'continue', serviceInstanceId: 'second' }), '');
  assert.equal(posterServicePin({ ...old, dataKey: 'custom', serviceInstanceId: 'second' }), '');

  const saved = { ...old, serviceInstanceId: 'second' };
  const layout = { rev: CONFIG_REV, groups: [saved], services: [] };
  const moved = applyGroupPlacement(layout, saved.id, 'side', 0);
  assert.equal(moved.groups[0].serviceInstanceId, 'second');
  assert.equal(moved.groups[0].name, old.name);

  const pin = posterServicePin(JSON.parse(JSON.stringify(saved)));
  const options = posterServiceOptions([first, second], [a, b]);
  assert.deepEqual(options, [first, second]);
  assert.equal(resolvePosterService(first, options, pin), second);

  // Late or inconsistent snapshots must not keep a revoked name or show data from another service.
  const revoked = posterServiceOptions([first, second], [a]);
  assert.deepEqual(revoked, [first]);
  assert.equal(resolvePosterService(first, revoked, pin), null);
  assert.equal(resolvePosterService(first, posterServiceOptions([first], [a, b]), pin), null);
  assert.equal(resolvePosterService(first, posterServiceOptions([first, second], [a, { ...b, widgets: ['status'] }]), pin), null);
  assert.equal(resolvePosterService(first, posterServiceOptions([first, second], undefined), pin), null);

  // Keeping the opaque ID in the personal layout makes the binding recoverable after access returns.
  assert.equal(posterServicePin(saved), 'second');
  assert.equal(resolvePosterService(first, posterServiceOptions([first, second], [a, b]), pin), second);
  assert.equal(resolvePosterService(first, revoked, posterServicePin({ ...saved, serviceInstanceId: undefined })), first);
});
