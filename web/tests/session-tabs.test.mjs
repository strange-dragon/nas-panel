import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

const settle = () => new Promise(resolve => setImmediate(resolve));
function browser(useChannel) {
  const tabs = [], channels = new Set(), messages = [];
  function tab() {
    const win = new EventTarget();
    const session = new Map();
    win.sessionStorage = {
      getItem: k => session.get(k) ?? null, setItem: (k,v) => session.set(k,v), removeItem: k => session.delete(k),
    };
    function publish(key, newValue) {
      if (newValue !== null) messages.push([key, newValue]);
      for (const peer of tabs.filter(t => t !== win)) {
        const e = Object.assign(new Event('storage'), {key, newValue, storageArea: peer.localStorage});
        queueMicrotask(() => peer.dispatchEvent(e));
      }
    }
    win.localStorage = {setItem: publish, removeItem: k => publish(k, null)};
    if (useChannel) win.BroadcastChannel = class extends EventTarget {
      constructor(name) { super(); this.name = name; channels.add(this); }
      postMessage(data) {
        messages.push([this.name, data]);
        for (const other of channels) if (other !== this && other.name === this.name)
          queueMicrotask(() => other.dispatchEvent(new MessageEvent('message', {data})));
      }
      close() { channels.delete(this); }
    };
    tabs.push(win);
    return win;
  }
  return {tab, messages};
}

test('panel session tabs recheck the server across ordinary account transitions', async t => {
  const vite = await createServer({server: {middlewareMode: true, hmr: false},
    optimizeDeps: {noDiscovery: true, include: []}, appType: 'custom'});
  t.after(() => vite.close());
  const {createAuthLifecycle} = await vite.ssrLoadModule('/src/auth.ts');
  const {bindSessionTabs, markPanelLogin} = await vite.ssrLoadModule('/src/session-tabs.ts');
  for (const bc of [true, false]) await t.test(bc ? 'BroadcastChannel' : 'storage fallback', async () => {
    const {tab, messages} = browser(bc);
    const one = tab(), two = tab();
    const account = id => Response.json({configured:true, authenticated:!!id, user:id ? {id} : null});
    let user = 'member-A', state = {}, held = null, reads = 0, allowLogout = true, oldSignal;
    const receiver = createAuthLifecycle({
      update: fn => {state = fn(state);}, navigate: () => assert.fail('peer must not navigate'),
      request: async (url, init) => {
        assert.equal(url, '/api/auth/me'); reads++;
        if (held) {oldSignal = init.signal; const p = held; held = null; return p;}
        return account(user);
      },
    });
    const remote = bindSessionTabs(two, receiver.peerChanged);
    let selfSignals = 0;
    let sender = bindSessionTabs(one, () => selfSignals++);
    const owner = createAuthLifecycle({announce: () => sender.announce(), update: () => {},
      request: async () => {
        if (!allowLogout) return Response.json({}, {status: 503});
        user = null; return Response.json({logout_url: null});
      }, navigate: () => assert.fail('no IdP in fixture')});
    try {
      await receiver.refresh();
      assert.equal(state.user.id, 'member-A');
      allowLogout = false;
      await assert.rejects(owner.logout(), /503/);
      assert.equal(messages.length, 0);
      allowLogout = true;
      let resolveOld;
      held = new Promise(resolve => {resolveOld = resolve;});
      const stale = receiver.refresh();
      await owner.logout();
      await settle();
      assert.equal(oldSignal.aborted, true);
      assert.equal(state.user, null);
      assert.equal(state.autoLoginSuppressed, true, 'background tabs cannot restart transparent login');
      resolveOld(account('member-A')); await stale;
      assert.equal(state.authenticated, false);

      // Owner makes an ordinary top-level login trip; mount the returning document in that tab.
      markPanelLogin(one); sender.dispose();
      user = 'member-B';
      let resolvePeer;
      held = new Promise(resolve => {resolvePeer = resolve;});
      sender = bindSessionTabs(one, () => selfSignals++);
      await settle();
      assert.equal(state.loading, true);
      assert.equal(state.user, null);
      resolvePeer(account(user)); await settle();
      assert.equal(state.user.id, 'member-B'); assert.equal(state.autoLoginSuppressed, false);
      sender.dispose(); sender = bindSessionTabs(one, () => selfSignals++);
      await settle(); assert.equal(reads, 4);
      assert.equal(selfSignals, 0);
      assert.deepEqual(messages, Array(2).fill(['nas-panel:session-recheck:v1', 'recheck']));
      // A restored document revalidates locally, without emitting another notification.
      two.dispatchEvent(Object.assign(new Event('pageshow'), {persisted:true}));
      await settle(); assert.equal(reads, 5); assert.equal(messages.length, 2);
      remote.dispose(); sender.announce(); await settle(); assert.equal(reads, 5);
    } finally {sender.dispose(); remote.dispose(); receiver.dispose(); owner.dispose();}
  });
});

test('an explicit sign-out preference uses only its own tab’s storage', async (t) => {
  const vite = await createServer({server: {middlewareMode: true, hmr: false},
    optimizeDeps: {noDiscovery: true, include: []}, appType: 'custom'});
  t.after(() => vite.close());
  const {tabLogoutPreference} = await vite.ssrLoadModule('/src/session-tabs.ts');
  const {tab, messages} = browser(true);
  const one = tab(), two = tab();
  const original = tabLogoutPreference(one);
  assert.equal(original.isSet(), false);
  original.set(true);
  assert.equal(tabLogoutPreference(one).isSet(), true, 'survives remount with the same browser tab');
  assert.equal(tabLogoutPreference(two).isSet(), false, 'never opt another tab out of normal login');
  assert.deepEqual(messages, []);
  original.set(false);
  assert.equal(tabLogoutPreference(one).isSet(), false);
  const disabled = tabLogoutPreference({get sessionStorage() {throw Error('Storage unavailable');}});
  assert.doesNotThrow(() => disabled.set(true));
  assert.equal(disabled.isSet(), false);
});
