import React,{useEffect,useRef,useState} from 'react';
import {fetchJson,object} from './service-api';

type Grant={view:string;grant:string|null;background:boolean;configured:boolean};
function parse(v:unknown):Grant {
  if(!object(v)||typeof v.view!=="string"||!/^[0-9a-f]{32}$/.test(v.view)||(v.grant!==null && !(typeof v.grant==='string' && /^[0-9a-f]{32}$/.test(v.grant)))||
     typeof v.background!=='boolean'||typeof v.configured!=='boolean')throw Error();
  return v as Grant;
}
export function SharedDownloadObservation({user,id,revision}:{user:string;id:string;revision:number}){
  const [state,setState]=useState<Grant|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(false);
  const current=useRef<AbortController|null>(null);
  async function run(previous?:Grant){
    current.current?.abort();const ac=current.current=new AbortController();setBusy(true);setError(false);
    try {
      const r=parse(await fetchJson('/api/services/'+encodeURIComponent(id)+'/shared-download-observation',{
        headers:{'X-NAS-User-ID':user,'X-NAS-Service-Revision':String(revision)},signal:ac.signal,
        ...(previous?{method:'PUT',body:JSON.stringify({enabled:!previous.grant,expected:previous.grant,view:previous.view})}:{})}));
      if(!ac.signal.aborted)setState(r);
    }catch{if(!ac.signal.aborted){setState(null);setError(true);}}
    finally{if(!ac.signal.aborted)setBusy(false);}
  }
  useEffect(()=>{void run();return()=>current.current?.abort();},[id,revision,user]);
  return <section aria-label="无人登录时观察共享下载" className="space-y-2 rounded border border-slate-700 p-3 text-xs">
    <p>无人登录时观察本共享下载实例：仅使用共享凭据。可访问该实例的成员会看到下载完成提示，不显示任务名称，也不归属于某个账号。</p>
    {state && <p role="status">{state.grant?'已授权此实例。':!state.background?'请先在设置开启后台下载活动。':!state.configured?'请先保存共享下载凭据。':'尚未授权。'}
      配置或共享凭据变更后须重新授权。</p>}
    {state && <button type="button" disabled={busy||(!state.grant&&(!state.background||!state.configured))} className="focus-ring text-accent"
      onClick={()=>void run(state)}>{state.grant?'撤销无人登录采集':'授权此共享实例无人登录采集'}</button>}
    {error && <button type="button" className="focus-ring text-accent" onClick={()=>void run()}>设置可能已变化，重新读取</button>}
  </section>;
}
