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
      lyrics_state: 'ready', lyrics_total:625, lyrics_ref:'a'.repeat(64),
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
  assert.equal(instance.lyrics_total,625);
  assert.equal(instance.lyrics_ref,'a'.repeat(64));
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

test('reported time drives bounded progress and selects only timed current lyrics', async t => {
  const vite = await createServer({server:{middlewareMode:true},appType:'custom'}); t.after(()=>vite.close());
  const {readTiming, playbackPosition, currentLyric, normalizeMusicPanel} = await vite.ssrLoadModule('/src/music-panel.ts');
  const timing = {position:10,duration:30,sample_ms:9000};
  assert.equal(readTiming({...timing, duration:-1}), undefined);
  assert.equal(readTiming({...timing, position:Infinity}), undefined);
  assert.equal(playbackPosition(timing,false,11000),10);
  assert.equal(playbackPosition(timing,true,11000),12);
  assert.equal(playbackPosition(timing,true,29000),18);
  assert.equal(playbackPosition(timing,true,3000),10);
  assert.equal(currentLyric([{startMs:11000},{text:'no timing'},{startMs:16000}],12),0);
  assert.equal(currentLyric([{startMs:11000}],9),-1);
  const [s]=normalizeMusicPanel({instances:[{id:'i',name:'Music',state:'ready',now_state:'ready',
    adapter_id:'webmusic',revision:2,now:{title:'Current',playing:true,timing}}]}).instances;
  assert.equal(s.adapter_id,'webmusic'); assert.equal(s.revision,2); assert.deepEqual(s.now.timing,timing);
});

test('real markup shows a progress bar and current lyric rather than mock controls', async t => {
  const vite = await createServer({server:{middlewareMode:true},appType:'custom'}); t.after(()=>vite.close());
  const {TrackProgress,LiveLyrics} = await vite.ssrLoadModule('/src/live-music.tsx');
  const {createElement} = await import('react');
  const {renderToStaticMarkup} = await import('react-dom/server');
  const t0 = {position:31.5,duration:95,sample_ms:Date.now()};
  const progress = renderToStaticMarkup(createElement(TrackProgress,{timing:t0,playing:false}));
  assert.match(progress,/aria-label="播放进度"/); assert.match(progress,/0:31/); assert.match(progress,/1:35/);
  const lines = renderToStaticMarkup(createElement(LiveLyrics,{lines:[{text:'past',startMs:10000},
    {text:'current',translation:'译',startMs:30000},{text:'future',startMs:60000}], timing:t0,playing:false}));
  assert.match(lines,/aria-current="true"[^>]*><p>current/); assert.match(lines,/译/);
});
