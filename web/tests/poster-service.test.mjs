import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

async function load(t) {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  return server;
}

test('recent posters can pin an eligible live instance without migrating old layouts', async (t) => {
  const server = await load(t);
  const { mediaWidgetCapability, mediaServicePin, mediaServiceOptions, resolveMediaService } =
    await server.ssrLoadModule('/src/business-data.tsx');
  const posterServiceOptions = (instances, services) => mediaServiceOptions(instances, services, 'media-grid');
  const { applyGroupPlacement, CONFIG_REV } = await server.ssrLoadModule('/src/layout.tsx');
  const first = { id: 'first', name: 'Primary library', url: 'https://first.test/', state: 'healthy' };
  const second = { id: 'second', name: 'Other library', url: 'https://second.test/', state: 'healthy' };
  const a = { id: 'first', widgets: ['status', 'media-grid'] };
  const b = { id: 'second', widgets: ['media-grid'] };
  const old = { id: 'old', name: 'Recently added', kind: 'widget', widget: 'posters',
    view: 'media', zone: 'primary', span: 2, rows: 2, order: 100 };

  assert.equal(mediaWidgetCapability(old), 'media-grid');
  assert.equal(mediaServicePin(old), '');
  assert.equal(resolveMediaService(first, [], mediaServicePin(old)), first);
  assert.deepEqual(old, { id: 'old', name: 'Recently added', kind: 'widget', widget: 'posters',
    view: 'media', zone: 'primary', span: 2, rows: 2, order: 100 });
  assert.equal(CONFIG_REV, 5);
  assert.equal(mediaServicePin({ ...old, serviceInstanceId: 5 }), '');
  assert.equal(mediaServicePin({ ...old, widget: 'carousel', serviceInstanceId: 'second' }), '');
  assert.equal(mediaServicePin({ ...old, dataKey: 'custom', serviceInstanceId: 'second' }), '');

  const saved = { ...old, serviceInstanceId: 'second' };
  const layout = { rev: CONFIG_REV, groups: [saved], services: [] };
  const moved = applyGroupPlacement(layout, saved.id, 'side', 0);
  assert.equal(moved.groups[0].serviceInstanceId, 'second');
  assert.equal(moved.groups[0].name, old.name);

  const pin = mediaServicePin(JSON.parse(JSON.stringify(saved)));
  const options = posterServiceOptions([first, second], [a, b]);
  assert.deepEqual(options, [first, second]);
  assert.equal(resolveMediaService(first, options, pin), second);

  // Late or inconsistent snapshots must not keep a revoked name or show data from another service.
  const revoked = posterServiceOptions([first, second], [a]);
  assert.deepEqual(revoked, [first]);
  assert.equal(resolveMediaService(first, revoked, pin), null);
  assert.equal(resolveMediaService(first, posterServiceOptions([first], [a, b]), pin), null);
  assert.equal(resolveMediaService(first, posterServiceOptions([first, second], [a, { ...b, widgets: ['status'] }]), pin), null);
  assert.equal(resolveMediaService(first, posterServiceOptions([first, second], undefined), pin), null);

  // Keeping the opaque ID in the personal layout makes the binding recoverable after access returns.
  assert.equal(mediaServicePin(saved), 'second');
  assert.equal(resolveMediaService(first, posterServiceOptions([first, second], [a, b]), pin), second);
  assert.equal(resolveMediaService(first, revoked, mediaServicePin({ ...saved, serviceInstanceId: undefined })), first);
});

test('continue watching binds only its own manifest capability and never replaces a pinned watch history', async (t) => {
  const server = await load(t);
  const { businessEmpty, mediaWidgetCapability, mediaServicePin, mediaServiceOptions, resolveMediaService } =
    await server.ssrLoadModule('/src/business-data.tsx');
  const pageInstance = { id: 'first', name: 'Primary', url: '', state: 'healthy', continue: { title: 'First record' } };
  const chosenInstance = { id: 'second', name: 'Secondary', url: '', state: 'healthy', continue: null, continue_state: 'ready' };
  const services = [
    { id: 'first', widgets: ['media-grid'] },
    { id: 'second', widgets: ['continue-watching'] },
  ];
  const old = { id: 'continue', name: '上次观看', kind: 'widget', widget: 'continue', view: 'media', zone: 'side' };
  const saved = { ...old, serviceInstanceId: 'second' };
  const capability = mediaWidgetCapability(old);
  assert.equal(capability, 'continue-watching');
  assert.deepEqual(mediaServiceOptions([pageInstance, chosenInstance], services, 'media-grid'), [pageInstance]);
  const options = mediaServiceOptions([pageInstance, chosenInstance], services, capability);
  assert.deepEqual(options, [chosenInstance]);
  assert.equal(resolveMediaService(pageInstance, options, mediaServicePin(old)), pageInstance);
  assert.equal(mediaServicePin({ ...saved, dataKey: 'custom' }), '');

  const pin = mediaServicePin(saved);
  const preferred = resolveMediaService(pageInstance, options, pin);
  assert.equal(preferred, chosenInstance);
  assert.equal(businessEmpty(preferred, '没有播放记录', preferred.continue_state), '没有播放记录');

  const lost = mediaServiceOptions([pageInstance, chosenInstance], [services[0]], capability);
  assert.equal(resolveMediaService(pageInstance, lost, pin), null);
  assert.equal(resolveMediaService(pageInstance, options, pin), chosenInstance);
  assert.equal(mediaServicePin(saved), 'second');
  assert.equal(resolveMediaService(pageInstance, lost, mediaServicePin({ ...saved, serviceInstanceId: undefined })), pageInstance);
});
