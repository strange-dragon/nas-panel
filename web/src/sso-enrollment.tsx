import React, { useEffect, useRef, useState } from 'react';

const base = '/api/admin/sso-enrollment';
const verbs = {create:'申请接入', update:'申请更改授权组', retire:'申请退役', reenroll:'申请重新接入'} as const;
type Verb = keyof typeof verbs;
const phases = {queued:'等待宿主处理', uncertain:'结果不明，需由宿主核对', rejected:'宿主已拒绝', candidate_not_applied:'宿主已暂存，尚未应用'} as const;
const reasons:Record<string,string> = {unknown_candidate:'候选不存在', revision_conflict:'版本已变化', invalid_transition:'状态不允许',
  group_scope:'组别超出范围', id_conflict:'申请编号冲突', capacity:'宿主队列已满', invalid_request:'申请格式无效'};
const active = {unknown:'无法确认运行授权', inactive:'当前无匹配的运行授权', active:'当前有匹配的运行授权'} as const;
const automatic = {ready:'宿主已允许自动应用', applying:'宿主正在安装闭合配置并核验', applied:'本次运行授权已验证',
  retired_closed:'受管入口已关闭（503）', blocked:'自动应用已停止，需要宿主核对', disabled:'宿主已停止自动应用',
  unknown:'运行结果尚不能确认', admission_unconfirmed:'目前不能确认本次运行授权'} as const;
const appObservation = {healthy:'探测通过',unhealthy:'探测未通过',auth_required:'要求认证',redirect:'返回跳转',unknown:'暂无可靠记录'} as const;
const freshness = {recent:'最近 2 分钟内',historical:'历史记录（超过 2 分钟）',unknown:'时间不明'} as const;
type ApplicationObservation={state:keyof typeof appObservation;freshness:keyof typeof freshness};
const desired = {available:'未接入', staged:'已暂存', retired:'已退役（暂存）'} as const;
type Last = {request_id:string; state:keyof typeof phases; verb:Verb; expected_revision:number; groups:string[]; code?:string; revision?:number};
type Row = {candidate_id:string; label:string; adapter_id:'webmusic'|'qbittorrent'; revision:number; groups:string[]; allowed_groups:string[];
  required_groups:string[]; state:keyof typeof desired; active:keyof typeof active; service_available:boolean; service_match?:'matched'|'review_required'|'missing'; last_proposal:Last|null; application_observation?:ApplicationObservation; allow_reenroll?:boolean; auto_apply?:keyof typeof automatic};
type View = {mode:'disabled'|'stage_only';items:Row[];delivery_available?:boolean;maintenance_scope?:'all_managed_routes'};
const obj = (v:unknown):v is Record<string,unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const key = (o:object,k:unknown) => typeof k === 'string' && Object.prototype.hasOwnProperty.call(o,k);
const rev = (n:unknown) => Number.isInteger(n)&&Number(n)>=0&&Number(n)<=2147483647;
const groups = (v:unknown):v is string[] => Array.isArray(v)&&v.length<=16&&v.every((s,i)=>typeof s==='string'&&/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,31}$/.test(s)&&(!i||s>v[i-1]));
function validAppObservation(v:unknown) {
  return obj(v)&&Object.keys(v).length===2&&key(appObservation,v.state)&&key(freshness,v.freshness)&&
    (v.state==='unknown')===(v.freshness==='unknown');
}
function validLast(v:unknown) {
  return v===null||(obj(v)&&typeof v.request_id==='string'&&/^[a-f0-9]{32}$/.test(v.request_id)&&key(phases,v.state)&&key(verbs,v.verb)&&groups(v.groups)&&rev(v.expected_revision)&&
    (v.state==='rejected'?key(reasons,v.code)&&rev(v.revision):v.state==='candidate_not_applied'?v.code==='ok'&&v.revision===Number(v.expected_revision)+1:true));
}
export function validEnrollment(v:unknown):v is View {
  return obj(v)&&Array.isArray(v.items)&&v.items.length<=32&&((v.mode==='stage_only'&&typeof v.delivery_available==='boolean')||v.mode==='disabled'&&!v.items.length)&&
    (!Object.prototype.hasOwnProperty.call(v,'maintenance_scope')||(v.mode==='stage_only'&&v.maintenance_scope==='all_managed_routes'&&v.items.length===2))&&
    v.items.every((r:unknown)=>obj(r)&&typeof r.candidate_id==='string'&&/^[a-f0-9]{32}$/.test(r.candidate_id)&&
      typeof r.label==='string'&&[...r.label].length>0&&[...r.label].length<=64&&(r.adapter_id==='webmusic'||r.adapter_id==='qbittorrent')&&
      rev(r.revision)&&groups(r.groups)&&groups(r.required_groups)&&!!r.required_groups.length&&groups(r.allowed_groups)&&
      key(active,r.active)&&key(desired,r.state)&&typeof r.service_available==='boolean'&&(!Object.prototype.hasOwnProperty.call(r,'application_observation')||
      (r.service_available===true&&validAppObservation(r.application_observation)))&&(!Object.prototype.hasOwnProperty.call(r,'service_match')||
        ((r.service_match==='matched'||r.service_match==='missing'||r.service_match==='review_required')&&(r.service_match==='matched')===r.service_available))&&(!Object.prototype.hasOwnProperty.call(r,'allow_reenroll')||typeof r.allow_reenroll==='boolean')&&validLast(r.last_proposal)&&(!Object.prototype.hasOwnProperty.call(r,'auto_apply')||key(automatic,r.auto_apply)))&&
    new Set(v.items.map(r=>r.candidate_id)).size===v.items.length&&
    (!Object.prototype.hasOwnProperty.call(v,'maintenance_scope')||(v.items.every(r=>key(automatic,r.auto_apply))&&new Set(v.items.map(r=>r.adapter_id)).size===2));
}
const button='focus-ring rounded-lg border border-slate-700 px-3 py-2 text-xs disabled:opacity-50';
const headers=(id:string)=>({'X-NAS-User-ID':id});
const opts:RequestInit={cache:'no-store', credentials:'same-origin', redirect:'error'};

// Do not derive a launch URL from a catalog or a receipt. Only the service list
// knows the authenticated viewer's actual launch target. Ignore harmless polls.
function launchKey(v:View) {
  return JSON.stringify([v.mode,v.items.map(r=>[r.candidate_id,r.revision,r.state,r.service_available,r.active,r.auto_apply??null])
    .sort((a,b)=>String(a[0]).localeCompare(String(b[0])))]);
}
type EnrollmentProps={userId:string;open:boolean;onToggle:()=>void;onRegistryChanged:()=>void};
export function SsoEnrollment({userId,open,onToggle,onRegistryChanged}:EnrollmentProps) {
  const [visited,setVisited]=useState(false);
  useEffect(()=>{if(open)setVisited(true);},[open]);
  return <section className="rounded-xl border border-slate-700 p-4 text-sm" aria-label="应用单点登录接入">
    <button id="sso-enrollment-toggle" className={button} aria-expanded={open} onClick={onToggle}>应用单点登录接入</button>
    {(open||visited)&&<div hidden={!open}><EnrollmentList key={userId} userId={userId} open={open} onRegistryChanged={onRegistryChanged}/></div>}
  </section>;
}
export function GlobalMaintenanceNotice({scope}:{scope?:View['maintenance_scope']}){
  return scope==='all_managed_routes'?<p role="note">这两项服务共用网关。接入、更改授权组或退役会短暂关闭全部受管入口，并换发运行授权；不会清除已有的个人账号绑定，退役也不会停止或删除应用。任一应用停止或共享网关未通过续期核验时，两项受管入口都可能失去授权；这不等于两个应用都已停止。</p>:null;
}
// Shared gate impact is a read-only summary of the last validated projection.
// Application probes cannot authorize a route or diagnose the cause of a
// shared proof failure. In particular, a recent healthy probe is not proof
// that the application is still up or that automatic login is safe.
export function SharedRuntimeNotice({view}:{view:View|null}){
  if(view?.mode!=='stage_only'||view.maintenance_scope!=='all_managed_routes')return null;
  const staged=view.items.filter(r=>r.state==='staged');
  const unconfirmed=staged.filter(r=>r.active!=='active'||r.auto_apply!=='applied');
  if(!unconfirmed.length)return null;
  const name=(r:Row)=>r.adapter_id==='webmusic'?'webMusic':'qBittorrent';
  const confirmed=staged.length-unconfirmed.length;
  const applying=view.items.some(r=>r.auto_apply==='applying');
  return <aside role={applying?'status':'alert'} className="space-y-1 rounded-lg border border-slate-700 p-3">
    <p className="font-semibold">共享网关：{applying?'正在维护，运行授权待确认':'已暂存受管入口的运行授权待核对'}</p>
    <p>已确认运行授权 {confirmed}/{staged.length}；以下为应用探测与授权的独立记录。</p>
    <ul className="list-disc pl-5">
      {view.items.map(r=><li key={r.candidate_id}>{name(r)}：{r.state!=='staged'?desired[r.state]:unconfirmed.includes(r)?'运行授权未确认':'当前有匹配的运行授权'}；应用探测：{r.application_observation?appObservation[r.application_observation.state]+'（'+freshness[r.application_observation.freshness]+'）':'无可靠记录'}</li>)}
    </ul>
    <p>即使某项应用最近探测通过，共享运行证明未确认时也不能据此恢复自动登录。当前页面无法确定故障根因，请核对宿主状态。</p>
  </aside>;
}
// The projection describes authorization, not Docker health. Keep this handoff
// local: no new host request, URL, group, username, credentials or raw error.
function reviewSteps(r:Row,delivery:boolean,shared:boolean):string[] {
  const steps:string[]=[];
  if(r.service_match==='review_required')
    steps.push('请宿主管理员比对原实例的目标地址、账号模式和访问范围，重新审核后发布该实例的候选记录。恢复同名卡片不能代替审核。');
  else if(r.service_match==='missing'||!r.service_available)
    steps.push('先确认原实例是否仍在服务中心。新发现的实例必须由宿主单独审核，不能继承旧实例的绑定。');
  if(r.last_proposal?.state==='uncertain')
    steps.push('用申请编号查宿主收件记录和回执。结果不明时不要重复投递。');
  if(r.auto_apply==='blocked')
    steps.push(shared?'请宿主管理员先查看双应用续期或自动应用服务首次失败的日志。若出现 dual_role_changed，表示某个受管角色的运行状态、身份或网络与审核记录不符，不代表两个应用都停止。核对两个应用及 HAProxy、Authelia、面板的实际状态，再按宿主流程核验。':'请宿主管理员查看自动应用或续期服务首次失败的日志，核对已审核的运行环境。');
  if(r.auto_apply==='admission_unconfirmed'||r.auto_apply==='unknown')
    steps.push('当前状态不足以确认入口可用。请宿主管理员核对最近一次运行授权与回执，不要把暂存记录当作已生效。');
  if(r.auto_apply==='disabled')
    steps.push('自动应用已由宿主停用；重建卡片或在此页反复保存不会启用它。');
  if(r.state==='retired'&&r.allow_reenroll!==true)
    steps.push('请宿主管理员核对该实例是否获准重新接入、入口是否已确认关闭。条件满足后，刷新页面才会出现重新接入操作。');
  if(!delivery)steps.push('投递目录不可用；请宿主管理员检查面板的投递目录挂载和权限。');
  return steps;
}
function HostReview({row:r,delivery,shared,recheck}:{row:Row;delivery:boolean;shared:boolean;recheck?:()=>void}) {
  const steps=reviewSteps(r,delivery,shared);
  if(!steps.length)return null;
  const summary=[
    'NAS Panel 自动登录 · 宿主核对信息（不是授权申请）',
    '候选编号：'+r.candidate_id+' · '+r.adapter_id+' · 目录版本：'+r.revision,
    '期望配置：'+desired[r.state]+'；运行授权：'+active[r.active],
    ...(r.auto_apply?['自动应用：'+automatic[r.auto_apply]]:[]),
    ...(r.application_observation?['应用探测（与授权无关）：'+appObservation[r.application_observation.state]+'；'+freshness[r.application_observation.freshness]]:[]),
    ...(shared?['影响范围：两项受管入口共用授权']:[]),
    ...(r.last_proposal?.state==='uncertain'?['待核对申请编号：'+r.last_proposal.request_id]:[]),
    ...steps
  ].join('\n');
  return <details className="rounded-lg border border-slate-700 p-2">
    <summary className="focus-ring cursor-pointer">宿主核对步骤与交接信息</summary>
    <ol className="my-2 list-decimal space-y-1 pl-5">{steps.map(step=><li key={step}>{step}</li>)}</ol>
    <label className="block">可复制给宿主管理员（只读，不会自动发送）
      <textarea readOnly value={summary} rows={4} className="mt-1 w-full"/>
    </label>
    <p>宿主处理后刷新状态。只有重新出现可用操作时才能送审；复制这段信息不会变更授权。</p>
    {recheck&&<button type="button" className={button} onClick={recheck}>重新核对宿主状态（只读）</button>}
  </details>;
}
function EnrollmentList({userId,open,onRegistryChanged}:Pick<EnrollmentProps,'userId'|'open'|'onRegistryChanged'>){
  const [v,setV]=useState<View|null>(null),[count,setCount]=useState(0),[msg,setMsg]=useState(''),[failed,setFailed]=useState(false);
  const lastKey=useRef<string|null>(null),watching=useRef(false);
  useEffect(()=>{
    if(!open&&!watching.current)return;
    const ac=new AbortController();let timer:number|undefined;
    function observe(key:string){
      if(lastKey.current!==key){lastKey.current=key;onRegistryChanged();}
    }
    (async()=>{
      try{
        const r=await fetch(base,{...opts,headers:headers(userId),signal:ac.signal});
        if(!r.ok)throw Error();
        const data:unknown=await r.json();
        if(!validEnrollment(data))throw Error();
        if(ac.signal.aborted)return;
        setV(data);setFailed(false);
        observe(launchKey(data));
        // Follow a submitted change even when the administrator folds the
        // section. After a terminal result the folded panel no longer polls.
        watching.current=data.mode==='stage_only'&&data.items.some(r=>r.last_proposal?.state==='queued'||
          r.auto_apply==='applying'||(r.last_proposal?.state==='candidate_not_applied'&&
            (r.revision<Number(r.last_proposal.revision)||(r.auto_apply==='unknown'))));
        if(watching.current||(open&&data.items.some(r=>r.auto_apply!==undefined)))
          timer=window.setTimeout(()=>setCount(n=>n+1),5000);
      }catch{if(!ac.signal.aborted){setV(null);setFailed(true);observe('unavailable');
        if(open||watching.current)timer=window.setTimeout(()=>setCount(n=>n+1),15000);
      }}
    })();
    return ()=>{ac.abort();if(timer!==undefined)window.clearTimeout(timer);};
  },[userId,open,count,onRegistryChanged]);
  const refresh=()=>{setV(null);setFailed(false);setCount(n=>n+1);};
  return <div className="mt-3 space-y-3">
    <p>Docker 发现和添加服务只会创建面板入口，不会授予自动登录。请在以下宿主已审核的候选中选择实例；webMusic 使用个人绑定，qBittorrent 的受管入口仅供管理员使用。未列出的服务保留原有登录方式。</p>
    <GlobalMaintenanceNotice scope={v?.maintenance_scope}/>
    <SharedRuntimeNotice view={v}/>
    {msg&&<p role="status">{msg}</p>}
    {v?.mode==='stage_only'&&!v.delivery_available&&<p role="alert">宿主投递目录未就绪，本页只读。</p>}
    {failed?<p role="alert">未能读取宿主目录或当前账号无权访问。不能判断是否生效。</p>:
      !v?<p role="status">正在读取接入状态…</p>:v.mode==='disabled'?<p>此部署尚未启用页面送审。请先由宿主管理员配置只读候选目录和独立的投递目录。</p>:
      !v.items.length?<p>宿主尚未预授权任何候选服务。</p>:v.items.map(row=><EnrollmentRow key={row.candidate_id+':'+row.revision}
        row={row} delivery={v.delivery_available===true} userId={userId} recheck={()=>setCount(n=>n+1)} globalMaintenance={v.maintenance_scope==='all_managed_routes'} done={message=>{watching.current=true;setMsg(message);refresh();}}/>)}
    <button className={button} onClick={()=>{setMsg('');refresh();}}>刷新接入状态</button>
  </div>;
}
export function EnrollmentRow({row,userId,done,delivery,globalMaintenance=false,recheck}:{row:Row;delivery:boolean;recheck?:()=>void;userId:string;done:(m:string)=>void;globalMaintenance?:boolean}){
  const [chosen,setChosen]=useState<string[]>(row.state==='staged'?row.groups:row.required_groups),[busy,setBusy]=useState(false);
  const pending=useRef(false),live=useRef(true);
  useEffect(()=>{live.current=true;return()=>{live.current=false;};},[]);
  const last=row.last_proposal;
  const commonHeld=!delivery||row.revision===2147483647||
    last?.state==='queued'||last?.state==='uncertain'||(last?.state==='candidate_not_applied'&&row.revision<Number(last.revision));
  const next:Verb=row.state==='available'?'create':row.state==='retired'?'reenroll':'update';
  const stageOnly=row.auto_apply===undefined;
  const canChange=!commonHeld&&row.service_available&&(next==='reenroll'?
    row.allow_reenroll===true&&row.auto_apply==='retired_closed'&&row.active!=='active':
    stageOnly||row.auto_apply===(next==='create'?'ready':'applied'));
  const canRetire=!commonHeld&&row.state==='staged'&&(stageOnly?row.service_available:
    row.auto_apply==='applied'||row.auto_apply==='admission_unconfirmed');
  async function send(verb:Verb){
    if((verb==='retire'?!canRetire:!canChange)||pending.current)return;
    if(verb==='retire'&&!window.confirm('为「'+row.label+'」提交退役申请？只退役受管单点登录入口（专用入口将关闭），不停止、不删除原应用；申请并非即时生效。'+(globalMaintenance?'本次维护期间两项受管入口都会短暂关闭。':'')))return;
    if(verb==='reenroll'&&!window.confirm('为「'+row.label+'」重新申请自动登录？宿主将按本次所选的组重新核验并签发新授权。'+(globalMaintenance?'维护期间两项受管入口都会短暂关闭。':'')))return;
    pending.current=true;setBusy(true);
    let m='未能确认投递结果。请核对申请状态，不会自动重发。';
    try{
      const r=await fetch(base+'/proposals',{...opts,method:'POST',headers:{...headers(userId),'Content-Type':'application/json'},
        body:JSON.stringify({candidate_id:row.candidate_id,expected_revision:row.revision,verb,groups:verb==='retire'?[]:chosen})});
      if(r.status===202){const data=await r.json();if(data.state==='queued'&&data.applied===false)m='申请已投递，等待宿主处理；请根据后续运行状态确认结果。';}
      else if(r.status===409)m='候选或申请状态已变化，或该操作已送审。请按最新状态核对。';
      else if(r.status===401||r.status===403)m='会话或授权已变化，未确认送审。';
    }catch{/* ambiguous transport; never automatically retry a mutation */}
    if(live.current){pending.current=false;setBusy(false);done(m);}
  }
  return <article className="space-y-2 rounded-xl border border-slate-700 p-3">
    <h3 className="font-semibold"><bdi>{row.label}</bdi> · {row.adapter_id==='webmusic'?'webMusic':'qBittorrent'}</h3>
    <p>期望配置：{desired[row.state]} · 版本 {row.revision} · 组：{row.groups.join('、')||'无'}</p>
    <p>实际运行：{active[row.active]}。此状态不代表本次申请已生效。</p>
    {row.application_observation&&<p>应用探测：{appObservation[row.application_observation.state]} · {freshness[row.application_observation.freshness]}。仅为最近一次服务检测，不代表入口已授权或容器仍在运行。</p>}
    {row.auto_apply&&<p role="status">自动应用：{automatic[row.auto_apply]}。</p>}
    {last&&<p>最近申请：{verbs[last.verb]} · {last.state==='candidate_not_applied'&&!stageOnly?'已受理，运行结果见上方':phases[last.state]}{last.state==='rejected'?'（'+reasons[last.code!]+'）':''} · 基于版本 {last.expected_revision} · 组：{last.groups.join('、')||'无'}</p>}
    {last?.state==='uncertain'&&<p className="break-all">宿主核对编号：<code>{last.request_id}</code>。核对之前不会重复投递。</p>}
    {!row.service_available&&<p role="status">{row.service_match==='review_required'?
      '登录配置已变化，等待宿主重新审核。请核对地址、账号模式和访问组；旧授权不能用于当前配置。':
      row.service_match==='missing'?'原有服务实例已不存在。同名或重新发现的服务不会继承它的登录授权。':
      '找不到与宿主审核记录匹配的服务；请核对服务实例和登录配置。'}</p>}
    {row.state==='retired'&& !canChange&&<p>重新接入需要同一实例的宿主预授权和已确认关闭的入口，不能通过重建面板卡片恢复。</p>}
    <HostReview row={row} delivery={delivery} shared={globalMaintenance} recheck={recheck}/>
    {(canChange||canRetire)&&<fieldset disabled={busy} className="space-y-2"><legend>接入操作</legend>
      {canChange&&<>
      <div className="flex flex-wrap gap-3">{(row.adapter_id==='qbittorrent'?row.required_groups:row.allowed_groups).map(g=>
        <label key={g}><input type="checkbox" checked={chosen.includes(g)} disabled={row.required_groups.includes(g)}
          onChange={e=>setChosen(e.target.checked?[...chosen,g].sort():chosen.filter(x=>x!==g))}/> {g}{row.required_groups.includes(g)?'（必选）':''}</label>)}</div>
      <button className={button} disabled={next==='update'&&chosen.join()===row.groups.join()} onClick={()=>void send(next)}>{verbs[next]}</button></>}
      {canRetire&&<button className={button} onClick={()=>void send('retire')}>{verbs.retire}</button>}
    </fieldset>}
  </article>;
}
