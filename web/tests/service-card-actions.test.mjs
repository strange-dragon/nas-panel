import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('service card has visible primary actions and a native disclosure only for administrators', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom' });
  t.after(() => server.close());
  const { ServiceCardActions } = await server.ssrLoadModule('/src/services.tsx');
  const noop = () => {};
  const props = { serviceName: 'Music', serviceUrl: 'https://music.test/', canConfigure: false,
    testing: false, deleting: false, onView: noop, onConfigure: noop, onTest: noop, onEdit: noop, onRemove: noop };
  const member = renderToStaticMarkup(React.createElement(ServiceCardActions, { ...props, isAdmin: false }));
  assert.match(member, /打开 WebUI/);
  assert.match(member, /查看数据/);
  assert.doesNotMatch(member, /编辑服务|删除服务|<summary/);
  const admin = renderToStaticMarkup(React.createElement(ServiceCardActions, { ...props, serviceUrl: null, isAdmin: true, canConfigure: true }));
  assert.doesNotMatch(admin, /打开 WebUI/);
  assert.match(admin, /<details[^>]*><summary[^>]*aria-label="管理 Music"/);
  assert.match(admin, /检测连通性/);
  assert.match(admin, /编辑服务/);
  assert.match(admin, /删除服务/);
  assert.match(admin, /配置账号/);
});
