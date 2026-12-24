import React from 'react';
import {createRoot} from 'react-dom/client';
import {RuntimeSettingsCard} from '../../src/settings';

const defaults={METRICS_HISTORY_ENABLE:true,DOWNLOAD_ACTIVITY_BACKGROUND:false,WEATHER_ENABLE:true,WEATHER_LAT:22.54,WEATHER_LON:114.06,WEATHER_CITY:'Initial city',UPDATES_ENABLE:true,ESDE_ROOT:'',DOCKER_SNAPSHOT_ENABLE:false,DOCKER_SNAPSHOT_FILE:''};
const server={...defaults},writes=[],prompts=[],answers=[];let reads=0, revision=0, conflict=false;
const path='/api/runtime-settings', original=window.fetch.bind(window);
const snapshot=()=>({settings:{...server},defaults,revision});
const expect=(value,description)=>{if(!value)throw new Error(description);};
window.confirm=message=>{prompts.push(message);return answers.shift()===true;};
window.fetch=async(url,init={})=>{
  if(![path,path+'/reset'].includes(String(url)))return original(url,init);
  expect(new Headers(init.headers).get('X-NAS-User-ID')==='admin','Missing admin scope');
  if(!init.method||init.method==='GET'){
    reads++;
    if(reads===1)return Response.json({message:'fixture unavailable'},{status:503});
    if(reads===2)return Response.json({...snapshot(),settings:{WEATHER_CITY:'partial'}});
    return Response.json(snapshot());
  }
  const body=JSON.parse(init.body);writes.push({url,body});
  if(conflict)return Response.json({error:'settings_changed',message:'Fixture conflict'},{status:409});
  if(url.endsWith('/reset'))Object.assign(server,defaults);else Object.assign(server,body.settings);
  revision++;return Response.json(snapshot());
};
const button=t=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===t);
const input=t=>[...document.querySelectorAll('label')].find(l=>l.textContent.startsWith(t))?.querySelector('input');
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function until(test){for(let i=0;i<300;i++){if(test())return;await sleep(20);}throw Error('Timed out: '+document.body.textContent.slice(0,450));}
function editCity(value){const el=input('城市显示名');Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,value);el.dispatchEvent(new Event('input',{bubbles:true}));}
async function run(){
  createRoot(document.getElementById('root')).render(<RuntimeSettingsCard userId="admin"/>);
  for(let i=1;i<=2;i++){
    await until(()=>reads===i&&button('重新读取设置')&&document.querySelector('[role=alert]'));
    expect(button('保存设置').disabled&&button('恢复部署默认值').disabled&&input('城市显示名').disabled,'A failed/partial read enabled writes');
    button('恢复部署默认值').click();expect(writes.length===0,'A blind reset ran');
    button('重新读取设置').click();
  }
  await until(()=>reads===3&&input('城市显示名')?.value===defaults.WEATHER_CITY&&!input('城市显示名').disabled);
  expect(button('保存设置').disabled,'Clean form can be submitted');
  // A different administrator has enabled shared observation since tab A loaded.
  server.DOWNLOAD_ACTIVITY_BACKGROUND=true;revision++;
  editCity('New city');await until(()=>button('保存设置')?.disabled===false);button('保存设置').click();
  await until(()=>writes.length===1&&input('后台下载活动').checked&&!input('后台下载活动').disabled);
  expect(writes[0].body.expected_revision===0&&Object.keys(writes[0].body.settings).join()==='WEATHER_CITY'&&writes[0].body.settings.WEATHER_CITY==='New city'&&!prompts.length,'Old tab sent unrelated settings');
  // Even reset-all requires a second, *separate* confirmation for shared grants.
  answers.push(true,false);button('恢复部署默认值').click();await sleep(20);
  expect(prompts.length===2&&prompts[1].includes('永久删除')&&writes.length===1,'Missing independent destructive reset consent');
  input('后台下载活动').click();await until(()=>button('保存设置')?.disabled===false);
  answers.push(false);button('保存设置').click();expect(writes.length===1&&prompts.at(-1).includes('永久删除'),'Canceled destructive save made a request');
  answers.push(true);button('保存设置').click();await until(()=>writes.length===2&&button('保存设置')?.disabled===true&&!input('后台下载活动').disabled);
  const b=writes[1].body;
  expect(b.confirm_download_revoke===true&&b.expected_revision===2&&Object.keys(b.settings).join()==='DOWNLOAD_ACTIVITY_BACKGROUND'&&b.settings.DOWNLOAD_ACTIVITY_BACKGROUND===false,'Wrong revocation request');
  conflict=true;editCity('Last change');await until(()=>button('保存设置')?.disabled===false);button('保存设置').click();
  await until(()=>button('重新读取设置')&&document.querySelector('[role=alert]')?.textContent==='Fixture conflict');
  expect(writes.length===3&&button('恢复部署默认值').disabled&&button('保存设置').disabled,'Conflict was silently replayed');
}
run().then(()=>original('/__done',{method:'POST',body:'pass'})).catch(e=>original('/__done',{method:'POST',body:String(e.stack || e)}));
