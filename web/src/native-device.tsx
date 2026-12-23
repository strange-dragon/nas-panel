import React,{useEffect,useRef,useState} from 'react';
import {fetchJson,object} from './service-api';

type Device={account:string;accountId:number;name:string;platform:string;validForMs:number};
const labels:Record<string,string>={
  not_configured:'未配置原生账号 Token。',invalid_credentials:'原生账号 Token 已失效。',
  not_authorized:'此原生账号未获授权。',no_player:'当前没有活动播放客户端。',
  unsupported:'当前音乐服务版本不提供播放客户端信息。',
  http_credentials_blocked:'原生账号仅支持 HTTPS。',target_changed:'活动播放客户端已变化，请重新读取。',
  busy:'播放服务繁忙，请稍后读取。',unavailable:'暂时无法读取活动播放客户端。',
};
function parse(x:unknown):Device|null{
  if(!object(x)||x.state!=='ready'||!object(x.device)||typeof x.account!=='string'||!x.account||x.account.length>64||
    typeof x.accountId!=='number'||!Number.isSafeInteger(x.accountId)||x.accountId<1||
    typeof x.device.name!=='string'||!x.device.name||x.device.name.length>64||
    typeof x.device.platform!=='string'||!x.device.platform||x.device.platform.length>32||
    typeof x.validForMs!=='number'||!Number.isInteger(x.validForMs)||x.validForMs<1||x.validForMs>15000)return null;
  return {account:x.account,accountId:x.accountId,name:x.device.name,platform:x.device.platform,validForMs:x.validForMs};
}
// Scoped separately from the queue: no background polling, no control commands,
// and no stale label after source/account/revision changes or lease expiry.
export function NativeDeviceStatus({id,rev,owner,accountId}:{id:string;rev:number;owner:string;accountId?:number}){
  const [value,setValue]=useState<Device|null>(null),[message,setMessage]=useState(''),[busy,setBusy]=useState(false);
  const controller=useRef<AbortController|null>(null),deadline=useRef(0),timer=useRef<ReturnType<typeof setTimeout>>();
  useEffect(()=>{
    const expire=()=>{if(deadline.current&&performance.now()>=deadline.current){deadline.current=0;setValue(null);setMessage('播放客户端信息已过期，请刷新。');}};
    document.addEventListener('visibilitychange',expire);window.addEventListener('focus',expire);
    return()=>{controller.current?.abort();controller.current=null;clearTimeout(timer.current);deadline.current=0;
      document.removeEventListener('visibilitychange',expire);window.removeEventListener('focus',expire);};
  },[]);
  const read=async()=>{
    if(controller.current)return;
    const c=new AbortController();controller.current=c;clearTimeout(timer.current);deadline.current=0;
    setValue(null);setMessage('');setBusy(true);
    const started=performance.now();
    try{
      const x=await fetchJson('/api/services/'+encodeURIComponent(id)+'/music-control/native/device',
        {signal:c.signal,headers:{'X-NAS-User-ID':owner,'X-NAS-Service-Revision':String(rev)}});
      if(c.signal.aborted||controller.current!==c)return;
      const d=parse(x);
      if(!d){setMessage(object(x)&&typeof x.state==='string'&&Object.prototype.hasOwnProperty.call(labels,x.state)?labels[x.state]:labels.unavailable);return;}
      if(accountId!==undefined&&accountId!==d.accountId){setMessage('原生账号已变化，请刷新原生播放队列。');return;}
      const remaining=d.validForMs-(performance.now()-started);
      if(remaining<=0){setMessage('播放客户端信息已过期，请刷新。');return;}
      deadline.current=performance.now()+remaining;setValue(d);
      timer.current=setTimeout(()=>{deadline.current=0;setValue(null);setMessage('播放客户端信息已过期，请刷新。');},remaining);
    }catch{if(!c.signal.aborted)setMessage(labels.unavailable);}
    finally{if(controller.current===c){controller.current=null;if(!c.signal.aborted)setBusy(false);}}
  };
  return <section aria-label="活动播放客户端" className="space-y-1 text-xs">
    <button type="button" className="focus-ring text-accent" disabled={busy} onClick={()=>void read()}>{value?'刷新活动播放客户端':'读取活动播放客户端'}</button>
    {busy&&<p role="status">正在读取活动客户端。</p>}
    {value&&<p className="break-words"><strong>{value.name}</strong> · {value.platform}（{value.account}）</p>}
    {message&&<p role="status">{message}</p>}
    <p className="text-[10px] text-slate-500">当前账号的注册客户端，不代表实际声卡或音箱。</p>
  </section>;
}
