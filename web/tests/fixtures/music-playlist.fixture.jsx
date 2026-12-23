import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {MusicLibraryBrowser} from '../../src/live-music';
import {LiveOwnerContext} from '../../src/store';

const root=createRoot(document.querySelector('#root'));
const render=(owner='alice',revision=1)=>flushSync(()=>root.render(
  <LiveOwnerContext.Provider value={owner}><MusicLibraryBrowser id="music" revision={revision} state="ready" initialShelf="playlists"/></LiveOwnerContext.Provider>
));
const body=()=>document.querySelector('#root').textContent;
const button=label=>[...document.querySelectorAll('button')].find(b=>b.textContent===label);
async function wait(fn){for(let n=0;n<300;n++){if(fn())return;await new Promise(r=>setTimeout(r,20));}throw Error('timeout: '+body());}
const ref='a'.repeat(64),nativeFetch=window.fetch.bind(window),requests=[];
let mode='tracks',unblock;
window.fetch=async(url,options)=>{
 if(!String(url).startsWith('/api/'))return nativeFetch(url,options);
 const path=new URL(url,location.href),params=path.searchParams, owner=options.headers.get('X-NAS-User-ID');
 const revision=options.headers.get('X-NAS-Service-Revision'), detail=params.get('detail_ref');
 if(path.pathname!=='/api/services/music/music-library'||params.get('shelf')!=='playlists'||params.get('offset')!=='0'||!revision)throw Error('unexpected request');
 requests.push({owner,revision,detail});
 let page={state:'ready',source:'local',next_offset:null,limited:false,items:[]};
 if(!detail){page.items=owner==='alice'?[{title:'My playlist',artist:'',detail_ref:ref},{title:'Legacy without ID',artist:''}]:[];}
 else {
  if(detail!==ref||params.get('source')!=='local')throw Error('unbound selection');
  if(mode==='tracks'){page.items=[{title:'Fixture song',artist:'Fixture artist'}];page.limited=true;}
  if(mode==='large'){page.items=Array.from({length:200},(_,i)=>({title:'Large song '+String(i+1).padStart(3,'0'),artist:''}));page.limited=true;}
  if(mode==='error')page={state:'unavailable'};
  if(mode==='slow'){await new Promise(r=>unblock=r);page.items=[{title:'Stale private song',artist:''}];}
 }
 return new Response(JSON.stringify(page),{headers:{'Content-Type':'application/json'}});
};
async function run(){
 render();await wait(()=>button('My playlist'));if(button('Legacy without ID'))throw Error('legacy row clickable');
 button('My playlist').click();await wait(()=>body().includes('Fixture song')&&body().includes('仅显示部分曲目'));
 button('返回歌单列表').click();await wait(()=>button('My playlist'));
 mode='large';button('My playlist').click();await wait(()=>body().includes('Large song 050')&&button('下一页'));
 const oneRead=requests.length;button('下一页').click();await wait(()=>body().includes('Large song 100')&&!body().includes('Large song 050'));
 button('下一页').click();await wait(()=>body().includes('Large song 150'));button('下一页').click();await wait(()=>body().includes('Large song 200')&&!button('下一页'));
 if(requests.length!==oneRead||!body().includes('最多返回 200 首'))throw Error('local-only detail pages must not refetch or hide cap');
 button('上一页').click();await wait(()=>body().includes('Large song 150'));button('返回歌单列表').click();await wait(()=>button('My playlist'));
 mode='empty';button('My playlist').click();await wait(()=>body().includes('歌单暂无曲目'));
 button('返回歌单列表').click();await wait(()=>button('My playlist'));
 mode='error';button('My playlist').click();await wait(()=>body().includes('当前来源不支持'));
 button('返回歌单列表').click();await wait(()=>button('My playlist'));
 mode='slow';button('My playlist').click();await wait(()=>unblock&&body().includes('正在读取'));
 render('bob',2);await wait(()=>body().includes('没有更多项目'));unblock();await new Promise(r=>setTimeout(r,60));
 if(body().includes('Stale private song')||body().includes('My playlist')||!requests.some(x=>x.owner==='bob'&&x.revision==='2'))throw Error('stale account/revision');
}
run().then(()=>nativeFetch('/__done',{method:'POST',body:'pass'})).catch(e=>nativeFetch('/__done',{method:'POST',body:String(e)}));
