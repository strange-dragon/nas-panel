import { configRevision } from './service-api';
import type { ServiceRecord } from './service-api';

export type BridgeService = Pick<ServiceRecord, 'id'|'config_revision'|'revision'|'public_url'|'adapter_id'>;
export type BridgeStatus = { supported:true; bound:boolean; binding_revision:string|null;
  service_revision:number; shared_instance:boolean; account_hint?:string|null };
export type BridgeLaunch = { action:string; ticket:string };

const record = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const revision = (value:unknown): value is string => typeof value === 'string'
  && /^[1-9][0-9]{0,18}$/.test(value) && BigInt(value)<2n**63n;
const invalid = (): never => { throw new Error('自动登录响应格式无效，请刷新服务。'); };

async function bridgeRequest(userId:string,path:string,method:'GET'|'POST',body?:unknown,signal?:AbortSignal,management=false):Promise<unknown> {
  const response=await fetch('/api/browser-bridge/'+path, {
    method, credentials:'same-origin',cache:'no-store',redirect:'error',signal,
    headers:{'X-NAS-User-ID':userId,...(management?{'X-NAS-Binding-View':'manage'}:{}),...(method==='POST'?{'Content-Type':'application/json'}:{})},
    ...(method==='POST'?{body:JSON.stringify(body)}:{}),
  });
  const data:unknown=await response.json().catch(()=>null);
  if (!response.ok) {
    const code=record(data)?data.error:null;
    if(code==='reauthentication_required') throw new Error('需要先重新登录面板以确认当前身份。');
    if(code==='binding_changed') throw new Error('服务或账号已变更，请刷新后重试。');
    if(code==='binding_conflict') throw new Error('此应用账号已存在绑定，不能用于独立账号自动登录。');
    if(code==='upstream_auth_bypassed') throw new Error('qBittorrent 对面板的访问地址绕过了原生认证，无法验证账号。请关闭对应的免认证规则后再绑定。');
    if(code==='login_rejected') throw new Error('应用未接受这组登录凭据，请检查用户名和密码。');
    if(code==='rate_limited') throw new Error('登录尝试过多，请稍后再试。');
    throw new Error('自动登录暂不可用，请检查服务绑定和代理配置。');
  }
  return data;
}

export async function bridgeStatus(userId:string,service:BridgeService,signal?:AbortSignal,management=false):Promise<BridgeStatus> {
  const d=await bridgeRequest(userId,'status/'+encodeURIComponent(service.id),'GET',undefined,signal,management);
  if(!record(d)||d.supported!==true||typeof d.bound!=='boolean'||d.service_revision!==configRevision(service)||
    typeof d.shared_instance!=='boolean'||(d.bound?!revision(d.binding_revision):d.binding_revision!==null)) return invalid();
  if(management && d.account_hint!==undefined && d.account_hint!==null && !(typeof d.account_hint==='string' &&
    /^[\p{L}\p{N}]…[\p{L}\p{N}]$/u.test(d.account_hint) && d.bound))return invalid();
  return d as BridgeStatus;
}

export async function bindBrowserAccount(userId:string,service:BridgeService,status:BridgeStatus,
  fields:{username:string;password:string;shared_instance_confirmed:boolean}):Promise<{binding_revision:string;verification_logout_confirmed:boolean}> {
  if(status.service_revision!==configRevision(service)||!fields.username.trim()||!fields.password||
     (status.shared_instance&&!fields.shared_instance_confirmed)) return invalid();
  const d=await bridgeRequest(userId,'bind','POST',{service_id:service.id,service_revision:configRevision(service),
    binding_revision:status.binding_revision,...fields});
  if(!record(d)||d.bound!==true||!revision(d.binding_revision)||typeof d.verification_logout_confirmed!=='boolean')return invalid();
  return {binding_revision:d.binding_revision,verification_logout_confirmed:d.verification_logout_confirmed};
}

export async function unbindBrowserAccount(userId:string,service:BridgeService,status:BridgeStatus):Promise<void>{
  if(!status.bound||!revision(status.binding_revision)||status.service_revision!==configRevision(service))return invalid();
  const d=await bridgeRequest(userId,'unbind','POST',{service_id:service.id,service_revision:configRevision(service),
    binding_revision:status.binding_revision});
  if(!record(d)||d.bound!==false) return invalid();
}

export async function prepareBrowserLaunch(userId:string,service:BridgeService):Promise<BridgeLaunch>{
  const d=await bridgeRequest(userId,'start','POST',{service_id:service.id,service_revision:configRevision(service)});
  if(!record(d)||typeof d.action!=='string'||typeof d.ticket!=='string'||!/^[A-Za-z0-9_-]{43}$/.test(d.ticket))return invalid();
  let target:URL;
  try{target=new URL(service.public_url||'');}catch{return invalid();}
  if(target.protocol!=='https:'||target.username||target.password||target.pathname!=='/'||target.search||target.hash||
    d.action!==target.origin+'/.nas-panel-bridge/redeem') return invalid();
  return {action:d.action,ticket:d.ticket};
}

/** Same tab POST, never put a ticket in URL, localStorage or an opener. */
export function submitBrowserLaunch(launch:BridgeLaunch,service:BridgeService):void{
  let target:URL;
  try{target=new URL(service.public_url||'');}catch{return invalid();}
  if(target.protocol!=='https:'||target.username||target.password||target.pathname!=='/'||target.search||target.hash||
     launch.action!==target.origin+'/.nas-panel-bridge/redeem'||!/^[A-Za-z0-9_-]{43}$/.test(launch.ticket))return invalid();
  const form=document.createElement('form');form.method='POST';form.action=launch.action;form.target='_self';
  form.style.display='none';
  const ticket=document.createElement('input');ticket.type='hidden';ticket.name='ticket';ticket.value=launch.ticket;
  form.append(ticket);document.body.append(form);form.submit();
}
