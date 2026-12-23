import React, { useEffect, useRef, useState } from 'react';

const base = '/api/admin/sso-enrollment';
const verbs = {create:'申请接入', update:'申请更改授权组', retire:'申请退役'} as const;
type Verb = keyof typeof verbs;
const phases = {queued:'等待宿主处理', uncertain:'结果不明，需由宿主核对', rejected:'宿主已拒绝', candidate_not_applied:'宿主已暂存，尚未应用'} as const;
const reasons:Record<string,string> = {unknown_candidate:'候选不存在', revision_conflict:'版本已变化', invalid_transition:'状态不允许',
  group_scope:'组别超出范围', id_conflict:'申请编号冲突', capacity:'宿主队列已满', invalid_request:'申请格式无效'};
const active = {unknown:'无法确认运行授权', inactive:'当前无匹配的运行授权', active:'当前有匹配的运行授权'} as const;
const desired = {available:'未接入', staged:'已暂存', retired:'已退役（暂存）'} as const;
type Last = {request_id:string; state:keyof typeof phases; verb:Verb; expected_revision:number; groups:string[]; code?:string; revision?:number};
type Row = {candidate_id:string; label:string; adapter_id:'webmusic'|'qbittorrent'; revision:number; groups:string[]; allowed_groups:string[];
  required_groups:string[]; state:keyof typeof desired; active:keyof typeof active; service_available:boolean; last_proposal:Last|null};
type View = {mode:'disabled'|'stage_only';items:Row[];delivery_available?:boolean};
const obj = (v:unknown):v is Record<string,unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const key = (o:object,k:unknown) => typeof k === 'string' && Object.prototype.hasOwnProperty.call(o,k);
const rev = (n:unknown) => Number.isInteger(n)&&Number(n)>=0&&Number(n)<=2147483647;
const groups = (v:unknown):v is string[] => Array.isArray(v)&&v.length<=16&&v.every((s,i)=>typeof s==='string'&&/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,31}$/.test(s)&&(!i||s>v[i-1]));
function validLast(v:unknown) {
  return v===null||(obj(v)&&typeof v.request_id==='string'&&/^[a-f0-9]{32}$/.test(v.request_id)&&key(phases,v.state)&&key(verbs,v.verb)&&groups(v.groups)&&rev(v.expected_revision)&&
    (v.state==='rejected'?key(reasons,v.code)&&rev(v.revision):v.state==='candidate_not_applied'?v.code==='ok'&&v.revision===Number(v.expected_revision)+1:true));
}
export function validEnrollment(v:unknown):v is View {
  return obj(v)&&Array.isArray(v.items)&&v.items.length<=32&&((v.mode==='stage_only'&&typeof v.delivery_available==='boolean')||v.mode==='disabled'&&!v.items.length)&&
    v.items.every((r:unknown)=>obj(r)&&typeof r.candidate_id==='string'&&/^[a-f0-9]{32}$/.test(r.candidate_id)&&
      typeof r.label==='string'&&[...r.label].length>0&&[...r.label].length<=64&&(r.adapter_id==='webmusic'||r.adapter_id==='qbittorrent')&&
      rev(r.revision)&&groups(r.groups)&&groups(r.required_groups)&&!!r.required_groups.length&&groups(r.allowed_groups)&&
      key(active,r.active)&&key(desired,r.state)&&typeof r.service_available==='boolean'&&validLast(r.last_proposal))&&
    new Set(v.items.map(r=>r.candidate_id)).size===v.items.length;
}
const button='focus-ring rounded-lg border border-slate-700 px-3 py-2 text-xs disabled:opacity-50';
const headers=(id:string)=>({'X-NAS-User-ID':id});
const opts:RequestInit={cache:'no-store', credentials:'same-origin', redirect:'error'};

export function SsoEnrollment({userId}:{userId:string}) {
  const [open,setOpen]=useState(false);
  return <section className="rounded-xl border border-slate-700 p-4 text-sm" aria-label="应用单点登录接入">
    <button className={button} aria-expanded={open} onClick={()=>setOpen(!open)}>应用单点登录接入</button>
    {open&&<EnrollmentList key={userId} userId={userId}/>}
  </section>;
}
function EnrollmentList({userId}:{userId:string}){
  const [v,setV]=useState<View|null>(null),[count,setCount]=useState(0),[msg,setMsg]=useState(''),[failed,setFailed]=useState(false);
  useEffect(()=>{
    const ac=new AbortController();
    (async()=>{
      try{
        const r=await fetch(base,{...opts,headers:headers(userId),signal:ac.signal});
        if(!r.ok)throw Error();
        const data:unknown=await r.json();
        if(!validEnrollment(data))throw Error();
        if(!ac.signal.aborted){setV(data);setFailed(false);}
      }catch{if(!ac.signal.aborted){setV(null);setFailed(true);}}
    })();
    return ()=>ac.abort();
  },[userId,count]);
  const refresh=()=>{setV(null);setFailed(false);setCount(n=>n+1);};
  return <div className="mt-3 space-y-3">
    <p>这里只能对宿主预先允许的实例提申请。暂存配置和当前运行授权分开显示；提交不会重载代理、开放入口或修改个人账号绑定。</p>
    {msg&&<p role="status">{msg}</p>}
    {v?.mode==='stage_only'&&!v.delivery_available&&<p role="alert">宿主投递目录未就绪，本页只读。</p>}
    {failed?<p role="alert">未能读取宿主目录或当前账号无权访问。不能判断是否生效。</p>:
      !v?<p role="status">正在读取接入状态…</p>:v.mode==='disabled'?<p>此部署尚未启用页面送审。请先由宿主管理员配置只读候选目录和独立的投递目录。</p>:
      !v.items.length?<p>宿主尚未预授权任何候选服务。</p>:v.items.map(row=><EnrollmentRow key={row.candidate_id+':'+row.revision}
        row={row} delivery={v.delivery_available===true} userId={userId} done={message=>{setMsg(message);refresh();}}/>)}
    <button className={button} onClick={()=>{setMsg('');refresh();}}>刷新接入状态</button>
  </div>;
}
export function EnrollmentRow({row,userId,done,delivery}:{row:Row;delivery:boolean;userId:string;done:(m:string)=>void}){
  const [chosen,setChosen]=useState<string[]>(row.state==='available'?row.required_groups:row.groups),[busy,setBusy]=useState(false);
  const pending=useRef(false),live=useRef(true);
  useEffect(()=>{live.current=true;return()=>{live.current=false;};},[]);
  const last=row.last_proposal;
  const held=!delivery||!row.service_available||row.state==='retired'||row.revision===2147483647||
    last?.state==='queued'||last?.state==='uncertain'||(last?.state==='candidate_not_applied'&&row.revision<Number(last.revision));
  const next:Verb=row.state==='available'?'create':'update';
  async function send(verb:Verb){
    if(held||pending.current)return;
    if(verb==='retire'&&!window.confirm('为「'+row.label+'」提交退役申请？这不会立刻撤销运行授权。'))return;
    pending.current=true;setBusy(true);
    let m='未能确认投递结果。请核对申请状态，不会自动重发。';
    try{
      const r=await fetch(base+'/proposals',{...opts,method:'POST',headers:{...headers(userId),'Content-Type':'application/json'},
        body:JSON.stringify({candidate_id:row.candidate_id,expected_revision:row.revision,verb,groups:verb==='retire'?[]:chosen})});
      if(r.status===202){const data=await r.json();if(data.state==='queued'&&data.applied===false)m='申请已投递，等待宿主处理；运行配置未因此改变。';}
      else if(r.status===409)m='候选或申请状态已变化，或该操作已送审。请按最新状态核对。';
      else if(r.status===401||r.status===403)m='会话或授权已变化，未确认送审。';
    }catch{/* ambiguous transport; never automatically retry a mutation */}
    if(live.current){pending.current=false;setBusy(false);done(m);}
  }
  return <article className="space-y-2 rounded-xl border border-slate-700 p-3">
    <h3 className="font-semibold"><bdi>{row.label}</bdi> · {row.adapter_id==='webmusic'?'webMusic':'qBittorrent'}</h3>
    <p>期望配置：{desired[row.state]} · 版本 {row.revision} · 组：{row.groups.join('、')||'无'}</p>
    <p>实际运行：{active[row.active]}。此状态不代表本次申请已生效。</p>
    {last&&<p>最近申请：{verbs[last.verb]} · {phases[last.state]}{last.state==='rejected'?'（'+reasons[last.code!]+'）':''} · 基于版本 {last.expected_revision} · 组：{last.groups.join('、')||'无'}</p>}
    {last?.state==='uncertain'&&<p className="break-all">宿主核对编号：<code>{last.request_id}</code>。核对之前不会重复投递。</p>}
    {!row.service_available&&<p>找不到匹配的服务实例或配置版本已变化；不能提交申请。</p>}
    {!held&&<fieldset disabled={busy} className="space-y-2"><legend>申请授权的组</legend>
      <div className="flex flex-wrap gap-3">{(row.adapter_id==='qbittorrent'?row.required_groups:row.allowed_groups).map(g=>
        <label key={g}><input type="checkbox" checked={chosen.includes(g)} disabled={row.required_groups.includes(g)}
          onChange={e=>setChosen(e.target.checked?[...chosen,g].sort():chosen.filter(x=>x!==g))}/> {g}{row.required_groups.includes(g)?'（必选）':''}</label>)}</div>
      <div className="flex flex-wrap gap-2"><button className={button} disabled={next==='update'&&chosen.join()===row.groups.join()} onClick={()=>void send(next)}>{verbs[next]}</button>
      {row.state==='staged'&&<button className={button} onClick={()=>void send('retire')}>{verbs.retire}</button>}</div>
    </fieldset>}
  </article>;
}
