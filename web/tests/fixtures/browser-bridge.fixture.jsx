import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {BrowserBridgePanel} from '../../src/browser-bridge-panel';
const root=createRoot(document.querySelector('#root'));
const service={id:'fixture',revision:9,config_revision:5,adapter_id:'webmusic',public_url:'https://music.r09.test'};
let submitted=[];
HTMLFormElement.prototype.submit=function(){submitted.push({action:this.action,method:this.method,ticket:new FormData(this).get('ticket')});this.remove();};
function render(user){flushSync(()=>root.render(<BrowserBridgePanel enabled userId={user} service={service}/>));}
const button=t=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===t&&!b.disabled);
async function wait(fn){const start=Date.now();for(;Date.now()-start<12000;){const val=fn();if(val)return val;await new Promise(r=>setTimeout(r,30));}throw Error(document.body.innerText.slice(-700));}
function set(input,value){Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,value);input.dispatchEvent(new Event('input',{bubbles:true}));}
async function run(){
 render('alice');await wait(()=>document.body.innerText.includes('尚未绑定'));
 const input=document.querySelectorAll('input');set(input[0],'fixture-user');set(input[1],'fixture-password');
 (await wait(()=>button('验证并绑定'))).click();await wait(()=>document.body.innerText.includes('应用账号已绑定'));
 if(document.body.innerText.includes('fixture-password'))throw Error('password visible');
 (await wait(()=>button('自动登录打开'))).click();
 await wait(()=>submitted.length===1);
 if(submitted[0].action!=='https://music.r09.test/.nas-panel-bridge/redeem'||submitted[0].method!=='post'||submitted[0].ticket!=='a'.repeat(43))throw Error('wrong launch');
 (await wait(()=>button('自动登录打开'))).click(); // second launch intentionally returns late
 render('bob');await wait(()=>document.body.innerText.includes('尚未绑定'));
 await new Promise(r=>setTimeout(r,900));
 if(submitted.length!==1)throw Error('stale account submitted a launch');
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'})).catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
