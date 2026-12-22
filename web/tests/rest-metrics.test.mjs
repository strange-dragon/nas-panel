import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

let vite, mod, bindings;
before(async () => {
  vite = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  mod = await vite.ssrLoadModule('/src/rest-metrics.tsx');
  bindings = await vite.ssrLoadModule('/src/business-data.tsx');
});
after(async () => { await vite?.close(); });
test('mapped REST values appear in shortcuts and the independently bindable metrics card', () => {
  const data = { id: 'r1', name: 'Fixture REST', state: 'ready',
    metrics: { disk: 638, cpu: 0, text: '<tag>', online: false, enabled: true, ignored: ['hidden'], invalid: Infinity } };
  const shortcut = renderToStaticMarkup(React.createElement(mod.RestMetricSummary, { metrics: data.metrics }));
  assert.match(shortcut, /638/);
  assert.match(shortcut, />0</);
  const card = renderToStaticMarkup(React.createElement(mod.RestMetricsContent, { data, pinned: true }));
  assert.match(card, /Fixture REST/);
  assert.match(card, /638/);
  assert.match(card, /&lt;tag&gt;/);
  assert.match(card, />false</);
  assert.match(card, />true</);
  assert.doesNotMatch(card, /hidden|Infinity/);
  const denied = renderToStaticMarkup(React.createElement(mod.RestMetricsContent, { data: null, pinned: true }));
  assert.match(denied, /不可用或无权访问/);
  const error = renderToStaticMarkup(React.createElement(mod.RestMetricsContent, { data: {...data, state:'unreachable'}, pinned: true }));
  assert.doesNotMatch(error, /638/);
  assert.equal(bindings.widgetServiceCapability({kind:'widget',widget:'restMetrics',dataKey:'rest'}), 'metrics');
  assert.deepEqual(bindings.widgetServiceOptions([data], [{id:'r1',adapter_id:'rest-http',widgets:['metrics']}], 'metrics'), [data]);
  assert.deepEqual(bindings.widgetServiceOptions([data], [], 'metrics'), []);
  assert.notEqual(bindings.serviceSelectionKey('owner-a', 'music'), bindings.serviceSelectionKey('owner-b', 'music'));
  assert.equal(bindings.serviceSelectionKey(null, 'music'), null);
  assert.equal(bindings.resolveInstance([data], 'missing'), null);
});
