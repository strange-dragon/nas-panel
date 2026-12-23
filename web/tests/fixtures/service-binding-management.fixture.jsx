import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {ServiceCenter} from '../../src/services';

const root=createRoot(document.getElementById('root'));
let user='alice',version=0,starts=0,statusReads=0,mutations=0,delayed=false;
const sid='a'.repeat(32);
const binding={alice:{revision:'9007199254740993',hint:'a…1'},bob:{revision:'9007199254740998',hint:'b…1'}};
const service={id:sid,revision:5,adapter_id:'webmusic',icon:'box',name:'Music',url:'/bridge-launch/'+sid,public_url:'https://music.example.test',visibility:'members',credential_mode:'per-user',credentials_configured:false,browser_bridge:true,health:{state:'unknown',status_code:null,checked_at:null,error:null}};
const originalFetch=window.fetch.bind(window);
const reply=(o,s=200)=>Response.json(o,{status:s});
window.fetch=async(input,init={})=>{
 const path=String(input);
 if(path==='/api/integrations')return reply({integrations:[]});
 if(path==='/api/services')return reply({services:[service,{...service,id:'b'.repeat(32),name:'Other (not enabled)',browser_bridge:false,url:''}]});
 if(!path.startsWith('/api/browser-bridge/'))return originalFetch(input,init);
 if(init.headers['X-NAS-User-ID']!==user)throw Error('incorrect local owner');
 const b=binding[user];const rev=b?.revision??null;
 if(path==='/api/browser-bridge/status/'+sid && init.method==='GET'){
   statusReads++;if(init.headers['X-NAS-Binding-View']!=='manage')throw Error('wrong scope');
   const response=reply({supported:true,bound:!!b,binding_revision:rev,account_hint:b?.hint??null,service_revision:5,shared_instance:false});
   if(delayed){delayed=false;await new Promise(r=>setTimeout(r,300));}
   return response;
 }
 if(path.endsWith('/start')){starts++;throw Error('unexpected launch');}
 const data=JSON.parse(init.body);
 if(user!=='alice'||data.service_id!==sid||data.service_revision!==5||data.binding_revision!==rev||init.method!=='POST')throw Error('wrong management scope');
 if(path.endsWith('/bind')){
   if(!b||data.username!=='other2'||data.password!=='test-only-password'||data.shared_instance_confirmed!==false)throw Error('wrong replacement');
   binding.alice={hint:'o…2',revision:'9007199254740997'};mutations++;
   return reply({bound:true,binding_revision:binding.alice.revision,verification_logout_confirmed:true});
 }
 if(path.endsWith('/unbind')){binding.alice=null;mutations++;return reply({bound:false});}
 throw Error('unexpected route');
};
function render(owner){user=owner;version++;flushSync(()=>root.render(<ServiceCenter key={version} user={{id:user,username:user,role:'member',groups:[]}}/>));}
const button=t=>[...document.querySelectorAll('button')].find(e=>e.textContent.trim()===t&&!e.disabled);
async function wait(f){for(let i=0;i<500;i++){const v=f();if(v)return v;await new Promise(r=>setTimeout(r,30));}throw Error('UI did not settle: '+document.body.innerText.slice(-650));}
function input(field,val){Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(field,val);field.dispatchEvent(new Event('input',{bubbles:true}));}
const text=()=>document.body.innerText;
async function expand(){(await wait(()=>button('管理自动登录绑定'))).click();}
async function run(){
 render('alice');await wait(()=>button('管理自动登录绑定'));
 if(statusReads||document.querySelectorAll('button[aria-expanded]').length!==1)throw Error('unexpected eager management');
 await expand();await wait(()=>text().includes('a…1'));if(button('自动登录打开')||starts)throw Error('management must not launch');
 button('更换绑定账号').click();await wait(()=>button('取消更换'));button('取消更换').click();
 await wait(()=>button('更换绑定账号'));if(mutations)throw Error('cancel wrote');
 button('更换绑定账号').click();await wait(()=>button('取消更换'));
 const region=document.querySelector('section[aria-label="自动登录"]'),fields=region.querySelectorAll('input');
 input(fields[0],'other2');input(fields[1],'test-only-password');
 (await wait(()=>button('验证并更换绑定'))).click();await wait(()=>text().includes('o…2'));
 if(text().includes('test-only-password')||mutations!==1)throw Error('bad replacement');
 let confirmed=false;window.confirm=()=>confirmed;
 button('解除绑定').click();await wait(()=>button('解除绑定'));if(mutations!==1)throw Error('unconfirmed revoke');
 confirmed=true;button('解除绑定').click();await wait(()=>text().includes('尚未绑定应用账号'));if(mutations!==2)throw Error('wrong number of writes');
 render('bob');await expand();await wait(()=>text().includes('b…1'));button('收起绑定管理').click();
 await wait(()=>button('管理自动登录绑定'));delayed=true;const before=statusReads;await expand();await wait(()=>statusReads>before);
 render('alice');await expand();await wait(()=>text().includes('尚未绑定应用账号'));await new Promise(r=>setTimeout(r,450));
 if(text().includes('b…1')||starts||mutations!==2||location.pathname!=='/')throw Error('stale account or unexpected side effect');
}
run().then(()=>originalFetch('/__done',{method:'POST',body:'pass'})).catch(e=>originalFetch('/__done',{method:'POST',body:String(e)}));
