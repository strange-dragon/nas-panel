import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('selected business instance is always one of the current authorized instances', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  try {
    const { resolveInstance, businessEmpty } = await server.ssrLoadModule('/src/business-data.tsx');
    const a = {id:'a',name:'A',url:'',state:'ready'};
    const b = {id:'b',name:'B',url:'',state:'credentials_required'};
    assert.equal(resolveInstance([a,b], 'b'), b);
    assert.equal(resolveInstance([a], 'b'), a);
    assert.equal(resolveInstance([], 'b'), null);
    assert.equal(businessEmpty(b, 'empty'), '尚未配置服务凭据');
    assert.equal(businessEmpty(a, 'empty'), 'empty');
  } finally { await server.close(); }
});
