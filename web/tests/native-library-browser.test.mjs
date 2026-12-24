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
test('local library: separate grant, named account, paged search, click to play, ambiguous not replayed', {skip:!chrome,timeout:100000}, async t=>{
 const profile=await mkdtemp(join(tmpdir(),'nas-native-library-'));let finish,browser,exit,vite;const done=new Promise(r=>{finish=r});
 let posts=0,reads=0,heartWrites=0,favorite=false,bad=false,seen=new Set(),stderr='';
 t.after(async()=>{browser?.kill();if(exit)await exit;await vite?.close();await rm(profile,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
 const fixture={name:'native-library-fixture',configureServer(v){v.middlewares.use(async(req,res,next)=>{
  const u=new URL(req.url,'http://127.0.0.1');if(u.pathname==='/'){res.setHeader('Content-Type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/native-library.fixture.jsx"></script>');return;}
  if(u.pathname==='/__done'){let b='';for await(const c of req)b+=c;res.end();finish(b);return;}
  if(!u.pathname.startsWith('/api/'))return next();
  const user=req.headers['x-nas-user-id'],rev=req.headers['x-nas-service-revision'],route=u.pathname.replace('/api/services/fixture/music-control/','');
  const send=(json,status=200)=>{res.statusCode=status;res.setHeader('Content-Type','application/json');res.end(JSON.stringify(json));};
  if(req.method==='GET'&&route==='native/queue')return send({state:'no_player',account:user==='b'?'乙':'Native Account',accountId:user==='b'?9:8,libraryGranted:user!=='b'});
  if(req.method!=='POST'){bad=true;return send({},400);}
  let content='';for await(const d of req)content+=d;const b=JSON.parse(content);
  if(route==='native/library/search'){
    ++reads;if(Object.keys(b).sort().join(',')!=='page,q'||b.q!=='local'||![0,1].includes(b.page))bad=true;
    if(user==='b')return send({state:'not_configured'});
    const ready=rev==='1';const count=56;
    return send({state:'ready',account:'Native Account',accountId:rev==='3'?99:8,page:b.page,total:count,more:b.page===0,limited:false,playerState:ready?'ready':'no_player',
      rows:Array.from({length:Math.min(50,count-b.page*50)},(_,i)=>({title:'Local song '+(b.page*50+i),album:'Album',artists:['Artist'],
        ...(rev==='4'?{favoriteKey:(favorite?'e':'d').repeat(64),liked:i===0&&favorite,favoriteRef:'2000000000:'+i+':'+'b'.repeat(64)}:{}),...(ready?{targetKey:String(i+b.page*50).padStart(64,'0'),ref:'2000000000:'+i+':'+'a'.repeat(64)}:{})}))});
  }
  if(route==='native/library/favorite'){
    ++heartWrites;if(user!=='a'||rev!=='4'||Object.keys(b).sort().join(',')!=='on,page,q,ref'||b.q!=='local'||b.page!==0||b.ref!=='2000000000:0:'+'b'.repeat(64)||b.on===favorite)bad=true;
    favorite=b.on;return send({state:'favorite_saved',account:'Native Account',accountId:heartWrites===3?99:8,title:'Local song 0',on:b.on});
  }
  if(route==='native/library/play'){
    ++posts;if(user!=='a'||rev!=='1'||b.q!=='local'||Object.keys(b).sort().join(',')!=='intentId,page,q,ref'||b.page!==1||b.ref!=='2000000000:5:'+'a'.repeat(64)||
      !/^[a-f0-9]{32}$/.test(b.intentId)||seen.has(b.intentId))bad=true;seen.add(b.intentId);
    return posts===1?send({state:'applied',title:'Local song 55',account:'Native Account',accountId:8,inserted:true}):send({},502);
  }
  bad=true;return send({error:'unexpected'},400);
 });}};
 vite=await createServer({configFile:false,cacheDir:join(profile,'vite-fixture'),plugins:[fixture],esbuild:{jsx:'automatic'},optimizeDeps:{include:['react','react-dom','react-dom/client','react/jsx-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});await vite.listen();
 const url='http://127.0.0.1:'+vite.httpServer.address().port+'/';browser=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-sync','--no-first-run','--disable-dev-shm-usage','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--user-data-dir='+profile,url],{stdio:['ignore','ignore','pipe']});browser.stderr.on('data',c=>{stderr=(stderr+c).slice(-1200);});exit=once(browser,'exit').catch(()=>[]);
 const timer=setTimeout(()=>finish('browser did not report a result'),85000);const result=await Promise.race([done,exit]).finally(()=>clearTimeout(timer));assert.equal(result,'pass',String(result)+' '+stderr);assert.equal(bad,false);assert.equal(posts,2);assert.equal(reads,17);assert.equal(heartWrites,3);
});
