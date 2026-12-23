import {configRevision} from './service-api';
import React,{useEffect,useId,useRef,useState} from 'react';
import type { BridgeService,BridgeStatus } from './browser-bridge-api';
import { bindBrowserAccount,bridgeStatus,prepareBrowserLaunch,submitBrowserLaunch,unbindBrowserAccount } from './browser-bridge-api';

export function BrowserBridgePanel({enabled,userId,service}:{enabled:boolean;userId:string;service:BridgeService}){
  // Until the actual proxy + server capability is enabled, render nothing
  // and do not send requests (unknown apps keep their normal login links).
  if(!enabled||!['webmusic','qbittorrent'].includes(service.adapter_id))return null;
  return <BridgeAccount key={userId+':'+service.id+':'+configRevision(service)} userId={userId} service={service}/>;
}

type ManagementProps={enabled:boolean;userId:string;service:BridgeService & {name:string}};
export function BrowserBindingManagement({enabled,userId,service}:ManagementProps){
  if(!enabled||!['webmusic','qbittorrent'].includes(service.adapter_id))return null;
  return <ManagementToggle key={JSON.stringify([userId,service.id,configRevision(service)])} userId={userId} service={service}/>;
}
function ManagementToggle({userId,service}:Omit<ManagementProps,'enabled'>){
  const [open,setOpen]=useState(false), bodyId=useId();
  return <div>
    <button type="button" aria-expanded={open} aria-controls={bodyId} aria-label={(open?'收起':'管理')+' '+service.name+' 的自动登录绑定'} onClick={()=>setOpen(!open)}
      className="focus-ring min-h-10 rounded-lg border border-slate-700 px-3 py-2 text-xs">
      {open?'收起绑定管理':'管理自动登录绑定'}</button>
    <div id={bodyId}>{open&&<BridgeAccount userId={userId} service={service} management/>}</div>
  </div>;
}
function BridgeAccount({userId,service,management=false}:{userId:string;service:BridgeService;management?:boolean}){
  const [status,setStatus]=useState<BridgeStatus|null>(null),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const [username,setUsername]=useState(''),[password,setPassword]=useState(''),[shared,setShared]=useState(false);
  const [replacing,setReplacing]=useState(false),[reload,setReload]=useState(0);
  const [busy,setBusy]=useState(false); const active=useRef(false),running=useRef(false);
  useEffect(()=>{
    active.current=true;const controller=new AbortController();
    setStatus(null);setError('');
    bridgeStatus(userId,service,controller.signal,management).then(value=>{if(!controller.signal.aborted)setStatus(value);})
      .catch((e:unknown)=>{if(!controller.signal.aborted)setError(e instanceof Error?e.message:'读取自动登录状态失败');});
    return()=>{active.current=false;controller.abort();};
  },[userId,service.id,configRevision(service),reload,management]);
  const run=async(action:'bind'|'open'|'unbind')=>{
    if(!status||busy||running.current)return;running.current=true;setBusy(true);setError('');setNotice('');
    try{
      if(action==='bind'){
        const result=await bindBrowserAccount(userId,service,status,{username,password,shared_instance_confirmed:shared});
        if(active.current){
          setReplacing(false);setShared(false);setUsername('');
          if(management){setStatus(null);setReload(n=>n+1);}
          else setStatus({...status,bound:true,binding_revision:result.binding_revision});
          setNotice(result.verification_logout_confirmed?'已绑定应用账号。':'已绑定；验证会话的远端注销未确认。');}
      }else if(action==='unbind'){
        if(!window.confirm('解除你在此服务的自动登录绑定？对应的桥接会话会失效；采集凭据和其他成员不受影响。'))return;
        await unbindBrowserAccount(userId,service,status);
        if(active.current){setReplacing(false);setShared(false);setUsername('');setStatus({...status,bound:false,binding_revision:null,account_hint:null});setNotice('已解除绑定。');}
      }else{
        const launch=await prepareBrowserLaunch(userId,service);
        if(active.current)submitBrowserLaunch(launch,service);
      }
    }catch(e:unknown){if(active.current){setError(e instanceof Error?e.message:'自动登录操作失败');
      if(management){setStatus(null);setReplacing(false);setShared(false);setUsername('');}}}
    finally{running.current=false;if(active.current){setPassword('');setBusy(false);}}
  };
  return <section className="space-y-3 rounded-xl border border-slate-700 p-4 text-xs" aria-label="自动登录">
    <h3 className="text-sm font-semibold">自动登录</h3>
    <p className="text-slate-400">单独绑定已有应用账号，后续由面板建立原生会话。不会复用采集凭据。</p>
    {error&&<div><p role="alert" className="text-rose-300">{error}</p>
      {management&&<button type="button" disabled={busy} className="focus-ring underline" onClick={()=>{setNotice('');setReload(n=>n+1);}}>刷新绑定状态</button>}</div>}
    {notice&&<p role="status" className="text-emerald-300">{notice}</p>}
    {!status&&!error&&<p role="status">读取状态…</p>}
    {status&&<>
      <p>{status.bound?'应用账号已绑定':'尚未绑定应用账号'}{management&&status.bound&&status.account_hint&&<> · 登录名提示：<bdi>{status.account_hint}</bdi></>}</p>
      {status.shared_instance&&<p className="text-amber-300">这个应用是实例级共享权限，不具备个人任务隔离。</p>}
      {status.bound&&!replacing?<div className="flex flex-wrap gap-2">
        {management
          ? <button type="button" className="focus-ring rounded-lg border px-3 py-2" disabled={busy} onClick={()=>{setNotice('');setShared(false);setReplacing(true);}}>更换绑定账号</button>
          : <button type="button" className="focus-ring rounded-lg border px-3 py-2" disabled={busy} onClick={()=>void run('open')}>自动登录打开</button>}
        <button type="button" className="focus-ring rounded-lg border px-3 py-2" disabled={busy} onClick={()=>void run('unbind')}>解除绑定</button>
      </div>:<>
        {replacing&&<p>新账号验证通过后才替换原绑定，并撤销原账号在本面板的桥接会话。</p>}
        <label className="block">应用用户名<input className="mt-1 block w-full rounded-lg border border-slate-600 bg-slate-800 p-2" value={username} autoComplete="off" onChange={e=>setUsername(e.target.value)} disabled={busy}/></label>
        <label className="block">应用密码<input type="password" className="mt-1 block w-full rounded-lg border border-slate-600 bg-slate-800 p-2" value={password} autoComplete="new-password" onChange={e=>setPassword(e.target.value)} disabled={busy}/></label>
        {status.shared_instance&&<label className="flex gap-2"><input type="checkbox" checked={shared} onChange={e=>setShared(e.target.checked)} disabled={busy}/>我确认这是共享实例权限</label>}
        <button type="button" className="focus-ring rounded-lg border px-3 py-2" disabled={busy||!username.trim()||!password||(status.shared_instance&&!shared)} onClick={()=>void run('bind')}>{replacing?'验证并更换绑定':'验证并绑定'}</button>
        {replacing&&<button type="button" disabled={busy} onClick={()=>{setReplacing(false);setUsername('');setPassword('');setShared(false);}}>取消更换</button>}
      </>}
    </>}
  </section>;
}
