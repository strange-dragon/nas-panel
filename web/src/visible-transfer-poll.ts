// One active view, one in-flight read. Aborted fetches may still resolve;
// the generation fence applies even when the transport ignores abort.
export function watchVisible<T>(doc: Pick<Document,'visibilityState'|'addEventListener'|'removeEventListener'>,
  read:(signal:AbortSignal)=>Promise<T>, publish:(value:T)=>void, failed:(error:unknown)=>void | false,
  clear:()=>void, interval=10_000) {
  let closed=false, sequence=0, active:AbortController | null=null;
  let visible=doc.visibilityState==='visible';
  let timer:ReturnType<typeof setTimeout> | undefined;
  function cancel() { sequence++; clearTimeout(timer); active?.abort(); active=null; }
  function tick() {
    if (closed || doc.visibilityState !== 'visible' || active) return;
    const version=++sequence;
    const controller=active=new AbortController();
    const current=()=>!closed && version===sequence && doc.visibilityState==='visible';
    let retry=true;
    void read(controller.signal).then(value=>{if(current()) publish(value);},
      error=>{if(current()) retry=failed(error)!==false;}).finally(()=>{
      if(current()) {active=null; if(retry) timer=setTimeout(tick,interval);}
    });
  }
  function visibility() {
    const next=doc.visibilityState==='visible';
    if(visible===next) return;
    visible=next; cancel(); clear();
    if (visible) tick();
  }
  doc.addEventListener('visibilitychange',visibility);
  tick();
  return ()=>{closed=true;cancel();doc.removeEventListener('visibilitychange',visibility);};
}
