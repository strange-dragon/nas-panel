import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {MusicControlPanel} from '../../src/music-control';
import {LiveOwnerContext} from '../../src/store';
import {CredentialDraftFields,useCredentialDraft} from '../../src/service-credential-fields';
function Draft(){const m={credential_fields:[{key:'token',label:'MCP',secret:true},{key:'native_token',label:'队列',secret:true},{key:'native_library_token',label:'曲库授权',secret:true}],credential_combinations:[['token'],['token','native_token'],['token','native_library_token']]};
 const d=useCredentialDraft('a','fixture','webmusic',m);return <CredentialDraftFields draft={d} disabled={false} onEdit={()=>{}}/>;}
const root=createRoot(document.querySelector('#root'));let stage='initial';
const render=(user,rev=1)=>flushSync(()=>root.render(<LiveOwnerContext.Provider value={user}><MusicControlPanel id="fixture" revision={rev}/></LiveOwnerContext.Provider>));
const text=()=>document.body.innerText;
const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name&&!b.disabled);
async function wait(fn){const start=Date.now();while(Date.now()-start<16000){const value=fn();if(value)return value;await new Promise(r=>setTimeout(r,30));}throw Error(stage+': '+text().slice(-300));}
async function search(){
 const detail=[...document.querySelectorAll('details')].find(d=>d.querySelector('summary')?.textContent.includes('本地曲库点播'));
 if(!detail.open)detail.querySelector('summary').click();
 const i=detail.querySelector('input');Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(i,'local');
 i.dispatchEvent(new Event('input',{bubbles:true}));(await wait(()=>button('搜索本地歌曲'))).click();
}
async function run(){
 stage='grant';flushSync(()=>root.render(<Draft/>));const sel=document.querySelector('select');
 if(sel.value!=='token')throw Error('wrong default');
 sel.value='native_token,token';sel.dispatchEvent(new Event('change',{bubbles:true}));await wait(()=>text().includes('不允许搜索本地曲库'));
 sel.value='native_library_token,token';sel.dispatchEvent(new Event('change',{bubbles:true}));await wait(()=>text().includes('额外允许搜索服务器本地索引'));
 stage='search';render('a');await search();await wait(()=>text().includes('Native Account（#8）'));await wait(()=>button('Local song 49'));
 stage='page';button('下一页').click();(await wait(()=>button('Local song 55'))).click();await wait(()=>text().includes('插入并选中《Local song 55》'));
 stage='unknown';await search();(await wait(()=>button('下一页'))).click();(await wait(()=>button('Local song 55'))).click();await wait(()=>text().includes('不会自动重发'));
 await new Promise(r=>setTimeout(r,500));if(button('Local song 55'))throw Error('ambiguous retry exposed');
 stage='queue-only account';render('b');await search();await wait(()=>text().includes('尚未授权本地曲库'));if(text().includes('Native Account'))throw Error('account state retained');
 stage='read-only player';render('a',2);await search();await wait(()=>text().includes('仅可查看搜索结果'));if(button('Local song 0'))throw Error('read-only entry clickable');
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'})).catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
