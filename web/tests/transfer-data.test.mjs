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
    const qPending = {...qbit, data_state:'pending'}, aPending = {...aria, data_state:'pending'};
    assert.deepEqual(summarizeTransfers({clients:[]},[qPending,aPending]), {state:'pending',clients:[],active:null,download:null,credentialsMissing:false});
    assert.equal(summarizeTransfers({clients:[]},[qPending,aria]).state,'unavailable');
    assert.equal(summarizeTransfers({clients:[]},[qPending,aria]).credentialsMissing,true);
    assert.equal(summarizeTransfers({clients:[rows]},[qbit,aPending]).state,'partial');
    assert.equal(summarizeTransfers({clients:[rows]},[qbit,aPending]).active,11);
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
    const { widgetServiceCapability, widgetServiceOptions, businessEmpty } = await server.ssrLoadModule('/src/business-data.tsx');
    assert.equal(widgetServiceCapability({ kind: 'widget', widget: 'transfer' }), 'transfer-list');
    assert.equal(businessEmpty({state:'pending'},'没有媒体'),'正在采集数据');
    assert.equal(widgetServiceCapability({ kind: 'widget', widget: 'transfer', dataKey: 'games' }), null);
    assert.deepEqual(widgetServiceOptions(undefined, [...sources, { ...docker, name: 'Docker', widgets: ['transfer-list'] }], 'transfer-list')
      .map(source => source.id), ['qbit', 'aria']);
    const mock = { id: 'demo', items: [{ speed: 2 }] };
    assert.equal(summarizeTransfers({ clients: [mock] }, undefined, true).active, 1);
  } finally { await server.close(); }
});


test('transfer status labels cover qBittorrent and Aria2 task states', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { transferStatusLabel } = await server.ssrLoadModule('/src/transfer-data.ts');
  const expected = {
    downloading: '下载中', queued: '排队中', queuedDL: '排队中', paused: '已暂停',
    pausedDL: '已暂停', complete: '已完成', error: '错误', waiting: '等待中',
    active: '进行中', checkingDL: '检查中', missingFiles: '缺少文件',
  };
  for (const [state, label] of Object.entries(expected)) assert.equal(transferStatusLabel(state), label, state);
  assert.equal(transferStatusLabel('not-a-real-state'), '');
});

test('historical rows do not inflate active count or current speed', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { activeTransferCount, summarizeTransfers } = await server.ssrLoadModule('/src/transfer-data.ts');
  const source = [{ id: 'qbit', adapter_id: 'qbittorrent', widgets: ['transfer-list'], data_state: 'healthy' }];
  const client = { id: 'qbit', name: 'qBittorrent', tone: 'info', items: [
    { id: 'done', name: 'done', status: 'complete', progress: 100, speed: 99, size: '1 GB' },
    { id: 'paused', name: 'paused', status: 'pausedDL', progress: 40, speed: 88, size: '1 GB' },
    { id: 'error', name: 'error', status: 'error', progress: 10, speed: 77, size: '1 GB' },
    { id: 'live', name: 'live', status: 'downloading', progress: 50, speed: 2, size: '1 GB' },
  ] };
  assert.equal(activeTransferCount(client), 1);
  const summary = summarizeTransfers({ clients: [client] }, source);
  assert.equal(summary.state, 'ready');
  assert.equal(summary.active, 1);
  assert.equal(summary.download, 2);
});

test('empty active queue keeps completed, paused and error history visible', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { summarizeTransfers, hasTransferRows } = await server.ssrLoadModule('/src/transfer-data.ts');
  const source = [{ id: 'qbit', adapter_id: 'qbittorrent', widgets: ['transfer-list'], data_state: 'healthy' }];
  const result = summarizeTransfers({ clients: [{
    id: 'qbit', name: 'qBittorrent', tone: 'info', active_count: 0, download_speed: 0,
    items: [
      { id: 'done', name: 'done', status: 'complete', progress: 100, speed: 0, size: '1 GB' },
      { id: 'paused', name: 'paused', status: 'pausedDL', progress: 40, speed: 0, size: '1 GB' },
      { id: 'error', name: 'error', status: 'error', progress: 10, speed: 0, size: '1 GB' },
    ],
  }] }, source);
  assert.equal(result.state, 'empty');
  assert.equal(result.active, 0);
  assert.equal(hasTransferRows(result.clients), true);
  assert.deepEqual(result.clients[0].items.map((row) => row.status), ['complete', 'pausedDL', 'error']);
});

test('pending, unavailable, partial and pinned-source states stay distinct', async (t) => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, include: [] }, appType: 'custom' });
  t.after(() => server.close());
  const { summarizeTransfers } = await server.ssrLoadModule('/src/transfer-data.ts');
  const source = [
    { id: 'qbit', adapter_id: 'qbittorrent', widgets: ['transfer-list'], data_state: 'healthy' },
    { id: 'aria', adapter_id: 'aria2', widgets: ['transfer-list'], data_state: 'healthy' },
  ];
  assert.equal(summarizeTransfers(undefined, source).state, 'pending');
  assert.equal(summarizeTransfers({ clients: [] }, []).state, 'not_configured');
  const unavailable = summarizeTransfers({ clients: [] }, [{ ...source[0], data_state: 'credentials_required' }]);
  assert.equal(unavailable.state, 'unavailable');
  assert.equal(unavailable.credentialsMissing, true);
  const partial = summarizeTransfers({ clients: [{
    id: 'qbit', name: 'qBittorrent', tone: 'info', active_count: 1, download_speed: 1, items: [],
  }] }, source);
  assert.equal(partial.state, 'partial');
  assert.equal(partial.active, 1);
  assert.equal(summarizeTransfers({ clients: [] }, source, false, 'missing').state, 'source_unavailable');
});

test('unreconciled Aria2 rows never become aggregate zero or an invented estimate',async t=>{
  const server=await createServer({server:{middlewareMode:true,hmr:false},optimizeDeps:{noDiscovery:true,include:[]},appType:'custom'});
  t.after(()=>server.close());
  const {summarizeTransfers,activeTransferCount}=await server.ssrLoadModule('/src/transfer-data.ts');
  const sources=[{id:'a',adapter_id:'aria2',data_state:'partial'},{id:'q',adapter_id:'qbittorrent'}];
  const a={id:'a',name:'Aria',tone:'info',statistics_state:'partial',active_count:null,download_speed:null,items:[
    {id:'x',name:'completed',status:'complete',progress:100,speed:0,size:'1 GB'},
    {id:'y',name:'active',status:'active',progress:22,speed:5,size:'1 GB'}]};
  assert.equal(activeTransferCount(a),null);
  const alone=summarizeTransfers({clients:[a]},sources.slice(0,1));
  assert.equal(alone.state,'partial');assert.equal(alone.active,null);assert.equal(alone.download,null);
  assert.equal(alone.clients[0].items.length,2);
  const q={id:'q',name:'qBit',tone:'info',active_count:9,download_speed:2*1024*1024,items:[]};
  const mixed=summarizeTransfers({clients:[a,q]},sources);
  assert.equal(mixed.state,'partial');assert.equal(mixed.active,9);assert.equal(mixed.download,2);
});
