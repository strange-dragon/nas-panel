import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('card edit controls render and tile keeps link/button/inert semantics', async () => {
  const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  try {
    const { GroupEditBar, SizePicker } = await server.ssrLoadModule('/src/shell.tsx');
    const { PanelCtx } = await server.ssrLoadModule('/src/sort.tsx');
    const { CONFIG } = await server.ssrLoadModule('/src/config.ts');
    const { Tile } = await server.ssrLoadModule('/src/primitives.tsx');
    const group = CONFIG.groups.find(item => item.zone === 'primary');
    assert.ok(group);
    const markup = renderToStaticMarkup(React.createElement(PanelCtx.Provider, { value: {} },
      React.createElement(GroupEditBar, { group, index: 0, total: 2 })));
    assert.match(markup, /aria-label="重命名"/);
    assert.match(markup, /aria-label="上移"/);
    assert.match(markup, /aria-label="删除卡片"/);
    assert.match(markup, /aria-label="1 行 1 轨"/);
    const sizes = props => [...renderToStaticMarkup(React.createElement(SizePicker, props))
      .matchAll(/aria-label="(\d) 行 (\d) 轨"/g)].map(match => match[1] + 'x' + match[2]).sort();
    assert.deepEqual(sizes({}), ['1x1','1x2','1x3','1x4','2x1','2x2','2x4','4x1','4x4']);
    assert.deepEqual(sizes({spanMax:1, rowsMax:2}), ['1x1','2x1']);
    const tile = props => renderToStaticMarkup(React.createElement(Tile, props, '服务'));
    assert.match(tile({ href: 'https://example.test' }), /<a href="https:\/\/example.test" target="_blank" rel="noopener noreferrer"/);
    assert.match(tile({ onClick() {} }), /<button type="button"/);
    assert.match(tile({ href: 'https://example.test', inert: true }), /^<div /);
  } finally {
    await server.close();
  }
});

test('status card does not report Online before the first host sample', async () => {
  const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  try {
    const { WIDGETS } = await server.ssrLoadModule('/src/widgets.tsx');
    const markup = renderToStaticMarkup(React.createElement(WIDGETS.statusbar));
    assert.match(markup, /暂无采样/);
    assert.doesNotMatch(markup, />Online</);
  } finally {
    await server.close();
  }
});
