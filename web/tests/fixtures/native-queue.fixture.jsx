import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {MusicSourceProvider} from '../../src/music-source';
import {MusicControlPanel} from '../../src/music-control';
import {LiveOwnerContext} from '../../src/store';
import {CredentialDraftFields,useCredentialDraft} from '../../src/service-credential-fields';
function Draft(){const m={credential_fields:[{key:'token',label:'MCP Token',secret:true},{key:'native_token',label:'普通账号原生 API Token',secret:true},{key:'native_scoped_token',label:'自选原生权限',secret:true},{key:'native_scopes',label:'额外权限',secret:false}],credential_combinations:[['token'],['token','native_token'],['token','native_scoped_token','native_scopes']]};
 const draft=useCredentialDraft('user','fixture','webmusic',m);return <CredentialDraftFields draft={draft} disabled={false} onEdit={()=>{}}/>;}
const root=createRoot(document.querySelector('#root'));
let stage="start",poll=null;
const timer=window.setInterval.bind(window);
window.setInterval=(fn,ms,...args)=>{if(ms===15000){poll=fn;return timer(fn,60000,...args);}return timer(fn,ms,...args);};
const render=(owner,rev=1)=>flushSync(()=>root.render(<LiveOwnerContext.Provider value={owner}><MusicSourceProvider key={JSON.stringify([owner,rev])}><MusicControlPanel id="fixture" revision={rev}>MCP测试账号甲的曲目</MusicControlPanel></MusicSourceProvider></LiveOwnerContext.Provider>));
const text=()=>document.body.innerText;
const button=name=>[...document.querySelectorAll('button')].find(x=>x.textContent.trim()===name&&!x.matches(':disabled'));
async function wait(fn){const start=Date.now();while(Date.now()-start<12000){const val=fn();if(val)return val;await new Promise(r=>setTimeout(r,30));}throw Error(stage+": "+text().slice(-600));}
async function run(){
 stage='credential opt-in';flushSync(()=>root.render(<Draft/>));const select=document.querySelector('select');
 if(select.value!=='token'||document.querySelectorAll('input[type=password]').length!==1)throw Error('MCP not default');
 select.value='native_token,token';select.dispatchEvent(new Event('change',{bubbles:true}));await wait(()=>text().includes('账号级')&&text().includes('不受 MCP 只读'));
 if(document.querySelectorAll('input[type=password]').length!==2)throw Error('missing separate credential');
 select.value='token';select.dispatchEvent(new Event('change',{bubbles:true}));await wait(()=>document.querySelectorAll('input[type=password]').length===1);
 select.value='native_scoped_token,native_scopes,token';select.dispatchEvent(new Event('change',{bubbles:true}));
 const box=t=>[...document.querySelectorAll('label')].find(l=>l.textContent.includes(t))?.querySelector('input[type=checkbox]');
 await wait(()=>box('本地曲库搜索和点播'));if(!box('本地收藏').disabled||[...document.querySelectorAll('[type=checkbox]')].some(el=>el.checked))throw Error('silent scopes');
 box('本地曲库搜索和点播').click();await wait(()=>!box('本地收藏').disabled);box('本地收藏').click();box('云音桥在线搜索').click();await wait(()=>box('云音桥在线搜索').checked&&box('本地收藏').checked);
 box('本地曲库搜索和点播').click();await wait(()=>!box('本地收藏').checked&&box('本地收藏').disabled&&box('云音桥在线搜索').checked);
 stage='render';render('a');await wait(()=>button('原生账号播放器'));if(!text().includes('MCP测试账号甲的曲目'))throw Error('missing MCP track');if(text().includes('原生歌曲'))throw Error('unexpected fetched data');
 stage='read';button('原生账号播放器').click();await wait(()=>text().includes('原生乙（#2）'));await wait(()=>text().includes('52. 原生歌曲 51（当前）'));
 if(text().includes('MCP测试账号甲的曲目')||button('读取播放控制')||!text().includes('正在播放：原生歌曲 51'))throw Error('mixed accounts');
 stage='device read';button('读取活动播放客户端').click();await wait(()=>text().includes('客厅播放客户端 · web'));
 if(!text().includes('原生歌曲 51')||!text().includes('不代表实际声卡或音箱'))throw Error('queue changed or device mislabelled');
 stage='wrong device account';button('刷新活动播放客户端').click();await wait(()=>text().includes('原生账号已变化，请刷新原生播放队列'));
 if(text().includes('Mismatched device')||text().includes('客厅播放客户端'))throw Error('stale or other account device');
 stage='device failure';button('读取活动播放客户端').click();await wait(()=>text().includes('暂时无法读取活动播放客户端'));
 if(!text().includes('原生歌曲 51'))throw Error('device error hid queue');
 stage='device expiry';button('读取活动播放客户端').click();await wait(()=>text().includes('客厅播放客户端 · web'));
 await wait(()=>text().includes('播放客户端信息已过期，请刷新。'));
 if(text().includes('客厅播放客户端'))throw Error('expired label');
 stage='page';(await wait(()=>button('下一页'))).click();await wait(()=>text().includes('81. 原生歌曲 80'));
 stage='select';button('81. 原生歌曲 80').click();await wait(()=>text().includes('已接受播放操作'));await wait(()=>text().includes('81. 原生歌曲 80（当前）'));
 stage='renderer clock';poll();await wait(()=>text().includes('进度 0:24 / 1:00'));
 stage='native sources';button('打开本地曲库').click();await wait(()=>text().includes('只搜索 webMusic'));button('打开云音桥在线曲库').click();
 await wait(()=>text().includes('只展示当前原生账号')&&!text().includes('只搜索 webMusic'));if(!button('暂停'))throw Error('controls disappeared on source switch');
 stage='transport';for(const name of ['暂停','播放','上一首','下一首']){
   const prev=await wait(()=>button(name));prev.click();await wait(()=>!document.body.contains(prev));await wait(()=>button('上一首'));
 }
 for(const [label,value] of [['应用音量',77],['跳到此处',33000]]){
   const input=[...document.querySelectorAll('input[type=range]')].find(i=>Number(i.max)===(label==='应用音量'?100:60000));
   Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,String(value));
   input.dispatchEvent(new Event('input',{bubbles:true}));const prev=await wait(()=>button(label));prev.click();
   await wait(()=>!document.body.contains(prev));await wait(()=>button('上一首'));
 }
 if(!text().includes('只展示当前原生账号'))throw Error('transport closed the open library');
 button('返回原生播放队列').click();await wait(()=>button('开启随机播放'));stage='shuffle';button('开启随机播放').click();await wait(()=>text().includes('不会自动重发'));if(button('开启随机播放'))throw Error('ambiguous retry exposed');
 await new Promise(r=>setTimeout(r,600));stage='switch account';render('b');button('原生账号播放器').click();await wait(()=>text().includes('未启用。'));
 if(text().includes('原生乙')||text().includes('原生歌曲'))throw Error('cross-account queue');stage='old target';render('a',2);button('原生账号播放器').click();await wait(()=>text().includes('不支持原生队列'));
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'})).catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
