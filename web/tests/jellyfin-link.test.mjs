import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

test('Jellyfin links use the authorized instance and item; never carry credentials or playback commands', async t => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom',
    optimizeDeps: { noDiscovery: true, include: [] } });
  t.after(() => vite.close());
  const { jellyfinItemHref, JellyfinItemLink } = await vite.ssrLoadModule('/src/jellyfin-link.tsx');
  const server = 'f'.repeat(32), id = 'a'.repeat(32), item = {id: 'fixture:' + id, url: 'https://other.invalid'};
  const library = {id: 'fixture', jellyfin_server_id: server, url: 'https://nas.test/jellyfin/'};
  const expected = 'https://nas.test/jellyfin/web/index.html#/details?id=' + id + '&serverId=' + server;
  for (const suffix of ['', '/', '/web/', '/web/index.html']) {
    assert.equal(jellyfinItemHref({...library, url: 'https://nas.test/jellyfin' + suffix}, item), expected);
  }
  assert.equal(jellyfinItemHref({...library, url:'http://[fd00::1]:8096/'}, item),
    'http://[fd00::1]:8096/web/index.html#/details?id=' + id + '&serverId=' + server);
  for (const url of ['javascript:alert(1)', 'https://unsafe:token@host/', '/relative', 'https://nas.test/?api_key=secret', 'https://nas.test/#session']) {
    assert.equal(jellyfinItemHref({...library, url}, item), undefined);
  }
  for (const candidate of [{...library, id: 'other'}, {...library, jellyfin_server_id: 'foreign&command=resume'}]) {
    assert.equal(jellyfinItemHref(candidate, item), undefined);
  }
  for (const bad of ['fixture:' + id + '&other=1', 'fixture:/path', 'other:' + id, 'fixture:']) {
    assert.equal(jellyfinItemHref(library, {id:bad}), undefined);
  }
  const { ContinueWatchingCard } = await vite.ssrLoadModule('/src/widgets.tsx');
  const renderCard = data => renderToStaticMarkup(React.createElement(ContinueWatchingCard, {data}));
  const completed = {id:'fixture:' + 'b'.repeat(32), title:'Finished episode'};
  const resume = {...item, title:'Partially watched', progress:47};
  const both = renderCard({...library, continue:resume, last_completed:completed, played_state:'ready', continue_state:'ready'});
  assert.match(both, /Partially watched/);
  assert.match(both, /最近已看：Finished episode/);
  assert.match(both, /在 Jellyfin 中选择续播/);
  assert.equal((both.match(/\/web\/index\.html#\/details\?id=/g) || []).length, 2);
  const onlyCompleted = renderCard({...library, last_completed:completed, played_state:'ready', continue_state:'ready'});
  assert.match(onlyCompleted, /最近已看/);
  assert.doesNotMatch(onlyCompleted, /在 Jellyfin 中选择续播/);
  const noRecord = renderCard({...library, continue_state:'ready', played_state:'ready'});
  assert.match(noRecord, /没有播放记录/);
  const html = renderToStaticMarkup(React.createElement(JellyfinItemLink, {library, item, label:'影片详情'}, '片名'));
  assert.match(html, /<a href="https:\/\/nas\.test\/jellyfin\/web\/index\.html#\/details\?id=/);
  assert.doesNotMatch(html, /api_key|autoplay|other\.invalid/);
  assert.doesNotMatch(renderToStaticMarkup(React.createElement(JellyfinItemLink, {library:null, item}, '片名')), /href=/);
});
