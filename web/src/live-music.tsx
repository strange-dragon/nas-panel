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
type Page = {source:string; items:{title:string; artist:string}[]; next_offset:number|null; limited:boolean};
function parsePage(v:any): Page {
  if (v?.state !== 'ready') throw new Error(v?.state === 'credentials_required' ? '请先配置个人凭据。'
    : v?.state === 'invalid_credentials' ? '个人凭据无效。' : '当前来源不支持此列表，或 webMusic 播放页面不在线。');
  if (typeof v.source !== 'string' || !v.source || v.source.length>120 || !Array.isArray(v.items)
      || v.items.length>100 || !v.items.every((x:any) => x && typeof x.title==='string' && x.title.length<=160
      && typeof x.artist==='string' && x.artist.length<=120) || !(v.next_offset===null || Number.isSafeInteger(v.next_offset)
      && v.next_offset>0 && v.next_offset<=10000) || typeof v.limited!=='boolean') throw new Error('列表响应无法识别。');
  return v;
}

function LibraryView({id, owner, initialShelf}: {id:string;owner:string;initialShelf?:Shelf}) {
  const [query, setQuery] = useState<{shelf:Shelf; offset:number; source:string; previous:number[]}|null>(initialShelf ? {shelf:initialShelf,offset:0,source:"",previous:[]} : null);
  const [page,setPage]=useState<Page|null>(null), [error,setError]=useState('');
  useEffect(() => {
    if (!query) return;
    const abort = new AbortController();
    const params = new URLSearchParams({shelf:query.shelf,offset:String(query.offset),source:query.source});
    void fetchJson('/api/services/'+encodeURIComponent(id)+'/music-library?'+params, {
      signal:abort.signal,headers:{'X-NAS-User-ID':owner}
    }).then(parsePage).then(p=>{ if (!abort.signal.aborted) setPage(p); })
      .catch(e=>{ if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '读取失败'); });
    return () => abort.abort();
  },[query,id,owner]);
  const show=(q:typeof query)=>{ setError(''); setPage(null); setQuery(q); };
  return <section aria-label="音乐库" className="space-y-2 border-t border-slate-800 pt-3">
    <div className="flex flex-wrap gap-3">{(Object.keys(shelves) as Shelf[]).map(shelf=>
      <button key={shelf} type="button" aria-pressed={shelf===query?.shelf} className="focus-ring text-xs text-accent"
        onClick={()=>show({shelf,offset:0,source:'',previous:[]})}>{shelves[shelf]}</button>)}</div>
    {query && <><button type="button" className="text-xs text-slate-400" onClick={()=>show(null)}>收起列表</button>
      {error ? <p role="status">{error}</p> : !page ? <p role="status">正在读取…</p> :
      <><p className="text-xs text-slate-400">{shelves[query.shelf]} · {page.source} · {page.items.length} 项{page.limited && '（已达读取上限）'}</p>
      {!page.items.length && <p>没有更多项目</p>}
      <ol className="max-h-60 space-y-1 overflow-y-auto scroll-thin" start={query.offset+1}>{page.items.map((row,i)=>
        <li className="text-sm" key={i}>{row.title}{row.artist && <span className="text-slate-400"> · {row.artist}</span>}</li>)}</ol>
      <nav aria-label="音乐库翻页" className="flex gap-4 text-xs">{query.previous.length>0 && <button type="button" onClick={()=>
        show({...query,source:page.source,offset:query.previous[query.previous.length-1],previous:query.previous.slice(0,-1)})}>上一页</button>}
      {page.next_offset !== null && <button type="button" onClick={()=>
        show({...query,source:page.source,offset:page.next_offset!,previous:[...query.previous,query.offset]})}>下一页</button>}</nav></>}</>}
  </section>;
}
export function MusicLibraryBrowser({id,revision,state,initialShelf}: {id:string; revision?:number;state:string;initialShelf?:Shelf}) {
  const owner=useContext(LiveOwnerContext);
  if (!owner || !id || !['ready','healthy'].includes(state)) return null;
  return <LibraryView key={JSON.stringify([owner,id,revision])} id={id} owner={owner} initialShelf={initialShelf}/>;
}
