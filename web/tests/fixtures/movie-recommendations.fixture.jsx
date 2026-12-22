import React from 'react';
import {createRoot} from 'react-dom/client';
import {WIDGETS} from '../../src/widgets';
import {LiveOwnerContext,setSnapshot} from '/fixture-media-store';
const root=createRoot(document.querySelector('#root'));
const snapshot=(revision,scope,services,owner='watcher')=>{
 const instances=services.map(id=>({id,name:id,url:'https://movies.test/'+id,jellyfin_server_id:'f'.repeat(32),state:'ready',
   recommendation_scope:scope,recommendation_revision:revision,featured:[{id:'recent',title:'not-an-actual-recommendation'}]}));
 setSnapshot({services:services.map(id=>({id,name:id,adapter_id:'jellyfin',widgets:['media-grid']})),media:{instances}});
 root.render(<LiveOwnerContext.Provider value={owner}><WIDGETS.carousel group={{kind:'widget',widget:'carousel',dataKey:'media',serviceInstanceId:'one'}}/></LiveOwnerContext.Provider>);
};
const text=()=>document.body.innerText;
async function wait(fn) {const start=Date.now();while(Date.now()-start<12000) {if(fn())return;await new Promise(r=>setTimeout(r,30));}throw Error(text().slice(-400));}
async function run() {
 snapshot(1,'per-user',['one','two']);
 await wait(()=>text().includes('Official account recommendation'));
 if(text().includes('not-an-actual-recommendation')||!document.querySelector('a')?.href.includes('/one/web/index.html#/details?id=')) throw Error('wrong metadata or link');
 snapshot(2,'per-user',['one','two']);
 await wait(()=>text().includes('暂无电影推荐')&&!text().includes('Official account recommendation'));
 snapshot(3,'per-user',['one','two']);
 await wait(()=>text().includes('Jellyfin 推荐暂不可用'));
 document.querySelector('button').click();
 await wait(()=>text().includes('Official account recommendation'));
 snapshot(4,'shared',['one','two']);
 await wait(()=>text().includes('共享实例不展示个人推荐')&&!text().includes('Official account recommendation'));
 snapshot(5,'per-user',['two']);
 await wait(()=>text().includes('所选服务不可用或无权访问'));
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'}))
.catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
