import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const admin = { id: 'a'.repeat(64), role: 'admin' };
const row = {
  id: '9007199254740993', action: 'service.update', actor_id: 'a'.repeat(64),
  service_id: 'b'.repeat(32), created_at: 123,
};
const reply = (events, next_before = null) => ({ events, count: events.length, next_before });
const json = (value, status = 200) => new Response(JSON.stringify(value), { status });

async function withVite(run) {
  const server = await createServer({ server: { middlewareMode: true }, appType: 'custom', optimizeDeps: { noDiscovery: true } });
  const originalFetch = globalThis.fetch;
  try { await run(path => server.ssrLoadModule(path)); }
  finally { globalThis.fetch = originalFetch; await server.close(); }
}

test('only the administrator sees the collapsed audit section in Settings', () => withVite(async load => {
  const { SettingsPage } = await load('/src/settings.tsx');
  globalThis.fetch = () => { throw new Error('collapsed section must not fetch'); };
  const props = { sync: { phase: 'ready' }, user: { ...admin, name: 'Synthetic admin' } };
  const adminMarkup = renderToStaticMarkup(React.createElement(SettingsPage, props));
  assert.match(adminMarkup, /系统设置/);
  assert.match(adminMarkup, /aria-expanded="false"[^>]*>查看服务审计/);
  assert.doesNotMatch(adminMarkup, /服务审计事件/);
  const memberMarkup = renderToStaticMarkup(React.createElement(SettingsPage, {
    ...props, user: { ...props.user, role: 'member' },
  }));
  assert.match(memberMarkup, /系统设置/);
  assert.doesNotMatch(memberMarkup, /服务审计/);
}));

test('audit API uses an owner-bound GET and never retains unknown details', () => withVite(async load => {
  const { loadAuditPage, auditActionLabel } = await load('/src/admin-audit-api.ts');
  const controller = new AbortController();
  const before = '9007199254740994';
  let calls = 0;
  globalThis.fetch = async (url, options) => {
    ++calls;
    assert.equal(url, '/api/admin/audit?limit=20&before=' + before);
    assert.equal(options.method, 'GET');
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.signal, controller.signal);
    assert.equal(options.headers['X-NAS-User-ID'], admin.id);
    return json({ ...reply([row, {
      ...row, id: '9007199254740992', action: 'unknown mock secret', actor_id: 'not an id',
      service_id: 'https://not-for-display.test', created_at: 'raw date',
      details_json: 'do not retain',
    }], '9007199254740992'), token: 'do not retain' });
  };
  const page = await loadAuditPage(admin, before, controller.signal);
  assert.deepEqual(page, reply([row, {
    id: '9007199254740992', action: 'unknown', actor_id: null, service_id: null, created_at: null,
  }], '9007199254740992'));
  assert.equal(auditActionLabel[page.events[0].action], '更新服务配置');
  assert.equal(auditActionLabel[page.events[1].action], '其他服务操作');
  await assert.rejects(loadAuditPage({ ...admin, role: 'member' }, null, controller.signal), { reason: 'forbidden' });
  await assert.rejects(loadAuditPage(admin, '9223372036854775808', controller.signal), { reason: 'invalid' });
  assert.equal(calls, 1);
}));

test('audit API rejects malformed pagination and cancelled stale replies without echoing strings', () => withVite(async load => {
  const { loadAuditPage } = await load('/src/admin-audit-api.ts');
  const active = new AbortController();
  for (const value of [
    { ...reply([row]), count: 2 },
    reply([row], '9007199254740992'),
    reply([row, row]),
    reply([{ ...row, id: '9223372036854775808' }]),
    reply(Array.from({ length: 21 }, (_, index) => ({ ...row, id: String(100 - index) }))),
  ]) {
    globalThis.fetch = async () => json(value);
    await assert.rejects(loadAuditPage(admin, null, active.signal), { reason: 'invalid' });
  }
  for (const [status, reason] of [[401, 'auth'], [403, 'forbidden'], [409, 'account'], [503, 'unavailable']]) {
    globalThis.fetch = async () => json({ error: 'raw server error must not surface' }, status);
    await assert.rejects(loadAuditPage(admin, null, active.signal), { reason, message: reason });
  }
  const stale = new AbortController();
  globalThis.fetch = async () => {
    stale.abort();
    return json(reply([row]));
  };
  await assert.rejects(loadAuditPage(admin, null, stale.signal), { name: 'AbortError' });
}));


test('only the first page asks for record bounds and keeps insertion order and privacy', () => withVite(async load => {
  const { loadAuditPage } = await load('/src/admin-audit-api.ts');
  const { AuditRecordSummary } = await load('/src/admin-audit.tsx');
  const controller = new AbortController();
  const record_bounds = { first_written_at: 900, last_written_at: 123 };
  globalThis.fetch = async url => {
    assert.equal(url, '/api/admin/audit?limit=20&include_record_bounds=1');
    return json({ ...reply([row]), record_bounds: { ...record_bounds, private: 'ignored' } });
  };
  const page = await loadAuditPage(admin, null, controller.signal);
  assert.deepEqual(page.record_bounds, record_bounds);
  const html = renderToStaticMarkup(React.createElement(AuditRecordSummary, { bounds: page.record_bounds }));
  assert.match(html, /当前保留的记录（按写入顺序）/);
  assert.match(html, /首条：.*1970-01-01T00:15:00\.000Z.*末条：.*1970-01-01T00:02:03\.000Z/);
  const missing = renderToStaticMarkup(React.createElement(AuditRecordSummary, {
    bounds: { first_written_at: null, last_written_at: 0 },
  }));
  assert.match(missing, /首条：.*时间未记录.*末条：.*1970-01-01T00:00:00\.000Z/);
  assert.doesNotMatch(html, /ignored/);

  for (const ignored of [undefined, { first_written_at: 'private timestamp', last_written_at: 123 },
    { first_written_at: 900, last_written_at: 999 }]) {
    globalThis.fetch = async () => json({ ...reply([row]), record_bounds: ignored });
    assert.deepEqual(await loadAuditPage(admin, null, controller.signal), reply([row]));
  }
  globalThis.fetch = async () => json({ ...reply([row]), record_bounds });
  assert.deepEqual(await loadAuditPage(admin, '9007199254740994', controller.signal), reply([row]));
  globalThis.fetch = async () => json({ ...reply([]), record_bounds: null });
  assert.equal((await loadAuditPage(admin, null, controller.signal)).record_bounds, null);
}));
