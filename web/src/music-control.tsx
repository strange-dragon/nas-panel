import React, {useCallback, useContext, useEffect, useRef, useState} from 'react';
import {fetchJson, object} from './service-api';
import {LiveOwnerContext} from './store';
import {NativeQueue} from './native-queue';
import {useMusicSource} from './music-source';

const labels:Record<string,string> = {
  unsupported:'此服务没有提供 v1 播放控制接口；仍可打开原服务操作。',
  no_player:'没有已连接且支持控制的播放页面。请先在 webMusic 打开播放器。',
  credentials_required:'请在服务中心设置你自己的 webMusic 凭据。',
  invalid_credentials:'webMusic 拒绝了你的个人凭据。',
  not_authorized:'webMusic 未授权此次控制。请在你自己的播放器设置中启用 MCP、关闭只读，并主动开启「允许面板控制播放」。',
  http_credentials_blocked:'当前连接不允许传输凭据。',
  busy:'请求过于频繁，请稍后再试。',
  unavailable:'目前不能确认播放器状态。',
  receipt_missing:'未找到此操作的回执；无法确认是否执行。',
  unknown:'无法确认操作结果。不会自动重发，请查看播放器或再查回执。',
  intent_conflict:'请求与已有操作冲突，只能查询原回执。',
  target_changed:'播放设备、曲目或授权已变化，请重新读取控制目标。',
  intent_expired:'操作已过期，未重发。请重新读取控制目标。',
  invalid_control:'播放器拒绝了这项操作。',
  sending:'正在提交，尚未收到播放器回执。',
  pending:'命令已提交，等待播放页面领取。', claimed:'播放页面已领取，等待回执。',
  accepted_by_player:'播放页面已接受指令；这不代表设备已经发出声音。',
  rejected:'这条指令已被拒绝，未执行。', expired_before_claim:'指令已过期，没有播放页面领取。'
};
type Action='play'|'pause'|'seekTo'|'setVolume'|'setRepeat'|'selectPrevious'|'selectNext';
type Target={player:string;actions:Action[];durationMs:number;serverTimeMs:number;ticket:string;sample:number};
type Intent={id:string;time:number};
const pattern=/^[0-9]{13}-[0-9a-f]{32}$/;
const resultStates=new Set(['pending','claimed','accepted_by_player','rejected','expired_before_claim','unknown']);
const terminal=new Set(['accepted_by_player','rejected','expired_before_claim']);
function loadIntent(key:string):Intent|null {
  try { const x=JSON.parse(sessionStorage.getItem(key)||'null'); return x && typeof x.id==='string' && pattern.test(x.id)
    && Number.isFinite(x.time) && Date.now()-x.time>=0 && Date.now()-x.time<86400000 ? x : null; } catch {return null;}
}
function remember(key:string, value:Intent|null){
  try{if(value) sessionStorage.setItem(key,JSON.stringify(value)); else sessionStorage.removeItem(key);}catch{/* Memory guard still applies. */}
}
function parseTarget(x:unknown):Target|null{
  if(!object(x) || x.state!=='ready' || typeof x.player!=='string' || !x.player || x.player.length>64 ||
    !Array.isArray(x.actions) || !x.actions.length || x.actions.length>7 || !x.actions.every(a=>['play','pause','seekTo','setVolume','setRepeat','selectPrevious','selectNext'].includes(a)) ||
    typeof x.durationMs!=='number'||!Number.isInteger(x.durationMs)||x.durationMs<0||x.durationMs>604800000 ||
    typeof x.serverTimeMs!=='number'||!Number.isInteger(x.serverTimeMs)|| x.serverTimeMs<1e12 || x.serverTimeMs>=1e13 ||
    typeof x.ticket!=='string'||!x.ticket||x.ticket.length>600)return null;
  return {player:x.player,actions:x.actions as Action[],durationMs:x.durationMs,serverTimeMs:x.serverTimeMs,ticket:x.ticket,sample:performance.now()};
}
function newId(t:Target):string{
  const bytes=crypto.getRandomValues(new Uint8Array(16));
  return String(Math.floor(t.serverTimeMs+Math.max(0,performance.now()-t.sample)))+'-'+Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
}
function valueState(x:unknown):string {return object(x)&&typeof x.state==='string'&&Object.prototype.hasOwnProperty.call(labels,x.state)?x.state:'unknown';}
function useCommands(id:string,rev:number,owner:string) {
  const key='nas.control.v1:'+JSON.stringify([owner,id,rev]);
  const [intent,setIntent]=useState<Intent|null>(()=>loadIntent(key));
  const [target,setTarget]=useState<Target|null>(null),[status,setStatus]=useState(''),[busy,setBusy]=useState(false);
  const active=useRef(true), locked=useRef(false), pending=useRef(intent), timer=useRef<ReturnType<typeof setTimeout>|undefined>(undefined);
  const transport=useRef<AbortController|null>(null);
  useEffect(()=>{active.current=true;return()=>{active.current=false;transport.current?.abort();clearTimeout(timer.current);};},[]);
  const call=useCallback((path:string,init:RequestInit={})=>{
    const ac=new AbortController();transport.current=ac;
    return fetchJson('/api/services/'+encodeURIComponent(id)+'/music-control/'+path,{...init,signal:ac.signal,
      headers:{'X-NAS-User-ID':owner,'X-NAS-Service-Revision':String(rev)}});
  },[id,owner,rev]);
  const lock=()=>{if(locked.current)return false; locked.current=true;setBusy(true);return true;};
  const unlock=()=>{locked.current=false;if(active.current)setBusy(false);};
  const save=(v:Intent|null)=>{pending.current=v;remember(key,v);setIntent(v);};
  const receive=(v:unknown,i:Intent)=>{
    const receipt=object(v)&&v.state==='receipt'&&v.intentId===i.id&&typeof v.status==='string'&&resultStates.has(v.status);
    const state=receipt ? (v as {status:string}).status : valueState(v);
    setStatus(state);
    // An authoritative pre-dispatch rejection or terminal receipt permits a *new* gesture.
    // Conflicting, missing, or ambiguous receipts remain locked, including after remount.
    if((receipt && terminal.has(state)) || ['invalid_control','target_changed','intent_expired'].includes(state)) save(null);
    return state;
  };
  const poll=async(i:Intent, attempts:number)=>{
    if(!active.current||pending.current?.id!==i.id||!lock())return;
    let s='unknown';
    try{const v=await call('commands/'+i.id);
      if(active.current&&pending.current?.id===i.id)s=receive(v,i);
    }catch{if(active.current)setStatus('unknown');}finally{unlock();}
    if(active.current && attempts>0 && ['pending','claimed'].includes(s))
      timer.current=setTimeout(()=>void poll(i,attempts-1),1600);
  };
  const read=async()=>{
    if(pending.current){clearTimeout(timer.current);return poll(pending.current,0);}
    if(!lock())return;
    setTarget(null);setStatus('');
    try{const x=await call('target');if(active.current){const t=parseTarget(x);setTarget(t);setStatus(t?'':valueState(x));}}
    catch{if(active.current)setStatus('unavailable');}finally{unlock();}
  };
  const send=async(action:Action,value?:number|string)=>{
    if(!target||pending.current||!target.actions.includes(action)||locked.current)return;
    if(performance.now()-target.sample>30000){setTarget(null);setStatus('target_changed');return;}
    if(action==='seekTo' && (typeof value!=='number'||!Number.isInteger(value)||value<0||value>target.durationMs))return;
    if(action==='setVolume' && (typeof value!=='number'||!Number.isInteger(value)||value<0||value>100))return;
    if(action==='setRepeat' && (typeof value!=='string'||!['off','one','all'].includes(value)))return;
    if(!lock())return;
    let i:Intent;
    try{i={id:newId(target),time:Date.now()};}catch{unlock();setStatus('unavailable');return;}
    save(i);setTarget(null);setStatus('sending');let s='unknown';
    try{const x=await call('commands',{method:'POST',body:JSON.stringify({intentId:i.id,ticket:target.ticket,action,
        ...(action==='seekTo'?{positionMs:value}: action==='setVolume'?{volumePercent:value}:action==='setRepeat'?{repeatMode:value}:{})})});
      if(active.current)s=receive(x,i);
    }catch{if(active.current)setStatus('unknown');}finally{unlock();}
    // A missing submit response can conceal a delivered command: only GET, never POST.
    if(active.current && pending.current && ['pending','claimed','unknown'].includes(s))
      timer.current=setTimeout(()=>void poll(i,3),1000);
  };
  const abandon=()=>{if(locked.current)return;clearTimeout(timer.current);save(null);setTarget(null);setStatus('');};
  return {intent,target,status,busy,read,send,abandon};
}
export function MusicControlView({id,rev,owner}:{id:string;rev:number;owner:string}){
  const c=useCommands(id,rev,owner);
  const [sec,setSec]=useState(''),[forget,setForget]=useState(false),[volume,setVolume]=useState(''),[repeat,setRepeat]=useState('');
  const position=sec.trim()!==''&&Number.isFinite(Number(sec))?Math.round(Number(sec)*1000):-1;
  return <section aria-label="个人播放控制" className="space-y-2 border-t border-slate-800 pt-3 text-xs">
    <button type="button" className="focus-ring text-accent" disabled={c.busy} onClick={()=>{setSec('');setForget(false);void c.read();}}>
      {c.intent?'查询操作回执':c.target?'刷新控制目标':'读取播放控制'}</button>
    {c.target&&<div className="space-y-2"><p>控制设备：{c.target.player}。操作针对该设备当前曲目，不是面板所在浏览器。</p>
      <div className="flex flex-wrap items-center gap-3">
        {c.target.actions.includes('play')&&<button type="button" disabled={c.busy} onClick={()=>void c.send('play')}>播放</button>}
        {c.target.actions.includes('pause')&&<button type="button" disabled={c.busy} onClick={()=>void c.send('pause')}>暂停</button>}
        {c.target.actions.includes('selectPrevious')&&<button type="button" disabled={c.busy} onClick={()=>void c.send('selectPrevious')}>上一首</button>}
        {c.target.actions.includes('selectNext')&&<button type="button" disabled={c.busy} onClick={()=>void c.send('selectNext')}>下一首</button>}
        {c.target.actions.includes('seekTo')&&<><label>跳至（秒） <input type="number" step="0.1" min="0" max={c.target.durationMs/1000}
          className="w-20 rounded bg-slate-900 p-1" value={sec} onChange={e=>setSec(e.target.value)}/></label>
          <button type="button" disabled={c.busy||position<0||position>c.target.durationMs} onClick={()=>void c.send('seekTo',position)}>定位</button></>}
        {c.target.actions.includes('setVolume')&&<><label>音量（%） <input type="number" step="1" min="0" max="100" aria-label="设置音量"
          className="w-20 rounded bg-slate-900 p-1" value={volume} onChange={e=>setVolume(e.target.value)}/></label>
          <button type="button" disabled={c.busy||!volume.trim()||!Number.isInteger(Number(volume))||Number(volume)<0||Number(volume)>100} onClick={()=>void c.send('setVolume',Number(volume))}>设置音量</button></>}
        {c.target.actions.includes('setRepeat')&&<><label>循环 <select aria-label="循环模式" value={repeat} onChange={e=>setRepeat(e.target.value)} className="rounded bg-slate-900 p-1">
          <option value="">选择模式</option><option value="off">不循环</option><option value="all">列表循环</option><option value="one">单曲循环</option></select></label>
          <button type="button" disabled={c.busy||!repeat} onClick={()=>void c.send('setRepeat',repeat)}>设置循环</button></>}
      </div></div>}
    {c.status&&<p role="status">{labels[c.status]||labels.unknown}</p>}
    {c.intent&&!c.status&&<p role="status">上次操作的结果尚未确认；可查询回执。</p>}
    {c.intent&&!c.busy&&<div>{forget ? <><p>这不会取消已提交的操作。请先核实播放器状态。</p>
      <button type="button" onClick={()=>{c.abandon();setForget(false);}}>我已核实，结束查询</button></>:
      <button type="button" onClick={()=>setForget(true)}>停止追踪此操作</button>}</div>}
  </section>;
}
export function MusicControlPanel({id,revision,children,library}:{id:string;revision?:number;children?:React.ReactNode;library?:React.ReactNode}){
  const owner=useContext(LiveOwnerContext),source=useMusicSource(id,revision);
  if(!owner||!id||typeof revision!=='number'||!Number.isSafeInteger(revision))return <>{children}{library}</>;
  return <React.Fragment key={JSON.stringify([owner,id,revision])}>
    {source.selectable&&<div role="group" aria-label="播放器账号来源" className="flex flex-wrap gap-2 text-xs">
      <button type="button" className="focus-ring rounded-lg border px-2 py-1" aria-pressed={!source.native} onClick={()=>source.select(false)}>MCP 播放器</button>
      <button type="button" className="focus-ring rounded-lg border px-2 py-1" aria-pressed={source.native&&!source.stale} onClick={()=>source.select(true)}>原生账号播放器</button>
    </div>}
    {source.stale?<p role="status">服务或个人凭据已变化，请重新选择播放器来源。</p>:source.native?<NativeQueue id={id} rev={revision} owner={owner}/>:<>{children}<MusicControlView id={id} rev={revision} owner={owner}/>{library}</>}
  </React.Fragment>;
}
