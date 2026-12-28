import { sourceMessage, type PanelSourceMeta } from './source-status';
import React, { useEffect, useRef, useState } from 'react';
import { dockcgEntry } from './service-view';
import { capacityText, storagePercentOf, volumeStatus, volumeEvidenceTime } from './storage-data';
import { Empty, Icon } from './primitives';
import { fetchJson, object } from './service-api';

type DockerRow = {id: string; name: string; state: string; cpu?: number | null; mem?: number | null; port?: number | null};
const PAGE_SIZE = 20;
export function dockerPage(rows: DockerRow[], search: string, state: string, requested = 1) {
  const q = search.trim().toLowerCase();
  const filtered = rows.filter(r => typeof r?.name === 'string' && (!q || r.name.toLowerCase().includes(q)) &&
      (state === 'all' || (state === 'running' ? r.state === 'running' : r.state !== 'running')));
  const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const page = Math.min(Math.max(requested, 1), pages);
  return {items: filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE), page, pages, total: filtered.length};
}
function Dialog({ title, close, children }: {title: string; close: () => void; children: React.ReactNode}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { const d = ref.current; d?.showModal(); return () => {if (d?.open) d.close()}; }, []);
  return <dialog ref={ref} aria-label={title} onCancel={e => {e.preventDefault(); close()}} onKeyDown={e => e.stopPropagation()}
    className="m-auto max-h-[80vh] w-[min(92vw,44rem)] overflow-y-auto rounded-2xl border border-slate-700 bg-slate-900 p-4 text-sm text-slate-300 backdrop:bg-black/60">
    <header className="mb-4 flex items-center justify-between gap-2">
      <h2 className="font-semibold text-slate-100">{title}</h2>
      <button type="button" autoFocus onClick={close} className="focus-ring rounded px-2 py-1 text-accent">关闭</button>
    </header>{children}
  </dialog>;
}
type StorageRow = Parameters<typeof storagePercentOf>[0] & {id:string;name:string};
export function StorageRows({rows}:{rows:StorageRow[]}) {
  return <ul className="divide-y divide-slate-800">{rows.map(row=><li key={row.id} className="flex flex-wrap justify-between gap-2 py-2">
    <span className="break-all">{row.name}{volumeStatus(row) && <span className="block text-xs text-slate-400">{volumeStatus(row)}</span>}</span>
    <span className="font-mono">{capacityText(row)}{storagePercentOf(row)!=null && ' · '+storagePercentOf(row)+'%'}{volumeEvidenceTime(row) && <span className="block text-xs text-slate-400">{volumeEvidenceTime(row)}</span>}</span></li>)}</ul>;
}
export function StorageListButton({rows,limit}:{rows:StorageRow[];limit:number}) {
  const [open,setOpen]=useState(false);
  if(rows.length<=limit && !rows.some(row=>row.measurement_state)) return <span className="font-mono">{rows.length} 个卷</span>;
  return <><button type="button" aria-haspopup="dialog" onClick={()=>setOpen(true)} className="focus-ring text-accent hover:underline">查看全部 {rows.length} 个卷</button>
    {open && <Dialog title="全部已采集存储卷" close={()=>setOpen(false)}>
      <StorageRows rows={rows}/>
    </Dialog>}</>;
}
export function DockerListButton({rows, partial, editing = false, owner, sourceIds = []}: {rows: DockerRow[]; partial?: boolean; editing?: boolean; owner?: string | null; sourceIds?: string[]}) {
  const [open, setOpen] = useState(false);
  const scope = JSON.stringify([owner,sourceIds]);
  useEffect(() => { if (editing || !rows.length) setOpen(false); }, [editing, rows.length]);
  if (editing || !rows.length) return null;
  return <>
    <button type="button" aria-haspopup="dialog" onClick={() => setOpen(true)} className="focus-ring text-[11px] text-accent hover:underline">查看全部</button>
    {open && (owner && sourceIds.length ? <DockerFullDialog key={scope} owner={owner} sourceIds={sourceIds} close={()=>setOpen(false)}/>
      : <DockerDialog rows={rows} partial={partial} close={() => setOpen(false)} />)}
  </>;
}
function validDockerRow(row: unknown): row is DockerRow {
  return object(row) && typeof row.id==='string' && typeof row.name==='string' && row.name.length>0 && row.name.length<=128 &&
    ['running','stopped'].includes(String(row.state)) && (row.cpu==null || typeof row.cpu==='number' && Number.isFinite(row.cpu)) &&
    (row.mem==null || typeof row.mem==='number' && Number.isFinite(row.mem)) && (row.port==null || typeof row.port==='number' && Number.isInteger(row.port));
}
function DockerFullDialog({owner,sourceIds,close}:{owner:string;sourceIds:string[];close:()=>void}) {
  const [result,setResult]=useState<{rows:DockerRow[];partial:boolean}|null>(null);
  const [retry,setRetry]=useState(0);
  const ids=JSON.parse(JSON.stringify(sourceIds)) as string[];
  const key=JSON.stringify(ids);
  useEffect(()=>{
    const ac=new AbortController();setResult(null);
    // Explicit dialog action only. No live polling, no stale sample fallback on access loss.
    Promise.all(ids.map(async id=>{
      try {
        const data=await fetchJson('/api/services/'+encodeURIComponent(id)+'/docker-containers',{signal:ac.signal,headers:{'X-NAS-User-ID':owner}});
        if(!object(data)||!['healthy','empty','partial'].includes(String(data.state))||!Array.isArray(data.containers)||data.containers.length>200)return {rows:[] as DockerRow[],partial:true};
        const good=data.containers.filter(validDockerRow).filter(row=>row.id.startsWith(id+':'));
        return {rows:good,partial:data.state==='partial'||good.length!==data.containers.length};
      }catch{return {rows:[] as DockerRow[],partial:true};}
    })).then(values=>{if(!ac.signal.aborted)setResult({rows:values.flatMap(v=>v.rows),partial:values.some(v=>v.partial)});});
    return ()=>ac.abort();
  },[owner,key,retry]);
  if(result===null)return <Dialog title="Docker 容器清单" close={close}><p role="status">正在读取完整清单…</p></Dialog>;
  return <DockerDialog rows={result.rows} partial={result.partial} close={close} refresh={()=>setRetry(v=>v+1)}/>;
}
function DockerDialog({rows, partial, close, refresh}: {rows: DockerRow[]; partial?: boolean; close: () => void; refresh?: ()=>void}) {
  const [search, setSearch] = useState('');
  const [state, setState] = useState('all');
  const [pageNumber, setPage] = useState(1);
  const page = dockerPage(rows, search, state, pageNumber);
  return <Dialog title="Docker 容器清单" close={close}>
    <p className="mb-3 text-xs text-slate-400">{partial ? '部分实例数据不可用；' : ''}仅显示当前已授权、采集器已返回的 {rows.length} 个容器，未采集的 CPU/内存不显示为零。不执行容器控制。</p>
    {refresh && <button type="button" className="focus-ring mb-3 text-accent" onClick={refresh}>刷新清单</button>}
    <div className="mb-3 flex flex-wrap gap-2">
      <input type="search" aria-label="搜索容器" placeholder="搜索容器名称" value={search} maxLength={120}
        onChange={e => {setSearch(e.target.value);setPage(1)}} className="focus-ring min-w-0 flex-1 rounded-lg bg-slate-800 px-3 py-2"/>
      <select aria-label="容器状态" value={state} onChange={e => {setState(e.target.value);setPage(1)}} className="focus-ring rounded-lg bg-slate-800 p-2">
        <option value="all">全部</option><option value="running">运行中</option><option value="stopped">非运行</option>
      </select>
    </div>
    <p role="status" className="text-xs text-slate-400">{page.total} 个匹配 · 第 {page.page}/{page.pages} 页</p>
    {page.items.length ? <ul aria-label="已返回容器" className="my-3 divide-y divide-slate-700">
      {page.items.map(row => <li key={row.id} className="flex flex-wrap justify-between gap-2 py-2">
        <span className="min-w-0 break-all text-slate-100">{row.name}</span>
        <span className="text-xs">{row.state === 'running' ? '运行' : row.state || '未知'} · {row.port == null ? '无端口数据' : ':' + row.port} · CPU {row.cpu == null ? '—' : row.cpu + '%'} · RAM {row.mem == null ? '—' : row.mem + ' MB'}</span>
      </li>)}
    </ul> : <p className="my-3 text-slate-400">没有匹配的已返回容器。</p>}
    <div className="flex gap-4"><button type="button" disabled={page.page<=1} onClick={()=>setPage(page.page-1)} className="focus-ring text-accent disabled:opacity-40">上一页</button>
      <button type="button" disabled={page.page>=page.pages} onClick={()=>setPage(page.page+1)} className="focus-ring text-accent disabled:opacity-40">下一页</button></div>
  </Dialog>;
}

type Alert = {id: string; key?: string; title: string; tone?: string};
function advice(alert: Alert) {
  if (alert.key === '存储') return '在 NAS 或原有存储管理工具中检查空间占用；先确认文件与备份，面板不会直接删除文件。';
  if (alert.key === '容器采集') return '检查 Docker 清单采集器、只读快照路径和连接新鲜度；未核实全部容器前不要将空列表当成运行正常。';
  if (alert.key === '容器') return '打开已关联的容器管理工具或服务中心，检查原容器状态、日志与配置；面板不会自动重启容器。';
  if (alert.key === '系统') return '此提示来自面板运行环境的本地软件包索引，不能代表其他 NAS 主机。请在对应系统管理器确认索引和升级计划；面板不会自动升级。';
  return '请根据当前告警核对对应服务。面板不会执行未经确认的修改。';
}
export function AlertDetailsCard({sample, services, updates, sources, editing = false}: {sources?: Partial<Record<'storage'|'updates', PanelSourceMeta>>; sample?: Alert[] | null; services?: any[]; updates?: any; editing?: boolean}) {
  const [opened, setOpened] = useState<string | null>(null);
  useEffect(() => { if (editing || !Array.isArray(sample) || !sample.length || (opened && opened !== '__all__' && !sample.some(a=>a.id===opened))) setOpened(null); }, [editing, sample, opened]);
  if (!Array.isArray(sample)) return <div className="px-4 pb-4"><Empty title="等待告警数据" desc="数据未加载，不能确认是否存在待处理项。" hint={null}/></div>;
  const incomplete = (['storage', 'updates'] as const).map(key => {
    const source = sources?.[key];
    if (source?.state !== 'stale' && source?.state !== 'unavailable') return null;
    return sourceMessage(source, key === 'storage' ? '存储' : '更新检查');
  }).filter(Boolean).join('、');
  if (!sample.length && incomplete) return <div className="nas-alerts flex items-start gap-2 px-4 pb-4 text-[13px] text-slate-300">
    <Icon name="alert" className="h-4 w-4 shrink-0 text-amber-300" />{incomplete}，部分项目尚未核实
  </div>;
  if (!sample.length) return <div className="nas-alerts flex items-center gap-2 px-4 pb-4 text-[13px] text-slate-300"><Icon name="checkCircle" className="h-4 w-4 shrink-0 text-accent" />当前已核实项目没有待处理项</div>;
  const detail = sample.find(a=>a.id===opened);
  const all = opened==='__all__';
  const manager = dockcgEntry(services ?? []);
  return <div className="nas-alerts min-h-0 flex-1 px-4 pb-4">
    {incomplete && <p className="mb-3 text-xs text-amber-300">{incomplete}，部分项目尚未核实</p>}
    <ul className="space-y-3">{sample.slice(0,4).map(a=><li key={a.id} className="flex items-start justify-between gap-2 text-xs">
      <Icon name={a.tone==='warn'?'alert':'activity'} className="h-4 w-4 shrink-0 text-amber-300" />
      <span className="line-clamp-2 min-w-0 flex-1 break-words text-slate-200" title={a.title}>{a.title}</span>
      {!editing && <button type="button" aria-haspopup="dialog" onClick={()=>setOpened(a.id)} className="focus-ring shrink-0 text-accent">处理建议</button>}
    </li>)}</ul>
    {!editing && sample.length>4 && <button type="button" aria-haspopup="dialog" onClick={()=>setOpened('__all__')} className="focus-ring mt-3 text-xs text-accent">查看全部 {sample.length} 项</button>}
    {!editing && (all||detail) && <Dialog title={all?'全部待处理事项':'待处理事项'} close={()=>setOpened(null)}>
      <ul className="space-y-3">{(all?sample:detail?[detail]:[]).map(a=><li key={a.id} className="rounded-xl bg-slate-800/60 p-3">
        <p className="text-slate-100">{a.title}</p><p className="mt-2 text-xs text-slate-400">{advice(a)}</p>
        {(a.key==='容器' || a.key==='容器采集') && <a className="focus-ring mt-2 inline-block text-accent" href={manager?.href || '#services'}
          target={manager?.external ? '_blank' : undefined} rel={manager?.external?'noopener noreferrer':undefined}
          onClick={()=>{if(!manager?.external)setOpened(null)}}>{manager?.label || '打开服务中心'}</a>}
        {a.key==='系统' && Array.isArray(updates?.sample) && <ul className="mt-2 text-xs text-slate-300">
          {updates.sample.slice(0,8).filter((x:any)=>typeof x?.name==='string').map((x:any,i:number)=><li key={i}>{x.name}{x.security===true?' · 安全更新':''}</li>)}
        </ul>}
      </li>)}</ul>
    </Dialog>}
  </div>
}
