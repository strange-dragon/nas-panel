import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {ServiceCenter} from '../../src/services';

const root=createRoot(document.getElementById('root')),sid='a'.repeat(32),cid='b'.repeat(32),rid='e'.repeat(32);
const original=window.fetch.bind(window),respond=(data,status=200)=>Response.json(data,{status});
const service={id:sid,revision:7,adapter_id:'webmusic',icon:'box',name:'客厅音乐',public_url:'https://example.test',
  visibility:'members',credential_mode:'per-user',credentials_configured:false,health:{state:'unknown',status_code:null,checked_at:null,error:null}};
const row={candidate_id:cid,label:'客厅音乐',adapter_id:'webmusic',revision:4,state:'retired',groups:[],
  required_groups:['admin'],allowed_groups:['admin','family'],active:'inactive',service_available:true,service_match:'matched',
  allow_reenroll:false,auto_apply:'retired_closed',last_proposal:null};
const direct='https://example.test/',managed='/bridge-launch/'+sid;
let gets=0,lists=0,writes=0,user='owner',confirmed=false,failList=false,later=null;
const tick=ms=>new Promise(r=>setTimeout(r,ms));
window.confirm=()=>confirmed;
window.fetch=async(path,init={})=>{
  if(path==='/api/services'){lists++;if(new Headers(init.headers).get('X-NAS-User-ID')!==user)throw Error('stale registry owner');if(failList)return respond({},503);
    return respond({services:[{...service,url:row.active==='active'?managed:direct,browser_bridge:row.active==='active'}]});}
  if(path==='/api/integrations')return respond({integrations:[]});
  if(path==='/api/admin/sso-enrollment'){
    gets++;if(init.headers['X-NAS-User-ID']!==user||user!=='owner')throw Error('unexpected enrollment reader');
    if(later){const next=later;later=null;await next;}
    return respond({mode:'stage_only',delivery_available:true,items:[row]});}
  if(path==='/api/admin/sso-enrollment/proposals'){
    if(init.method!=='POST'||user!=='owner'||!confirmed)throw Error('unexpected proposal');
    const q=JSON.parse(init.body);
    if(q.verb!=='reenroll'||q.expected_revision!==4||q.candidate_id!==cid||q.groups.join()!=='admin,family')throw Error('incorrect proposal');
    writes++;row.last_proposal={request_id:rid,state:'queued',verb:'reenroll',expected_revision:4,groups:q.groups};
    return respond({state:'queued',applied:false},202);}
  if(String(path).startsWith('/api/'))return respond({},404);
  return original(path,init);
};
const button=t=>[...document.querySelectorAll('button')].find(e=>!e.disabled&&!e.closest('[hidden]')&&e.textContent.trim()===t);
const href=()=>[...document.querySelectorAll('a')].find(e=>e.textContent==='客厅音乐')?.getAttribute('href');
const wait=async(f,note)=>{for(let n=0;n<600;n++){let v=f();if(v)return v;await tick(30);}throw Error(note+'; '+document.body.innerText.slice(0,500));};
const show=(name,role)=>{user=name;flushSync(()=>root.render(<ServiceCenter user={{id:user,username:user,role,groups:[]}}/>));};
async function run(){
  show('member','member');await wait(()=>href()===direct,'member card');if(gets||button('应用单点登录接入'))throw Error('member can read admin catalog');
  show('owner','admin');(await wait(()=>button('查看可接入的单点登录实例'),'service card access')).click();
  const details=await wait(()=>[...document.querySelectorAll('article details')].find(e=>e.querySelector('summary')?.textContent==='宿主核对步骤与交接信息'),'ineligible candidate review');
  details.querySelector('summary').click();
  if(!details.open||!details.querySelector('textarea')?.value.includes(cid)||button('申请重新接入')||writes)
    throw Error('review exposed a grant or lost candidate reference');
  row.allow_reenroll=true; // The synthetic host, not the Panel, changed eligibility.
  const n=gets;button('重新核对宿主状态（只读）').click();
  await wait(()=>gets>n&&button('申请重新接入'),'read-only recheck of host decision');
  if(writes)throw Error('host review recheck submitted a mutation');
  (await wait(()=>button('申请重新接入'),'closed candidate')).click();if(writes)throw Error('cancelled reentry submitted');
  const family=[...document.querySelectorAll('section[aria-label="应用单点登录接入"] label')]
    .find(label=>label.textContent.trim()==='family')?.querySelector('input[type="checkbox"]:enabled');
  if(!family)throw Error('missing optional family group');
  family.click();
  confirmed=true;(await wait(()=>button('申请重新接入'),'reenrollment')).click();
  await wait(()=>writes===1&&document.body.innerText.includes('等待宿主处理'),'queued state');
  if(href()!==direct)throw Error('202 receipt advertised a grant');
  button('应用单点登录接入').click();
  Object.assign(row,{revision:5,state:'staged',groups:['admin','family'],auto_apply:'applied',active:'active',
    allow_reenroll:false,last_proposal:{...row.last_proposal,state:'candidate_not_applied',code:'ok',revision:5}});
  await wait(()=>href()===managed,'folded section did not follow completed request');
  button('应用单点登录接入').click();await wait(()=>document.body.innerText.includes('本次运行授权已验证'),'open applied view');
  await tick(150);const before=lists;
  button('刷新接入状态').click();await wait(()=>button('申请退役'),'unchanged view');
  if(lists!==before)throw Error('unchanged observation reloaded the whole registry');
  Object.assign(row,{state:'retired',revision:6,groups:[],active:'inactive',auto_apply:'retired_closed',last_proposal:null});
  failList=true;button('刷新接入状态').click();
  await wait(()=>document.body.innerText.includes('旧入口已隐藏'),'revoked + registry fetch failed');
  if(href())throw Error('stale enabled link left in DOM');
  failList=false;button('刷新').click();await wait(()=>href()===direct,'recovered card');
  let unblock;later=new Promise(r=>{unblock=r;});const count=gets;button('刷新接入状态').click();await wait(()=>gets>count,'pending admin read');
  show('member','member');unblock();await wait(()=>href()===direct,'switched account');await tick(80);
  if(button('应用单点登录接入')||document.body.innerText.includes('受管入口已关闭')||writes!==1)throw Error('account isolation');
}
run().then(()=>original('/__done',{method:'POST',body:'pass'})).catch(e=>original('/__done',{method:'POST',body:String(e)}));
