import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

test('managed-route cleanup requires explicit review and rejects mismatched targets', async t => {
  const vite = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => vite.close());
  const { ManagedRouteCleanup, reviewRemoval, readManagedRoutes } = await vite.ssrLoadModule('/src/managed-route-cleanup.tsx');
  const signal = new AbortController().signal, id = 'a'.repeat(32), hash = 'b'.repeat(64);
  const route = { service_id: id, host: 'media.example.test' };
  let calls = [];
  const f = t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push(url);
    if (!init.method || init.method === 'GET') return Response.json({ configured: true, routes: [route] });
    const write = url.endsWith('/remove');
    assert.equal(init.headers.get('X-NAS-User-ID'), 'owner');
    assert.deepEqual(JSON.parse(init.body), write ? { confirm: 'REMOVE_ROUTE', plan_id: hash } : {});
    return Response.json({ ready: true, applied: write, dry_run: !write, removed_service_id: id,
      removed_host: route.host, plan_id: hash, can_apply: true, retained_service_ids: [], files: [{ path: 'haproxy.cfg', changed: true }] });
  });
  const markup = renderToStaticMarkup(React.createElement(ManagedRouteCleanup, { userId: 'owner', services: [] }));
  assert.match(markup, /读取挂载配置中的路由/);
  assert.doesNotMatch(markup, /确认备份/);
  assert.equal(calls.length, 0);
  assert.deepEqual((await readManagedRoutes(signal)).routes, [route]);
  const plan = await reviewRemoval('owner', id, signal);
  assert.equal(plan.host, route.host);
  assert.deepEqual(plan.files, ['haproxy.cfg']);
  assert.equal((await reviewRemoval('owner', id, signal, plan.id)).id, hash);
  assert.equal(calls.length, 3);
  await assert.rejects(reviewRemoval('owner', id, signal, 'not-reviewed'), /预检/);
  assert.equal(calls.length, 3);
  f.mock.mockImplementation(async () => Response.json({ ready: true, applied: true, dry_run: false,
    removed_service_id: 'c'.repeat(32), removed_host: route.host, plan_id: hash, retained_service_ids: [], files: [] }));
  await assert.rejects(reviewRemoval('owner', id, signal, hash), /不匹配/);
});
