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
test('ES-DE catalogue opens real details, toggles personal favorites, filters recent games and clears revoked detail', {skip: !chrome,timeout:100000}, async t=>{
  const profile=await mkdtemp(join(tmpdir(),'nas-games-'));
  let finish, browser, exit, vite;
  const done=new Promise(r=>{finish=r});
  let requests=0, bad=false, favorite=false, deny=false, stderr='';
  t.after(async()=>{browser?.kill(); if(exit) await exit; await vite?.close(); await rm(profile,{force:true,recursive:true,maxRetries:8,retryDelay:100});});
  const fixture={name:'games-fixture',configureServer(v) {
    v.middlewares.use(async(req,res,next)=>{
      const u=new URL(req.url,'http://127.0.0.1');
      if(u.pathname==='/') {res.setHeader('Content-Type','text/html');res.end('<meta charset=utf-8><div id=root></div><script type=module src="/tests/fixtures/esde-game-browser.fixture.jsx"></script>');return;}
      if(u.pathname==='/__done') {let text='';for await(const c of req)text+=c;res.end();finish(text);return;}
      if(!u.pathname.startsWith('/api/')) return next();
      requests++;
      const source='b'.repeat(64), id='a'.repeat(32);
      const base='/api/services/one/games', game={id,title:'Fixture Game',system:'arcade',has_image:false,playcount:3,
        play_count:3,favorite,lastplayed:'20261220T160000'};
      res.setHeader('Content-Type','application/json');
      if(req.headers['x-nas-user-id']!=='test-owner') {bad=true;res.writeHead(401).end('{}');return;}
      if(u.pathname===base && req.method==='GET') {
        const visible=u.searchParams.get('view')!=='favorites'||favorite;
        res.end(JSON.stringify({source,state:'healthy',page:1,pages:1,matched:visible?1:0,systems:['arcade'],
          more_systems:false,games:visible?[game]:[]}));return;
      }
      if(req.headers['x-game-source']!==source) {bad=true;res.writeHead(409).end('{}');return;}
      if(u.pathname===base+'/'+id && req.method==='GET') {
        res.end(JSON.stringify({...game,source,description:'safe detail only',rating:0.5,genre:'Puzzle',developer:null,
          publisher:null,players:null,releasedate:null,playtime_seconds:3723}));return;
      }
      if(u.pathname===base+'/'+id+'/favorite' && ['PUT','DELETE'].includes(req.method)) {
        if(deny){res.writeHead(404).end('{"error":"service_not_found"}');return;}
        favorite=req.method==='PUT';if(!favorite)deny=true;
        res.end(JSON.stringify({source,id,favorite}));return;
      }
      bad=true;res.writeHead(404).end('{}');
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
