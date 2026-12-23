import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {SettingsPage} from '../../src/settings';
const root=createRoot(document.getElementById('root'));
const send=window.fetch.bind(window), path='/api/me/browser-bindings';
const ref='a'.repeat(64);
let user='alice',rev='9007199254740993',reads=0,posts=0,fail=409,delay=false;
const reply=(data,status=200)=>Response.json(data,{status});
window.fetch=async(url,init={})=>{
 if(!String(url).startsWith(path))return send(url,init);
 const owner=init.headers['X-NAS-User-ID'];
 if(owner!==user||init.cache!=='no-store'||init.credentials!=='same-origin')throw Error('scope');
 if(url===path+'?offset=0'){
   reads++;const response=reply({items:owner==='alice'&&rev?[{revision:rev,ref,label:null}]:owner==='bob'?[{revision:'814',ref:'b'.repeat(64),label:'Bob service'}]:[],next_offset:null});
   if(delay){delay=false;await new Promise(r=>setTimeout(r,600));}
   return response;
 }
 if(url===path+'/revoke'&&init.method==='POST'){
   const body=JSON.parse(init.body);if(owner!=='alice'||body.ref!==ref||body.revision!==rev||Object.keys(body).length!==2)throw Error('CAS');
   posts++;if(fail===409){fail=502;rev='9007199254740995';return reply({},409);}
   if(fail===502){fail=0;return reply({},502);}
   rev=null;return reply({revoked:true});
 }
 throw Error('unexpected request');
};
function render(owner){user=owner;flushSync(()=>root.render(<SettingsPage user={{id:owner,username:owner,role:'member',groups:[]}} sync={{phase:'local'}}/>));}
const btn=t=>[...document.querySelectorAll('button')].find(e=>e.textContent.trim()===t&&!e.disabled);
async function wait(f){for(let i=0;i<600;i++){const v=f();if(v)return v;await new Promise(r=>setTimeout(r,20));}throw Error(document.body.innerText.slice(-900));}
const text=()=>document.body.innerText;
async function run(){
 render('alice');(await wait(()=>btn('我的应用登录绑定'))).click();
 await wait(()=>text().includes('已不可访问的服务'));if(reads!==1||posts)throw Error('eager read/write');
 window.confirm=()=>false;btn('撤销绑定').click();if(posts)throw Error('cancel wrote');
 window.confirm=()=>true;btn('撤销绑定').click();await wait(()=>text().includes('绑定已变化')&&btn('撤销绑定'));if(posts!==1)throw Error('stale CAS replay');
 btn('撤销绑定').click();await wait(()=>text().includes('未能确认撤销结果')&&!btn('撤销绑定'));if(posts!==2)throw Error('blind retry');
 btn('刷新绑定列表').click();(await wait(()=>btn('撤销绑定'))).click();await wait(()=>text().includes('面板已撤销此绑定')&&text().includes('当前页没有绑定'));
 render('bob');(await wait(()=>btn('我的应用登录绑定'))).click();await wait(()=>text().includes('Bob service'));
 delay=true;const before=reads;btn('刷新绑定列表').click();await wait(()=>reads>before);
 render('alice');(await wait(()=>btn('我的应用登录绑定'))).click();await wait(()=>text().includes('当前页没有绑定'));
 await new Promise(r=>setTimeout(r,750));if(posts!==3||text().includes('Bob service'))throw Error('old account or duplicate writes');
}
run().then(()=>send('/__done',{method:'POST',body:'pass'})).catch(e=>send('/__done',{method:'POST',body:String(e)}));
