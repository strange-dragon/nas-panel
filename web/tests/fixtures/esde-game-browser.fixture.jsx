import React from 'react';
import {createRoot} from 'react-dom/client';
import {GameCatalogueButton} from '../../src/game-catalogue';
const root=createRoot(document.querySelector('#root'));
const text=()=>document.body.innerText, button=(t)=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===t);
async function wait(check){
  const start=Date.now();while(Date.now()-start<10000){const v=check();if(v)return v;await new Promise(r=>setTimeout(r,30));}
  throw Error('timeout: '+text().slice(-360));
}
async function run(){
  root.render(<GameCatalogueButton id="one" owner="test-owner" name="Fixture library" />);
  (await wait(()=>button('浏览完整游戏库'))).click();await wait(()=>document.querySelector('dialog:modal')&&button('Fixture Game'));
  button('我的收藏').click();await wait(()=>text().includes('当前筛选下没有个人收藏'));
  button('最近游玩').click();await wait(()=>text().includes('2026-12-20 16:00:00'));
  button('Fixture Game').click();await wait(()=>text().includes('safe detail only')&&text().includes('1 小时 2 分钟 3 秒'));
  button('加入我的收藏').click();await wait(()=>button('取消我的收藏')?.getAttribute('aria-pressed')==='true');
  button('返回游戏列表').click();await wait(()=>button('Fixture Game ★'));
  const recentCard=button('Fixture Game ★');button('我的收藏').click();
  (await wait(()=>button('我的收藏')?.getAttribute('aria-pressed')==='true' && button('Fixture Game ★')!==recentCard && button('Fixture Game ★'))).click();(await wait(()=>button('取消我的收藏'))).click();
  (await wait(()=>button('加入我的收藏'))).click();await wait(()=>text().includes('权限或游戏库已变更')&&!text().includes('safe detail only'));
  button('返回游戏列表').click();await wait(()=>text().includes('当前筛选下没有个人收藏'));button('关闭').click();
  await wait(()=>!document.querySelector('dialog'));
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'})).catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
