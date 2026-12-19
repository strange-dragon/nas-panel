import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

function deferred() {
  let resolve;
  const promise = new Promise((complete) => { resolve = complete; });
  return { promise, resolve };
}
const account = (id) => Response.json({ configured: true, authenticated: true, user: { id } });
const anonymous = () => Response.json({ configured: true, authenticated: false, user: null });
const expire = () => Response.json({}, { status: 401 });

test('authentication entry point invalidates old reads and preserves explicit sign-out', async (t) => {
  const server = await createServer({
    server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] },
    appType: 'custom',
  });
  t.after(() => server.close());
  const { createAuthLifecycle } = await server.ssrLoadModule('/src/auth.ts');

  function harness(t, checkTimeoutMs, logoutPreference) {
    const probes = [], logouts = [], redirects = [];
    let state = { loading: true, configured: false, authenticated: false,
      autoLoginSuppressed: false, user: null, configurationError: null, error: null };
    const auth = createAuthLifecycle({
      checkTimeoutMs, logoutPreference,
      request(url, init) {
        const request = { init, ...deferred() };
        assert.equal(init.credentials, 'same-origin');
        if (url === '/api/auth/me') {
          assert.equal(init.cache, 'no-store');
          probes.push(request);
        } else {
          assert.equal(url, '/api/auth/logout');
          assert.equal(init.method, 'POST');
          logouts.push(request);
        }
        return request.promise;
      },
      navigate: (url) => redirects.push(url),
      update: (apply) => { state = apply(state); },
    });
    t.after(auth.dispose);
    return { auth, probes, logouts, redirects, state: () => state };
  }

  await t.test('only a confirmed explicit logout inhibits the initiating tab’s automatic login after reload', async (t) => {
    let marked = false;
    const logoutPreference = { isSet: () => marked, set: (value) => { marked = value; } };
    const first = harness(t, undefined, logoutPreference);
    let probe = first.auth.refresh();
    first.probes[0].resolve(account('A')); await probe;
    const denied = first.auth.logout();
    await Promise.resolve();
    first.logouts[0].resolve(Response.json({}, { status: 503 }));
    await assert.rejects(denied, /503/);
    assert.equal(marked, false);

    const exited = first.auth.logout();
    await Promise.resolve();
    first.logouts[1].resolve(Response.json({ ok: true, logout_url: null }));
    await exited;
    first.auth.dispose();

    const reload = harness(t, undefined, logoutPreference);
    probe = reload.auth.refresh();
    reload.probes[0].resolve(anonymous()); await probe;
    assert.equal(reload.state().authenticated, false);
    assert.equal(reload.state().autoLoginSuppressed, true, 'explicit logout must not restart transparent OIDC on reload');

    const otherTab = harness(t);
    probe = otherTab.auth.refresh();
    otherTab.probes[0].resolve(anonymous()); await probe;
    assert.equal(otherTab.state().autoLoginSuppressed, false, 'an ordinary first visit still allows transparent login');

    reload.auth.login();
    assert.deepEqual(reload.redirects, ['/api/auth/login']);
    assert.equal(marked, false, 'explicitly choosing login clears this tab’s stored preference');

    // A legitimate current server session also clears a prior tab-local hint.
    logoutPreference.set(true);
    probe = reload.auth.refresh();
    reload.probes[1].resolve(account('B')); await probe;
    assert.equal(reload.state().user.id, 'B');
    assert.equal(reload.state().autoLoginSuppressed, false);
    assert.equal(marked, false);
  });

  await t.test('logout takes priority over a pending JSON body, shows local sign-out, then permits a fresh account', async (t) => {
    const { auth, probes, logouts, redirects, state } = harness(t);
    const start = auth.refresh();
    probes[0].resolve(account('A'));
    await start;
    assert.equal(state().user.id, 'A');

    const read = auth.refresh();
    const oldBody = deferred();
    probes[1].resolve({ ok: true, status: 200, json: () => oldBody.promise });
    await Promise.resolve();
    const signOut = auth.logout();
    assert.equal(auth.logout(), signOut, 'the same user action must not send two POSTs');
    await auth.refresh();
    auth.login();
    assert.equal(probes.length, 2);
    assert.equal(logouts.length, 1);
    assert.deepEqual(redirects, []);
    assert.equal(probes[1].init.signal.aborted, true);

    logouts[0].resolve(Response.json({ ok: true, logout_url: null }));
    await signOut;
    oldBody.resolve({ configured: true, authenticated: true, user: { id: 'A' } });
    await read;
    assert.equal(state().user, null);
    assert.equal(state().loading, false);
    assert.equal(state().autoLoginSuppressed, true);

    const afterLogout = auth.refresh();
    probes[2].resolve(anonymous());
    await afterLogout;
    assert.equal(state().autoLoginSuppressed, true, 'anonymous refresh must not start transparent login after explicit logout');
    const newSession = auth.refresh();
    probes[3].resolve(account('B'));
    await newSession;
    assert.equal(state().user.id, 'B');
    assert.equal(state().autoLoginSuppressed, false);
  });

  await t.test('a stale 401 cannot expire the newest account and a current 403 remains a distinct failure', async (t) => {
    const { auth, probes, state } = harness(t);
    const old = auth.refresh();
    const active = auth.refresh();
    assert.equal(probes[0].init.signal.aborted, true);
    probes[1].resolve(account('B'));
    await active;
    probes[0].resolve(expire());
    await old;
    assert.equal(state().user.id, 'B');
    assert.equal(state().error, null);

    const forbidden = auth.refresh();
    probes[2].resolve(Response.json({}, { status: 403 }));
    await forbidden;
    assert.match(state().error, /HTTP 403/);
    assert.doesNotMatch(state().error, /过期/);

    const recheck = auth.refresh();
    probes[3].resolve(expire());
    await recheck;
    assert.equal(state().user, null);
    assert.match(state().error, /过期/);
  });

  await t.test('expiry and explicit login invalidate in-flight checks without undoing logout priority', async (t) => {
    const { auth, probes, logouts, redirects, state } = harness(t);
    const active = auth.refresh();
    probes[0].resolve(account('A'));
    await active;
    const old = auth.refresh();
    auth.expired();
    assert.equal(probes[1].init.signal.aborted, true);
    probes[1].resolve(account('A'));
    await old;
    assert.equal(state().user, null);
    assert.equal(state().configured, true);
    assert.match(state().error, /过期/);

    const beforeLogin = auth.refresh();
    auth.login();
    assert.deepEqual(redirects, ['/api/auth/login']);
    probes[2].resolve(account('A'));
    await beforeLogin;
    assert.equal(state().user, null);

    const signOut = auth.logout();
    auth.expired();
    assert.equal(state().loading, true, 'expiry during sign-out must not initiate automatic login');
    await Promise.resolve();
    logouts[0].resolve(Response.json({}, { status: 403 }));
    await assert.rejects(signOut, /HTTP 403/);
    assert.equal(state().loading, false);
    assert.match(state().error, /过期/);
  });

  await t.test('the deadline bounds response body reads and prevents later state reappearance', async (t) => {
    const { auth, probes, state } = harness(t, 20);
    const started = auth.refresh();
    const body = deferred();
    probes[0].resolve({ ok: true, status: 200, json: () => body.promise });
    const { signal } = probes[0].init;
    await new Promise((resolve) => signal.addEventListener('abort', resolve, { once: true }));
    assert.equal(state().loading, false);
    assert.match(state().error, /超时/);
    const current = auth.refresh();
    probes[1].resolve(account('B'));
    await current;
    body.resolve({ configured: true, authenticated: true, user: { id: 'A' } });
    await started;
    assert.equal(state().user.id, 'B');
  });

  await t.test('peer revalidation masks existing workspace, then restores only a verified same session', async t => {
    const { auth, probes, state } = harness(t);
    const initial = auth.refresh();
    probes[0].resolve(account('A')); await initial;
    const old = auth.peerChanged();
    assert.equal(state().loading, true);
    assert.equal(state().peerRevalidating, true);
    assert.equal(state().user.id, 'A', 'keep owner mounted behind the mask to preserve draft state');
    const current = auth.peerChanged();
    assert.equal(probes[1].init.signal.aborted, true);
    probes[1].resolve(account('B')); await old;
    assert.equal(state().peerRevalidating, true);
    assert.equal(state().user.id, 'A', 'late new identity cannot open a workspace');
    probes[2].resolve(account('A')); await current;
    assert.equal(state().peerRevalidating, false);
    assert.equal(state().user.id, 'A');
    const failed = auth.peerChanged();
    probes[3].resolve(Response.json({}, {status: 503})); await failed;
    assert.equal(state().user, null);
    assert.equal(state().authenticated, false, 'inconclusive identity may never reveal a prior account');
  });

  await t.test('several peer signals during logout coalesce; latest server reply wins', async (t) => {
    const { auth, probes, logouts, state } = harness(t);
    const initial = auth.refresh();
    probes[0].resolve(account('A')); await initial;
    const signOut = auth.logout();
    auth.peerChanged(); auth.peerChanged();
    await Promise.resolve();
    assert.equal(probes.length, 1);
    logouts[0].resolve(Response.json({ ok: true, logout_url: null }));
    await signOut;
    assert.equal(probes.length, 2);
    assert.equal(state().user, null);
    const newest = auth.peerChanged();
    assert.equal(probes[1].init.signal.aborted, true);
    probes[2].resolve(account('B')); await newest;
    probes[1].resolve(anonymous()); await new Promise(resolve => setImmediate(resolve));
    assert.equal(state().user.id, 'B');
    const failed = auth.peerChanged();
    assert.equal(state().peerRevalidating, true);
    assert.equal(state().user.id, 'B', 'the last verified owner remains mounted only while masked');
    probes[3].resolve(Response.json({}, {status: 503})); await failed;
    assert.equal(state().user, null, 'inconclusive validation disposes the old owner');
    assert.equal(state().autoLoginSuppressed, false, 'a hint cannot prove sign-out');
    assert.match(state().error, /503/);
  });

  await t.test('an old unmounted lifecycle cannot publish state or redirect a new page lifecycle', async (t) => {
    const { auth, probes, logouts, redirects, state } = harness(t);
    const check = auth.refresh();
    const signOut = auth.logout();
    await Promise.resolve();
    auth.dispose();
    probes[0].resolve(account('A'));
    logouts[0].resolve(Response.json({ ok: true, logout_url: '/mock-idp/end-session' }));
    const lastState = state();
    await Promise.all([check, signOut]);
    assert.equal(probes[0].init.signal.aborted, true);
    assert.equal(state(), lastState);
    assert.deepEqual(redirects, []);
  });
});
