import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {MusicControlPanel} from '../../src/music-control';
import {LiveOwnerContext} from '../../src/store';
const root=createRoot(document.querySelector('#root'));
let stage="start";
const render=(owner,rev=1)=>flushSync(()=>root.render(<LiveOwnerContext.Provider value={owner}><MusicControlPanel id="fixture" revision={rev}/></LiveOwnerContext.Provider>));
const text=()=>document.body.innerText;
const button=name=>[...document.querySelectorAll('button')].find(x=>x.textContent.trim()===name&&!x.disabled);
async function wait(fn){const start=Date.now();while(Date.now()-start<12000){const val=fn();if(val)return val;await new Promise(r=>setTimeout(r,30));}throw Error(stage+": "+text().slice(-600));}
async function run(){
 stage='unsupported';render('old'); (await wait(()=>button('读取播放控制'))).click();await wait(()=>text().includes('没有提供 v1'));
 if(button('播放'))throw Error('unsupported player exposes control');
 stage='read target';render('a');(await wait(()=>button('读取播放控制'))).click();await wait(()=>text().includes('Fixture Player'));
 stage='submit';(await wait(()=>button('播放'))).click();await wait(()=>text().includes('无法确认操作结果'));
 await wait(()=>text().includes('已接受指令')); // one POST, then receipt GET only
 stage='revision change';render('a',2);(await wait(()=>button('读取播放控制'))).click();await wait(()=>text().includes('没有已连接'));
 stage='account change';render('b');(await wait(()=>button('读取播放控制'))).click();await wait(()=>text().includes('请在服务中心设置你自己的'));
 if(text().includes('Fixture Player')||text().includes('已接受指令'))throw Error('cross-account state leak');
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'})).catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
