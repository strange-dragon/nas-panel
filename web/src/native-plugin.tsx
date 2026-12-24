import React,{useEffect,useRef,useState} from 'react';
import {fetchJson,object} from './service-api';

const labels:Record<string,string>={
  not_configured:'此功能需要独立的云音桥原生授权。',not_authorized:'此账号未获授权。',
  invalid_credentials:'原生 API Token 无效。',http_credentials_blocked:'原生账号必须通过 HTTPS 访问。',
  unsupported_plugin:'当前插件版本或接口尚未适配。云音桥 0.5.8 可浏览，0.5.9 支持点播；请在 webMusic 核对版本。',
  invalid_provider:'无法确认网易云账号。请到音乐服务核对登录后重新读取。',
  plugin_sign_in:'请先通过下方「打开音乐服务」在 webMusic 登录云音桥。',
  browse_only:'此云音桥版本已验证可浏览，但不支持在面板点播。',
  no_player:'原生账号没有活动播放客户端，仅可浏览。',unsupported:'当前播放客户端不支持权威队列控制。',
  invalid_request:'请求参数无效，请重新读取。',target_changed:'账号、曲目、歌单或播放器已变化，或本次浏览已过期。请重新读取歌单或搜索。',
  too_large:'超过读取上限。单个歌单最多 5,000 条、整理后的内容最多 4 MiB，上游整包也有大小限制；请到 webMusic 查看。',
  ambiguous_track:'曲目标识存在歧义，请在原应用核对。',unknown:'无法确认点播结果，不会自动重发。请刷新原生播放队列。',
  unavailable:'暂时无法读取云音桥或播放器。',busy:'服务繁忙，请稍后重新读取。',
};
const opaque=(v:unknown):v is string=>typeof v==='string'&&/^[a-f0-9]{32}\.[a-f0-9]{64}$/.test(v);
const displayKey=(v:unknown):v is string=>typeof v==='string'&&/^[a-f0-9]{64}$/.test(v);
const string=(v:unknown,n:number):v is string=>typeof v==='string'&&!!v&&v.length<=n;
const uint=(v:unknown,max=10000):v is number=>typeof v==='number'&&Number.isSafeInteger(v)&&v>=0&&v<=max;
type Account={account:string;accountId:number;provider:string;accountKey:string};
type Track={title:string;artists:string[];album:string;unavailable:boolean;liked?:boolean;targetKey?:string;ref?:string};
type Playlist={name:string;count:number|null;mine:boolean;saved:boolean;ref:string;playlistKey:string};
type Cursor={offset:number;nextOffset:number|null};
type ReadTracks=Account&Cursor&{rows:Track[];playerState:string;favoritesUnavailable:boolean};
type Search=ReadTracks&{mode:'search';query:string;skippedLocal:number;limited:boolean};
type Detail=ReadTracks&{mode:'playlist';playlist:string;playlistRef:string;snapshot:string;playlistKey:string;playlistVersion:string;recovered?:boolean;count:number;reportedTotal:number|null;partial:boolean};
type ListPage=Account&Cursor&{mode:'playlists';rows:Playlist[];count:number};
type ReadTracksPage=Search|Detail;
type Page=ReadTracksPage|ListPage;
const readAccount=(x:Record<string,unknown>):Account|null=>string(x.account,64)&&uint(x.accountId,Number.MAX_SAFE_INTEGER)&&x.accountId>0&&string(x.provider,64)&&displayKey(x.accountKey)?
  {account:x.account,accountId:x.accountId,provider:x.provider,accountKey:x.accountKey}:null;
function parse(x:unknown,mode:Page['mode'],query=''):Page|null{
  if(!object(x)||x.state!=='ready')return null;const a=readAccount(x);
  if(!a||!uint(x.offset)||(x.nextOffset!==null&&(!uint(x.nextOffset)||x.nextOffset<=x.offset))||!Array.isArray(x.rows))return null;
  const cursor={offset:x.offset,nextOffset:x.nextOffset as number|null};
  if(mode==='playlists'){
    if(!uint(x.count,1000)||x.rows.length>40||x.rows.length!==Math.max(0,Math.min(40,x.count-x.offset))||
      !x.rows.every(r=>object(r)&&string(r.name,120)&&(r.count===null||uint(r.count,2**31-1))&&typeof r.mine==='boolean'&&typeof r.saved==='boolean'&&opaque(r.ref)&&displayKey(r.playlistKey)))return null;
    return {...a,...cursor,mode,rows:x.rows as Playlist[],count:x.count};
  }
  if(typeof x.playerState!=='string'||!['ready','no_player','unsupported','browse_only','too_large','unavailable'].includes(x.playerState)||
     typeof x.favoritesUnavailable!=='boolean'||x.rows.length>40||!x.rows.every(r=>object(r)&&string(r.title,120)&&
       Array.isArray(r.artists)&&r.artists.length<=8&&r.artists.every(s=>string(s,80))&&typeof r.album==='string'&&r.album.length<=120&&
       typeof r.unavailable==='boolean'&&(r.liked===undefined||typeof r.liked==='boolean')&&
       (r.ref===undefined||(opaque(r.ref)&&typeof r.targetKey==='string'&&/^[0-9a-f]{64}$/.test(r.targetKey)&&!r.unavailable&&x.playerState==='ready'))))return null;
  const tracks={...a,...cursor,rows:x.rows as Track[],playerState:x.playerState,favoritesUnavailable:x.favoritesUnavailable};
  if(mode==='search'){
    if(!uint(x.skippedLocal,30)||x.rows.length>30||x.rows.length+x.skippedLocal>59||typeof x.limited!=='boolean')return null;
    return {...tracks,mode,query,skippedLocal:x.skippedLocal,limited:x.limited};
  }
  if(!string(x.playlist,120)||!opaque(x.snapshot)||!opaque(x.playlistRef)||!displayKey(x.playlistKey)||!displayKey(x.playlistVersion)||!uint(x.count,5000)||
      (x.reportedTotal!==null&&(!uint(x.reportedTotal,2**31-1)||x.reportedTotal<x.count))||
      typeof x.partial!=='boolean'||x.rows.length!==Math.max(0,Math.min(40,x.count-x.offset)))return null;
  return {...tracks,mode,playlist:x.playlist,playlistRef:x.playlistRef,playlistKey:x.playlistKey,playlistVersion:x.playlistVersion,snapshot:x.snapshot,count:x.count,reportedTotal:x.reportedTotal as number|null,partial:x.partial};
}
const message=(x:unknown,fallback:string)=>object(x)&&typeof x.state==='string'&&Object.prototype.hasOwnProperty.call(labels,x.state)?labels[x.state]:labels[fallback];

export function NativePlugin({id,rev,owner,accountId,onPlayed}:{id:string;rev:number;owner:string;accountId:number;onPlayed?:()=>void}){
  const [q,setQ]=useState(''),[page,setPage]=useState<Page|null>(null),[msg,setMsg]=useState(''),[busy,setBusy]=useState(false);
  const [locked,setLocked]=useState(false);
  const request=useRef<AbortController|null>(null);
  useEffect(()=>()=>request.current?.abort(),[]);
  const base='/api/services/'+encodeURIComponent(id)+'/music-control/native/plugin/';
  const headers={'X-NAS-User-ID':owner,'X-NAS-Service-Revision':String(rev)};
  async function load(c:AbortController,mode:Page['mode'],offset:number,query:string,playlistRef:string,snapshot:string|null,
      playlistKey='',expected?:Account){
    const send=(body:unknown)=>fetchJson(base+mode,{method:'POST',signal:c.signal,headers,body:JSON.stringify(body)});
    const body=mode==='search'?{q:query,offset}:mode==='playlists'?{offset}:{ref:playlistRef,offset,snapshot};
    let x=await send(body),recovered=false;
    // A display key can reopen only an exact currently visible playlist.
    // Never retry a write; only recover an expired/retired read snapshot once.
    if(mode==='playlist'&&displayKey(playlistKey)&&object(x)&&x.state==='target_changed'&&!c.signal.aborted){
      x=await send({playlistKey,offset});recovered=true;
    }
    if(c.signal.aborted)throw new Error('aborted');
    const value=parse(x,mode,query);
    if(!value)throw new Error(object(x)&&typeof x.state==='string'&&Object.prototype.hasOwnProperty.call(labels,x.state)?x.state:'unavailable');
    if(value.accountId!==accountId||(expected&&(value.account!==expected.account||value.provider!==expected.provider||value.accountKey!==expected.accountKey)))throw new Error('target_changed');
    if(value.mode==='playlist'){
      if(value.playlistKey!==playlistKey||(!recovered&&value.playlistRef!==playlistRef)||
          (value.offset!==offset&&(!recovered||offset<value.count||value.offset!==Math.max(0,Math.floor((value.count-1)/40)*40))))
        throw new Error('target_changed');
      return {...value,recovered};
    }
    if(value.offset!==offset)throw new Error('target_changed');
    return value;
  }
  function readError(e:unknown){
    const code=e instanceof Error?e.message:'unavailable';
    if(['not_authorized','not_configured','invalid_credentials','target_changed','service_changed','service_not_found','unauthorized','forbidden','plugin_sign_in','unsupported_plugin','invalid_provider'].includes(code))setPage(null);
    return code==='rate_limited'?'浏览过快，请稍后重新读取。播放控制不受此浏览额度影响。':labels[code]||labels.unavailable;
  }
  async function read(mode:Page['mode'],offset=0,query='',playlistRef='',snapshot:string|null=null,playlistKey=''){
    if(request.current)return;
    const c=new AbortController();request.current=c;setMsg('');setBusy(true);
    try{
      const value=await load(c,mode,offset,query,playlistRef,snapshot,playlistKey,mode==='playlist'?page??undefined:undefined);
      if(!c.signal.aborted){
        setPage(value);setLocked(false);
        if(value.mode==='playlist'&&value.recovered){
          const changed=page?.mode==='playlist'&&(page.playlistVersion!==value.playlistVersion||value.offset!==offset);
          setMsg(changed?'歌单内容已变化，已重新读取当前可用页；请重新选曲。':'已重新连接原歌单并恢复浏览位置。');
        }
      }
    }catch(e){if(!c.signal.aborted){setLocked(true);setMsg(readError(e));}}
    finally{if(!c.signal.aborted){request.current=null;setBusy(false);}}
  }
  async function play(row:Track){
    if(request.current||locked||!row.ref||!row.targetKey||!page||page.mode==='playlists')return;
    const current=page,slot=page.rows.indexOf(row);const c=new AbortController();
    request.current=c;setMsg('');setBusy(true);let sent=false;
    const refresh=async(basis:ReadTracksPage=current)=>{
      const value=await load(c,basis.mode,basis.offset,basis.mode==='search'?basis.query:'',
        basis.mode==='playlist'?basis.playlistRef:'',basis.mode==='playlist'?basis.snapshot:null,
        basis.mode==='playlist'?basis.playlistKey:'',current);
      if(value.mode==='playlists'||current.account!==value.account||current.provider!==value.provider)throw new Error('target_changed');
      return value;
    };
    const reconcile=async(basis:ReadTracksPage)=>{
      // If a POST could have been sent, a best-effort, read-only reconciliation
      // can detect provider revocation without ever replaying the command.
      // Even when it succeeds the user must explicitly refresh before writing.
      try{const next=await refresh(basis);if(!c.signal.aborted)setPage(next);}
      catch(e){if(!c.signal.aborted)readError(e);}
    };
    let displayed=current;
    try{
      const fresh=await refresh();
      if(c.signal.aborted)return;
      const chosen=fresh.rows[slot];
      displayed=fresh;setPage(fresh);
      if(fresh.offset!==current.offset||!chosen?.ref||chosen.targetKey!==row.targetKey||
          (current.mode==='playlist'&&(fresh.mode!=='playlist'||current.playlistVersion!==fresh.playlistVersion))){
        setMsg(current.mode==='playlist'?'歌单内容、账号或播放器已变化，已更新页面，请重新选曲。':labels.target_changed);return;
      }
      const intentId=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
      sent=true;
      const x=await fetchJson(base+'play',{method:'POST',signal:c.signal,headers,body:JSON.stringify({ref:chosen.ref,intentId})});
      if(c.signal.aborted)return;
      if(object(x)&&x.state==='applied'&&x.accountId===accountId&&x.account===current.account&&x.provider===current.provider&&x.accountKey===current.accountKey&&x.title===row.title&&typeof x.inserted==='boolean'){
        onPlayed?.();
        const applied='webMusic 已更新《'+row.title+'》的队列。插件按当前登录会话解析音源，这不代表已发出声音。';
        try{const next=await refresh(fresh);if(!c.signal.aborted){setPage(next);setMsg(applied);}}
        catch(e){if(!c.signal.aborted){setLocked(true);setMsg(applied+' '+readError(e));}}
      }else{
        setLocked(true);
        const code=object(x)&&typeof x.state==='string'?x.state:'unknown';
        if(['not_authorized','not_configured','invalid_credentials','plugin_sign_in','unsupported_plugin','invalid_provider'].includes(code))setPage(null);
        else if(code==='unknown'||code==='applied')await reconcile(fresh);
        if(!c.signal.aborted)setMsg(message(x,'unknown'));
      }
    }catch(e){if(!c.signal.aborted){
      setLocked(true);const why=readError(e);
      const code=e instanceof Error?e.message:'';
      if(sent&&!['rate_limited','unauthorized','service_not_found','service_changed','forbidden'].includes(code))await reconcile(displayed);
      if(!c.signal.aborted)setMsg(sent?(code==='rate_limited'?'播放操作过快，本次未发送。请稍后再试。':labels.unknown):why);
    }}
    finally{if(!c.signal.aborted){request.current=null;setBusy(false);}}
  }
  const move=(offset:number)=>{
    if(!page)return;
    if(page.mode==='search')void read('search',offset,page.query);
    else if(page.mode==='playlists')void read('playlists',offset);
    else void read('playlist',offset,'',page.playlistRef,page.snapshot,page.playlistKey);
  };
  return <section aria-label="云音桥在线曲库" className="space-y-2 border-t border-slate-800 pt-3 text-xs">
    <h3 className="font-semibold">云音桥在线曲库 · 网易云</h3>
    <p>只展示当前原生账号的已登录云音桥在线结果。网易云红心只读；修改收藏或插件账号请使用下方「打开音乐服务」。</p>
    <form className="flex flex-wrap gap-2" onSubmit={e=>{e.preventDefault();if(q.trim())void read('search',0,q.trim());}}>
      <label>在线搜索 <input aria-label="在线搜索" maxLength={80} value={q} disabled={busy} onChange={e=>{setQ(e.target.value);setPage(null);setMsg('');}}
        className="rounded bg-slate-900 px-2 py-1"/></label><button type="submit" disabled={busy||!q.trim()} className="focus-ring text-accent">搜索在线歌曲</button>
    </form>
    <button type="button" disabled={busy} onClick={()=>void read('playlists')} className="focus-ring text-accent">读取网易云歌单</button>
    {busy&&<p role="status">正在联系云音桥。</p>}{msg&&<p role="status">{msg}</p>}
    {page&&<>
      <button type="button" disabled={busy} onClick={()=>move(page.offset)}>刷新当前页</button>
      <p>原生账号：{page.account}（#{page.accountId}） · 网易云：{page.provider}</p>
      {page.mode==='playlists'?<>
        <p>共 {page.count} 个歌单。</p>
        {page.rows.length===0&&<p>未读取到歌单。</p>}
        <ul className="max-h-64 overflow-y-auto">{page.rows.map(r=><li key={r.playlistKey} className="py-1">
          <button type="button" disabled={busy} className="focus-ring text-accent" onClick={()=>void read('playlist',0,'',r.ref,null,r.playlistKey)}>{r.name}</button>
          {' · '}{r.mine?'自有':r.saved?'已收藏':'其他'}{r.count!==null?' · '+r.count+' 首':''}
        </li>)}</ul>
      </>:<>
        {page.mode==='playlist'&&<p>{page.playlist} · 本次歌单快照实际返回 {page.count} 首。{page.partial?(page.reportedTotal===null?'上游总数未知。':'上游报告 '+page.reportedTotal+' 首，缺失曲目未补造。'):''}</p>}
        {page.mode==='search'&&page.skippedLocal>0&&<p>本页已跳过 {page.skippedLocal} 条本地文件结果。</p>}
        {page.mode==='search'&&page.limited&&<p>已达到搜索安全上限，请缩小搜索范围。</p>}
        {page.playerState!=='ready'&&<p role="status">{labels[page.playerState]||labels.unavailable}</p>}
        {page.favoritesUnavailable&&<p role="status">未能核对网易云红心状态，仍可浏览。</p>}
        {page.rows.length===0&&<p>本页没有在线曲目。</p>}
        <ol start={page.offset+1} className="max-h-64 overflow-y-auto">{page.rows.map((r,i)=><li key={i} className="break-words py-1">
          {r.ref&&!locked?<button disabled={busy} type="button" className="focus-ring text-accent text-left" onClick={()=>void play(r)}>{r.title}</button>:r.title}
          {r.unavailable?'（不可播放）':''}{r.artists.length?' · '+r.artists.join('、'):''}{r.album?' · '+r.album:''}
          {r.liked!==undefined&&<span aria-label={r.liked?'网易云已收藏':'网易云未收藏'} className="ml-2 text-slate-400">{r.liked?'♥ 已收藏':'♡ 未收藏'}</span>}
        </li>)}</ol>
      </>}
      {(page.offset>0||page.nextOffset!==null)&&<nav aria-label="云音桥分页" className="flex items-center gap-3">
        <button type="button" disabled={busy||page.offset===0} onClick={()=>move(page.mode==='search'?0:Math.max(0,page.offset-40))}>{page.mode==='search'?'返回首页':'上一页'}</button>
        <span>位置 {page.offset+1}</span>
        <button type="button" disabled={busy||page.nextOffset===null} onClick={()=>move(page.nextOffset!)}>下一页</button>
      </nav>}
      {page.mode==='playlist'&&<button type="button" onClick={()=>void read('playlists')} className="focus-ring text-accent">返回歌单列表</button>}
    </>}
  </section>;
}
