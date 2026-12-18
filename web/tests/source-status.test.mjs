import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('dashboard names unavailable data without making an empty graph show zero samples', async (t) => {
  const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => server.close());
  const { sourceMessage } = await server.ssrLoadModule('/src/source-status.ts');
  const { WIDGETS } = await server.ssrLoadModule('/src/widgets.tsx');
  assert.equal(sourceMessage({ state: 'stale', last_success: '2026-12-18T16:30+00:00' }, '天气'), '天气采样已过期');
  assert.equal(sourceMessage({ state: 'disabled', last_success: null }, '天气'), '天气未启用');
  assert.equal(sourceMessage({ state: 'unavailable', last_success: null }, '存储'), '存储暂不可用');
  assert.equal(sourceMessage({ state: 'restricted', last_success: null }, '存储'), '存储仅管理员可见');
  assert.equal(sourceMessage({ state: 'fresh', last_success: null }, '天气'), null);
  const markup = renderToStaticMarkup(React.createElement(WIDGETS.resource, {}));
  assert.match(markup, /暂无采样/);
  assert.doesNotMatch(markup, /均 0/);
});
