import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {MusicSourceProvider} from '../../src/music-source';
import {MusicControlPanel} from '../../src/music-control';
import {LiveOwnerContext} from '../../src/store';
import {CredentialDraftFields,useCredentialDraft} from '../../src/service-credential-fields';
function Draft(){
 const model={credential_fields:[{key:'token',label:'MCP',secret:true},{key:'native_plugin_token',label:'云音桥授权',secret:true}],
 credential_combinations:[['token'],['token','native_plugin_token']]};
 const d=useCredentialDraft('a','fixture','webmusic',model);return <CredentialDraftFields draft={d} disabled={false} onEdit={()=>{}}/>;
}
const root=createRoot(document.querySelector('#root'));let stage='initial';
const render=(user,rev=1)=>flushSync(()=>root.render(<LiveOwnerContext.Provider value={user}>
 <MusicSourceProvider key={JSON.stringify([user,rev])}><MusicControlPanel id="fixture" revision={rev}>MCP fixture song</MusicControlPanel></MusicSourceProvider>
 </LiveOwnerContext.Provider>));
const text=()=>document.body.innerText;
const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name&&!b.disabled);
async function wait(fn){const start=Date.now();while(Date.now()-start<12000){const v=fn();if(v)return v;await new Promise(r=>setTimeout(r,30));}throw Error(stage);}
async function open(user='a',rev=1){
 render(user,rev);(await wait(()=>button('原生账号播放器'))).click();
 await wait(()=>text().includes('原生账号：'));
 if(user==='a')(await wait(()=>button('打开云音桥在线曲库'))).click();
}
async function search(){
 const input=await wait(()=>document.querySelector('input[aria-label="在线搜索"]'));
 Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,'cloud');
 input.dispatchEvent(new Event('input',{bubbles:true}));
 (await wait(()=>button('搜索在线歌曲'))).click();
}
async function run(){
 stage='explicit grant';flushSync(()=>root.render(<Draft/>));const select=document.querySelector('select');
 if(select.value!=='token')throw Error(stage);
 select.value='native_plugin_token,token';select.dispatchEvent(new Event('change',{bubbles:true}));
 await wait(()=>text().includes('不修改网易云收藏'));
 stage='plugin search';await open();if(text().includes('MCP fixture song')||button('打开本地曲库'))throw Error(stage);
 await search();await wait(()=>button('Cloud hit'));await wait(()=>text().includes('♥ 已收藏')&&text().includes('Cloud provider'));
 if(button('收藏')||button('取消收藏'))throw Error('unexpected write');
 await wait(()=>text().includes('跳过 1 条本地文件结果'));
 stage='playlist pages';button('读取网易云歌单').click();(await wait(()=>button('My large playlist'))).click();
 await wait(()=>text().includes('实际返回 257 首')&&text().includes('上游报告 260 首'));
 for(let i=0;i<5;i++){
  (await wait(()=>button('下一页'))).click();await wait(()=>text().includes('位置 '+(1+(i+1)*40)));
 }
 await wait(()=>button('Cloud song 201'));
 stage='play success';const list=document.querySelector('section[aria-label="云音桥在线曲库"] ol');list.scrollTop=84;const scroll=list.scrollTop;button('Cloud song 201').click();await wait(()=>text().includes('已更新《Cloud song 201》的队列'));
 if(!text().includes('位置 201')||document.querySelector('section[aria-label="云音桥在线曲库"] ol')!==list||list.scrollTop!==scroll)throw Error('lost playlist page/scroll: '+text().slice(-100)+' / same '+(document.querySelector('section[aria-label="云音桥在线曲库"] ol')===list)+' / scroll '+list.scrollTop+' vs '+scroll);
 stage='expired snapshot changed playlist';(await wait(()=>button('Cloud song 201'))).click();
 await wait(()=>text().includes('已更新页面，请重新选曲'));
 if(!text().includes('位置 201')||document.querySelector('section[aria-label="云音桥在线曲库"] ol')!==list||list.scrollTop!==scroll)throw Error('lost page on changed snapshot');
 stage='explicit reconfirm';(await wait(()=>button('Cloud song 201'))).click();
 await wait(()=>text().includes('已更新《Cloud song 201》的队列'));
 stage='withdrawn provider';(await wait(()=>button('刷新当前页'))).click();
 await wait(()=>!text().includes('Cloud song 201')&&text().includes('账号、曲目、歌单或播放器已变化'));
 stage='different target same title';await search();(await wait(()=>button('Cloud hit'))).click();await wait(()=>text().includes('账号、曲目、歌单或播放器已变化'));
 stage='ambiguous no replay';(await wait(()=>button('Cloud hit'))).click();await wait(()=>text().includes('不会自动重发'));
 await new Promise(r=>setTimeout(r,400));if(button('Cloud hit')||!text().includes('Cloud hit')||document.querySelector('input[aria-label="在线搜索"]').value!=='cloud')throw Error(stage);
 stage='ambiguous write with changed provider identity';
 (await wait(()=>button('刷新当前页'))).click();(await wait(()=>button('Cloud hit'))).click();
 await wait(()=>text().includes('不会自动重发')&&!text().includes('Cloud hit'));
 stage='concurrent recovery abort';let reopening=false;
 const original=window.fetch.bind(window);
 window.fetch=(url,opts)=>{if(typeof url==='string'&&url.endsWith('/plugin/playlist')&&JSON.parse(opts.body).playlistKey){reopening=true;return original(url,{...opts,signal:undefined});}return original(url,opts);};
 (await wait(()=>button('读取网易云歌单'))).click();(await wait(()=>button('My large playlist'))).click();await wait(()=>reopening);
 stage='cross-account';await open('b');await new Promise(r=>setTimeout(r,650));if(button('打开云音桥在线曲库')||text().includes('Cloud provider')||text().includes('Cloud hit'))throw Error(stage);
 stage='mismatched result';await open('a',2);await search();await wait(()=>text().includes('账号、曲目、歌单或播放器已变化'));
 if(text().includes('Cloud hit'))throw Error(stage);
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'})).catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
