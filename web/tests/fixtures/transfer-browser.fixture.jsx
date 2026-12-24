import React from 'react';
import {createRoot} from 'react-dom/client';
import {TransferCard} from '../../src/widgets';
import {LiveOwnerContext} from '../../src/store';
const root=createRoot(document.querySelector('#root'));
const service = {id: 'one', name: 'Test downloader', adapter_id: 'aria2', widgets:['transfer-list']};
const render = services => root.render(<LiveOwnerContext.Provider value="scope-fixture">
  <TransferCard services={services} sample={{clients:[]}} pin="one" />
</LiveOwnerContext.Provider>);
const text = () => document.body.innerText;
const button = t => [...document.querySelectorAll('button')].find(b => b.textContent.includes(t));
async function wait(f, timeout=10000) {
  const start=Date.now();
  while (Date.now()-start < timeout) {
    const r=f(); if(r) return r;
    await new Promise(r=>setTimeout(r,25));
  }
  throw Error('timeout: '+text().slice(-400));
}
async function run() {
  render([service, {...service,id:'two',name:'Other downloader'}]);
  (await wait(()=>button('查看全部任务'))).click();
  await wait(()=>document.querySelector('dialog:modal') && text().includes('first-task'));
  // Leave the current page open; the second upstream response must update the same dialog.
  await wait(()=>text().includes('67%'),17000);
  if (text().includes('Other downloader')) throw Error('pin escaped');
  button('下一页').click();
  await wait(()=>text().includes('second-task') && !text().includes('first-task'));
  button('上一页').click();
  await wait(()=>text().includes('first-task'));
  const select=document.querySelector('select');
  function filter(name) {select.value=name;select.dispatchEvent(new Event('change',{bubbles:true}));}
  filter('paused');
  await wait(()=>text().includes('本段没有匹配项') && !text().includes('first-task'));
  button('下一页').click();
  await wait(()=>text().includes('paused-task') && text().includes('已暂停'));
  filter('complete');
  await wait(()=>text().includes('已发现入库文件') && text().includes('本批媒体记录暂未匹配')
    && text().includes('未取得可验证的文件路径') && text().includes('未发现不代表入库失败'));
  document.querySelector('button[aria-label="检查入库：unconfirmed-task"]').click();
  await wait(()=>document.querySelector('button[aria-label="检查入库：unconfirmed-task"]')?.closest('li')?.textContent.includes('已发现入库文件'));
  button('检查下一批').click();
  await wait(()=>text().includes('本批媒体记录暂未匹配'));
  filter('error');
  await wait(()=>text().includes('上游拒绝了当前凭据') && !text().includes('imported-task'));
  filter('all');
  await wait(()=>text().includes('first-task'));
  render([]);
  await wait(()=>!document.querySelector('dialog') && !text().includes('first-task') && !button('查看全部任务'));
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'}))
.catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
