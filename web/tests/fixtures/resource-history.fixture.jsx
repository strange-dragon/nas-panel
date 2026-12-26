import React from 'react';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {WIDGETS} from '../../src/widgets';
import {LiveOwnerContext} from '../../src/store';
const Resource=WIDGETS.resource,root=createRoot(document.getElementById('root')),original=window.fetch.bind(window);
const jobs=[],minuteTimers=new Map();let seq=0,visibility='hidden';
Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>visibility});
const realTimeout=window.setTimeout.bind(window),realClear=window.clearTimeout.bind(window);
window.setTimeout=(fn,ms,...args)=>{if(ms!==60000)return realTimeout(fn,ms,...args);const id=--seq;minuteTimers.set(id,()=>fn(...args));return id;};
window.clearTimeout=id=>{if(id<0)minuteTimers.delete(id);else realClear(id);};
const show=value=>{visibility=value;document.dispatchEvent(new Event('visibilitychange'));};
window.fetch=(input,init={})=>{
 const url=String(input);
 if(!url.startsWith('/api/metrics?range='))return original(input,init);
 return new Promise((resolve,reject)=>jobs.push({range:url.split('=')[1],owner:new Headers(init.headers).get('X-NAS-User-ID'),signal:init.signal,resolve,reject}));
};
function sample(range,n){const [length,bucketSeconds]=range==='1H'?[60,60]:range==='24H'?[144,600]:[168,3600];return Response.json({window:range,enabled:true,storageState:'ok',sampleCount:n,capturedAt:123,state:'fresh',bucketSeconds,bins:{cpu:Array(length).fill(n),net:Array(length).fill(null)},stats:{cpu:{avg:n,peak:n},net:{avg:null,peak:null}}});}
function render(owner='admin'){flushSync(()=>root.render(<LiveOwnerContext.Provider value={owner}><Resource group={{dataKey:'monitor'}}/></LiveOwnerContext.Provider>));}
function assert(value,message){if(!value)throw Error(message);}
const tick=()=>new Promise(r=>realTimeout(r,40));
const text=()=>document.body.innerText;
async function wait(f,message){for(let i=0;i<100;i++){if(f())return;await tick();}throw Error(message+'：'+text().slice(0,300));}
async function run(){
 render();await tick();assert(jobs.length===0,'hidden mount requested history');
 show('visible');await tick();assert(jobs.length===1&&jobs[0].owner==='admin','first visible fetch');
 show('visible');assert(jobs.length===1,'duplicate visibility event fetched');
 jobs[0].resolve(sample('1H',3));await wait(()=>text().includes('3 个分钟样本')&&minuteTimers.size===1,'initial sample or poll timer absent');
 show('hidden');await tick();assert(minuteTimers.size===0&&text().includes('3 个分钟样本'),'hidden did not halt timer/retain history');
 show('visible');await tick();assert(jobs.length===2,'no immediate resume');show('hidden');assert(jobs[1].signal.aborted,'hide did not abort');
 show('visible');await tick();assert(jobs.length===3,'second resume');
 jobs[2].resolve(sample('1H',4));await wait(()=>text().includes('4 个分钟样本'),'resume sample absent');jobs[1].resolve(sample('1H',99));await tick();assert(text().includes('4 个分钟样本')&&!text().includes('99 个分钟样本'),'late hidden result was rendered');
 [...document.querySelectorAll('button')].find(x=>x.textContent==='24H').click();await tick();assert(jobs.length===4&&jobs[3].range==='24H','range switch did not refresh');
 render(null);await tick();assert(jobs[3].signal.aborted&&minuteTimers.size===0&&!text().includes('4 个分钟样本'),'suspended account remained active');
 render('other');await tick();assert(jobs.length===5&&jobs[4].owner==='other','new owner not refreshed');
 jobs[4].resolve(sample('24H',5));await wait(()=>text().includes('5 个分钟样本'),'new owner sample absent');jobs[3].resolve(sample('24H',77));await tick();assert(text().includes('5 个分钟样本')&&!text().includes('77 个分钟样本'),'late old owner leaked');
 flushSync(()=>root.unmount());assert(minuteTimers.size===0,'unmount timer leaked');
}
run().then(()=>original('/__done',{method:'POST',body:'pass'})).catch(e=>original('/__done',{method:'POST',body:String(e)}));
