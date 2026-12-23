import React,{useEffect,useRef,useState} from 'react';

type Row={label:string|null;revision:string;ref:string};
const base='/api/me/browser-bindings';
const button='focus-ring min-h-9 rounded-lg border border-slate-700 px-3 py-1.5 disabled:opacity-50';
const hiddenLabel=(r:Row)=>r.label??('已不可访问的服务（绑定 '+r.ref.slice(0,8)+'）');

export function LocalBindingRevocation({userId}:{userId:string}){
  return <Account key={userId} userId={userId}/>;
}
function Account({userId}:{userId:string}){
  const [open,setOpen]=useState(false);
  return <div className="mt-4 text-xs">
    <button type="button" className={button} aria-expanded={open} onClick={()=>setOpen(!open)}>
      {open?'收起我的应用登录绑定':'我的应用登录绑定'}</button>
    {open&&<BindingList userId={userId}/>}
  </div>;
}
function BindingList({userId}:{userId:string}){
  const [rows,setRows]=useState<Row[]|null>(null),[next,setNext]=useState<number|null>(null);
  const [offset,setOffset]=useState(0),[refresh,setRefresh]=useState(0);
  const [message,setMessage]=useState(''),[busy,setBusy]=useState(false);
  const live=useRef(true),pending=useRef(false);
  useEffect(()=>{live.current=true;return()=>{live.current=false;};},[]);
  useEffect(()=>{
    const ac=new AbortController();
    setRows(null);setNext(null);
    fetch(base+'?offset='+offset,{cache:'no-store',credentials:'same-origin',redirect:'error',
      headers:{'X-NAS-User-ID':userId},signal:ac.signal})
      .then(async r=>{
        if(!r.ok)throw Error();
        const d=await r.json();
        if(!Array.isArray(d?.items)||d.items.length>32||!d.items.every((v:Row)=>v&&
          (v.label===null||(typeof v.label==='string'&&v.label.length<=200))&&
          typeof v.ref==='string'&&/^[a-f0-9]{64}$/.test(v.ref)&&typeof v.revision==='string'&&
          /^[1-9][0-9]{0,18}$/.test(v.revision))||
          !(d.next_offset===null||d.next_offset===offset+32))throw Error();
        if(!ac.signal.aborted){setRows(d.items);setNext(d.next_offset);}
      }).catch(()=>{if(!ac.signal.aborted)setMessage('无法读取本账号绑定，请刷新。');});
    return()=>ac.abort();
  },[userId,offset,refresh]);
  function reread(){setRows(null);setNext(null);setOffset(0);setRefresh(n=>n+1);}
  async function revoke(row:Row){
    if(pending.current||!window.confirm('仅撤销你对「'+hiddenLabel(row)+'」的面板自动登录绑定？'))return;
    pending.current=true;setBusy(true);setMessage('');
    try{
      const r=await fetch(base+'/revoke',{method:'POST',cache:'no-store',credentials:'same-origin',redirect:'error',
        headers:{'X-NAS-User-ID':userId,'Content-Type':'application/json'},body:JSON.stringify({ref:row.ref,revision:row.revision})});
      if(!live.current)return;
      if(r.status===409){setMessage('绑定已变化，请按最新状态重新选择。');reread();return;}
      if(!r.ok||(await r.json()).revoked!==true)throw Error();
      if(live.current){setMessage('面板已撤销此绑定。');reread();}
    }catch{if(live.current){setRows(null);setNext(null);setMessage('未能确认撤销结果，请刷新确认。不会自动重试。');}}
    finally{pending.current=false;if(live.current)setBusy(false);}
  }
  return <section aria-label="本人应用绑定撤销" className="mt-3 space-y-2">
    <p>这里仅管理你保存在面板的自动登录绑定。中间层停用后也可撤销。撤销会阻止后续桥接授权，不会删除应用账号、采集凭据，也不等于已打开的应用立即退出。</p>
    {message&&<p role="status">{message}</p>}
    {rows===null&&!message&&<p role="status">读取绑定中…</p>}
    {rows?.length===0&&<p>当前页没有绑定。</p>}
    <ul>{rows?.map(row=><li key={row.ref} className="flex flex-wrap items-center gap-2 py-1"><bdi>{hiddenLabel(row)}</bdi>
      <button type="button" className={button} disabled={busy} aria-label={'撤销 '+hiddenLabel(row)+' 的绑定'} onClick={()=>void revoke(row)}>撤销绑定</button></li>)}</ul>
    <div className="flex flex-wrap gap-2">
      <button className={button} disabled={busy} onClick={()=>{setMessage('');reread();}}>刷新绑定列表</button>
      {offset>0&&<button className={button} disabled={busy} onClick={()=>{setMessage('');setOffset(offset-32);}}>上一页</button>}
      {next!==null&&<button className={button} disabled={busy} onClick={()=>{setMessage('');setOffset(next);}}>下一页</button>}
    </div>
  </section>;
}
