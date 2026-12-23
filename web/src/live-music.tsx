import React, {useContext, useEffect, useRef, useState} from 'react';
import {fetchJson} from './service-api';
import {LiveOwnerContext} from './store';
import {currentLyric, playbackPosition, type PlaybackTiming} from './music-panel';

function usePosition(timing: PlaybackTiming | undefined, playing: boolean) {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!timing || !playing) return;
    const age = Date.now() - timing.sample_ms;
    if (age < 0 || age >= 8000) return;
    const id = window.setInterval(() => {
      tick(v => v + 1);
      if (Date.now() - timing.sample_ms >= 8000) window.clearInterval(id);
    }, 500);
    return () => window.clearInterval(id);
  }, [timing?.sample_ms, playing]);
  return timing ? playbackPosition(timing, playing, Date.now()) : null;
}
function clock(seconds: number) {
  const s = Math.floor(seconds); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
}
export function TrackProgress({timing,playing}: {timing?:PlaybackTiming; playing:boolean}) {
  const p = usePosition(timing, playing);
  if (!timing || p === null) return null;
  return <div className="space-y-1"><progress aria-label="播放进度" className="block h-1.5 w-full accent-cyan-400" max={timing.duration} value={p}/>
    <div className="flex justify-between text-[11px] text-slate-400"><span>{clock(p)}</span><span>{clock(timing.duration)}</span></div></div>;
}

type Line = { text:string; translation?:string; startMs?:number };
export function LiveLyrics({lines, timing, playing}: {lines:Line[]; timing?:PlaybackTiming; playing:boolean}) {
  const p = usePosition(timing, playing), at = currentLyric(lines,p);
  const [follow,setFollow] = useState(true);
  const viewport = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const vp = viewport.current, item = vp?.querySelector<HTMLElement>('[aria-current="true"]');
    if (!vp || !item || !follow) return;
    const diff = item.getBoundingClientRect().top - vp.getBoundingClientRect().top;
    if (diff < 0 || diff + item.offsetHeight > vp.clientHeight) vp.scrollTop += diff - vp.clientHeight/3;
  },[at, follow, lines]);
  return <div>{timing && lines.some(l => l.startMs !== undefined) && <button type="button" aria-pressed={follow}
    className="focus-ring mb-2 text-xs text-accent" onClick={() => setFollow(!follow)}>{follow ? '关闭歌词跟随' : '跟随当前歌词'}</button>}
    <div ref={viewport} onWheel={() => setFollow(false)} onTouchMove={() => setFollow(false)}
      className="max-h-56 space-y-2 overflow-auto scroll-thin" tabIndex={0} aria-label="歌词">
      {lines.map((line,i) => <div key={i} aria-current={i===at ? 'true' : undefined}
        className={i===at ? 'text-sm font-semibold text-accent' : 'text-xs text-slate-400'}><p>{line.text}</p>
        {line.translation && <p className="text-xs">{line.translation}</p>}</div>)}</div></div>;
}

const shelves = {recent:'最近播放', tracks:'曲库歌曲', albums:'曲库专辑', playlists:'歌单'} as const;
type Shelf = keyof typeof shelves;
type Page = {source:string; items:{title:string; artist:string; detail_ref?:string}[]; next_offset:number|null; limited:boolean};
const DETAIL_PAGE_SIZE=50;
function parsePage(v:any, detail=false): Page {
  if (v?.state !== 'ready') throw new Error(v?.state === 'credentials_required' ? '请先配置个人凭据。'
    : v?.state === 'invalid_credentials' ? '个人凭据无效。' : '当前来源不支持此列表，或 webMusic 播放页面不在线。');
  if (typeof v.source !== 'string' || !v.source || v.source.length>120 || !Array.isArray(v.items)
      || v.items.length>(detail?200:100) || (detail && v.next_offset!==null) || !v.items.every((x:any) => x && typeof x.title==='string' && x.title.length<=160
      && typeof x.artist==='string' && x.artist.length<=120 && (x.detail_ref === undefined ||
        typeof x.detail_ref === 'string' && /^[a-f0-9]{64}$/.test(x.detail_ref))) || !(v.next_offset===null || Number.isSafeInteger(v.next_offset)
      && v.next_offset>0 && v.next_offset<=10000) || typeof v.limited!=='boolean') throw new Error('列表响应无法识别。');
  return v;
}

type Query = {shelf:Shelf; offset:number; source:string; previous:number[]; detail?:{ref:string; title:string}};
function LibraryView({id, owner, revision, initialShelf}: {id:string;owner:string;revision?:number;initialShelf?:Shelf}) {
  const [query, setQuery] = useState<Query|null>(initialShelf ? {shelf:initialShelf,offset:0,source:"",previous:[]} : null);
  const [detailPage,setDetailPage]=useState(0);
  // A response belongs to a specific selection even before React runs effect cleanup.
  const [result,setResult]=useState<{query:Query;page?:Page;error?:string}|null>(null);
  const page = result?.query === query ? result?.page : null;
  const error = result?.query === query ? result?.error : '';
  useEffect(() => {
    if (!query) return;
    const abort = new AbortController();
    const params = new URLSearchParams({shelf:query.shelf,offset:String(query.offset),source:query.source});
    if (query.detail) params.set('detail_ref',query.detail.ref);
    const headers:Record<string,string> = {'X-NAS-User-ID':owner};
    if (Number.isSafeInteger(revision)) headers['X-NAS-Service-Revision'] = String(revision);
    void fetchJson('/api/services/'+encodeURIComponent(id)+'/music-library?'+params, {
      signal:abort.signal,headers
    }).then(v=>parsePage(v,!!query.detail)).then(p=>{
        if (query.source && p.source !== query.source) throw new Error('来源已变更，请重新打开列表。');
        if (!abort.signal.aborted) setResult({query,page:p});
      })
      .catch(e=>{ if (!abort.signal.aborted) setResult({query,error:e instanceof Error ? e.message : '读取失败'}); });
    return () => abort.abort();
  },[query,id,owner,revision]);
  const show=(q:typeof query)=>{ setResult(null); setDetailPage(0); setQuery(q); };
  const detailStart=detailPage*DETAIL_PAGE_SIZE;
  const visibleItems=query?.detail?page?.items.slice(detailStart,detailStart+DETAIL_PAGE_SIZE):page?.items;
  return <section aria-label="音乐库" className="space-y-2 border-t border-slate-800 pt-3">
    <div className="flex flex-wrap gap-3">{(Object.keys(shelves) as Shelf[]).map(shelf=>
      <button key={shelf} type="button" aria-pressed={shelf===query?.shelf} className="focus-ring text-xs text-accent"
        onClick={()=>show({shelf,offset:0,source:'',previous:[]})}>{shelves[shelf]}</button>)}</div>
    {query && <><button type="button" className="text-xs text-slate-400" onClick={()=>show(null)}>收起列表</button>
      {query.detail && <div className="flex items-center gap-3"><button type="button" className="focus-ring text-xs text-accent"
        onClick={()=>show({...query,detail:undefined})}>返回歌单列表</button><h3 className="text-sm">{query.detail.title}</h3></div>}
      {error ? <p role="status">{error}</p> : !page ? <p role="status">正在读取…</p> :
      <><p className="text-xs text-slate-400">{query.detail ? '歌单曲目' : shelves[query.shelf]} · {page.source} · {page.items.length} 项{page.limited && (query.detail ? '（仅显示部分曲目，上游最多返回 200 首）' : '（已达读取上限）')}</p>
      {!page.items.length && <p>{query.detail ? page.limited ? '来源未返回可展示曲目' : '歌单暂无曲目' : '没有更多项目'}</p>}
      <ol key={query.detail?detailPage:query.offset} className="max-h-60 space-y-1 overflow-y-auto scroll-thin" start={query.detail?detailStart+1:query.offset+1}>{visibleItems?.map((row,i)=>
        <li className="text-sm" key={i}>{query.shelf==='playlists' && !query.detail && row.detail_ref && Number.isSafeInteger(revision)
          ? <button type="button" className="focus-ring text-left text-accent" onClick={()=>show({...query,source:page.source,
            detail:{ref:row.detail_ref!,title:row.title}})}>{row.title}</button> : row.title}{row.artist && <span className="text-slate-400"> · {row.artist}</span>}</li>)}</ol>
      <nav aria-label="音乐库翻页" className="flex gap-4 text-xs">{query.detail ? <>{detailPage>0 && <button type="button" onClick={()=>setDetailPage(x=>Math.max(0,x-1))}>上一页</button>}{page.items.length>DETAIL_PAGE_SIZE && <span>{detailPage+1}/{Math.ceil(page.items.length/DETAIL_PAGE_SIZE)}</span>}{detailStart+DETAIL_PAGE_SIZE<page.items.length && <button type="button" onClick={()=>setDetailPage(x=>Math.min(Math.ceil(page.items.length/DETAIL_PAGE_SIZE)-1,x+1))}>下一页</button>}</> : <>{query.previous.length>0 && <button type="button" onClick={()=>
        show({...query,source:page.source,offset:query.previous[query.previous.length-1],previous:query.previous.slice(0,-1)})}>上一页</button>}
      {page.next_offset !== null && <button type="button" onClick={()=>
        show({...query,source:page.source,offset:page.next_offset!,previous:[...query.previous,query.offset]})}>下一页</button>}</>}</nav></>}</>}
  </section>;
}
export function MusicLibraryBrowser({id,revision,state,initialShelf}: {id:string; revision?:number;state:string;initialShelf?:Shelf}) {
  const owner=useContext(LiveOwnerContext);
  if (!owner || !id || !['ready','healthy'].includes(state)) return null;
  return <LibraryView key={JSON.stringify([owner,id,revision])} id={id} owner={owner} revision={revision} initialShelf={initialShelf}/>;
}
