import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('ES-DE dashboard cards distinguish healthy, no artwork, partial, empty and unavailable', async (t) => {
  // Replace only the live transport boundary. The game cards, BusinessScope,
  // widget binding, empty-state formatting and rendering are production code.
  const fixtureKey = Symbol.for('nas-panel:test:esde-live');
  const virtual = '\0nas-panel-test-esde-live';
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
    plugins: [{
      name: 'nas-panel-test-esde-live',
      enforce: 'pre',
      resolveId(source, importer) {
        if (source === './store' && /\/(widgets|business-data)\.tsx$/.test(importer || '')) return virtual;
      },
      load(id) {
        if (id === virtual) return "export { LiveOwnerContext, useMode } from '/src/store.ts';" +
          "export const useLive = key => globalThis[Symbol.for('nas-panel:test:esde-live')]?.[key];";
      },
    }],
  });
  t.after(async () => {
    delete globalThis[fixtureKey];
    await server.close();
  });
  const { WIDGETS } = await server.ssrLoadModule('/src/widgets.tsx');
  const { BusinessScope } = await server.ssrLoadModule('/src/business-data.tsx');

  const img = '/api/services/esde/media/1234567890abcdef1234567890abcdef';
  const played = { id: 'esde:played', title: 'Played Game', img, platform: 'snes',
    desc: 'snes · 已游玩 7 次', played: 7, lastplayed: '20261220T160000' };
  const noCover = { id: 'esde:missing', title: 'No Cover', img: null, platform: 'snes',
    desc: 'snes · 已游玩 0 次', played: 0, lastplayed: '' };

  const renderCard = (name, data, pin) => {
    globalThis[fixtureKey] = {
      games: { library: data.library, instances: [{ id: 'esde', name: 'ES-DE', url: '', ...data }] },
      services: [{ id: 'esde', adapter_id: 'es-de', widgets: ['game-library'] }],
    };
    const group = { id: name, kind: 'widget', widget: name, view: 'games', serviceInstanceId: pin };
    return renderToStaticMarkup(React.createElement(BusinessScope, { view: 'games' },
      React.createElement(WIDGETS[name], { group })));
  };

  const healthy = { state: 'healthy', library: [played, noCover], hero: played, pick: noCover };
  for (const name of ['gameLibrary', 'gameHero', 'gamePick']) {
    const missing = renderCard(name, healthy, 'revoked-source');
    assert.match(missing, /所选服务不可用或无权访问/);
    assert.doesNotMatch(missing, /Played Game|No Cover|浏览完整游戏库/);
    assert.match(renderCard(name, healthy, 'esde'), /Played Game|No Cover/);
  }
  const library = renderCard('gameLibrary', healthy);
  assert.match(library, /浏览完整游戏库/);
  assert.match(library, /aria-haspopup="dialog"/);
  assert.match(library, /Played Game/);
  assert.match(library, /No Cover/);
  assert.match(library, /无封面/);
  assert.equal((library.match(/<img\b/g) || []).length, 1);
  assert.ok(library.includes(img));
  assert.match(renderCard('gameHero', healthy), /最近游玩.*Played Game.*7 次/s);
  assert.match(renderCard('gameHero', healthy), /以 ES-DE 已保存的游玩记录为准/);
  assert.match(renderCard('gameHero', healthy), /约每 15 分钟/);
  const uncoveredPick = renderCard('gamePick', healthy);
  assert.match(uncoveredPick, /No Cover.*snes · 已游玩 0 次/s);
  assert.doesNotMatch(uncoveredPick, /<img\b/);
  const coveredPick = renderCard('gamePick', { ...healthy, pick: played });
  assert.match(coveredPick, /Played Game.*snes · 已游玩 7 次/s);
  assert.ok(coveredPick.includes(img));

  for (const name of ['gameLibrary', 'gameHero', 'gamePick']) {
    assert.doesNotMatch(renderCard(name, healthy), /部分游戏库数据无法读取/);
    const partial = renderCard(name, { ...healthy, state: 'partial' });
    assert.match(partial, /部分游戏库数据无法读取/);
    assert.match(partial, /Played Game|No Cover/);
  }
  for (const [name, emptyText] of [
    ['gameLibrary', /游戏库是空的/], ['gameHero', /没有最近游玩记录/], ['gamePick', /没有推荐/],
  ]) {
    const blank = { library: [], hero: null, pick: null };
    const empty = renderCard(name, { ...blank, state: 'empty' });
    assert.match(empty, emptyText);
    assert.doesNotMatch(empty, /暂不可用|Played Game|No Cover|<img\b/);
    const unavailable = renderCard(name, { ...blank, state: 'unavailable' });
    assert.match(unavailable, /数据暂不可用/);
    assert.doesNotMatch(unavailable, emptyText);
  }
});
