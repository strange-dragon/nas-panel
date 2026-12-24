import React,{useState} from 'react';
import {object} from './service-api';

export type TransportIntent = {action:'play'|'pause'|'prev'|'next'}|{action:'seekTo';positionMs:number}|{action:'setVolume';volumePercent:number};
type Transport = {desiredPlaying:boolean;volumePercent?:number;positionMs?:number;durationMs?:number};
const uint=(v:unknown,max:number):v is number=>typeof v==='number'&&Number.isSafeInteger(v)&&v>=0&&v<=max;
export function parseTransport(raw:unknown):Transport|null {
  if(!object(raw)||typeof raw.desiredPlaying!=='boolean')return null;
  return {desiredPlaying:raw.desiredPlaying,...(uint(raw.volumePercent,100)?{volumePercent:raw.volumePercent}:{}),
    ...(uint(raw.durationMs,2147483647)&&raw.durationMs>0&&uint(raw.positionMs,raw.durationMs)?{positionMs:raw.positionMs,durationMs:raw.durationMs}:{})};
}
const time=(ms:number)=>Math.floor(ms/60000)+':'+String(Math.floor(ms/1000)%60).padStart(2,'0');
export function NativeTransport({value,submit}:{value:Transport;submit:(intent:TransportIntent)=>void}){
  // Input drafts only: the renderer clock and all playback state belong to webMusic.
  const [volumeDraft,setVolume]=useState<number>(),[positionDraft,setPosition]=useState<number>();
  const volume=volumeDraft??value.volumePercent,position=positionDraft??value.positionMs;
  return <fieldset aria-label="原生播放控制" className="space-y-2"><div className="flex flex-wrap gap-3">
    <button type="button" title="按 webMusic 的规则返回上一首或从头播放当前曲目" onClick={()=>submit({action:'prev'})}>上一首</button>
    <button type="button" onClick={()=>submit({action:value.desiredPlaying?'pause':'play'})}>{value.desiredPlaying?'暂停':'播放'}</button>
    <button type="button" onClick={()=>submit({action:'next'})}>下一首</button>
  </div>{value.volumePercent!==undefined&&volume!==undefined&&<div className="flex flex-wrap gap-2">
    <label>音量 {volume}% <input type="range" min={0} max={100} value={volume} onChange={e=>setVolume(Number(e.target.value))}/></label>
    <button type="button" disabled={volume===value.volumePercent} onClick={()=>{setVolume(undefined);submit({action:'setVolume',volumePercent:volume});}}>应用音量</button>
  </div>}{value.durationMs!==undefined&&position!==undefined&&<div className="flex flex-wrap gap-2">
    <label>进度 {time(position)} / {time(value.durationMs)} <input type="range" min={0} max={value.durationMs}
      value={position} onChange={e=>setPosition(Number(e.target.value))}/></label>
    <button type="button" disabled={position===value.positionMs} onClick={()=>{setPosition(undefined);submit({action:'seekTo',positionMs:position});}}>跳到此处</button>
  </div>}</fieldset>;
}
