import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {MusicControlPanel} from '../../src/music-control';
import {LiveOwnerContext} from '../../src/store';
import {CredentialDraftFields,useCredentialDraft} from '../../src/service-credential-fields';
function Draft(){const m={credential_fields:[{key:'token',label:'MCP Token',secret:true},{key:'native_token',label:'普通账号原生 API Token',secret:true}],credential_combinations:[['token'],['token','native_token']]};
 const draft=useCredentialDraft('user','fixture','webmusic',m);return <CredentialDraftFields draft={draft} disabled={false} onEdit={()=>{}}/>;}
const root=createRoot(document.querySelector('#root'));
let stage="start";
const render=(owner,rev=1)=>flushSync(()=>root.render(<LiveOwnerContext.Provider value={owner}><MusicControlPanel id="fixture" revision={rev}/></LiveOwnerContext.Provider>));
const text=()=>document.body.innerText;
const button=name=>[...document.querySelectorAll('button')].find(x=>x.textContent.trim()===name&&!x.disabled);
async function wait(fn){const start=Date.now();while(Date.now()-start<12000){const val=fn();if(val)return val;await new Promise(r=>setTimeout(r,30));}throw Error(stage+": "+text().slice(-600));}
async function run(){
 stage='credential opt-in';flushSync(()=>root.render(<Draft/>));const select=document.querySelector('select');
 if(select.value!=='token'||document.querySelectorAll('input[type=password]').length!==1)throw Error('MCP not default');
 select.value='native_token,token';select.dispatchEvent(new Event('change',{bubbles:true}));await wait(()=>text().includes('账号级')&&text().includes('不受 MCP 只读'));
 if(document.querySelectorAll('input[type=password]').length!==2)throw Error('missing separate credential');
 select.value='token';select.dispatchEvent(new Event('change',{bubbles:true}));await wait(()=>document.querySelectorAll('input[type=password]').length===1);
 stage='render';render('a');await wait(()=>button('读取原生账号队列'));if(text().includes('原生歌曲'))throw Error('unexpected fetched data');
 stage='read';button('读取原生账号队列').click();await wait(()=>text().includes('原生乙（#2）'));await wait(()=>text().includes('52. 原生歌曲 51（当前）'));
 stage='page';(await wait(()=>button('下一页'))).click();await wait(()=>text().includes('81. 原生歌曲 80'));
 stage='select';button('81. 原生歌曲 80').click();await wait(()=>text().includes('已更新播放队列'));await wait(()=>text().includes('81. 原生歌曲 80（当前）'));
 stage='shuffle';button('开启随机播放').click();await wait(()=>text().includes('不会自动重发'));if(button('开启随机播放'))throw Error('ambiguous retry exposed');
 await new Promise(r=>setTimeout(r,600));stage='switch account';render('b');button('读取原生账号队列').click();await wait(()=>text().includes('未启用。'));
 if(text().includes('原生乙')||text().includes('原生歌曲'))throw Error('cross-account queue');stage='old target';render('a',2);button('读取原生账号队列').click();await wait(()=>text().includes('不支持原生队列'));
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'})).catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
