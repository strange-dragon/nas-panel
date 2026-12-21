import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('live music panel contract keeps ready current, queue and lyrics data', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => vite.close());
  const { normalizeMusicPanel } = await vite.ssrLoadModule('/src/music-panel.ts');

  const data = normalizeMusicPanel({
    instances: [{
      id: 'music-1', name: 'webMusic', url: 'https://music.example',
      state: 'ready', now_state: 'ready',
      now: { title: 'Current', artist: 'Artist', private_token: 'drop-me' },
      queue_state: 'ready',
      queue: [{ title: 'Current', current: true, duration: 180, private_token: 'drop-me' }],
      lyrics_state: 'ready',
      lyrics: [{ text: '第一句', translation: 'First line', startMs: 1000, secret: 'drop-me' }],
      albums_state: 'ready',
      albums: [{ id: 'album-1', title: 'Album', img: 'https://img.example/album.jpg' }],
    }],
  });

  assert.equal(data.instances.length, 1);
  const instance = data.instances[0];
  assert.equal(instance.now.title, 'Current');
  assert.equal(instance.queue[0].current, true);
  assert.equal(instance.queue[0].duration, 180);
  assert.equal(instance.lyrics[0].translation, 'First line');
  assert.equal(instance.lyrics[0].startMs, 1000);
  assert.equal(instance.albums[0].img, 'https://img.example/album.jpg');
  assert(!JSON.stringify(data).includes('drop-me'));
});

test('unready or malformed music sections are not rendered as live data', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => vite.close());
  const { normalizeMusicPanel } = await vite.ssrLoadModule('/src/music-panel.ts');

  const data = normalizeMusicPanel({
    instances: [{
      id: 'music-1', name: 'webMusic', state: 'healthy',
      now_state: 'unavailable', now: { title: 'stale' },
      queue_state: 'unavailable', queue: [{ title: 'stale' }],
      lyrics_state: 'partial', lyrics: [{ text: 'stale' }],
      albums_state: 'partial', albums: [null, { title: 'kept' }, 'invalid'],
    }, {
      id: 42, name: 'invalid instance', state: 'healthy',
    }],
  });

  assert.equal(data.instances.length, 1);
  const instance = data.instances[0];
  assert.equal(instance.now, null);
  assert.deepEqual(instance.queue, []);
  assert.deepEqual(instance.lyrics, []);
  assert.deepEqual(instance.albums, [{ title: 'kept' }]);
  assert.deepEqual(normalizeMusicPanel({ instances: [{ ...instance, albums_state: 'unreachable' }] }).instances[0].albums, []);
  assert.equal(normalizeMusicPanel({ instances: 'invalid' }), null);
  assert.equal(normalizeMusicPanel(null), null);
});
