import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {MusicSourceProvider} from '../../src/music-source';
import {MusicControlPanel} from '../../src/music-control';
import {LiveOwnerContext} from '../../src/store';
import {CredentialDraftFields,useCredentialDraft} from '../../src/service-credential-fields';
function Draft(){const m={credential_fields:[{key:'token',label:'MCP',secret:true},{key:'native_token',label:'队列',secret:true},{key:'native_library_token',label:'曲库授权',secret:true},{key:'native_local_favorite_token',label:'本地收藏授权',secret:true}],credential_combinations:[['token'],['token','native_token'],['token','native_library_token'],['token','native_local_favorite_token']]};
 const d=useCredentialDraft('a','fixture','webmusic',m);return <CredentialDraftFields draft={d} disabled={false} onEdit={()=>{}}/>;}
const root=createRoot(document.querySelector('#root'));let stage='initial';
const render=(user,rev=1)=>flushSync(()=>root.render(<LiveOwnerContext.Provider value={user}><MusicSourceProvider key={JSON.stringify([user,rev])}><MusicControlPanel id="fixture" revision={rev}>MCP测试账号甲的曲目</MusicControlPanel></MusicSourceProvider></LiveOwnerContext.Provider>));
const text=()=>document.body.innerText;
const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name&&!b.disabled);
async function wait(fn){const start=Date.now();while(Date.now()-start<16000){const value=fn();if(value)return value;await new Promise(r=>setTimeout(r,30));}throw Error(stage+': '+text().slice(-300));}
async function search(){
 if(!document.querySelector('section[aria-label=本地曲库点播]'))(await wait(()=>button('打开本地曲库'))).click();
 const detail=await wait(()=>document.querySelector('section[aria-label=本地曲库点播]'));
 const i=detail.querySelector('input');Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(i,'local');
 i.dispatchEvent(new Event('input',{bubbles:true}));(await wait(()=>button('搜索本地歌曲'))).click();
}
async function run(){
 stage='grant';flushSync(()=>root.render(<Draft/>));const sel=document.querySelector('select');
 if(sel.value!=='token')throw Error('wrong default');
 sel.value='native_token,token';sel.dispatchEvent(new Event('change',{bubbles:true}));await wait(()=>text().includes('不允许搜索本地曲库'));
 sel.value='native_library_token,token';sel.dispatchEvent(new Event('change',{bubbles:true}));await wait(()=>text().includes('额外允许搜索服务器本地索引'));
 if(text().includes('不操作网易云等插件的红心'))throw Error('favorite silently granted');
 sel.value='native_local_favorite_token,token';sel.dispatchEvent(new Event('change',{bubbles:true}));await wait(()=>text().includes('不操作网易云等插件的红心'));
 stage='search';render('a');button('原生账号播放器').click();await search();await wait(()=>text().includes('Native Account（#8）'));await wait(()=>button('Local song 49'));
 if(text().includes('MCP测试账号甲的曲目')||button('读取播放控制')||button('收藏'))throw Error('mixed accounts');
 stage='page';button('下一页').click();(await wait(()=>button('Local song 55'))).click();await wait(()=>text().includes('插入并选中《Local song 55》'));
 if(!text().includes('第 2 页')||!text().includes('Local song 55'))throw Error('lost page after play');
 stage='unknown';await search();(await wait(()=>button('下一页'))).click();(await wait(()=>button('Local song 55'))).click();await wait(()=>text().includes('不会自动重发'));
 await new Promise(r=>setTimeout(r,500));if(!text().includes('第 2 页')||!text().includes('Local song 55')||button('Local song 55'))throw Error('ambiguous retry exposed');
 stage='queue-only account';render('b');button('原生账号播放器').click();await wait(()=>text().includes('原生账号：乙'));if(button('打开本地曲库'))throw Error('queue-only token exposed library');if(text().includes('Native Account'))throw Error('account state retained');
 stage='read-only player';render('a',2);button('原生账号播放器').click();await search();await wait(()=>text().includes('仅可查看搜索结果'));if(button('Local song 0'))throw Error('read-only entry clickable');
 stage='search account changes';render('a',3);button('原生账号播放器').click();await search();await wait(()=>text().includes('账号或播放器已变化'));if(text().includes('Local song 0'))throw Error('cross-account search leak');
 stage='favorite without player';render('a',4);button('原生账号播放器').click();await search();
 (await wait(()=>document.querySelector('button[aria-label="收藏Local song 0"]:not(:disabled)'))).click();await wait(()=>text().includes('Native Account 已收藏《Local song 0》'));
 await search();(await wait(()=>document.querySelector('button[aria-label="取消收藏Local song 0"]:not(:disabled)'))).click();await wait(()=>text().includes('Native Account 已取消收藏《Local song 0》'));
 await search();(await wait(()=>document.querySelector('button[aria-label="收藏Local song 0"]:not(:disabled)'))).click();await wait(()=>text().includes('不会自动重发'));
 if(text().includes('Native Account 已收藏')||document.querySelector('button[aria-label="收藏Local song 0"]'))throw Error('wrong user or retry exposed');
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'})).catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
