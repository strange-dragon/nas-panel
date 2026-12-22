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
test('resume card: explicit own device click, details fallback and no ambiguous replay', {skip:!chrome,timeout:100000},async t=>{
 const profile=await mkdtemp(join(tmpdir(),'nas-jellyfin-resume-'));let finish,browser,exit,vite;const done=new Promise(r=>{finish=r});
 let posts=0,reads=0,bad=false,stderr='';
 t.after(async()=>{browser?.kill();if(exit)await exit;await vite?.close();await rm(profile,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
 const fixture={name:'jellyfin-resume-fixture',configureServer(v){v.middlewares.use(async(req,res,next)=>{
  const u=new URL(req.url,'http://127.0.0.1');
  if(u.pathname==='/'){res.setHeader('Content-Type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/jellyfin-resume.fixture.jsx"></script>');return;}
  if(u.pathname==='/__done'){let b='';for await(const c of req)b+=c;res.end();finish(b);return;}
  if(!u.pathname.startsWith('/api/'))return next();
  const send=(json,status=200)=>{res.statusCode=status;res.setHeader('Content-Type','application/json');res.end(JSON.stringify(json));};
  const owner=req.headers['x-nas-user-id'];if(req.headers['x-nas-service-revision']!=='3')bad=true;
  if(req.method==='GET'&&u.pathname==='/api/services/test/jellyfin-resume/'+'9'.repeat(32)+'/'+'8'.repeat(32)+'/targets'){
   ++reads;return send(owner==='a'?{state:'ready',devices:[{name:'客厅电视',ticket:'a'.repeat(32)}]}:{state:'no_device'});
  }
  if(req.method==='POST'&&u.pathname==='/api/services/test/jellyfin-resume/submit'){
   ++posts;let b='';for await(const c of req)b+=c;if(owner!=='a'||b!==JSON.stringify({ticket:'a'.repeat(32)}))bad=true;
   return posts===1?send({state:'sent'}):send({},502);
  }
  bad=true;send({},400);
 });}};
 vite=await createServer({configFile:false,plugins:[fixture],esbuild:{jsx:'automatic'},optimizeDeps:{include:['react','react-dom','react-dom/client','react/jsx-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});await vite.listen();
 const url='http://127.0.0.1:'+vite.httpServer.address().port+'/';browser=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-sync','--no-first-run','--disable-dev-shm-usage','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--user-data-dir='+profile,url],{stdio:['ignore','ignore','pipe']});browser.stderr.on('data',c=>{stderr=(stderr+c).slice(-1200);});exit=once(browser,'exit').catch(()=>[]);
 const timer=setTimeout(()=>finish('browser did not report a result'),85000);const result=await Promise.race([done,exit]).finally(()=>clearTimeout(timer));assert.equal(result,'pass',String(result)+' '+stderr);assert.equal(bad,false);assert.equal(posts,2);assert.equal(reads,3);
});
