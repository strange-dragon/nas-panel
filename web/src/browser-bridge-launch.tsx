import React,{useEffect,useState} from 'react';
import {listRegisteredServices,type ServiceRecord} from './service-api';
import {bridgeStatus,prepareBrowserLaunch,submitBrowserLaunch} from './browser-bridge-api';
import {BrowserBridgePanel} from './browser-bridge-panel';

/** Future opt-in Panel route /bridge-launch/<registered service id>.
 * Not mounted until the private gateway/proxy has been validated.
 * No ticket, credential, or target address comes from the URL.
 */
export function BrowserBridgeLaunchPage({enabled,userId,serviceId}:{enabled:boolean;userId:string;serviceId:string}){
  return <Launch key={userId+':'+serviceId} enabled={enabled} userId={userId} serviceId={serviceId}/>;
}
function Launch({enabled,userId,serviceId}:{enabled:boolean;userId:string;serviceId:string}){
  const [service,setService]=useState<ServiceRecord|null>(null),[error,setError]=useState(''),[loading,setLoading]=useState(true);
  useEffect(()=>{
    const controller=new AbortController();let active=true;
    const current=()=>active&&!controller.signal.aborted;
    async function run(){
      if(!enabled||!/^[0-9a-f]{32}$/.test(serviceId))throw new Error('此自动登录入口未启用。');
      const services=await listRegisteredServices(controller.signal);
      const match=services.find(s=>s.id===serviceId&&s.browser_bridge===true&&['webmusic','qbittorrent'].includes(s.adapter_id));
      if(!match)throw new Error('此服务未授权或无法自动登录。');
      if(!current())return;
      setService(match);
      const status=await bridgeStatus(userId,match,controller.signal);
      if(!current())return;
      if(!status.bound){setLoading(false);return;}
      // Browser may bounce back if IdP/proxy rotates cookie or denies a route.
      // Store only a short non-secret timestamp, never a ticket/password.
      const key='nas-bridge-launch-attempt:'+userId+':'+serviceId;
      try{
        const last=Number(sessionStorage.getItem(key)||'0');
        if(Date.now()-last<20000){setLoading(false);setError('自动进入未完成，请确认账号与代理状态后重试。');return;}
        sessionStorage.setItem(key,String(Date.now()));
      }catch{setLoading(false);return;}
      const launch=await prepareBrowserLaunch(userId,match);
      if(current())submitBrowserLaunch(launch,match);
    }
    run().catch((e:unknown)=>{if(current()){setError(e instanceof Error?e.message:'自动进入失败');setLoading(false);}});
    return()=>{active=false;controller.abort();};
  },[enabled,userId,serviceId]);
  return <main className="mx-auto max-w-md space-y-4 p-6 text-sm">
    <h1 className="text-xl font-semibold">打开应用</h1>
    {loading&&<p role="status">正在确认当前账号及服务…</p>}
    {error&&<p role="alert" className="text-rose-300">{error}</p>}
    {!loading&&service&&<BrowserBridgePanel enabled={enabled} userId={userId} service={service}/>}
    <a href="/" className="text-accent">返回面板</a>
  </main>;
}
