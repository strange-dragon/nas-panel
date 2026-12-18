import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('the registered-service wizard renders a named modal with explicit stage and cancel controls', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { ServiceSetup } = await server.ssrLoadModule('/src/services.tsx');
  const markup = renderToStaticMarkup(React.createElement(ServiceSetup, {
    initial: { name: 'Fixture service', base_url: 'http://service.invalid', adapter_id: 'webmusic' },
    user: { id: 'fixture' }, trigger: null, fallbackFocus: { current: null }, onClose() {}, onChanged() {},
  }));
  assert.match(markup, /^<dialog role="dialog" aria-modal="true" aria-label="服务配置向导 · Fixture service"/);
  assert.match(markup, /aria-current="step" tabindex="-1"[^>]*>1\. 连接检测</);
  assert.equal((markup.match(/aria-current="step"/g) ?? []).length, 1);
  assert.match(markup, /aria-label="关闭配置向导"/);
  assert.match(markup, />稍后配置<\/button>/);
  assert.match(markup, /overscroll-contain/);
});
