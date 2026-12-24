import React,{useEffect,useRef,useState} from 'react';
import {NativeLibrary} from './native-library';
import {NativeDeviceStatus} from './native-device';
import {NativeTransport,parseTransport,type TransportIntent} from './native-transport';
import {NativePlugin} from './native-plugin';
import {fetchJson,object} from './service-api';

const states:Record<string,string>={
  not_granted:'尚未授权原生播放控制。可在服务中心为自己的账号选择自选原生权限。',
  not_configured:'未启用。可在服务中心的个人凭据中选择额外的原生 API Token；不影响已有 MCP 控制。',
  not_authorized:'原生 Token 不能使用管理员账号，或该账号无权访问。原有 MCP 控制不受影响。',
  invalid_credentials:'原生 API Token 已失效，请到服务中心重新绑定。',
  unsupported:'当前版本或播放器不支持原生队列控制，请打开 webMusic 操作。',
  no_player:'此原生账号没有活跃的播放设备。',empty:'此账号的播放队列为空。',
  too_large:'队列超过读取上限，请在 webMusic 中操作。',invalid_control:'选曲参数无效，请刷新队列。',
  http_credentials_blocked:'账号级 Token 仅通过 HTTPS 发送。',busy:'播放器正处理其他操作，请稍后刷新队列。',
  target_changed:'队列、播放设备或凭据已变更。请刷新后重新选曲。',
  intent_conflict:'此操作编号已被使用，未重发。请刷新队列。',unchanged:'随机模式已是所选状态。',
  applied:'webMusic 已接受播放操作；这不代表设备已经发出声音。',
  unknown:'未能确认操作结果，不会自动重发。请先刷新队列核对当前状态。',unavailable:'暂时无法读取该账号的队列。'
};
type Row={index:number;title:string};
type Account={account:string;accountId:number;libraryGranted:boolean;pluginGranted:boolean};
function account(x:unknown):Account|null{
  return object(x)&&typeof x.account==='string'&&!!x.account&&x.account.length<=64&&typeof x.accountId==='number'&&Number.isSafeInteger(x.accountId)&&x.accountId>0&&typeof x.libraryGranted==='boolean'?
    {account:x.account,accountId:x.accountId,libraryGranted:x.libraryGranted,pluginGranted:x.pluginGranted===true}:null;
}
type Queue={transport:ReturnType<typeof parseTransport>;currentTitle:string;playing:boolean|null;count:number;page:number;index:number;shuffle:boolean;account:string;accountId:number;rows:Row[];targetKey:string;ticket:string};
function parse(x:unknown):Queue|null{
  if(!object(x)||x.state!=='ready'||!account(x)||typeof x.currentTitle!=='string'||!x.currentTitle||x.currentTitle.length>240||(x.playing!==null&&typeof x.playing!=='boolean')||typeof x.account!=='string'||!x.account||x.account.length>64||
    typeof x.accountId!=='number'||!Number.isSafeInteger(x.accountId)||x.accountId<1||typeof x.ticket!=='string'||
    typeof x.targetKey!=='string'||!/^[a-f0-9]{64}$/.test(x.targetKey)||x.ticket.length>96||!x.ticket||typeof x.shuffle!=='boolean')return null;
  const {count,page,index,rows}=x;
  if(typeof count!=='number'||!Number.isSafeInteger(count)||count<1||count>10000||typeof page!=='number'||
    !Number.isSafeInteger(page)||page<0||page*40>=count||typeof index!=='number'||!Number.isSafeInteger(index)||
    index<0||index>=count||!Array.isArray(rows)||rows.length!==Math.min(40,count-page*40)||
    !rows.every((r,i)=>object(r)&&r.index===page*40+i&&typeof r.title==='string'&&r.title.length<=240))return null;
  return {transport:parseTransport(x.transport),currentTitle:x.currentTitle,playing:x.playing===true?true:x.playing===false?false:null,count,page,index,rows:rows as Row[],account:x.account,accountId:x.accountId,targetKey:x.targetKey,ticket:x.ticket,shuffle:x.shuffle};
}
const status=(x:unknown,fallback:string)=>object(x)&&typeof x.state==='string'&&Object.prototype.hasOwnProperty.call(states,x.state)?x.state:fallback;

export function NativeQueue({id,rev,owner}:{id:string;rev:number;owner:string}){
  const [q,setQ]=useState<Queue|null>(null), [message,setMessage]=useState(''), [busy,setBusy]=useState(false);
  const [principal,setPrincipal]=useState<Account|null>(null),[library,setLibrary]=useState(false),[plugin,setPlugin]=useState(false);
  const [pageInput,setPageInput]=useState('');
  const ref=useRef<AbortController|null>(null), alive=useRef(false);
  useEffect(()=>{alive.current=true;return()=>{alive.current=false;ref.current?.abort();ref.current=null;};},[]);
  const [locked,setLocked]=useState(false);
  const polling=useRef<AbortController|null>(null);
  type Command={action:'playQueueAt'|'setShuffle';index?:number;enabled?:boolean}|TransportIntent;
  async function call(page?:number,intent?:Command,background=false){
    // An opportunistic clock read must never swallow a user's click.
    if((!background||page===undefined)&&ref.current&&ref.current===polling.current){ref.current.abort();ref.current=null;polling.current=null;}
    if(ref.current||(!q&&intent)||(locked&&(intent||background)))return;
    const control=new AbortController();ref.current=control;if(background)polling.current=control;
    if(!background){setBusy(true);setMessage('');}
    let sent=false;
    const clear=()=>{setQ(null);setPrincipal(null);setLibrary(false);setPlugin(false);};
    try{
      const headers={'X-NAS-User-ID':owner,'X-NAS-Service-Revision':String(rev)};
      const base='/api/services/'+encodeURIComponent(id)+'/music-control/native/';
      const chosen=page??q?.page;
      const raw=await fetchJson(base+'queue'+(chosen===undefined?'':'?page='+chosen),{signal:control.signal,headers});
      if(!alive.current||control.signal.aborted)return;
      const value=parse(raw),received=account(raw);
      if(principal&&received&&(principal.accountId!==received.accountId||principal.account!==received.account)){
        clear();setMessage('target_changed');return;
      }
      if(!value){
        if(received&&object(raw)&&['empty','no_player','unsupported','too_large'].includes(String(raw.state))){
          setQ(null);setPrincipal(received);
        }else clear();
        setMessage(status(raw,'unavailable'));return;
      }
      setQ(value);setPrincipal(received);
      if(!intent){if(!background){setLocked(false);setPageInput('');}return;}
      // This read renews only the *same* displayed target. A changed target
      // must be selected again, never silently rebase a mutation onto it.
      if(!q||q.targetKey!==value.targetKey||q.accountId!==value.accountId||q.account!==value.account||
          (['pause','play'].includes(intent.action)&&q.transport?.desiredPlaying!==value.transport?.desiredPlaying)){
        setMessage('target_changed');return;
      }
      const intentId=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
      sent=true;
      const reply=await fetchJson(base+'intent',{signal:control.signal,headers,method:'POST',body:JSON.stringify({...intent,intentId,ticket:value.ticket})});
      if(!alive.current||control.signal.aborted)return;
      const result=object(reply)&&reply.state==='applied'?parse(reply.queue):null;
      if(result&&result.accountId===value.accountId&&result.account===value.account){
        setQ(result);setMessage('applied');
      }else{
        setLocked(true);setMessage(status(reply,'unknown')==='applied'?'unknown':status(reply,'unknown'));
        if(object(reply)&&['invalid_credentials','not_authorized','not_granted','not_configured'].includes(String(reply.state)))clear();
      }
    }catch(e){if(alive.current&&!control.signal.aborted){
      if(e instanceof Error&&['service_changed','service_not_found','unauthorized','forbidden'].includes(e.message))clear();
      if(sent)setLocked(true);
      setMessage(sent?'unknown':'unavailable');
    }}finally{if(polling.current===control)polling.current=null;if(ref.current===control)ref.current=null;if(alive.current&&!control.signal.aborted&&!background)setBusy(false);}
  }
  useEffect(()=>{void call();},[]); // Component keyed by Panel owner, instance and revision.
  const update=useRef(()=>{});update.current=()=>{if(document.visibilityState==='visible'&&q&&!locked)void call(q.page,undefined,true);};
  useEffect(()=>{const timer=window.setInterval(()=>update.current(),15000);return()=>window.clearInterval(timer);},[]);
  return <section aria-label="原生账号队列" className="space-y-2 border-t border-slate-800 pt-3 text-xs">
    <button type="button" className="focus-ring text-accent" disabled={busy} onClick={()=>void call()}>刷新原生账号队列</button>
    {busy&&<p role="status">正在联系 webMusic。</p>}
    {message&&<p role="status">{states[message]}</p>}
    {principal&&<p>原生账号：{principal.account}（#{principal.accountId}）。仅显示和控制此账号。</p>}
    {principal&&<NativeDeviceStatus key={JSON.stringify([owner,id,rev,principal.accountId])} id={id} rev={rev} owner={owner} accountId={principal.accountId}/>}
    {principal?.libraryGranted&&<button type="button" className="focus-ring text-accent" aria-pressed={library}
      onClick={()=>{if(library){setLibrary(false);void call();}else {setLibrary(true);setPlugin(false);setMessage('');}}}>{library?'返回原生播放队列':'打开本地曲库'}</button>}

    {principal?.pluginGranted&&<button type="button" className="focus-ring text-accent" aria-pressed={plugin}
      onClick={()=>{if(plugin){setPlugin(false);void call();}else {setPlugin(true);setLibrary(false);setMessage('');}}}>{plugin?'返回原生播放队列':'打开云音桥在线曲库'}</button>}

    {q&&<fieldset disabled={busy||locked} className="space-y-2">
      <p><strong>{q.playing===true?'正在播放':q.playing===false?'已暂停':'当前曲目'}：{q.currentTitle}</strong></p>
      {q.transport&&<NativeTransport key={q.targetKey} value={q.transport} submit={i=>void call(undefined,i)}/>}
      {!q.transport&&<p className="text-slate-400">播放控制需要服务中心的个人播放授权及兼容播放器。</p>}
      {!library&&!plugin&&<>
      <p>共 {q.count} 首，当前第 {q.index+1} 首。随机播放：{q.shuffle?'开':'关'}。</p>
      <button type="button" className="focus-ring text-accent" onClick={()=>void call(undefined,{action:'setShuffle',enabled:!q.shuffle})}>{q.shuffle?'关闭随机播放':'开启随机播放'}</button>
      <ol start={q.page*40+1} className="max-h-64 overflow-y-auto">{q.rows.map(row=>
        <li key={row.index}><button type="button" className="focus-ring w-full break-words py-1 text-left" aria-current={row.index===q.index?'true':undefined}
          onClick={()=>void call(undefined,{action:'playQueueAt',index:row.index})}>{row.index+1}. {row.title}{row.index===q.index?'（当前）':''}</button></li>)}</ol>
      <nav aria-label="原生队列分页" className="flex flex-wrap items-center gap-3">
        <button type="button" disabled={q.page===0} onClick={()=>void call(q.page-1)}>上一页</button>
        <span>{q.page+1} / {Math.ceil(q.count/40)}</span>
        <button type="button" disabled={(q.page+1)*40>=q.count} onClick={()=>void call(q.page+1)}>下一页</button>
        {q.count>80&&<><label>跳到第 <input aria-label="跳至队列页码" type="number" min={1} max={Math.ceil(q.count/40)}
          className="w-16 rounded bg-slate-900 p-1" value={pageInput} onChange={e=>setPageInput(e.target.value)}/> 页</label>
          <button type="button" disabled={!/^\d{1,3}$/.test(pageInput)||Number(pageInput)<1||Number(pageInput)>Math.ceil(q.count/40)}
            onClick={()=>void call(Number(pageInput)-1)}>跳转</button></>}
      </nav></>}
    </fieldset>}
    {library&&principal?.libraryGranted&&<NativeLibrary id={id} rev={rev} owner={owner} accountId={principal.accountId} onPlayed={()=>void call(undefined,undefined,true)}/>}
    {plugin&&principal?.pluginGranted&&<NativePlugin id={id} rev={rev} owner={owner} accountId={principal.accountId} onPlayed={()=>void call(undefined,undefined,true)}/>}
  </section>;
}
