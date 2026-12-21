import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

test('live playing card reuses only its own local cover and preserves text when art is absent', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { CurrentMusicTrack } = await server.ssrLoadModule('/src/widgets.tsx');
  const id = 'a'.repeat(32), other = 'b'.repeat(32);
  const image = '/api/services/' + id + '/media/os-' + 'c'.repeat(64);
  const render = (img) => renderToStaticMarkup(React.createElement(CurrentMusicTrack, {
    instanceId: id, track: { img, title: 'Fixture song', artist: 'Fixture artist', playing: false },
  }));
  assert.match(render(image), /<img [^>]*data-local-cover="1"/);
  const webmusic = image.replace('os-', 'wm-');
  assert.match(render(webmusic), /<img [^>]*data-local-cover="1"/);
  for (const unavailable of [undefined, image.replace(id, other), webmusic.replace(id, other),
    'file:///music/cover.jpg', 'https://images.example.test/cover.png']) {
    const html = render(unavailable);
    assert.doesNotMatch(html, /<img |images\.example\.test/);
    for (const text of ['Fixture song', 'Fixture artist', '已暂停']) assert.ok(html.includes(text));
  }
});

test('live music cards render both providers through ready, empty, unknown and independent failures', async (t) => {
  const fixtureId = '\0nas-panel:music-fixture-store';
  const server = await createServer({
    plugins: [{
      name: 'fixture-music-snapshot',
      enforce: 'pre',
      resolveId(id) { return id === './store' || id === '/fixture-music-snapshot' ? fixtureId : null; },
      load(id) {
        if (id !== fixtureId) return null;
        return [
          "export * from '/src/store.ts';",
          "import { normalizeMusicPanel } from '/src/music-panel.ts';",
          "let music = null;",
          "export function setMusic(value) { music = normalizeMusicPanel(value); return music?.instances[0]; }",
          "export function useLive(key) { return key === 'music' ? music : undefined; }",
        ].join('\n');
      },
    }],
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { setMusic } = await server.ssrLoadModule('/fixture-music-snapshot');
  const { WIDGETS, MusicQueueView } = await server.ssrLoadModule('/src/widgets.tsx');
  const id = 'a'.repeat(32);
  const wmCover = '/api/services/' + id + '/media/wm-' + 'b'.repeat(64);
  const osCover = '/api/services/' + id + '/media/os-' + 'c'.repeat(64);
  const base = {
    id, name: 'webMusic', url: 'https://music.example.test', state: 'ready',
    now_state: 'ready', now: { title: '当前样片', artist: '样片艺术家', playing: true, img: wmCover },
    queue_state: 'ready', queue: [{ title: '队列样片', duration: 1_200, current: true }],
    lyrics_state: 'ready', lyrics: [{ text: '歌词原文', translation: '歌词翻译' }],
    albums_state: 'manifest_only',
  };
  function fixture(patch = {}) {
    return setMusic({ instances: [{ ...base, ...patch }] });
  }
  function card(widget) {
    return renderToStaticMarkup(React.createElement(WIDGETS[widget], {
      group: { kind: 'widget', widget, dataKey: 'music' },
    }));
  }
  function tab(data, name) {
    return renderToStaticMarkup(React.createElement(MusicQueueView, {
      data, tab: name, onTabChange: () => {}, live: true,
    }));
  }

  let view = fixture();
  let now = card('musicPlayer');
  assert.match(now, /正在播放/);
  assert.match(now, /当前样片/);
  assert.ok(now.includes(wmCover));
  assert.doesNotMatch(now, /aria-label="(?:播放|暂停|下一首)"/);
  assert.match(card('musicQueue'), /队列样片/);
  assert.match(card('musicQueue'), /20:00/);
  assert.match(tab(view, 'lyrics'), /歌词原文/);
  assert.match(tab(view, 'lyrics'), /歌词翻译/);

  fixture({ now: { title: '暂停样片', playing: false } });
  now = card('musicPlayer');
  assert.match(now, /暂停样片/);
  assert.match(now, /已暂停/);
  assert.doesNotMatch(now, /<img /);

  view = fixture({ now: null, queue: [], lyrics: [] });
  assert.match(card('musicPlayer'), /当前账号没有正在播放的曲目/);
  assert.match(tab(view, 'queue'), /暂无播放队列/);
  assert.match(tab(view, 'lyrics'), /暂无歌词/);

  view = fixture({ now_state: 'unavailable', queue_state: 'partial' });
  assert.match(card('musicPlayer'), /播放状态不可用/);
  assert.doesNotMatch(card('musicPlayer'), /当前样片|<img /);
  assert.match(card('musicQueue'), /部分数据获取失败/);
  assert.doesNotMatch(card('musicQueue'), /队列样片|暂无播放队列/);
  assert.match(tab(view, 'lyrics'), /歌词翻译/);

  view = fixture({ lyrics_state: 'unavailable' });
  assert.match(tab(view, 'queue'), /队列样片/);
  assert.match(tab(view, 'lyrics'), /歌词暂不可用/);
  assert.doesNotMatch(tab(view, 'lyrics'), /歌词原文|歌词翻译|暂无歌词/);
  assert.match(card('musicPlayer'), /当前样片/);

  fixture({ state: 'credentials_required', now_state: 'unavailable' });
  assert.match(card('musicPlayer'), /尚未配置服务凭据/);
  assert.doesNotMatch(card('musicPlayer'), /当前样片|<img /);
  setMusic(null);
  assert.match(card('musicQueue'), /没有已授权或已配置的音乐服务/);

  view = fixture({
    name: 'OpenSubsonic', now: { title: '服务观测曲目', img: osCover },
    queue_state: 'manifest_only', lyrics_state: 'manifest_only',
    albums_state: 'partial', albums: [{ id: 'present', title: '可读专辑' }],
  });
  now = card('musicPlayer');
  assert.match(now, /服务观测曲目/);
  assert.match(now, /播放状态未知/);
  assert.doesNotMatch(now, /正在播放|已暂停/);
  assert.ok(now.includes(osCover));
  for (const name of ['queue', 'lyrics']) {
    assert.match(tab(view, name), /当前集成尚未提供此能力/);
    assert.doesNotMatch(tab(view, name), /队列样片|歌词原文/);
  }
  const albums = card('albums');
  assert.match(albums, /可读专辑/);
  assert.match(albums, /部分专辑数据无法读取/);
  assert.doesNotMatch(albums, /<img /);
});
