import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('Docker inventory is linked only from the administrator service center and validates published TCP mappings', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom' });
  t.after(() => server.close());
  const { ServiceCenter } = await server.ssrLoadModule('/src/services.tsx');
  const { isDockerInventory, dockerWebUrl } = await server.ssrLoadModule('/src/docker-inventory.tsx');
  const render = role => renderToStaticMarkup(React.createElement(ServiceCenter, { user: { id: role, role } }));
  const adminMarkup = render('admin');
  assert.equal((adminMarkup.match(/id="docker-inventory"/g) || []).length, 1);
  assert.doesNotMatch(render('member'), /id="docker-inventory"/);
  const port = { host_port: 7654, container_port: 80, protocol: 'tcp', binding: 'any' };
  const inventory = { state: 'ready', containers: [{ name: 'music', project: 'media', service: 'music', ports: [port] }], truncated: false };
  assert.equal(isDockerInventory(inventory), true);
  assert.equal(isDockerInventory({ state: 'disabled', truncated: false, containers: [] }), true);
  assert.equal(isDockerInventory({ ...inventory, state: 'disabled' }), false);
  assert.equal(isDockerInventory({ state: 'stale', truncated: false, containers: [] }), true);
  assert.equal(isDockerInventory({ ...inventory, state: 'stale' }), false);
  assert.equal(isDockerInventory({ ...inventory, webui_defaults: { host: 'nas.local', scheme: 'https' } }), true);
  assert.equal(isDockerInventory({ ...inventory, webui_defaults: { host: '', scheme: 'ftp' } }), false);
  for (const changed of [{ protocol: 'udp' }, { host_port: 0 }, { host_port: 7654.5 }, { binding: 'unknown' }]) {
    assert.equal(isDockerInventory({ ...inventory, containers: [{ ...inventory.containers[0], ports: [{ ...port, ...changed }] }] }), false);
  }
  assert.equal(dockerWebUrl('nas.local', 'http', 7654), 'http://nas.local:7654');
  assert.equal(dockerWebUrl('[fd00::2]', 'https', 8443), 'https://[fd00::2]:8443');
  for (const value of ['', 'https://nas.local', 'nas.local:88', 'nas.local/foo', 'user@nas.local', '[not-ipv6]']) {
    assert.equal(dockerWebUrl(value, 'http', 7654), null);
  }
});
