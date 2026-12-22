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
test('music control is explicit, no duplicate command after ambiguous response and isolates account/revision', {skip:!chrome,timeout:100000}, async t=>{
 const profile=await mkdtemp(join(tmpdir(),'nas-music-control-'));let finish,browser,exit,vite;const done=new Promise(r=>{finish=r});
 let posts=0,receipts=0,bad=false,submitted,stderr='';
 t.after(async()=>{browser?.kill();if(exit)await exit;await vite?.close();await rm(profile,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
 const fixture={name:'music-control-fixture',configureServer(v){v.middlewares.use(async(req,res,next)=>{
  const u=new URL(req.url,'http://127.0.0.1');if(u.pathname==='/'){res.setHeader('Content-Type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/music-control.fixture.jsx"></script>');return;}
  if(u.pathname==='/__done'){let b='';for await(const c of req)b+=c;res.end();finish(b);return;}
  if(!u.pathname.startsWith('/api/'))return next();
  const user=req.headers['x-nas-user-id'],rev=req.headers['x-nas-service-revision'],route=u.pathname.replace('/api/services/fixture/music-control/','');
  const send=(json,status=200)=>{res.statusCode=status;res.setHeader('Content-Type','application/json');res.end(JSON.stringify(json));};
  if(route==='target'&&req.method==='GET')return send(user==='old'?{state:'unsupported'}:user==='b'?{state:'credentials_required'}:rev==='2'?{state:'no_player'}:{state:'ready',player:'Fixture Player',actions:['play','pause','seekTo'],durationMs:90000,serverTimeMs:Date.now(),ticket:'fixture-ticket'});
  if(route==='commands'&&req.method==='POST'){posts++;let b='';for await(const c of req)b+=c;const json=JSON.parse(b);if(user!=='a'||rev!=='1'||json.action!=='play'||json.ticket!=='fixture-ticket'||!/^\d{13}-[0-9a-f]{32}$/.test(json.intentId))bad=true;submitted=json.intentId;return send({error:'ambiguous'},502);}
  if(route==='commands/'+submitted&&req.method==='GET'&&user==='a'&&rev==='1'){receipts++;return send({state:'receipt',intentId:submitted,status:'accepted_by_player'});}
  bad=true;return send({error:'unexpected'},400);
 });}};
 vite=await createServer({configFile:false,plugins:[fixture],esbuild:{jsx:'automatic'},optimizeDeps:{include:['react','react-dom','react-dom/client','react/jsx-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});await vite.listen();
 const url='http://127.0.0.1:'+vite.httpServer.address().port+'/';browser=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-sync','--no-first-run','--disable-dev-shm-usage','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--user-data-dir='+profile,url],{stdio:['ignore','ignore','pipe']});browser.stderr.on('data',c=>{stderr=(stderr+c).slice(-1200);});exit=once(browser,'exit').catch(()=>[]);
 const timer=setTimeout(()=>finish('browser did not report a result'),85000);const result=await Promise.race([done,exit]).finally(()=>clearTimeout(timer));assert.equal(result,'pass',String(result)+' '+stderr);assert.equal(bad,false);assert.equal(posts,1);assert.equal(receipts,1);
});
