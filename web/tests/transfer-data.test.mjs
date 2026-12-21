import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'vite';

test('transfer summary counts full authorized totals but never mistakes a failed source for an empty queue', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  try {
    const { hasTransferRows, summarizeTransfers } = await server.ssrLoadModule('/src/transfer-data.ts');
    const qbit = { id: 'qbit', adapter_id: 'qbittorrent' };
    const aria = { id: 'aria', adapter_id: 'aria2', data_state: 'credentials_required' };
    const docker = { id: 'docker', adapter_id: 'docker' };
    const rows = { id: qbit.id, name: 'Q', tone: 'info', active_count: 11, download_speed: 2 * 1024 * 1024,
      items: [{ id: 'visible', speed: 1 }] };
    const qEmpty = { ...rows, active_count: 0, download_speed: 0, items: [] };
    const qHistory = { ...qEmpty, items: [{ id: 'done', status: 'complete', speed: 0 }] };
    const aReady = { id: aria.id, name: 'Aria', active_count: 9, download_speed: 1024 * 1024, items: [] };
    assert.equal(summarizeTransfers(undefined, undefined).state, 'pending');
    assert.equal(summarizeTransfers({ clients: [] }, [docker]).state, 'not_configured');
    assert.equal(summarizeTransfers({ clients: [] }, [qbit, aria]).active, null);
    assert.equal(summarizeTransfers({ clients: [] }, [qbit, aria]).state, 'unavailable');
    assert.equal(summarizeTransfers({ clients: [] }, [qbit, aria]).credentialsMissing, true);
    assert.deepEqual(summarizeTransfers({ clients: [qEmpty] }, [qbit]), {
      state: 'empty', active: 0, download: 0, clients: [qEmpty], credentialsMissing: false,
    });
    assert.equal(hasTransferRows([qEmpty]), false);
    assert.equal(hasTransferRows([qHistory]), true);
    assert.deepEqual(summarizeTransfers({ clients: [qEmpty] }, [qbit, aria]), {
      state: 'partial', active: 0, download: 0, clients: [qEmpty], credentialsMissing: true,
    });
    assert.deepEqual(summarizeTransfers({ clients: [rows] }, [qbit, aria]), {
      state: 'partial', active: 11, download: 2, clients: [rows], credentialsMissing: true,
    });
    const extra = { ...rows, id: 'not-visible', active_count: 73 };
    assert.deepEqual(summarizeTransfers({ clients: [rows, aReady, extra] }, [qbit, aria, docker]), {
      state: 'ready', active: 20, download: 3, clients: [rows, aReady], credentialsMissing: false,
    });
    const qManifest = { ...qbit, name: 'qBittorrent', widgets: ['transfer-list'] };
    const aManifest = { ...aria, name: 'Aria2', widgets: ['transfer-list'] };
    const sources = [qManifest, aManifest];
    const sample = { clients: [rows, aReady] };
    const pick = summarizeTransfers(sample, sources, false, 'aria');
    assert.deepEqual(pick.clients, [aReady]);
    assert.equal(pick.active, 9);
    assert.equal(summarizeTransfers({ clients: [qEmpty, aReady] }, sources, false, 'qbit').state, 'empty');
    const unavailable = summarizeTransfers({ clients: [rows] }, sources, false, 'aria');
    assert.equal(unavailable.state, 'unavailable');
    assert.equal(unavailable.credentialsMissing, true);
    const revoked = summarizeTransfers(sample, [qManifest], false, 'aria');
    assert.equal(revoked.state, 'source_unavailable');
    assert.deepEqual(revoked.clients, []);
    assert.equal(revoked.active, null);
    assert.equal(summarizeTransfers(sample, [qManifest, { ...aManifest, widgets: [] }], false, 'aria').state, 'source_unavailable');
    const { widgetServiceCapability, widgetServiceOptions } = await server.ssrLoadModule('/src/business-data.tsx');
    assert.equal(widgetServiceCapability({ kind: 'widget', widget: 'transfer' }), 'transfer-list');
    assert.equal(widgetServiceCapability({ kind: 'widget', widget: 'transfer', dataKey: 'games' }), null);
    assert.deepEqual(widgetServiceOptions(undefined, [...sources, { ...docker, name: 'Docker', widgets: ['transfer-list'] }], 'transfer-list')
      .map(source => source.id), ['qbit', 'aria']);
    const mock = { id: 'demo', items: [{ speed: 2 }] };
    assert.equal(summarizeTransfers({ clients: [mock] }, undefined, true).active, 1);
  } finally { await server.close(); }
});
