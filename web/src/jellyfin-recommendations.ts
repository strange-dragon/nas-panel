import { useEffect, useState } from 'react';
import { fetchJson, object } from './service-api';

type Row = {id: string; title: string; tag: string; meta: string; desc: string; img: string; rating: number | null};
type Feed = {state: string; items: Row[]};
const messages: Record<string, string> = {
  loading: '正在读取 Jellyfin 推荐…', empty: '当前 Jellyfin 账号暂无电影推荐',
  credentials_required: '尚未配置个人 Jellyfin 凭据', personal_account_required: '共享实例不展示个人推荐', personal_token_required: '需要可识别个人账号的 Jellyfin 用户凭据',
  invalid_credentials: 'Jellyfin 凭据无效', auth_required: '需要当前用户的 Jellyfin 登录凭据',
  http_credentials_blocked: '面板已阻止明文凭据，请使用 HTTPS 服务端地址',
  unavailable: 'Jellyfin 推荐暂不可用',
};
export const recommendationMessage = (state: string) => messages[state] ?? messages.unavailable;
const GUID = /^(?:[a-f\d]{32}|[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})$/i;
export function parseRecommendations(raw: unknown, sid: string): Feed {
  if (!object(raw) || typeof raw.state !== 'string') throw Error();
  if (!['ready','partial','empty'].includes(raw.state)) return {state: raw.state, items: []};
  if (!Array.isArray(raw.items) || raw.items.length > 6 || (raw.state === 'empty') !== (raw.items.length === 0)) throw Error();
  const items = raw.items.map(row => {
    if (!object(row) || typeof row.id !== 'string' || !row.id.startsWith(sid + ':')
        || !GUID.test(row.id.slice(sid.length+1)) || typeof row.title !== 'string' || !row.title.trim()
        || typeof row.desc !== 'string' || typeof row.meta !== 'string'
        || !(row.rating === null || typeof row.rating === 'number' && Number.isFinite(row.rating))) throw Error();
    const img = '/api/services/' + encodeURIComponent(sid) + '/media/' + row.id.slice(sid.length+1);
    return {id:row.id, title:row.title, tag:'Jellyfin 推荐', desc:row.desc, meta:row.meta,
      rating: row.rating as number | null, img: row.img === img ? img : ''};
  });
  return {state:raw.state, items};
}

export function useRecommendations(source: {id?: string; state?: string; recommendation_revision?: number;
  recommendation_scope?: string} | null, owner: string | null) {
  const id = source?.id;
  const allowed = source?.recommendation_scope === 'per-user' && ['partial','ready','healthy'].includes(source?.state ?? '');
  const revision = source?.recommendation_revision;
  const key = owner && id && allowed && Number.isSafeInteger(revision) ? JSON.stringify([owner,id,revision]) : '';
  const [result,setResult] = useState<{key:string; feed:Feed} | null>(null);
  const [attempt,setAttempt] = useState(0);
  useEffect(() => {
    if (!key || !owner || !id) return;
    let ctrl: AbortController | null = null;
    const load = () => {
      ctrl?.abort();
      if (document.hidden) return;
      const request = ctrl = new AbortController();
      setResult(null);
      fetchJson('/api/services/' + encodeURIComponent(id) + '/movie-recommendations',
        {headers:{'X-NAS-User-ID':owner,'X-NAS-Service-Revision':String(revision)}, signal:request.signal})
        .then(v=>parseRecommendations(v,id))
        .then(feed=>{ if (!request.signal.aborted) setResult({key,feed}); })
        .catch(()=>{ if (!request.signal.aborted) setResult({key,feed:{state:'unavailable',items:[]}}); });
    };
    load();
    document.addEventListener('visibilitychange', load);
    return () => {ctrl?.abort(); document.removeEventListener('visibilitychange', load);};
  }, [key,owner,id,revision,attempt]);
  const fallback = source?.recommendation_scope === 'shared' ? 'personal_account_required'
    : allowed ? 'loading' : source?.state ?? 'unavailable';
  const feed = key && result?.key === key ? result.feed : {state:fallback,items:[]};
  return {feed, retry:() => setAttempt(n=>n+1)};
}
