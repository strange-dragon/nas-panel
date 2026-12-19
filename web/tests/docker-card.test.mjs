import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('Docker card separates true empty, pending, stale and partial authorized snapshots', async t => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { DockerCard } = await server.ssrLoadModule('/src/widgets.tsx');
  const source = (id, data_state) => ({ id, adapter_id: 'docker', data_state });
  const row = id => ({ id: id + ':c1', name: id + '-container', state: 'running' });
  const render = (sample, services, mock = false) => renderToStaticMarkup(React.createElement(DockerCard, { sample, services, mock }));
  const healthy = source('good', 'healthy'), stale = source('old', 'stale'), partial = source('short', 'partial');

  assert.match(render(undefined, undefined), /等待 Docker 数据/);
  assert.match(render([], []), /没有已授权的 Docker 实例/);
  assert.match(render([], [healthy]), /当前没有容器/);
  assert.match(render([], [source('off', 'disabled')]), /状态采集未启用/);
  assert.match(render([], [source('failed', 'unreachable')]), /数据暂不可用/);
  const old = render([row('old')], [stale]);
  assert.match(old, /清单已过期/);
  assert.doesNotMatch(old, /old-container|当前没有容器/);
  for (const services of [[partial], [healthy, stale], [healthy, source('failed', 'unreachable')]]) {
    const empty = render([], services);
    assert.match(empty, /清单不完整/);
    assert.doesNotMatch(empty, /当前没有容器/);
  }
  const mixed = render([row('short'), row('old'), row('private')], [partial, stale]);
  assert.match(mixed, /部分容器数据/);
  assert.match(mixed, /已返回 1 个，其中 1 个运行/);
  assert.match(mixed, /short-container/);
  assert.doesNotMatch(mixed, /old-container|private-container/);
  assert.match(render([row('demo')], [], true), /demo-container/);
});
