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
test('native queue browser: independent account, page, explicit select and shuffle, ambiguous never retried', {skip:!chrome,timeout:100000}, async t=>{
 const profile=await mkdtemp(join(tmpdir(),'nas-native-queue-'));let finish,browser,exit,vite;const done=new Promise(r=>{finish=r});
 let desired=true,vol=20,pos=0;let posts=0,reads=0,deviceReads=0,bad=false,seen=new Set(),stderr='';
 t.after(async()=>{browser?.kill();if(exit)await exit;await vite?.close();await rm(profile,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
 const fixture={name:'native-queue-fixture',configureServer(v){v.middlewares.use(async(req,res,next)=>{
  const u=new URL(req.url,'http://127.0.0.1');if(u.pathname==='/'){res.setHeader('Content-Type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/native-queue.fixture.jsx"></script>');return;}
  if(u.pathname==='/__done'){let b='';for await(const c of req)b+=c;res.end();finish(b);return;}
  if(!u.pathname.startsWith('/api/'))return next();
  const user=req.headers['x-nas-user-id'],rev=req.headers['x-nas-service-revision'],route=u.pathname.replace('/api/services/fixture/music-control/','');
  const send=(json,status=200)=>{res.statusCode=status;res.setHeader('Content-Type','application/json');res.end(JSON.stringify(json));};
  const queue=page=>({state:'ready',account:'原生乙',accountId:2,currentTitle:'原生歌曲 '+(posts===0?51:80),playing:true,libraryGranted:true,pluginGranted:true,transport:{desiredPlaying:desired,volumePercent:vol,positionMs:pos,durationMs:60000},count:81,page,index:posts===0?51:80,shuffle:false,targetKey:posts.toString(16).padStart(64,'0'),ticket:'ticket'+page+'r'+reads,
    rows:Array.from({length:Math.min(40,81-page*40)},(_,i)=>({index:page*40+i,title:'原生歌曲 '+(page*40+i)}))});
  if(route==='native/queue'&&req.method==='GET'){++reads;if(posts===1)pos=24000;return send(user==='b'?{state:'not_configured'}:rev==='2'?{state:'unsupported'}:queue(Number(u.searchParams.get('page')??1)));}
  if(route==='native/device'&&req.method==='GET'){
    if(user!=='a'||rev!=='1')bad=true;
    ++deviceReads;
    if(deviceReads===2)return send({state:'ready',account:'Other account',accountId:99,device:{name:'Mismatched device',platform:'web'},validForMs:15000});
    if(deviceReads===3)return send({state:'unavailable'});
    return send({state:'ready',account:'原生乙',accountId:2,device:{name:'客厅播放客户端',platform:'web'},validForMs:deviceReads===4?1000:15000});
  }
  if(route==='native/intent'&&req.method==='POST'){
    let b='';for await(const data of req)b+=data;const c=JSON.parse(b);++posts;
    if(user!=='a'||rev!=='1'||c.ticket!==('ticket2r'+reads)||!/^([0-9a-f]{32})$/.test(c.intentId)||seen.has(c.intentId))bad=true;seen.add(c.intentId);
    if(posts===1&&c.action==='playQueueAt'&&c.index===80)return send({state:'applied',queue:queue(2)});
    if(posts>=2&&posts<=7){
      const expected=['pause','play','prev','next','setVolume','seekTo'][posts-2];
      if(c.action!==expected || (c.action==='setVolume'&&c.volumePercent!==77)||(c.action==='seekTo'&&c.positionMs!==33000))bad=true;
      if(c.action==='pause')desired=false;if(c.action==='play')desired=true;if(c.action==='setVolume')vol=c.volumePercent;if(c.action==='seekTo')pos=c.positionMs;
      return send({state:'applied',queue:queue(2)});
    }
    if(posts===8&&c.action==='setShuffle'&&c.enabled===true)return send({error:'ambiguous'},502);
  }
  bad=true;return send({error:'unexpected'},400);
 });}};
 vite=await createServer({configFile:false,plugins:[fixture],esbuild:{jsx:'automatic'},optimizeDeps:{include:['react','react-dom','react-dom/client','react/jsx-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});await vite.listen();
 const url='http://127.0.0.1:'+vite.httpServer.address().port+'/';browser=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-sync','--no-first-run','--disable-dev-shm-usage','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--user-data-dir='+profile,url],{stdio:['ignore','ignore','pipe']});browser.stderr.on('data',c=>{stderr=(stderr+c).slice(-1200);});exit=once(browser,'exit').catch(()=>[]);
 const timer=setTimeout(()=>finish('browser did not report a result'),85000);const result=await Promise.race([done,exit]).finally(()=>clearTimeout(timer));assert.equal(result,'pass',String(result)+' '+stderr);assert.equal(bad,false);assert.equal(posts,8);assert.ok(reads>=13&&reads<24, 'bounded reads and one fresh preflight per command: '+reads);assert.equal(deviceReads,4);
});
