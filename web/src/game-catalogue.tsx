import React, { useEffect, useId, useRef, useState } from 'react';

import { GameDetail, stampLabel } from './esde-game-detail';
type View = 'all' | 'recent' | 'favorites';
type Game = { id: string; title: string; system: string; playcount: number; play_count: number|null; lastplayed: string; favorite:boolean; has_image: boolean; image_revision?: string };
type Page = { source: string; state: string; page: number; pages: number; matched: number; systems: string[]; more_systems: boolean; games: Game[] };
const field = 'rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100';
const button = 'focus-ring rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 disabled:opacity-40';

function validPage(x: Page): boolean {
  return !!x && /^[0-9a-f]{64}$/.test(x.source) && ['healthy','empty','partial','unavailable'].includes(x.state)
    && Number.isInteger(x.page) && Number.isInteger(x.pages) && x.page >= 1 && x.page <= x.pages
    && Number.isInteger(x.matched) && x.matched >= 0 && typeof x.more_systems === 'boolean'
    && Array.isArray(x.systems) && x.systems.length <= 256 && x.systems.every(s => typeof s === 'string')
    && Array.isArray(x.games) && x.games.length <= 24 && x.games.every(g => g && /^[0-9a-f]{32}$/.test(g.id)
      && typeof g.title === 'string' && typeof g.system === 'string' && typeof g.has_image === 'boolean'
      && (g.image_revision==null || /^[0-9a-f]{20}$/.test(g.image_revision))
      && typeof g.favorite === 'boolean' && typeof g.lastplayed === 'string' && (g.play_count === null || Number.isSafeInteger(g.play_count))
      && Number.isInteger(g.playcount) && g.playcount >= 0);
}

function Catalogue({ id, owner, name, close }: { id: string; owner: string | null; name: string; close: () => void }) {
  const modal = useRef<HTMLDialogElement>(null);
  const heading = useId(), systemsList = useId();
  const [draft, setDraft] = useState(''), [system, setSystem] = useState('');
  const [query, setQuery] = useState({ q: '', system: '', view: 'all' as View, page: 1, attempt: 0 });
  const [detail, setDetail] = useState<{id:string; source:string}|null>(null);
  const [answer, setAnswer] = useState<{ key: typeof query; page?: Page; error?: string } | null>(null);
  const content = answer?.key === query ? answer : null;
  const page = content?.page;
  useEffect(() => {
    const node = modal.current;
    node?.showModal();
    return () => { if (node?.open) node.close(); };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ q: query.q, system: query.system, view: query.view, page: String(query.page) });
    (async () => {
      try {
        const resp = await fetch('/api/services/' + encodeURIComponent(id) + '/games?' + params, {
          credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
          headers: owner ? { 'X-NAS-User-ID': owner } : {},
        });
        if (resp.status === 401) throw Error('登录已失效，请重新登录。');
        if (resp.status === 404 || resp.status === 409) throw Error('此游戏库已变更或无权访问。');
        if (!resp.ok) throw Error('暂时无法读取游戏库。');
        const value = await resp.json();
        if (!validPage(value)) throw Error('游戏库响应无效。');
        if (!controller.signal.aborted) setAnswer({ key: query, page: value });
      } catch (e) {
        if (!controller.signal.aborted) setAnswer({ key: query, error: e instanceof Error ? e.message : '加载失败。' });
      }
    })();
    return () => controller.abort();
  }, [id, owner, query]);

  return <dialog ref={modal} onCancel={e => { e.preventDefault(); close(); }} aria-labelledby={heading}
    className="m-auto w-[min(56rem,94vw)] max-h-[90vh] overflow-auto rounded-2xl border border-slate-700 bg-slate-950 p-5 text-slate-100 backdrop:bg-black/70">
    <header className="flex items-start justify-between gap-4">
      <div><h2 id={heading} className="text-lg font-bold">完整游戏库</h2><p className="text-xs text-slate-400">{name}</p></div>
      <button type="button" className={button} onClick={close}>关闭</button>
    </header>
    {detail ? <GameDetail key={id+':'+owner+':'+detail.id} service={id} owner={owner} game={detail.id} source={detail.source}
      back={()=>{setDetail(null);setQuery(q=>({...q,attempt:q.attempt+1}));}} /> : <>
    <div role="group" aria-label="浏览范围" className="mt-4 flex flex-wrap gap-2">
      {([['all','全部游戏'],['recent','最近游玩'],['favorites','我的收藏']] as const).map(([view,label])=>
        <button key={view} type="button" className={button} aria-pressed={query.view===view} onClick={()=>setQuery({...query,view,page:1})}>{label}</button>)}
    </div>
    {query.view === 'recent' && <p className="mt-2 text-xs text-slate-400">按库中每款游戏最后一次记录排序，未记录日期的游戏不在此列。</p>}
    <form className="my-4 flex flex-wrap items-end gap-2" onSubmit={e => {
      e.preventDefault(); setQuery({ ...query, q: draft.trim(), system: system.trim(), page: 1, attempt: query.attempt + 1 });
    }}>
      <label className="grid gap-1 text-xs">游戏名称<input autoFocus type="search" maxLength={200} value={draft}
        onChange={e => setDraft(e.target.value)} placeholder="搜索整个游戏库" className={field} /></label>
      <label className="grid gap-1 text-xs">平台<input list={systemsList} maxLength={80} value={system}
        onChange={e => setSystem(e.target.value)} placeholder="全部平台" className={field} /></label>
      <datalist id={systemsList}>{page?.systems.map(s => <option key={s} value={s} />)}</datalist>
      <button className={button} type="submit">查询</button>
      {(query.q || query.system || draft || system) && <button type="button" className={button}
        onClick={() => { setDraft(''); setSystem(''); setQuery({ ...query, q: '', system: '', page: 1, attempt: 0 }); }}>清除筛选</button>}
    </form>
    {page?.more_systems && <p className="text-xs text-slate-400">平台较多，可直接输入完整平台名称。</p>}
    {!content && <p role="status" className="text-sm text-slate-400">正在读取游戏库…</p>}
    {content?.error && <p role="alert">{content.error} <button type="button" className={button}
      onClick={() => setQuery({ ...query, attempt: query.attempt + 1 })}>重试</button></p>}
    {page && <>
      {page.state === 'partial' && <p className="text-xs text-amber-300">部分游戏库数据无法读取，只展示已读取的游戏。</p>}
      {page.state === 'unavailable' ? <p>游戏库暂不可读。</p> : <>
        {!page.games.length && <p>{page.state === 'empty' ? '游戏库是空的。' : query.view === 'favorites' ? '当前筛选下没有个人收藏。' : query.view === 'recent' ? '没有符合条件的最近游玩记录。' : '没有符合条件的游戏。'}</p>}
        <ul className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {page.games.map((g, i) => <li key={g.id + ':' + i} className="rounded-lg bg-slate-900 p-2">
            {g.has_image && <img loading="lazy" alt="" src={'/api/services/' + encodeURIComponent(id) + '/media/' + g.id + (g.image_revision ? '?v='+g.image_revision : '')}
              className="mb-1 aspect-[4/3] w-full rounded object-contain" />}
            <button type="button" aria-label={'查看游戏详情：'+g.title} className="focus-ring break-words text-left text-sm text-accent"
              onClick={()=>setDetail({id:g.id,source:page.source})}>{g.title}{g.favorite ? ' ★' : ''}</button>
            <div className="text-xs text-slate-400">{g.system}{g.play_count !== null ? ' · 游玩 '+g.play_count+' 次' : ''}</div>
            {query.view === 'recent' && <div className="text-xs text-slate-400">{stampLabel(g.lastplayed)}</div>}
          </li>)}
        </ul>
        <nav aria-label="游戏库分页" className="mt-4 flex flex-wrap items-center justify-between gap-2">
          <button type="button" className={button} disabled={page.page <= 1}
            onClick={() => setQuery({ ...query, page: page.page - 1 })}>上一页</button>
          <span role="status" className="text-xs">已匹配 {page.matched} 款 · 第 {page.page} / {page.pages} 页</span>
          <button type="button" className={button} disabled={page.page >= page.pages}
            onClick={() => setQuery({ ...query, page: page.page + 1 })}>下一页</button>
        </nav>
      </>}
    </>}
    </>}
  </dialog>;
}

export function GameCatalogueButton(props: { id: string; name: string; owner: string | null }) {
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" onClick={() => setOpen(true)} aria-haspopup="dialog" aria-expanded={open}
      className="focus-ring mx-5 mb-2 w-fit text-sm text-accent">浏览完整游戏库</button>
    {open && <Catalogue {...props} close={() => setOpen(false)} />}
  </>;
}
