import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('registration uses a named native modal and guards Escape during saving and composition', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { ServiceRegistrationDialog, registrationCancelAllowed } = await server.ssrLoadModule('/src/services.tsx');
  const html = renderToStaticMarkup(React.createElement(ServiceRegistrationDialog, {
    label: '添加服务', saving: false, fallbackFocus: { current: null }, onClose() {},
  }, React.createElement('button', { type: 'button' }, '取消')));
  assert.match(html, /^<dialog role="dialog" aria-modal="true" aria-label="添加服务"/);
  assert.match(html, />取消<\/button>/);
  assert.equal(registrationCancelAllowed(false, false), true);
  assert.equal(registrationCancelAllowed(true, false), false);
  assert.equal(registrationCancelAllowed(false, true), false);
});

test('late discovery cannot update a closed or reopened registration dialog', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { createRegistrationProbeScope } = await server.ssrLoadModule('/src/services.tsx');
  const scope = createRegistrationProbeScope();
  const earlierHttp = scope.capture();
  const earlierDocker = scope.capture();
  assert.equal(earlierHttp(), true);
  scope.invalidate(); // Cancel / close / unmount.
  assert.equal(earlierHttp(), false);
  scope.invalidate(); // Open a new form, even for the same endpoint.
  const newDocker = scope.capture();
  assert.equal(earlierDocker(), false);
  assert.equal(newDocker(), true);
  scope.invalidate(); // Successful save or account change.
  assert.equal(newDocker(), false);
});
