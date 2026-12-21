import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('public summaries keep unavailable data explicit and reject unsafe values', async (t) => {
  const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
  t.after(() => server.close());
  const { summaryHint, summaryPercent, summaryRate, summaryState } = await server.ssrLoadModule('/src/public-summary.ts');

  assert.equal(summaryState(undefined), 'unavailable');
  assert.equal(summaryPercent({ state: 'unavailable', used_percent: 0 }), null);
  assert.equal(summaryRate({ state: 'disabled', down_mb_s: 0 }, 'down_mb_s'), null);
  assert.equal(summaryPercent({ state: 'ready', used_percent: 42 }), 42);
  assert.equal(summaryRate({ state: 'ready', down_mb_s: 4.5 }, 'down_mb_s'), 4.5);
  assert.equal(summaryRate({ state: 'ready', down_mb_s: Number.NaN }, 'down_mb_s'), null);
  assert.equal(summaryHint({ state: 'stale' }, '已用容量'), '采样已过期');
  assert.equal(summaryHint({ state: 'disabled' }, '网络吞吐'), '未启用');
  assert.equal(summaryHint(null, '网络吞吐'), '暂不可用');
});
