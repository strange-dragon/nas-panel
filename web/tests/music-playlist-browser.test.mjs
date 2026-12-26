import assert from 'node:assert/strict';
import {test} from 'node:test';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {existsSync} from 'node:fs';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createServer} from 'vite';

const chrome=[process.env.NAS_TEST_CHROME,'/usr/bin/google-chrome','/usr/bin/chromium','/usr/bin/chromium-browser'].find(p=>p&&existsSync(p));
test('playlist catalogue and lyrics continuation: late pages, limits, owner/song changes and stale responses', {skip:!chrome,timeout:100000},async t=>{
 const temp=await mkdtemp(join(tmpdir(),'nas-playlist-')); let browser,exited,vite,finish,timer;
 const done=new Promise(resolve=>finish=resolve);
 t.after(async()=>{clearTimeout(timer);browser?.kill();if(exited)await exited;await vite?.close();await rm(temp,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
 const entry={name:'playlist-fixture',configureServer(v){v.middlewares.use(async(req,res,next)=>{
  if(req.url==='/'){res.setHeader('content-type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/music-playlist.fixture.jsx"></script>');return;}
  if(req.url==='/__done'){let message='';for await(const chunk of req)message+=chunk;res.end();finish(message);return;}next();
 });}};
 vite=await createServer({configFile:false,cacheDir:join(temp,'vite'),plugins:[entry],resolve:{preserveSymlinks:true},esbuild:{jsx:'automatic'},
  optimizeDeps:{include:['react','react-dom','react-dom/client','react/jsx-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});
 await vite.listen();
 let diagnostic='';
 browser=spawn(chrome,['--headless','--no-first-run','--disable-gpu','--disable-sync','--disable-background-networking','--disable-dev-shm-usage','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--user-data-dir='+join(temp,'profile'),'http://127.0.0.1:'+vite.httpServer.address().port+'/'],{stdio:['ignore','ignore','pipe']});
 browser.stderr.on('data',chunk=>diagnostic=(diagnostic+chunk).slice(-1500));
 exited=once(browser,'exit').catch(()=>['launch error']);
 timer=setTimeout(()=>finish('fixture did not report'),85000);
 const result=await Promise.race([done,exited]); assert.equal(result,'pass',String(result)+' '+diagnostic);
});
