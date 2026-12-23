import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { existsSync } from 'node:fs';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';
const chrome=[process.env.NAS_TEST_CHROME,'/usr/bin/google-chrome','/usr/bin/chromium','/usr/bin/chromium-browser'].find(p=>p&&existsSync(p));
async function verify(){
 const wait=async(fn)=>{const end=Date.now()+18000;do{const v=fn();if(v)return v;await new Promise(r=>setTimeout(r,50))}while(Date.now()<end);throw Error('missing music list/control: '+document.body.innerText.slice(-900))};
 const card=await wait(()=>document.querySelector('[data-group-id="mu-player"]'));
 const button=label=>[...card.querySelectorAll('button')].find(b=>b.textContent===label);
 (await wait(()=>button('歌单'))).click();
 await wait(()=>card.textContent.includes('Fixture 49'));
 const next=await wait(()=>button('下一页')), link=await wait(()=>card.querySelector('a[target="_blank"][href="https://music.test"]'));
 for(const el of [next,link]){
   // A clipped child can be focused or scrolled by script even inside overflow:hidden.
   // Scroll only ancestors accessible to an actual wheel/touch user.
   for(let a=el.parentElement;a&&a!==document.body;a=a.parentElement){
     if(/auto|scroll/.test(getComputedStyle(a).overflowY)&&a.scrollHeight>a.clientHeight)a.scrollTop=a.scrollHeight;
   }
   const r=el.getBoundingClientRect();window.scrollBy(0,r.y-innerHeight/2);
   const b=el.getBoundingClientRect(), c=card.getBoundingClientRect();
   const hit=document.elementFromPoint(b.x+b.width/2,b.y+b.height/2);
   if(b.top<c.top||b.bottom>c.bottom+1||!(hit===el||el.contains(hit)))throw Error(el.textContent+' clipped: viewport='+innerWidth+' card '+[c.top,c.bottom]+' control '+[b.top,b.bottom]);
 }
 if(document.documentElement.scrollWidth>innerWidth+1)throw Error('horizontal overflow');
}
for (const width of [360,1200]) test('reachable expanded player actions at viewport '+width,{skip:!chrome,timeout:180000},async t=>{
 const profile=await mkdtemp(join(tmpdir(),'nas-layout-'));let vite,child,exit,finish,stderr='';const done=new Promise(r=>{finish=r});
 t.after(async()=>{child?.kill();if(exit)await exit;await vite?.close();await rm(profile,{recursive:true,force:true,maxRetries:12,retryDelay:100})});
 const fixture={name:'music-layout',transformIndexHtml(html){return {html:html.replace(/<link\b[^>]*https:\/\/fonts\.[^>]+>\n?/g,''),tags:[{tag:'meta',attrs:{name:'viewport',content:'width=device-width,initial-scale=1'}},{tag:'script',attrs:{type:'module',src:'/__check'},injectTo:'body'}]}},
 configureServer(v){v.httpServer.on('upgrade',(req,socket)=>{if(req.url==='/api/ws')socket.end('HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n\r\n')});v.middlewares.use(async(req,res,next)=>{
  const path=new URL(req.url,'http://127.0.0.1').pathname;
  if(path==='/__check'){res.setHeader('Content-Type','text/javascript');return res.end('('+verify.toString()+')().then(()=>"ok",e=>String(e)).then(body=>fetch("/__done",{method:"POST",body}));')}
  if(path==='/__done'){let s='';for await(const c of req)s+=c;res.end();finish(s);return}
  if(!path.startsWith('/api/'))return next();const json=o=>{res.setHeader('Content-Type','application/json');res.end(JSON.stringify(o))};
  if(path==='/api/auth/me')return json({configured:true,authenticated:true,user:{id:'u',role:'member',username:'u',name:'u',groups:[],email:null}});
  if(path==='/api/layout'){res.setHeader('X-NAS-User-ID','u');res.setHeader('ETag','"layout-'+'d'.repeat(32)+'"');return json({rev:5,groups:[{id:'mu-player',view:'music',zone:'primary',kind:'widget',name:'正在播放',widget:'musicPlayer',span:4,rows:1}],services:[]})}
  if(path==='/api/panel')return json({services:[],music:{instances:[{id:'a'.repeat(32),revision:1,adapter_id:'webmusic',name:'Music',state:'ready',url:'https://music.test',now_state:'ready',now:{title:'Fixture',artist:'Fixture artist',playing:true},queue_state:'ready',queue:[]}]}});
  if(path.endsWith('/music-library'))return json({state:'ready',source:'fixture',items:Array.from({length:50},(_,i)=>({title:'Fixture '+i,artist:''})),limited:false,next_offset:50});
  res.writeHead(404).end();
 })}};
 vite=await createServer({configFile:false,cacheDir:join(profile,'vite-cache'),plugins:[react(),fixture],optimizeDeps:{noDiscovery:true,include:['react','react-dom','react-dom/client','react/jsx-runtime','react/jsx-dev-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});await vite.listen();
 child=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-dev-shm-usage','--disable-sync','--no-first-run','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--window-size='+width+',820','--user-data-dir='+profile,'http://127.0.0.1:'+vite.httpServer.address().port+'/#music'],{stdio:['ignore','ignore','pipe']});child.stderr.on('data',c=>stderr=(stderr+c).slice(-900));exit=once(child,'exit').catch(()=>[]);
 const timeout=setTimeout(()=>finish('timeout'),155000);const result=await Promise.race([done,exit]).finally(()=>clearTimeout(timeout));assert.equal(result,'ok',String(result)+' '+stderr);
});
