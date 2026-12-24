import React, { useEffect, useRef, useState } from 'react';
import { fetchJson, object } from './service-api';
import { watchVisible } from './visible-transfer-poll';
import { transferStatusLabel } from './transfer-data';

const filters = {all: '全部', active: '活动', paused: '暂停 / 停止', complete: '已完成', error: '错误'};
type Filter = keyof typeof filters;
const importLabels = {
  matched:'已发现入库文件（本次核实至少一个，不代表整项入库）',
  pending_recheck:'已有核对记录，本轮未复核', source_changed:'下载文件已改变，需重新核对',
  rechecking:'先前匹配的位置已变化，需继续检查', not_found_recent:'最近媒体记录暂未匹配',
  media_credentials_required:'请先在服务中心关联个人 Jellyfin 凭据',
  no_match_batch:'本批媒体记录暂未匹配', queued:'此任务本轮未检查',
  unavailable:'入库检查暂不可用', not_checked:'未取得可验证的文件路径'
} as const;
type Progress = {file_start:number;file_count:number;files_total:number;library_start:number;library_count:number};
function progress(value:unknown): value is Progress {
  return object(value) && ['file_start','file_count','files_total','library_start','library_count'].every(k=>Number.isSafeInteger(value[k]) && Number(value[k])>=0);
}
type Row = {name: string; status: string; progress: number; speed: number; size: string;
  import_ref?: string; import_progress?: Progress; import_state?: keyof typeof importLabels};
type Page = {state: string; items: Row[]; next: string | null};
const notices: Record<string, string> = {credentials_required: '需要在服务中心配置下载账号或 RPC 凭据。',
  invalid_credentials: '上游拒绝了当前凭据。', http_credentials_blocked: '当前安全配置不允许通过明文 HTTP 发送凭据。',
  check_unavailable:'该任务或授权可能已变化，或服务暂不可用。请刷新列表后重选。', unavailable: '任务列表暂不可用。'};
function parsePage(value: unknown): Page {
  if (!object(value) || typeof value.state !== 'string') throw Error();
  if (value.state !== 'ready') return {state: value.state, items: [], next: null};
  if (!Array.isArray(value.items) || value.items.length > 20 || !value.items.every(row => object(row)
    && typeof row.name === 'string' && typeof row.status === 'string' && typeof row.size === 'string'
    && (row.import_ref === undefined || typeof row.import_ref === 'string' && /^[0-9a-f]{64}$/.test(row.import_ref))
    && typeof row.progress === 'number' && Number.isFinite(row.progress) && row.progress >= 0 && row.progress <= 100
    && typeof row.speed === 'number' && Number.isFinite(row.speed) && row.speed >= 0
    && (row.import_progress === undefined || progress(row.import_progress))
    && (row.import_state === undefined || typeof row.import_state === 'string'
      && Object.prototype.hasOwnProperty.call(importLabels,row.import_state)))
    || !(value.next === null || typeof value.next === 'string' && /^[qaws]:\d{1,10}$/.test(value.next))) throw Error();
  return {state: 'ready', items: value.items as Row[], next: value.next as string | null};
}
function Result({owner, id, filter, cursor, go}: {owner: string; id: string; filter: Filter; cursor: string;
  go: (cursor: string) => void}) {
  const [page, setPage] = useState<Page | null>(null);
  const [read, setRead] = useState({retry:0, check:''});
  function refresh(check='') {setPage(null); setRead(v=>({retry:v.retry+1,check}));}
  useEffect(() => {
    let target = read.check;
    let targeted = false;
    return watchVisible(document, async signal=>{
      const query = new URLSearchParams({filter, cursor});
      targeted = !!target;
      if (target) query.set('check',target);
      target=''; // one explicit check only; scheduled reads keep rotating fairly
      return parsePage(await fetchJson('/api/services/' + encodeURIComponent(id) + '/transfer-jobs?' + query,
        {headers:{'X-NAS-User-ID':owner},signal}));
    },setPage,()=>setPage({state:targeted?'check_unavailable':'unavailable',items:[],next:null}),()=>setPage(null));
  }, [owner, id, filter, cursor, read]);
  if (!page) return <p role="status">正在读取任务…</p>;
  if (page.state !== 'ready') return <div role="status">{notices[page.state] ?? notices.unavailable}
    <button type="button" className="focus-ring ml-2 text-accent" onClick={() => refresh()}>重试</button></div>;
  return <>
    {page.items.length ? <ul className="my-3 divide-y divide-slate-700" aria-label="下载任务">
      {page.items.map((t, i) => <li key={i} className="flex flex-wrap justify-between gap-x-3 py-2">
        <span className="min-w-0 break-all text-slate-100">{t.name}</span>
        <span>{transferStatusLabel(t.status) || '未知状态'} · {t.progress}% · {t.speed} MB/s · {t.size}
          {t.import_state && <span className="ml-2 text-xs text-slate-400">{importLabels[t.import_state]}</span>}
          {t.import_progress && <small className="ml-2">最近核对：文件 {t.import_progress.file_start+1}–{t.import_progress.file_start+t.import_progress.file_count}/{t.import_progress.files_total}；
            媒体偏移 {t.import_progress.library_start}，读取 {t.import_progress.library_count} 条</small>}
          {t.import_ref && <button type="button" className="focus-ring ml-2 text-accent" aria-label={`检查入库：${t.name}`} onClick={()=>refresh(t.import_ref)}>检查入库</button>}</span>
      </li>)}</ul> : <p role="status">{page.next ? '本段没有匹配项，下一页继续筛选。'
        : cursor ? '后续没有匹配的任务。' : '没有匹配的任务。'}</p>}
    {page.items.some(t=>t.import_ref) && <div className="text-xs text-slate-400"><p>本页可见时每 10 秒自动轮查最多 4 个任务。可单独检查某项；多文件和媒体库分批核对。发现至少一个文件才提示匹配，未发现不代表入库失败。</p><button type="button" className="focus-ring py-1 text-accent" onClick={()=>refresh()}>检查下一批</button></div>}
    {page.next && <button type="button" className="focus-ring mt-3 text-accent" onClick={() => go(page.next!)}>下一页</button>}
  </>;
}
function TransferDialog({owner, source, close}: {owner: string; source: Source; close: () => void}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [filter, setFilter] = useState<Filter>('all');
  const [history, setHistory] = useState(['']);
  const cursor = history[history.length-1];
  useEffect(() => { const d = ref.current; d?.showModal(); return () => { if (d?.open) d.close(); }; }, []);
  return <dialog ref={ref} aria-label={'下载任务 · ' + source.name} onCancel={e => {e.preventDefault(); close();}}
    className="m-auto max-h-[80vh] w-[min(90vw,36rem)] overflow-y-auto rounded-xl border border-slate-700 bg-slate-900 p-5 text-sm text-slate-300 backdrop:bg-black/60"
    onKeyDown={e => e.stopPropagation()}>
    <header className="mb-3 flex items-center justify-between gap-2"><h2 className="font-semibold text-slate-100">{source.name} · 下载任务</h2>
      <button type="button" autoFocus onClick={close} className="focus-ring text-accent">关闭</button></header>
    <p className="mb-3 text-xs">{source.adapter_id === 'aria2' ? 'Aria2 共享实例，仅显示上游保留的记录。' : '仅显示当前授权账号在 qBittorrent 可见的任务。'}
      下载完成不代表媒体已入库。本页可见时自动更新，隐藏或关闭后停止列表刷新。</p>
    <label>状态 <select value={filter} onChange={e => {setFilter(e.target.value as Filter); setHistory(['']);}}
      className="mb-3 rounded bg-slate-800 p-1">{Object.entries(filters).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
    <Result key={JSON.stringify([owner, source.id, filter, cursor])} owner={owner} id={source.id}
      filter={filter} cursor={cursor} go={c => setHistory(h => [...h, c])} />
    {history.length > 1 && <button type="button" className="focus-ring mt-3 block text-accent"
      onClick={() => setHistory(h => h.slice(0,-1))}>上一页</button>}
  </dialog>;
}
type Source = {id: string; name: string; adapter_id: string; widgets?: string[]; data_state?: string};
export function TransferBrowsers({owner, services, pin}: {owner: string | null; services?: Source[]; pin: string}) {
  const [opened, setOpened] = useState<string | null>(null);
  if (!owner) return null;
  const sources = (services ?? []).filter(s => (!pin || pin === s.id) && ['aria2','qbittorrent'].includes(s.adapter_id)
    && s.widgets?.includes('transfer-list'));
  if (!sources.length) return null;
  const chosen = sources.find(s => s.id === opened);
  return <div className="mt-2 flex shrink-0 flex-wrap gap-x-3 gap-y-1">
    {sources.map(s => <button key={s.id} type="button" onClick={() => setOpened(s.id)} aria-haspopup="dialog"
      className="focus-ring rounded py-1 text-xs text-accent">{s.name} · 查看全部任务</button>)}
    {chosen && <TransferDialog key={JSON.stringify([owner, chosen.id, chosen.data_state])}
      source={chosen} owner={owner} close={() => setOpened(null)} />}
  </div>;
}
