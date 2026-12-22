import assert from 'node:assert/strict';
import {test} from 'node:test';
import {spawn} from 'node:child_process';
import {existsSync} from 'node:fs';
import {mkdtemp, rm} from 'node:fs/promises';
import {once} from 'node:events';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {createServer} from 'vite';
const chrome=[process.env.NAS_TEST_CHROME,'/usr/bin/google-chrome','/usr/bin/chromium','/usr/bin/chromium-browser'].find(p => p && existsSync(p));
test('real bound Jellyfin carousel uses only authorized official recommendations and renders empty / error / retry / access loss', {skip: !chrome,timeout:100000}, async t=>{
  const profile=await mkdtemp(join(tmpdir(),'nas-recs-'));
  let finish, browser, exit, vite;
  const done=new Promise(r=>{finish=r});
  let requests=0, attempts=0, bad=false, stderr='';
  t.after(async()=>{browser?.kill(); if(exit) await exit; await vite?.close(); await rm(profile,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
  const virtual='\0fixture-media-store';
  const fixture={name:'movie-recommendations-fixture',enforce:'pre',
    resolveId(id){return id==='./store'||id==='/fixture-media-store'?virtual:null;},
    load(id){if(id===virtual)return "export * from '/src/store.ts';let snap={};export function setSnapshot(s){snap=s};export function useLive(k){return snap[k]};";},
    configureServer(v) {
    v.middlewares.use(async(req,res,next)=>{
      const u=new URL(req.url,'http://127.0.0.1');
      if(u.pathname==='/') {res.setHeader('Content-Type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/movie-recommendations.fixture.jsx"></script>');return;}
      if(u.pathname==='/__done') {let text='';for await(const c of req)text+=c;res.end();finish(text);return;}
      if(!u.pathname.startsWith('/api/')) return next();
      requests++;
      if(u.pathname!='/api/services/one/movie-recommendations'||req.method!=='GET'||req.headers['x-nas-user-id']!=='watcher'
        ||u.search||!['1','2','3'].includes(req.headers['x-nas-service-revision'])) {bad=true;res.writeHead(404).end();return;}
      const rev=req.headers['x-nas-service-revision'];
      const result=rev==='2'?{state:'empty',items:[]}:rev==='3'&&attempts++===0?{state:'unavailable'}:
        {state:'ready',items:[{id:'one:'+('1'.repeat(32)),title:'Official account recommendation',rating:8,meta:'2025',desc:'Fixture',img:''}]};
      res.setHeader('Content-Type','application/json');res.end(JSON.stringify(result));
    });
  }};
  vite=await createServer({configFile:false,plugins:[fixture],esbuild:{jsx:'automatic'},optimizeDeps:{include:['react','react-dom/client','react/jsx-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});
  await vite.listen();
  const url='http://127.0.0.1:'+vite.httpServer.address().port+'/';
  browser=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-component-update','--disable-sync','--no-first-run','--disable-dev-shm-usage','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--window-size=390,760','--user-data-dir='+profile,url],{stdio:['ignore','ignore','pipe']});
  browser.stderr.on('data',c=>{stderr=(stderr+c).slice(-1200);});exit=once(browser,'exit').catch(()=>[]);
  const timer=setTimeout(()=>finish('browser did not report a result'),85000);
  const result=await Promise.race([done,exit]).finally(()=>clearTimeout(timer));
  assert.equal(result,'pass',String(result)+' '+stderr);assert.equal(bad,false);assert.equal(requests,4);
});
