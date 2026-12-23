import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {ServiceCenter} from '../../src/services';
const root=createRoot(document.getElementById('root')),sid='a'.repeat(32), g='d'.repeat(32);
let who='admin',grant=null,reads=0,writes=0,version=0;
const service={id:sid,revision:5,config_revision:5,adapter_id:'qbittorrent',icon:'box',name:'Family downloads',url:'https://dl.test',public_url:'https://dl.test',visibility:'members',credential_mode:'shared',credentials_configured:true,health:{state:'unknown',status_code:null,checked_at:null,error:null}};
const original=window.fetch.bind(window),reply=o=>Response.json(o),text=()=>document.body.innerText;
window.fetch=async(input,init={})=>{
 const p=String(input);
 if(p==='/api/integrations')return reply({integrations:[]});
 if(p==='/api/services')return reply({services:[service]});
 if(p==='/api/services/'+sid+'/data')return reply({data:{state:'healthy',counts:{}}});
 if(p!=='/api/services/'+sid+'/shared-download-observation')return original(input,init);
 const h=new Headers(init.headers);
 if(who!=='admin'||h.get('X-NAS-User-ID')!=='admin'||h.get('X-NAS-Service-Revision')!=='5')throw Error('wrong scope');
 if(init.method==='PUT'){
  const b=JSON.parse(init.body);
  if(b.expected!==grant||b.enabled!==!grant||b.view!=="c".repeat(32))throw Error('not bound to current grant');
  grant=b.enabled?g:null;writes++;
 }else reads++;
 return reply({grant,view:"c".repeat(32),background:true,configured:true});
};
const button=t=>[...document.querySelectorAll('button')].find(e=>e.textContent.trim()===t&&!e.disabled);
async function wait(f){for(let i=0;i<500;i++){const v=f();if(v)return v;await new Promise(r=>setTimeout(r,30));}throw Error('No UI: '+text().slice(-600));}
function render(role){who=role;flushSync(()=>root.render(<ServiceCenter key={++version} user={{id:role,role,username:role,groups:[]}}/>));}
async function run(){
 render('admin');await wait(()=>button('查看数据'));if(reads||writes)throw Error('eager action');
 button('查看数据').click();await wait(()=>button('授权此共享实例无人登录采集'));
 if(!text().includes('不显示任务名称')||writes!==0||reads!==1)throw Error('consent missing');
 button('授权此共享实例无人登录采集').click();await wait(()=>button('撤销无人登录采集'));if(grant!==g||writes!==1)throw Error('grant not recorded');
 button('撤销无人登录采集').click();await wait(()=>button('授权此共享实例无人登录采集'));if(grant!==null||writes!==2)throw Error('grant still live');
 render('member');(await wait(()=>button('查看数据'))).click();await wait(()=>text().includes('数据摘要'));await new Promise(r=>setTimeout(r,150));
 if(text().includes('无人登录')||reads!==1||writes!==2)throw Error('member control or unexpected request');
}
run().then(()=>original('/__done',{method:'POST',body:'pass'})).catch(e=>original('/__done',{method:'POST',body:String(e)}));
