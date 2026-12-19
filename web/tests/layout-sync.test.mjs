import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

const etag = n => `"layout-${n.toString(16).padStart(32, '0')}"`;
const card = id => ({ id, view: 'home', name: id, zone: 'primary', kind: 'widget' });
const layout = (...ids) => ({ rev: 5, groups: ids.map(card), services: [] });
const memory = () => {
  const values = new Map();
  return {
    getItem: key => values.get(key) ?? null,
    setItem: (key, val) => values.set(key, val),
    removeItem: key => values.delete(key),
  };
};
const response = (body, revision, { account = 'a', status = 200 } = {}) =>
  new Response(JSON.stringify(body), { status, headers: { ETag: revision, 'X-NAS-User-ID': account } });

async function until(predicate) {
  for (let i = 0; i < 60; i++) {
    if (predicate()) return;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.ok(predicate(), 'layout operation did not finish');
}

async function withSync(run) {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  try {
    const { createLayoutSync } = await vite.ssrLoadModule('/src/layout-sync.ts');
    const opts = {
      account: 'a', endpoint: '/api/layout', storageKey: 'layout:a', fallback: layout('factory'),
      normalize: v => ({ ...v, rev: 5 }), shared: memory(), tab: memory(), delay: 0,
    };
    await run({ create: extra => createLayoutSync({ ...opts, ...extra }), opts });
  } finally {
    await vite.close();
  }
}

test('explicit empty server layout replaces a default and edits received before a stale read are preserved', async () => {
  await withSync(async ({ create }) => {
    let get;
    const fetcher = () => new Promise(resolve => { get = resolve; });
    const first = create({ fetcher });
    first.start();
    get(response(layout(), etag(1)));
    await until(() => first.get().phase === 'ready');
    assert.deepEqual(first.get().layout.groups, []);
    first.stop();

    const withEdit = create({ fetcher, shared: memory(), tab: memory() });
    withEdit.start();
    withEdit.change(() => layout('draft'));
    get(response(layout('server'), etag(2)));
    await until(() => withEdit.get().phase === 'conflict');
    assert.deepEqual(withEdit.get().layout, layout('draft'));
    withEdit.stop();
  });
});

test('rapid edits serialize and a newer draft uses only the preceding confirmed save revision', async () => {
  await withSync(async ({ create }) => {
    const calls = [];
    const fetcher = (_url, init) => init.method === 'PUT'
      ? new Promise(resolve => calls.push({ init, resolve }))
      : response(layout('original'), etag(1));
    const sync = create({ fetcher });
    sync.start();
    await until(() => sync.get().phase === 'ready');
    sync.change(() => layout('first'));
    await until(() => calls.length === 1);
    sync.change(() => layout('second'));
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(calls.length, 1);
    assert.equal(calls[0].init.signal.aborted, false);
    assert.equal(calls[0].init.headers['If-Match'], etag(1));
    calls[0].resolve(response({ ok: true }, etag(2)));
    await until(() => calls.length === 2);
    assert.equal(calls[1].init.headers['If-Match'], etag(2));
    assert.deepEqual(JSON.parse(calls[1].init.body), layout('second'));
    calls[1].resolve(response({ ok: true }, etag(3)));
    await until(() => sync.get().phase === 'ready');
    assert.equal(sync.get().hasDraft, false);
    assert.deepEqual(sync.get().layout, layout('second'));
    sync.stop();
  });
});

test('a second tab preserves its private draft and cannot overwrite a newer server version', async () => {
  await withSync(async ({ create }) => {
    let version = 1;
    let server = layout('original');
    let writes = 0;
    const fetcher = (_url, init) => {
      if (init.method !== 'PUT') return response(server, etag(version));
      writes++;
      if (init.headers['If-Match'] !== etag(version)) {
        return response({ error: 'layout_revision_conflict' }, etag(version), { status: 412 });
      }
      server = JSON.parse(init.body);
      return response({ ok: true }, etag(++version));
    };
    const a = create({ fetcher, tab: memory() });
    const bStorage = memory();
    const b = create({ fetcher, tab: bStorage });
    a.start();
    b.start();
    await until(() => a.get().phase === 'ready' && b.get().phase === 'ready');
    a.change(() => layout('saved in tab A'));
    await until(() => a.get().phase === 'ready');
    b.change(() => layout('draft in tab B'));
    await until(() => b.get().phase === 'conflict');
    b.retry();
    b.change(() => layout('further edits'));
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(writes, 2, 'conflict must not auto-overwrite the newest version');
    assert.deepEqual(server, layout('saved in tab A'));
    b.stop();

    const reloaded = create({ fetcher, tab: bStorage });
    reloaded.start();
    await until(() => reloaded.get().phase === 'conflict');
    assert.deepEqual(reloaded.get().layout, layout('further edits'));
    assert.equal(reloaded.get().draftStored, true);
    reloaded.readServer();
    await until(() => reloaded.get().phase === 'ready');
    assert.deepEqual(reloaded.get().layout, layout('saved in tab A'));
    assert.equal(reloaded.get().hasDraft, false);
    reloaded.stop();
    a.stop();
  });
});

test('a failed save is visible, retry checks its ETag, and late replies cannot publish after account change', async () => {
  await withSync(async ({ create, opts }) => {
    const delayed = [];
    let reads = 0;
    const fetcher = (_url, init) => {
      if (init.method === 'PUT') return new Promise(resolve => delayed.push({ init, resolve }));
      reads++;
      return response(layout('original'), etag(1));
    };
    const a = create({ fetcher });
    a.start();
    await until(() => a.get().phase === 'ready');
    a.change(() => layout('current draft'));
    await until(() => delayed.length === 1);
    delayed[0].resolve(response({ error: 'server unavailable' }, etag(1), { status: 500 }));
    await until(() => a.get().phase === 'error');
    assert.deepEqual(a.get().layout, layout('current draft'));
    a.retry();
    await until(() => delayed.length === 2);
    assert.equal(reads, 2);
    assert.equal(delayed[1].init.headers['If-Match'], etag(1));
    a.stop();

    const b = create({ account: 'b', storageKey: 'layout:b', fetcher: () => response(layout('only B'), etag(9), { account: 'b' }) });
    b.start();
    await until(() => b.get().phase === 'ready');
    delayed[1].resolve(response({ ok: true }, etag(2)));
    assert.equal(delayed[1].init.signal.aborted, true);
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.deepEqual(b.get().layout, layout('only B'));
    assert.ok(opts.tab.getItem('layout:a:draft'), 'account A retains its unsaved draft');
    b.stop();
  });
});

test('pausing a verified workspace cancels a pending write and retains the same-account draft', async () => {
  await withSync(async ({ create, opts }) => {
    let reads = 0;
    const saves = [];
    const sync = create({ delay: 25, fetcher: (_url, init) => {
      if (init.method === 'PUT') {
        saves.push(init);
        return response({ ok: true }, etag(2));
      }
      reads += 1;
      return response(layout('server'), etag(1));
    }});
    sync.start();
    await until(() => sync.get().phase === 'ready');
    const draft = layout('existing edit');
    sync.change(() => draft);
    sync.stop(); // Same transition used when the authenticated workspace is masked.
    sync.change(() => layout('masked change not applied'));
    await new Promise(resolve => setTimeout(resolve, 45));
    assert.equal(saves.length, 0, 'no pending autosave runs while masked');
    assert.deepEqual(JSON.parse(opts.tab.getItem('layout:a:draft')).layout, draft);
    assert.deepEqual(sync.get().layout, draft);
    sync.start(); // Once the current check confirms the same account.
    await until(() => saves.length === 1 && sync.get().phase === 'ready');
    assert.equal(reads, 2, 'resume revalidates the server revision once before saving');
    assert.equal(saves[0].headers['X-NAS-User-ID'], 'a');
    assert.deepEqual(JSON.parse(saves[0].body), draft);
    sync.stop();
  });
});

test('standalone layouts save to localStorage and never request the hosting server', async () => {
  await withSync(async ({ create, opts }) => {
    const local = create({ endpoint: '', fetcher: () => assert.fail('standalone sent a request') });
    local.start();
    local.change(() => layout());
    assert.equal(local.get().phase, 'local');
    assert.deepEqual(JSON.parse(opts.shared.getItem('layout:a')), layout());
    local.stop();
  });
});
