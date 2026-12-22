import assert from 'node:assert/strict';import {test} from 'node:test';import {spawn} from 'node:child_process';import {existsSync} from 'node:fs';import {mkdtemp,rm} from 'node:fs/promises';import {once} from 'node:events';import {join} from 'node:path';import {tmpdir} from 'node:os';import {createServer} from 'vite';
const chrome=[process.env.NAS_TEST_CHROME,'/usr/bin/google-chrome','/usr/bin/chromium','/usr/bin/chromium-browser'].find(p=>p&&existsSync(p));
test('actual Chromium bridge panel bind and POST launch, account switch discards stale launch',{skip:!chrome,timeout:100000},async t=>{
  const profile=await mkdtemp(join(tmpdir(),'nas-bridge-'));let finish,browser,exit,vite,starts=0,binds=0,bad=false,stderr='';const done=new Promise(r=>{finish=r});
  t.after(async()=>{browser?.kill();if(exit)await exit;await vite?.close();await rm(profile,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
  let bound=false;
  const fixture={name:'bridge-ui',configureServer(v){v.middlewares.use(async(req,res,next)=>{
    const u=new URL(req.url,'http://127.0.0.1');if(u.pathname==='/'){res.setHeader('Content-Type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/browser-bridge.fixture.jsx"></script>');return;}
    if(u.pathname==='/__done'){let b='';for await(const c of req)b+=c;res.end();finish(b);return;}
    if(!u.pathname.startsWith('/api/browser-bridge/')) return next();
    const uid=req.headers['x-nas-user-id'];let b='';for await(const c of req)b+=c;
    const data=b?JSON.parse(b):null;res.setHeader('Content-Type','application/json');
    if(u.pathname.includes('/status/')){res.end(JSON.stringify({supported:true,bound:uid==='alice'&&bound,binding_revision:uid==='alice'&&bound?'9007199254740993':null,service_revision:5,shared_instance:false}));return;}
    if(uid!=='alice'||data.service_id!=='fixture'||data.service_revision!==5)bad=true;
    if(u.pathname.endsWith('/bind')){binds++;if(data.username!=='fixture-user'||data.password!=='fixture-password'||data.binding_revision!==null)bad=true;bound=true;res.end(JSON.stringify({bound:true,binding_revision:'9007199254740993',verification_logout_confirmed:true}));return;}
    if(u.pathname.endsWith('/start')){starts++;if(starts===2)await new Promise(r=>setTimeout(r,600));res.end(JSON.stringify({action:'https://music.r09.test/.nas-panel-bridge/redeem',ticket:'a'.repeat(43)}));return;}
    bad=true;res.statusCode=404;res.end('{}');
  });}};
  vite=await createServer({configFile:false,plugins:[fixture],esbuild:{jsx:'automatic'},optimizeDeps:{include:['react','react-dom','react-dom/client','react/jsx-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});await vite.listen();
  const url='http://127.0.0.1:'+vite.httpServer.address().port+'/';browser=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-sync','--no-first-run','--disable-dev-shm-usage','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--user-data-dir='+profile,url],{stdio:['ignore','ignore','pipe']});browser.stderr.on('data',c=>{stderr=(stderr+c).slice(-1600);});exit=once(browser,'exit').catch(()=>[]);
  const timer=setTimeout(()=>finish('browser did not report'),85000);const result=await Promise.race([done,exit]).finally(()=>clearTimeout(timer));assert.equal(result,'pass',String(result)+' '+stderr);assert.equal(bad,false);assert.equal(binds,1);assert.equal(starts,2);
});
