import React, { useEffect, useRef, useState } from 'react';
type Detail = { id: string; title: string; system: string; source: string; favorite: boolean; description: string | null;
  developer: string | null; publisher: string | null; genre: string | null; players: string | null; releasedate: string | null;
  rating: number | null; play_count: number | null; lastplayed: string | null; playtime_seconds: number | null };
const maybeInt = (v: unknown) => v === null || Number.isSafeInteger(v) && Number(v)>=0;
function valid(r: unknown, id: string, source: string): r is Detail {
  if (!r || typeof r !== 'object') return false;
  const d = r as Record<string,unknown>;
  return d.id === id && d.source === source && typeof d.favorite === 'boolean' && typeof d.title === 'string' && typeof d.system === 'string'
    && ['description','developer','publisher','genre','players'].every(k => d[k] === null || typeof d[k] === 'string')
    && (d.releasedate === null || typeof d.releasedate === 'string' && /^\d{8}$/.test(d.releasedate))
    && (d.lastplayed === null || typeof d.lastplayed === 'string' && /^\d{8}T\d{6}$/.test(d.lastplayed))
    && (d.rating === null || typeof d.rating === 'number' && d.rating >= 0 && d.rating <= 1)
    && maybeInt(d.play_count) && maybeInt(d.playtime_seconds);
}
export function stampLabel(value: string | null) {
  if (!value) return '未记录';
  const date = value.slice(0,4)+'-'+value.slice(4,6)+'-'+value.slice(6,8);
  return value.length === 8 ? date : date+' '+value.slice(9,11)+':'+value.slice(11,13)+':'+value.slice(13,15);
}
export function durationLabel(seconds: number | null) {
  if (seconds === null) return '未记录';
  const h = Math.floor(seconds/3600), m = Math.floor(seconds/60)%60, s = seconds%60;
  return [h ? h+' 小时' : '', m ? m+' 分钟' : '', s || !seconds ? s+' 秒' : ''].filter(Boolean).join(' ');
}
const btn = 'focus-ring rounded-lg border border-slate-700 px-3 py-2 text-sm disabled:opacity-40';
export function GameDetail({ service, owner, game, source, back }: {service:string; owner:string|null; game:string; source:string; back:()=>void}) {
  const url = '/api/services/'+encodeURIComponent(service)+'/games/'+encodeURIComponent(game);
  const [data,setData] = useState<Detail|null>(null), [error,setError] = useState(''), [busy,setBusy] = useState(false);
  const [attempt,retry] = useState(0); const active = useRef<AbortController|null>(null);
  useEffect(() => {
    const ac = new AbortController(); active.current = ac;
    setError(''); setData(null); setBusy(false);
    (async () => {
      const r = await fetch(url,{credentials:'same-origin',cache:'no-store',signal:ac.signal,
        headers:{...(owner ? {'X-NAS-User-ID':owner}:{}),'X-Game-Source':source}});
      if (!r.ok) throw Error([401,403,404,409].includes(r.status) ? '游戏已变更或无权访问。' : '游戏详情暂不可用。');
      const value = await r.json();
      if (!valid(value,game,source)) throw Error('游戏详情响应无效。');
      if (!ac.signal.aborted) setData(value);
    })().catch(e=>{if (!ac.signal.aborted) setError(e.message || '游戏详情暂不可用。');});
    return () => ac.abort();
  }, [url,owner,source,game,attempt]);
  async function toggle(){
    const ac = active.current; if (!data || !owner || busy || !ac || ac.signal.aborted) return;
    setBusy(true); setError('');
    try {
      const r = await fetch(url+'/favorite',{method:data.favorite?'DELETE':'PUT',credentials:'same-origin',cache:'no-store',
        headers:{'X-NAS-User-ID':owner,'X-Game-Source':source},signal:ac.signal});
      const body = await r.json();
      if (ac.signal.aborted) return;
      if (!r.ok) {
        if (body.error === 'game_favorite_limit') throw Error('该实例已达 1024 个个人收藏上限。');
        if ([401,403,404,409].includes(r.status)) { setData(null); throw Error('登录、权限或游戏库已变更。'); }
        throw Error('收藏未能保存。');
      }
      if (body.id !== game || body.source !== source || body.favorite !== !data.favorite) throw Error('无法确认收藏状态。');
      setData({...data,favorite:body.favorite});
    } catch (e) { if (!ac.signal.aborted) setError(e instanceof Error ? e.message : '收藏未能保存。'); }
    finally { if (!ac.signal.aborted) setBusy(false); }
  }
  return <section className="mt-4 space-y-3" aria-label="游戏详情">
    <button type="button" className={btn} onClick={back}>返回游戏列表</button>
    {error && <p role="alert">{error} {!data && <button type="button" className={btn} onClick={()=>retry(a=>a+1)}>重试</button>}</p>}
    {!error && !data && <p role="status">正在读取游戏详情…</p>}
    {data && <><h3 className="text-lg font-semibold">{data.title}</h3>
      <button type="button" className={btn} aria-pressed={data.favorite} disabled={!owner || busy} onClick={()=>void toggle()}>{data.favorite?'取消我的收藏':'加入我的收藏'}</button>
      <p className="text-xs text-slate-400">收藏仅属于当前面板账号。游玩数据来自此 ES-DE 游戏库，不是个人逐次会话记录。</p>
      {data.description && <p className="break-words text-sm">{data.description}</p>}
      <dl className="grid gap-2 text-sm sm:grid-cols-2">
        {[['平台',data.system],['类型',data.genre],['开发商',data.developer],['发行商',data.publisher],
          ['发行日期',stampLabel(data.releasedate)],['玩家人数',data.players],['评分',data.rating === null ? null : Math.round(data.rating*100)+'/100'],
          ['游玩次数',data.play_count],['最近一次游玩',stampLabel(data.lastplayed)],['累计游玩时间',durationLabel(data.playtime_seconds)]]
          .map(([label,value])=><div key={String(label)}><dt className="text-xs text-slate-400">{label}</dt><dd>{value ?? '未记录'}</dd></div>)}
      </dl></>}
  </section>;
}
