import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {DockerCard} from '../../src/widgets';
import {LiveOwnerContext} from '../../src/store';
const root=createRoot(document.querySelector('#root'));
const rows=Array.from({length:4},(_,i)=>({id:'fixture:'+i,name:'container-'+i,state:'running',cpu:null,mem:null,port:null}));
const services=[{id:'fixture',adapter_id:'docker',data_state:'healthy'}];
function render(owner,visible=true){flushSync(()=>root.render(<LiveOwnerContext.Provider value={owner}><DockerCard sample={visible?rows:[]} services={visible?services:[]} /></LiveOwnerContext.Provider>));}
const text=()=>document.body.innerText;
const button=t=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===t&&!b.disabled);
async function wait(fn){const start=Date.now();for(;Date.now()-start<12000;){const val=fn();if(val)return val;await new Promise(r=>setTimeout(r,30));}throw Error(text().slice(-700));}
async function run(){
 render('admin');(await wait(()=>button('查看全部'))).click();await wait(()=>text().includes('60 个匹配'));
 const search=document.querySelector('[aria-label="搜索容器"]'); const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
 setter.call(search,'container-55');search.dispatchEvent(new Event('input',{bubbles:true}));
 await wait(()=>text().includes('container-55')&&text().includes('1 个匹配'));
 render('other',false);await wait(()=>!document.querySelector('dialog')&&!text().includes('container-55'));
}
run().then(()=>fetch('/__done',{method:'POST',body:'pass'})).catch(e=>fetch('/__done',{method:'POST',body:String(e)}));
