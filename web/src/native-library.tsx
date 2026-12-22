import React,{useEffect,useRef,useState} from 'react';
import {fetchJson,object} from './service-api';

const labels:Record<string,string>={
  not_configured:'尚未授权本地曲库。请在服务中心选择「原生队列＋搜索并播放服务器本地曲库」。原有队列授权不会自动扩展。',
  no_player:'此原生账号没有活跃播放器，仅可查看搜索结果。',unsupported:'此版本或播放器不支持该功能。',
  http_credentials_blocked:'账号级 Token 只通过 HTTPS 发送。',invalid_credentials:'请重新绑定有效的普通账号 API Token。',
  not_authorized:'此普通账号授权无效或已撤销。',busy:'播放器或服务正忙，请稍后重新搜索。',
  invalid_request:'搜索词或页码无效。',target_changed:'曲库结果、账号或播放器已变化，请重新搜索再选曲。',
  too_large:'响应或队列超出安全上限，请到 webMusic 操作。',unavailable:'暂时无法确认本地曲库或播放器状态。',
  unsupported_source:'此结果不属于受支持的服务器本地音频，不能在面板点播。',
  ambiguous_track:'发现重复的曲目标识，未点播。请到原播放器核对。',intent_conflict:'操作编号冲突，未重发。',
  unknown:'无法确认是否已提交，不会自动重发。请先核对原生账号队列。'
};
type Row={title:string;artists:string[];album:string;ref?:string};
type Page={account:string;accountId:number;page:number;total:number;more:boolean;limited:boolean;playerState:string;rows:Row[];query:string};
function parse(x:unknown,query:string):Page|null{
  if(!object(x)||x.state!=='ready'||typeof x.account!=='string'||!x.account||x.account.length>128||typeof x.accountId!=='number'||
     !Number.isSafeInteger(x.accountId)||x.accountId<1||typeof x.page!=='number'||!Number.isInteger(x.page)||x.page<0||x.page>=200||
     typeof x.total!=='number'||!Number.isInteger(x.total)||x.total<0||x.total>=2**31||typeof x.more!=='boolean'||typeof x.limited!=='boolean'||
     typeof x.playerState!=='string'||!['ready','no_player','unsupported'].includes(x.playerState)||!Array.isArray(x.rows)||
     x.rows.length!==Math.max(0,Math.min(50,x.total-x.page*50)))return null;
  const ready=x.playerState==='ready';
  if(!x.rows.every(r=>object(r)&&typeof r.title==='string'&&r.title.length<=240&&typeof r.album==='string'&&r.album.length<=240&&
     Array.isArray(r.artists)&&r.artists.length<=8&&r.artists.every(v=>typeof v==='string'&&v.length<=160)&&
     (ready?typeof r.ref==='string'&&/^\d{1,12}:\d{1,2}:[a-f0-9]{64}$/.test(r.ref):r.ref===undefined)))return null;
  return {account:x.account,accountId:x.accountId,page:x.page,total:x.total,more:x.more,limited:x.limited,playerState:x.playerState,rows:x.rows as Row[],query};
}
function message(x:unknown,fallback:string){
  return object(x)&&typeof x.state==='string'&&Object.prototype.hasOwnProperty.call(labels,x.state)?labels[x.state]:labels[fallback];
}
export function NativeLibrary({id,rev,owner}:{id:string;rev:number;owner:string}){
  const [q,setQ]=useState(''),[page,setPage]=useState<Page|null>(null),[msg,setMsg]=useState(''),[busy,setBusy]=useState(false);
  const req=useRef<AbortController|null>(null);
  useEffect(()=>()=>req.current?.abort(),[]);
  async function submit(query:string,n:number,row?:Row){
    if(req.current||!query||query.length>80||(row&&(!row.ref||page?.playerState!=='ready')))return;
    const ac=new AbortController();req.current=ac;setBusy(true);setPage(null);setMsg('');
    try{
      const body:Record<string,unknown>={q:query,page:n};
      if(row){body.ref=row.ref;body.intentId=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');}
      const x=await fetchJson('/api/services/'+encodeURIComponent(id)+'/music-control/native/library/'+(row?'play':'search'),{
        method:'POST',signal:ac.signal,headers:{'X-NAS-User-ID':owner,'X-NAS-Service-Revision':String(rev)},body:JSON.stringify(body)});
      if(ac.signal.aborted)return;
      if(row){
        if(object(x)&&x.state==='applied'&&x.account===page?.account&&x.accountId===page?.accountId&&x.title===row.title&&typeof x.inserted==='boolean'){
          setMsg('webMusic 已为 '+page.account+(x.inserted?' 插入并选中':' 选中队列已有的')+'《'+row.title+'》。这不代表设备已经发出声音。');
        }else setMsg(message(x,'unknown'));
      }else{
        const p=parse(x,query);
        if(p&&p.page===n)setPage(p);else setMsg(message(x,'unavailable'));
      }
    }catch{if(!ac.signal.aborted)setMsg(labels[row?'unknown':'unavailable']);}
    finally{if(!ac.signal.aborted){req.current=null;setBusy(false);}}
  }
  return <details className="space-y-2 border-t border-slate-800 pt-3 text-xs">
    <summary>本地曲库点播（可选）</summary>
    <p>只搜索 webMusic 服务器已索引的本地文件，不搜索插件曲库。点播归属下方原生账号，不是上方 MCP 歌单。</p>
    <form className="flex flex-wrap items-center gap-2" onSubmit={e=>{e.preventDefault();void submit(q.trim(),0);}}>
      <label>歌曲、歌手或专辑 <input maxLength={80} value={q} disabled={busy} className="rounded bg-slate-900 px-2 py-1"
        onChange={e=>{setQ(e.target.value);setPage(null);setMsg('');}}/></label>
      <button type="submit" className="focus-ring text-accent" disabled={busy||!q.trim()}>搜索本地歌曲</button>
    </form>
    {busy&&<p role="status">正在联系 webMusic。</p>}{msg&&<p role="status">{msg}</p>}
    {page&&<>
      <p>原生账号：{page.account}（#{page.accountId}）。共 {page.total} 首。{page.limited?'仅提供前 10,000 条结果，可缩小搜索范围。':''}</p>
      {page.playerState!=='ready'&&<p role="status">{labels[page.playerState]}</p>}
      {!page.rows.length&&<p>未找到本地歌曲。</p>}
      <ul className="max-h-64 overflow-y-auto">{page.rows.map((r,i)=><li key={i} className="py-1">
        {r.ref?<button type="button" className="focus-ring text-left" onClick={()=>void submit(page.query,page.page,r)}>{r.title}</button>:r.title}
        {r.artists.length>0?' · '+r.artists.join('、'):''}{r.album?' · '+r.album:''}
      </li>)}</ul>
      {(page.more||page.page>0)&&<nav aria-label="本地搜索分页" className="flex gap-3"><button type="button" disabled={!page.page}
        onClick={()=>void submit(page.query,page.page-1)}>上一页</button><span>第 {page.page+1} 页</span>
        <button type="button" disabled={!page.more} onClick={()=>void submit(page.query,page.page+1)}>下一页</button></nav>}
    </>}
  </details>;
}
