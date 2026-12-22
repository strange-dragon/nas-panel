import React, {useContext, useEffect, useRef, useState} from 'react';
import {fetchJson, object} from './service-api';
import {LiveOwnerContext} from './store';

const messages: Record<string, string> = {
  not_configured:'未授权设备续播。可在服务中心为自己的 Jellyfin 账号选择带续播权限的个人 Token。',
  no_device:'没有可选设备。请先在自己的设备打开 Jellyfin；只显示支持遥控、未播放且名称可区分的设备。',
  not_authorized:'需要带播放权限的 Jellyfin 普通账号；不能使用管理员或服务器 API Key。',
  unsupported:'目前设备续播仅支持已核对的 Jellyfin 12.1～12.4 版本。仍可打开影片详情。',
  http_credentials_blocked:'设备续播需要 HTTPS 服务地址。',
  unavailable:'未能读取设备或进度。仍可打开影片详情。',
  changed:'设备、影片、进度或账号已变化。请重新选择设备。',
  sent:'续播请求已发给 Jellyfin，请在所选设备确认是否开始播放。',
  unknown:'无法确认请求是否送达，不会自动重发。请先查看目标设备。',
};
const guid=/^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i;
type Device={name:string;ticket:string};
type Props={id:string;rev:number;server:string;item:string;owner:string};

function DeviceChooser({id,rev,server,item,owner}:Props){
  const [devices,setDevices]=useState<Device[]>([]), [status,setStatus]=useState(''), [busy,setBusy]=useState(false);
  const active=useRef(true), pending=useRef<AbortController|null>(null);
  useEffect(()=>{active.current=true;return ()=>{active.current=false;pending.current?.abort();};},[]);
  async function run(device?:Device){
    if(pending.current || !active.current)return;
    const ac=pending.current=new AbortController();
    setBusy(true);setDevices([]);setStatus('');
    try{
      const base='/api/services/'+encodeURIComponent(id)+'/jellyfin-resume/';
      const headers={'X-NAS-User-ID':owner,'X-NAS-Service-Revision':String(rev)};
      const r=await fetchJson(base+(device?'submit':server+'/'+item+'/targets'),{headers,signal:ac.signal,
        ...(device?{method:'POST',body:JSON.stringify({ticket:device.ticket})}:{})});
      if(!active.current || ac.signal.aborted)return;
      if(!object(r)||typeof r.state!=='string')throw Error();
      if(!device && r.state==='ready'){
        if(!Array.isArray(r.devices)||!r.devices.length||r.devices.length>12||
           !r.devices.every(d=>object(d)&&typeof d.name==='string'&&d.name.trim()&&d.name.length<=64&&
             typeof d.ticket==='string'&&/^[A-Za-z0-9_-]{32}$/.test(d.ticket)))throw Error();
        setDevices(r.devices as Device[]);return;
      }
      const wanted=device?['sent','unknown','changed','not_authorized','unsupported','not_configured','unavailable','http_credentials_blocked']:['no_device','changed','not_authorized','unsupported','not_configured','unavailable','http_credentials_blocked'];
      setStatus(wanted.includes(r.state)?r.state:device?'unknown':'unavailable');
    }catch{if(active.current&&!ac.signal.aborted)setStatus(device?'unknown':'unavailable');}
    finally{if(pending.current===ac)pending.current=null;if(active.current)setBusy(false);}
  }
  return <section aria-label="设备续播" className="space-y-2 px-4 py-2 text-xs">
    <button type="button" className="focus-ring text-accent" disabled={busy} onClick={()=>void run()}>{busy?'请稍候…':'选择续播设备'}</button>
    {devices.length>0&&<ul className="flex flex-wrap gap-2">{devices.map(d=><li key={d.ticket}><button type="button" className="focus-ring rounded-lg border border-slate-600 px-3 py-1.5" onClick={()=>void run(d)}>在{d.name}续播</button></li>)}</ul>}
    <p role="status" className="text-slate-400">{messages[status]??''}</p>
  </section>;
}

export function JellyfinResume({id,rev,server,row,mode}:{id?:string;rev?:number;server?:string;row?:string;mode?:string}){
  const owner=useContext(LiveOwnerContext);
  if(!owner||mode!=='per-user'||!id||typeof rev!=='number'||!Number.isSafeInteger(rev)||!server||!guid.test(server)||
     !row?.startsWith(id+':')||!guid.test(row.slice(id.length+1)))return null;
  const item=row.slice(id.length+1);
  return <DeviceChooser key={JSON.stringify([owner,id,rev,server,item])} {...{owner,id,rev,server,item}}/>;
}
