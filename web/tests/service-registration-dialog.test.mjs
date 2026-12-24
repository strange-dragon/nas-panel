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

test('Docker inventory can reuse only this draft’s explicitly entered address by clicking', async (t) => {
  const server = await createServer({server: {middlewareMode: true, hmr: false},
    optimizeDeps: {noDiscovery: true, include: []}, appType: 'custom'});
  t.after(() => server.close());
  const {DockerBrowserAddressReuse} = await server.ssrLoadModule('/src/services.tsx');
  const {dockerWebUrl} = await server.ssrLoadModule('/src/docker-inventory.tsx');
  const address = dockerWebUrl('[fd00::9]', 'https', 8443);
  const form = {dockerWebUiUrl: address, base_url: address, public_url: '',
    adapter_id: 'generic-http', visibility: 'members'};
  const calls = [];
  const onUse = value => calls.push(value);
  const node = DockerBrowserAddressReuse({form, onUse});
  const html = renderToStaticMarkup(node);
  assert.match(html, /<button type="button"/);
  assert.match(html, /将 Docker 关联地址填为 WebUI 地址/);
  assert.match(html, /https:\/\/\[fd00::9\]:8443/);
  assert.doesNotMatch(html, /href=|type="submit"/);
  assert.deepEqual(calls, [], 'rendering a draft must not fill it or fire any action');
  node.props.children[0].props.onClick();
  assert.deepEqual(calls, [address]);
  for (const change of [
    {dockerWebUiUrl: undefined}, // Manually added or editing an existing service.
    {base_url: 'http://172.16.0.2:8443'}, {public_url: 'https://gateway.test/music/'},
    {adapter_id: 'aria2'}, {adapter_id: 'metax'}, {adapter_id: 'docker'}, {adapter_id: 'es-de'},
    {dockerWebUiUrl: 'https://user:pass@nas.test:8443', base_url: 'https://user:pass@nas.test:8443'},
  ]) {
    assert.equal(DockerBrowserAddressReuse({form: {...form, ...change}, onUse}), null, JSON.stringify(change));
  }
  assert.deepEqual(calls, [address]);
});

test('ES-DE timezone field preserves existing controls, edits and system default', async (t) => {
  const server = await createServer({server:{middlewareMode:true,hmr:false},
    optimizeDeps:{noDiscovery:true,include:[]},appType:'custom'});
  t.after(() => server.close());
  const {EsdeTimezoneInput,esdeDraftSettings} = await server.ssrLoadModule('/src/services.tsx');
  const render = value => renderToStaticMarkup(React.createElement(EsdeTimezoneInput,{value,onChange(){}}));
  assert.match(render(undefined), /value="system"/);
  assert.match(render('Asia/Shanghai'), /value="Asia\/Shanghai"/);
  assert.deepEqual(esdeDraftSettings('.',{}), {library_subdir:'.'});
  assert.deepEqual(esdeDraftSettings('SNES',{timezone:' Asia/Shanghai '}), {library_subdir:'SNES',timezone:'Asia/Shanghai'});
  assert.deepEqual(esdeDraftSettings(' ',{timezone:''}), {library_subdir:'.',timezone:'system'});
});
