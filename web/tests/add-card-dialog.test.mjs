import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('the add-card picker is a named native dialog with an explicit first focus target', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { AddCardDialog, SIZE_GRID } = await server.ssrLoadModule('/src/shell.tsx');
  const { PanelCtx } = await server.ssrLoadModule('/src/sort.tsx');
  const markup = renderToStaticMarkup(React.createElement(PanelCtx.Provider, {
    value: { groups: [], view: 'home', clockMissing:true, clockFits:false },
  }, React.createElement(AddCardDialog, { state: { mode: 'widget', zone: 'primary' }, onClose() {} })));
  const heading = markup.match(/^<dialog role="dialog" aria-modal="true" aria-labelledby="([^"]+)"/)?.[1];
  assert.ok(heading);
  assert.ok(markup.includes('<h2 id="' + heading + '"'));
  assert.equal((markup.match(/data-add-card-focus=""/g) ?? []).length, 1);
  assert.match(markup, /overscroll-contain/);
  assert.match(markup, /补上默认时钟/);assert.match(markup,/布局已满/);
  assert.match(markup, /disabled=""[^>]*>添加<\/button>/);
  assert.equal(SIZE_GRID.flat().filter(Boolean).length, 9);
});
