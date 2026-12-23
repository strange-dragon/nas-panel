import React,{createContext,useContext,useState} from 'react';
import {LiveOwnerContext} from './store';

// UI preference, not authorization. In-memory and scoped to this signed-in
// workspace. Independent instances can choose different sources.
type Choice={scope:string; revision:number};
const Source=createContext<{choices:Choice[]; select:(s:string,r:number,native:boolean)=>void}|null>(null);
export function MusicSourceProvider({children}:{children:React.ReactNode}){
  const [choices,change]=useState<Choice[]>([]);
  const select=(scope:string,revision:number,native:boolean)=>change(old=>{
    const next=old.filter(v=>v.scope!==scope);
    return native?[...next,{scope,revision}]:next;
  });
  return <Source.Provider value={{choices,select}}>{children}</Source.Provider>;
}
export function useMusicSource(id?:string,revision?:number){
  const owner=useContext(LiveOwnerContext),ctx=useContext(Source);
  const valid=!!owner&&!!id&&typeof revision==='number'&&Number.isSafeInteger(revision);
  const scope=JSON.stringify([owner,id]);
  const choice=valid?ctx?.choices.find(c=>c.scope===scope):undefined;
  return {native:!!choice, stale:!!choice&&choice.revision!==revision,
    selectable:valid&&!!ctx, select:(n:boolean)=>{if(valid)ctx?.select(scope,revision!,n);}};
}
export function SourceNotice(){
  return <p className="p-5 text-sm text-slate-400">为避免混用账号，此卡已隐藏 MCP 数据。当前使用原生账号播放器。</p>;
}
