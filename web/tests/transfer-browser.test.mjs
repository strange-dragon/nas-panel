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
test('authorized download card opens read-only filtered pages, handles sparse/denied responses and loses revoked rows', {skip: !chrome,timeout:100000}, async t=>{
  const profile=await mkdtemp(join(tmpdir(),'nas-transfer-'));
  let finish, browser, exit, vite;
  const done=new Promise(r=>{finish=r});
  let requests=0, allFirstReads=0, bad=false, stderr='';
  t.after(async()=>{browser?.kill(); if(exit) await exit; await vite?.close(); await rm(profile,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
  const fixture={name:'transfer-fixture',configureServer(v) {
    v.middlewares.use(async(req,res,next)=>{
      const u=new URL(req.url,'http://127.0.0.1');
      if(u.pathname==='/') {res.setHeader('Content-Type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/transfer-browser.fixture.jsx"></script>');return;}
      if(u.pathname==='/__done') {let text='';for await(const c of req)text+=c;res.end();finish(text);return;}
      if(!u.pathname.startsWith('/api/')) return next();
      requests++;
      if(u.pathname!='/api/services/one/transfer-jobs'||req.method!=='GET'||req.headers['x-nas-user-id']!=='scope-fixture') {bad=true;res.writeHead(404).end();return;}
      const f=u.searchParams.get('filter'),c=u.searchParams.get('cursor'),check=u.searchParams.get('check');
      if(check && (check!=='a'.repeat(64) || f!=='complete')) bad=true;
      if(f==='all' && !c) allFirstReads++;
      const row=name=>({name,status:f==='paused'?'paused':'active',progress:allFirstReads>1?67:10,speed:0,size:'1 GB'});
      res.setHeader('Content-Type','application/json');
      res.end(JSON.stringify(f==='error'?{state:'invalid_credentials'}:
        f==='complete'?{state:'ready',items:[
          {...row('imported-task'),status:'complete',progress:100,import_state:'matched'},
          {...row('unconfirmed-task'),status:'complete',progress:100,import_state:check?'matched':'no_match_batch',import_ref:'a'.repeat(64)},
          {...row('not-checked-task'),status:'complete',progress:100,import_state:'not_checked'}],next:null}:
        {state:'ready',items:f==='paused'?(c?[row('paused-task')]:[]):[row(c?'second-task':'first-task')],next:c?null:'w:20'}));
    });
  }};
  vite=await createServer({configFile:false,plugins:[fixture],esbuild:{jsx:'automatic'},optimizeDeps:{include:['react','react-dom/client','react/jsx-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});
  await vite.listen();
  const url='http://127.0.0.1:'+vite.httpServer.address().port+'/';
  browser=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-component-update','--disable-sync','--no-first-run','--disable-dev-shm-usage','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--window-size=390,760','--user-data-dir='+profile,url],{stdio:['ignore','ignore','pipe']});
  browser.stderr.on('data',c=>{stderr=(stderr+c).slice(-1200);});exit=once(browser,'exit').catch(()=>[]);
  const timer=setTimeout(()=>finish('browser did not report a result'),85000);
  const result=await Promise.race([done,exit]).finally(()=>clearTimeout(timer));
  assert.equal(result,'pass',String(result)+' '+stderr);assert.equal(bad,false);assert.ok(requests>=7);
});
