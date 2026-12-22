import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('history card draws a real gap rather than connecting zero, unavailable and later data', async () => {
  const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  try {
    const { HistoryChart, isMetricHistory } = await server.ssrLoadModule('/src/metric-history.tsx');
    const h = {window:'1H',enabled:true,storageState:'ok',sampleCount:3,capturedAt:123,state:'fresh',bucketSeconds:60,
      bins:{cpu:Array(60).fill(null),net:Array(60).fill(null)}, stats:{cpu:{avg:5,peak:10},net:{avg:null,peak:null}}};
    h.bins.cpu[0] = 0; h.bins.cpu[58]=10; h.bins.cpu[59]=5;
    assert.ok(isMetricHistory(h, '1H')); assert.equal(isMetricHistory(h, '7D'), false);
    assert.equal(isMetricHistory({...h,bins:{...h.bins,cpu:[NaN]}}, '1H'), false);
    const html = renderToStaticMarkup(React.createElement(HistoryChart,{values:h.bins.cpu,color:'red'}));
    const d = html.match(/<path d="([^"]+)"/)[1];
    assert.match(d, /^M3\.00,52\.00l0\.01,0 M351\.00,4\.00l0\.01,0 L357\.00,/);
    const absent = renderToStaticMarkup(React.createElement(HistoryChart,{values:h.bins.net,color:'red'}));
    assert.match(absent, /<path d=""/);
  } finally { await server.close(); }
});
