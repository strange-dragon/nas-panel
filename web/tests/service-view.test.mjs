import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('service search and category/favorite filters compose without mutating source', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  try {
    const { filterServices } = await server.ssrLoadModule('/src/service-view.ts');
    const services = [{name:'Jellyfin', adapter_id:'jellyfin'}, {name:'Family Music', adapter_id:'music', favorite:true}, {name:'Cinema', adapter_id:'jellyfin', favorite:true}];
    const manifests = new Map([['jellyfin', {category:'media',name:'Jellyfin'}],['music',{category:'music', name:'Music'}]]);
    assert.deepEqual(filterServices(services,manifests,' jellyFIN ','media',true).map(s=>s.name), ['Cinema']);
    assert.deepEqual(filterServices(services,manifests,'影视','',false).map(s=>s.name), ['Cinema','Jellyfin']);
    assert.deepEqual(filterServices(services,manifests,'','music',false).map(s=>s.name), ['Family Music']);
    assert.deepEqual(filterServices(services,manifests,'unknown','',false), []);
    assert.equal(services[0].name,'Jellyfin');
  } finally { await server.close(); }
});
