import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('Docker association shows registration outcomes rather than replaying its preview', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { DockerAssociationRows } = await server.ssrLoadModule('/src/docker-association.tsx');
  const { registerDockerAssociations } = await server.ssrLoadModule('/src/service-api.ts');

  const plan = { container_id: 'a', container_name: 'Music', adapter_id: 'webmusic',
    base_url: 'http://nas.local:17654', can_register: true, state: 'ready', draft: {},
    layout: { category: 'music', view: 'music', recommendation: 'Music page' } };
  const rows = [
    { ...plan, result: 'created' },
    { ...plan, container_id: 'b', container_name: 'Second container', result: 'already_registered',
      state: 'matched', can_register: false, match_reason: '服务地址与 Docker 候选一致' },
    { ...plan, container_id: 'c', container_name: 'No address', result: 'needs_address',
      state: 'needs_address', can_register: false, base_url: '' },
    { ...plan, container_id: 'e', container_name:'Conflicting label', result:'needs_review',
      state:'needs_review',can_register:false,match_reason:'标签需要核对' },
    { ...plan, container_id: 'd', container_name: 'Invalid configuration', result: 'error',
      message: '服务配置不完整' },
  ];
  const payload = { applied: true, requires_confirmation: false, plans: rows };
  const request = t.mock.method(globalThis, 'fetch', async (path, init) => {
    assert.equal(path, '/api/services/discover/docker/register');
    assert.equal(init.method, 'POST');
    assert.equal(init.headers.get('X-NAS-User-ID'), 'admin');
    assert.deepEqual(JSON.parse(init.body), { container_ids: ['a', 'b', 'c', 'd','e'], overrides: {}, confirm: true });
    return Response.json(payload);
  });

  const preview = renderToStaticMarkup(React.createElement(DockerAssociationRows, { response: { kind: 'preview', rows: [plan] } }));
  assert.match(preview, /可创建/);
  assert.match(preview, /首页建议/);
  assert.doesNotMatch(preview, /已创建/);

  const results = await registerDockerAssociations('admin', ['a', 'b', 'c', 'd','e']);
  const html = renderToStaticMarkup(React.createElement(DockerAssociationRows, { response: { kind: 'results', rows: results } }));
  assert.match(html, /关联结果/);
  assert.match(html, /已创建/);
  assert.match(html, /已关联，不重复创建/);
  assert.match(html, /需补地址/);
  assert.match(html, /关联冲突，未创建/);
  assert.match(html, /标签需要核对/);
  assert.match(html, /创建失败/);
  assert.match(html, /服务配置不完整/);
  assert.doesNotMatch(html, /可创建|首页建议/);

  request.mock.mockImplementation(async () => Response.json({ ...payload, plans: [{ ...plan, result: 'unknown' }] }));
  await assert.rejects(registerDockerAssociations('admin', ['a']), /服务接口返回的格式无效/);
});
