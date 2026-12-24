import assert from 'node:assert/strict';
import {test} from 'node:test';
import {spawn} from 'node:child_process';
import {existsSync} from 'node:fs';
import {mkdtemp,rm} from 'node:fs/promises';
import {once} from 'node:events';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {createServer} from 'vite';

const chrome=[process.env.NAS_TEST_CHROME,'/usr/bin/google-chrome','/usr/bin/chromium','/usr/bin/chromium-browser'].find(p=>p&&existsSync(p));
const key=(n)=>n.toString(16).padStart(32,'0')+'.'+'a'.repeat(64);
test('cloud plugin: explicit grant, opaque refs, >200 playlist paging, no cloud mutation or replay', {skip:!chrome,timeout:100000},async t=>{
 const profile=await mkdtemp(join(tmpdir(),'nas-native-plugin-'));let finish,browser,exit,vite;const done=new Promise(r=>{finish=r});
 let searches=0,writes=0,reads=0,recoveries=0,touches200=0,bad=false,stderr='',seen=new Set();
 const playlistKey='b'.repeat(64),version=()=> (recoveries<3?'c':'d').repeat(64);
 t.after(async()=>{browser?.kill();if(exit)await exit;await vite?.close();await rm(profile,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
 const fixture={name:'native-plugin-fixture',configureServer(v){v.middlewares.use(async(req,res,next)=>{
   const u=new URL(req.url,'http://127.0.0.1');
   if(u.pathname==='/'){res.setHeader('Content-Type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/native-plugin.fixture.jsx"></script>');return;}
   if(u.pathname==='/__done'){let bytes='';for await(const chunk of req)bytes+=chunk;res.end();finish(bytes);return;}
   if(!u.pathname.startsWith('/api/'))return next();
   const owner=req.headers['x-nas-user-id'],rev=req.headers['x-nas-service-revision'],route=u.pathname.replace('/api/services/fixture/music-control/','');
   const send=(data,status=200)=>{res.statusCode=status;res.setHeader('Content-Type','application/json');res.end(JSON.stringify(data));};
   if(req.method==='GET'&&route==='native/queue')return send({state:'empty',account:owner==='a'?'Native A':'Native B',
     accountId:owner==='a'?8:9,libraryGranted:false,...(owner==='a'?{pluginGranted:true}:{})});
   if(req.method!=='POST'||owner!=='a'){bad=true;return send({},400);}
   let content='';for await(const chunk of req)content+=chunk;
   const body=JSON.parse(content),principal={state:'ready',account:'Native A',accountId:rev==='2'?99:8,provider:'Cloud provider',accountKey:(writes>=4?'8':'9').repeat(64)};
   const track=(i,title='Cloud song '+(i+1))=>({title,artists:['Singer'],album:'Album',unavailable:false,liked:true,targetKey:(i+1+(title==='Cloud hit'&&searches>=3?10000:0)+(title!=='Cloud hit'&&recoveries>=3?20000:0)).toString(16).padStart(64,'0'),ref:key(i+1+reads*10000)});
   if(route==='native/plugin/search'){
      if(Object.keys(body).sort().join(',')!=='offset,q'||body.q!=='cloud'||body.offset!==0)bad=true;
      ++reads;++searches;return send({...principal,rows:[track(0,'Cloud hit')],playerState:'ready',favoritesUnavailable:false,offset:0,nextOffset:null,skippedLocal:1,limited:false});
   }
   if(route==='native/plugin/playlists'){
      if(Object.keys(body).join(',')!=='offset'||body.offset!==0)bad=true;
      ++reads;return send({...principal,offset:0,nextOffset:null,count:1,rows:[{name:'My large playlist',count:260,mine:true,saved:false,ref:key(1000+recoveries),playlistKey}]});
   }
   if(route==='native/plugin/playlist'){
      const recovery=Object.keys(body).sort().join(',')==='offset,playlistKey';
      if(body.offset%40)bad=true;
      ++reads;
      if(recovery){
        if(body.playlistKey!==playlistKey)bad=true;
        ++recoveries;
        // On the fourth recovery, the same-looking provider is no longer
        // authorized for the old selection; a fifth intentionally returns late.
        if(recoveries===4)return send({state:'target_changed'});
        if(recoveries===5)await new Promise(r=>setTimeout(r,450));
      }else{
        if(Object.keys(body).sort().join(',')!=='offset,ref,snapshot'||body.ref!==key(1000+recoveries)||
           body.snapshot!==(body.offset===0?null:key(2000+recoveries)))bad=true;
        if(body.offset===200)++touches200;
        if(!body.snapshot||[2,4,7].includes(touches200)&&body.offset===200)return send({state:'target_changed'});
      }
      const count=257,n=Math.min(40,count-body.offset);
      return send({...principal,offset:body.offset,nextOffset:body.offset+n<count?body.offset+n:null,count,reportedTotal:260,partial:true,
        playlist:'My large playlist',snapshot:key(2000+recoveries),playlistRef:key(1000+recoveries),playlistKey,playlistVersion:version(),
        playerState:'ready',favoritesUnavailable:false,rows:Array.from({length:n},(_,i)=>track(body.offset+i))});
   }
   if(route==='native/plugin/play'){
      ++writes;if(Object.keys(body).sort().join(',')!=='intentId,ref'||body.ref!==key((writes<=2?201:1)+reads*10000)||
          !/^[a-f0-9]{32}$/.test(body.intentId)||seen.has(body.intentId))bad=true;
      seen.add(body.intentId);
      return writes<=2?send({...principal,state:'applied',title:'Cloud song 201',inserted:true}):send({state:'unknown'});
   }
   bad=true;return send({},400);
 });}};
 vite=await createServer({configFile:false,cacheDir:join(profile,'vite-fixture'),plugins:[fixture],esbuild:{jsx:'automatic'},
   optimizeDeps:{include:['react','react-dom','react-dom/client','react/jsx-runtime']},server:{host:'127.0.0.1',port:0,hmr:false}});
 await vite.listen();
 const url='http://127.0.0.1:'+vite.httpServer.address().port+'/';
 browser=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-sync','--no-first-run',
 '--disable-dev-shm-usage','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--user-data-dir='+profile,url],
 {stdio:['ignore','ignore','pipe']});browser.stderr.on('data',c=>{stderr=(stderr+c).slice(-1200);});exit=once(browser,'exit').catch(()=>[]);
 const timer=setTimeout(()=>finish('browser did not report a result'),85000);
 const result=await Promise.race([done,exit]).finally(()=>clearTimeout(timer));
 assert.equal(result,'pass',String(result)+' '+stderr);assert.equal(bad,false);assert.equal(writes,4);assert.equal(recoveries,5);assert.ok(reads>=23&&reads<=35,'bounded reads: '+reads);
});
