import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {ContinueWatchingCard} from '../../src/widgets';
import {LiveOwnerContext} from '../../src/store';
import {CredentialDraftFields,useCredentialDraft} from '../../src/service-credential-fields';
function Draft({mode}){
 const manifest={credential_fields:[{key:'token',label:'只读',secret:true},{key:'api_key',label:'API Key',secret:true},{key:'resume_token',label:'远程续播',secret:true}],
                 credential_combinations:[['token'],['api_key'],['resume_token']]};
 const draft=useCredentialDraft('a','test','jellyfin',manifest,mode);
 return <CredentialDraftFields draft={draft} disabled={false} onEdit={()=>{}}/>;
}
const root=createRoot(document.querySelector('#root'));
const library={id:'test',url:'https://jellyfin.example',jellyfin_server_id:'9'.repeat(32),recommendation_revision:3,
 recommendation_scope:'per-user',continue_state:'ready',continue:{id:'test:'+'8'.repeat(32),title:'Fixture movie',progress:42}};
const render=(owner,changes={})=>flushSync(()=>root.render(<LiveOwnerContext.Provider value={owner}><ContinueWatchingCard data={{...library,...changes}}/></LiveOwnerContext.Provider>));
const button=n=>[...document.querySelectorAll('button')].find(b=>b.textContent===n&&!b.disabled);
async function wait(fn){const start=Date.now();while(Date.now()-start<15000){if(fn())return;await new Promise(r=>setTimeout(r,20));}throw Error('Timeout: '+document.body.innerText);}
async function run(){
 flushSync(()=>root.render(<Draft mode="shared"/>));
 if(document.querySelector('option[value="resume_token"]'))throw Error('shared grant visible');
 flushSync(()=>root.render(<Draft mode="per-user"/>));
 const select=document.querySelector('select');if(select.value==='resume_token')throw Error('grant preselected');
 select.value='resume_token';select.dispatchEvent(new Event('change',{bubbles:true}));
 await wait(()=>document.querySelector('[role=note]')?.textContent.includes('替换你原来的只读采集凭据'));
 if(!document.querySelector('[role=note]').textContent.includes('不要填写管理员'))throw Error('no privilege warning');
 render('a');if(!document.querySelector('a[href*="details?id="]'))throw Error('missing fallback');
 if(button('在客厅电视续播'))throw Error('device preselected');
 button('选择续播设备').click();await wait(()=>button('在客厅电视续播'));button('在客厅电视续播').click();
 await wait(()=>document.body.innerText.includes('所选设备确认'));if(button('在客厅电视续播'))throw Error('ticket reused');
 button('选择续播设备').click();await wait(()=>button('在客厅电视续播'));button('在客厅电视续播').click();
 await wait(()=>document.body.innerText.includes('不会自动重发'));await new Promise(r=>setTimeout(r,250));
 render('b');if(document.body.innerText.includes('不会自动重发'))throw Error('account leak');
 button('选择续播设备').click();await wait(()=>document.body.innerText.includes('没有可选设备'));
 render('a',{recommendation_scope:'shared'});if(button('选择续播设备'))throw Error('shared control');
 render('a',{continue:null,last_completed:{id:'test:'+'8'.repeat(32),title:'Done'}});if(button('选择续播设备'))throw Error('finished control');
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'})).catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
