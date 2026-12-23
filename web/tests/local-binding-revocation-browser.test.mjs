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
test('account settings: local-only binding revoke, stale and ambiguous outcomes without auto-retry', {skip:!chrome,timeout:100000},async t=>{
 const profile=await mkdtemp(join(tmpdir(),'nas-local-revoke-'));let finish,browser,exit,vite;const done=new Promise(r=>{finish=r});
 let stderr='';
 t.after(async()=>{browser?.kill();if(exit)await exit;await vite?.close();await rm(profile,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
 const fixture={name:'local-binding-revocation-fixture',configureServer(v){v.middlewares.use(async(req,res,next)=>{
  const u=new URL(req.url,'http://127.0.0.1');
  if(u.pathname==='/'){res.setHeader('Content-Type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/local-binding-revocation.fixture.jsx"></script>');return;}
  if(u.pathname==='/__done'){let b='';for await(const c of req)b+=c;res.end();finish(b);return;}
  return next();
 });}};
 vite=await createServer({configFile:false,cacheDir:join(profile,'vite-cache'),plugins:[fixture],esbuild:{jsx:'automatic'},optimizeDeps:{include:['react','react-dom','react-dom/client','react/jsx-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});await vite.listen();
 const url='http://127.0.0.1:'+vite.httpServer.address().port+'/';browser=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-sync','--no-first-run','--disable-dev-shm-usage','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--user-data-dir='+profile,url],{stdio:['ignore','ignore','pipe']});browser.stderr.on('data',c=>{stderr=(stderr+c).slice(-1200);});exit=once(browser,'exit').catch(()=>[]);
 const timer=setTimeout(()=>finish('browser did not report a result'),85000);const result=await Promise.race([done,exit]).finally(()=>clearTimeout(timer));assert.equal(result,'pass',String(result)+' '+stderr);
});
