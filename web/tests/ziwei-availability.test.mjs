import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('the first-use action is visible only for an available personal configuration path', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { ZiweiAvailability } = await server.ssrLoadModule('/src/widgets.tsx');
  const render = (state, onConfigure) => renderToStaticMarkup(React.createElement(ZiweiAvailability, { state, onConfigure }));
  assert.match(render('disabled', () => {}), /尚未接入紫微服务/);
  assert.doesNotMatch(render('disabled', () => {}), /<button/);
  assert.doesNotMatch(render(undefined, () => {}), /<button/);
  assert.match(render('profile_required', () => {}), /<button[^>]*>设置我的生辰<\/button>/);
  assert.doesNotMatch(render('profile_required'), /<button/);
  assert.match(render('provider_required', () => {}), /请确认紫微排盘服务/);
  assert.match(render('provider_required', () => {}), /设置我的生辰/);
  assert.match(render('unavailable', () => {}), /紫微排盘暂不可用/);
  assert.doesNotMatch(render('unavailable', () => {}), /1994|示例生辰/);
});
