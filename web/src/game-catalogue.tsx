import React, { useEffect, useId, useRef, useState } from 'react';

type Game = { id: string; title: string; system: string; playcount: number; has_image: boolean };
type Page = { state: string; page: number; pages: number; matched: number; systems: string[]; more_systems: boolean; games: Game[] };
const field = 'rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100';
const button = 'focus-ring rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 disabled:opacity-40';

function validPage(x: Page): boolean {
  return !!x && ['healthy','empty','partial','unavailable'].includes(x.state)
    && Number.isInteger(x.page) && Number.isInteger(x.pages) && x.page >= 1 && x.page <= x.pages
    && Number.isInteger(x.matched) && x.matched >= 0 && typeof x.more_systems === 'boolean'
    && Array.isArray(x.systems) && x.systems.length <= 256 && x.systems.every(s => typeof s === 'string')
    && Array.isArray(x.games) && x.games.length <= 24 && x.games.every(g => g && /^[0-9a-f]{32}$/.test(g.id)
      && typeof g.title === 'string' && typeof g.system === 'string' && typeof g.has_image === 'boolean'
      && Number.isInteger(g.playcount) && g.playcount >= 0);
}

function Catalogue({ id, owner, name, close }: { id: string; owner: string | null; name: string; close: () => void }) {
  const modal = useRef<HTMLDialogElement>(null);
  const heading = useId(), systemsList = useId();
  const [draft, setDraft] = useState(''), [system, setSystem] = useState('');
  const [query, setQuery] = useState({ q: '', system: '', page: 1, attempt: 0 });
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
    const params = new URLSearchParams({ q: query.q, system: query.system, page: String(query.page) });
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
    <form className="my-4 flex flex-wrap items-end gap-2" onSubmit={e => {
      e.preventDefault(); setQuery({ q: draft.trim(), system: system.trim(), page: 1, attempt: query.attempt + 1 });
    }}>
      <label className="grid gap-1 text-xs">游戏名称<input autoFocus type="search" maxLength={200} value={draft}
        onChange={e => setDraft(e.target.value)} placeholder="搜索整个游戏库" className={field} /></label>
      <label className="grid gap-1 text-xs">平台<input list={systemsList} maxLength={80} value={system}
        onChange={e => setSystem(e.target.value)} placeholder="全部平台" className={field} /></label>
      <datalist id={systemsList}>{page?.systems.map(s => <option key={s} value={s} />)}</datalist>
      <button className={button} type="submit">查询</button>
      {(query.q || query.system || draft || system) && <button type="button" className={button}
        onClick={() => { setDraft(''); setSystem(''); setQuery({ q: '', system: '', page: 1, attempt: 0 }); }}>清除筛选</button>}
    </form>
    {page?.more_systems && <p className="text-xs text-slate-400">平台较多，可直接输入完整平台名称。</p>}
    {!content && <p role="status" className="text-sm text-slate-400">正在读取游戏库…</p>}
    {content?.error && <p role="alert">{content.error} <button type="button" className={button}
      onClick={() => setQuery({ ...query, attempt: query.attempt + 1 })}>重试</button></p>}
    {page && <>
      {page.state === 'partial' && <p className="text-xs text-amber-300">部分游戏库数据无法读取，只展示已读取的游戏。</p>}
      {page.state === 'unavailable' ? <p>游戏库暂不可读。</p> : <>
        {!page.games.length && <p>{page.state === 'empty' ? '游戏库是空的。' : '没有符合条件的游戏。'}</p>}
        <ul className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {page.games.map((g, i) => <li key={g.id + ':' + i} className="rounded-lg bg-slate-900 p-2">
            {g.has_image && <img loading="lazy" alt="" src={'/api/services/' + encodeURIComponent(id) + '/media/' + g.id}
              className="mb-1 aspect-[4/3] w-full rounded object-contain" />}
            <div className="break-words text-sm">{g.title}</div><div className="text-xs text-slate-400">{g.system} · 游玩 {g.playcount} 次</div>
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
