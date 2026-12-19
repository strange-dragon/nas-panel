import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('diagnostic guidance reflects the caller role and collection account mode', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { serviceDiagnosticHint: hint } = await server.ssrLoadModule('/src/service-diagnostics.ts');
  assert.match(hint('credentials_required', 'per-user', false), /你的采集账号/);
  assert.match(hint('invalid_credentials', 'shared', true), /重新核对共享采集账号/);
  assert.match(hint('invalid_credentials', 'shared', false), /联系管理员/);
  assert.doesNotMatch(hint('unreachable', 'shared', false), /重新核对|配置的服务端地址/);
  assert.match(hint('unreachable', 'per-user', true), /浏览器能打开 WebUI 不代表 Panel 能连通/);
  assert.match(hint('disabled', 'shared', true), /不代表没有运行中的服务/);
  assert.match(hint('partial', 'shared', false), /列表不完整/);
  for (const state of ['healthy', 'empty', 'unknown', 'https://internal.invalid/path']) {
    assert.equal(hint(state, 'shared', true), null);
  }
});
