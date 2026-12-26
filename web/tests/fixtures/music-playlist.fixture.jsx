import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {MusicLibraryBrowser, LiveLyrics} from '../../src/live-music';
import {LiveOwnerContext} from '../../src/store';

const root=createRoot(document.querySelector('#root'));
const render=(owner='alice',revision=1)=>flushSync(()=>root.render(
  <LiveOwnerContext.Provider value={owner}><MusicLibraryBrowser id="music" revision={revision} state="ready" initialShelf="playlists"/></LiveOwnerContext.Provider>
));
const body=()=>document.querySelector('#root').textContent;
const button=label=>[...document.querySelectorAll('button')].find(b=>b.textContent===label);
async function wait(fn){for(let n=0;n<300;n++){if(fn())return;await new Promise(r=>setTimeout(r,20));}throw Error('timeout: '+body());}
const ref='a'.repeat(64),nativeFetch=window.fetch.bind(window),requests=[];
let mode='tracks',unblock,lyricsMode='normal';
const lyricRef='b'.repeat(64);
const lines=Array.from({length:625},(_,i)=>({text:'Synthetic metadata row '+i,startMs:i*10}));
const renderLyrics=(owner='alice',revision=1,key=lyricRef)=>flushSync(()=>root.render(<LiveOwnerContext.Provider value={owner}><LiveLyrics lines={lines.slice(0,300)} playing={false} continuation={{id:'music',revision,ref:key,total:625}}/></LiveOwnerContext.Provider>));
window.fetch=async(url,options)=>{
 if(!String(url).startsWith('/api/'))return nativeFetch(url,options);
 const path=new URL(url,location.href),params=path.searchParams, owner=options.headers.get('X-NAS-User-ID');
 const revision=options.headers.get('X-NAS-Service-Revision'), detail=params.get('detail_ref');
 if(path.pathname!=='/api/services/music/music-library'||!revision)throw Error('unexpected request');
 const offset=Number(params.get('offset'));
 if(params.get('shelf')==='lyrics'){
  if(owner!=='alice'||revision!=='1'||detail!==lyricRef||![300,600].includes(offset)||params.has('source'))throw Error('wrong lyric scope');
  if(lyricsMode==='slow')await new Promise(r=>unblock=r); // intentionally ignores AbortSignal.
  const page={state:'ready',lyrics_ref:lyricsMode==='wrong'?'c'.repeat(64):lyricRef,lyrics_total:625,offset,
    lyrics:lines.slice(offset,offset+300),next_offset:offset+300<625?offset+300:null};
  return Response.json(page);
 }
 if(params.get('shelf')!=='playlists'||![0,100].includes(offset))throw Error('unexpected playlist request');
 requests.push({owner,revision,detail});
 let page={state:'ready',source:'local',next_offset:null,limited:false,items:[]};
 if(!detail){
  page.items=owner==='alice'?(offset===0?[{title:'My playlist',artist:'',detail_ref:ref},{title:'Legacy without ID',artist:''},...Array.from({length:98},(_,i)=>({title:'Playlist '+i,artist:''}))]:
      [{title:'Playlist beyond 100',artist:'',detail_ref:ref}]):[];
  page.next_offset=owner==='alice'&&offset===0?100:null;
 }
 else {
  if(detail!==ref||offset!==0||params.get('source')!=='local')throw Error('unbound selection');
  if(mode==='tracks'){page.items=[{title:'Fixture song',artist:'Fixture artist'}];page.limited=true;}
  if(mode==='large'){page.items=Array.from({length:200},(_,i)=>({title:'Large song '+String(i+1).padStart(3,'0'),artist:''}));page.limited=true;}
  if(mode==='error')page={state:'unavailable'};
  if(mode==='slow'){await new Promise(r=>unblock=r);page.items=[{title:'Stale private song',artist:''}];}
 }
 return new Response(JSON.stringify(page),{headers:{'Content-Type':'application/json'}});
};
async function run(){
 render();await wait(()=>button('My playlist'));if(button('Legacy without ID'))throw Error('legacy row clickable');
 button('下一页').click();await wait(()=>button('Playlist beyond 100'));
 button('Playlist beyond 100').click();await wait(()=>body().includes('Fixture song'));
 button('返回歌单列表').click();await wait(()=>button('Playlist beyond 100'));
 if(button('下一页'))throw Error('end of playlist catalogue was hidden or fabricated');
 button('上一页').click();await wait(()=>button('My playlist'));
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
 // Long lyrics remain a bounded preview until the user requests another page.
 renderLyrics();await wait(()=>body().includes('300 / 625')&&button('下一页歌词'));
 button('下一页歌词').click();await wait(()=>body().includes('Synthetic metadata row 599'));
 if(body().includes('Synthetic metadata row 624'))throw Error('lyrics leaked across requested page');
 button('下一页歌词').click();await wait(()=>body().includes('Synthetic metadata row 624'));
 if(!button('下一页歌词').disabled)throw Error('nonexistent lyric page');
 button('上一页歌词').click();await wait(()=>body().includes('Synthetic metadata row 599'));
 button('上一页歌词').click();await wait(()=>body().includes('Synthetic metadata row 299'));
 lyricsMode='wrong';button('下一页歌词').click();await wait(()=>body().includes('无法确认后续歌词'));
 if(body().includes('Synthetic metadata row 599'))throw Error('wrong document page shown');
 lyricsMode='slow';unblock=null;button('下一页歌词').click();await wait(()=>unblock);
 renderLyrics('bob',2,'c'.repeat(64));unblock();await new Promise(r=>setTimeout(r,80));
 if(body().includes('Synthetic metadata row 599')||body().includes('正在读取后续歌词'))throw Error('late lyric page restored after owner switch');

}
run().then(()=>nativeFetch('/__done',{method:'POST',body:'pass'})).catch(e=>nativeFetch('/__done',{method:'POST',body:String(e)}));
