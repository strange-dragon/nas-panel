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
  for (const unavailable of [undefined, image.replace(id, other), 'https://images.example.test/cover.png']) {
    const html = render(unavailable);
    assert.doesNotMatch(html, /<img |images\.example\.test/);
    for (const text of ['Fixture song', 'Fixture artist', '已暂停']) assert.ok(html.includes(text));
  }
});


test('live playing card renders explicitly supplied remote webMusic artwork', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { CurrentMusicTrack } = await server.ssrLoadModule('/src/widgets.tsx');
  const html = renderToStaticMarkup(React.createElement(CurrentMusicTrack, {
    instanceId: 'a'.repeat(32),
    track: {
      image_url: 'https://music.example.test/api/img?u=https%3A%2F%2Fcdn.example.test%2Fcover.jpg',
      title: 'WebMusic song',
      artist: 'WebMusic artist',
      playing: true,
    },
  }));
  assert.match(html, /<img [^>]*src="https:\/\/music\.example\.test\/api\/img/);
});
