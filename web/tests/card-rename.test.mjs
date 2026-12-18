import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('card titles trim surrounding whitespace and reject blank or oversized input', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  try {
    const { normalizeCardTitle } = await server.ssrLoadModule('/src/card-rename-dialog.tsx');
    assert.equal(normalizeCardTitle('  本地音乐  '), '本地音乐');
    assert.equal(normalizeCardTitle('\u3000\t\n'), null);
    assert.equal(normalizeCardTitle('字'.repeat(80)), '字'.repeat(80));
    assert.equal(normalizeCardTitle('x'.repeat(81)), null);
  } finally {
    await server.close();
  }
});
