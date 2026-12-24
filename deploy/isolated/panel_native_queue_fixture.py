"""Optional native AOT integration. All users, PATs, and renderer sessions are disposable.
Uses the existing launcher, substituting ONLY a transport for one synthetic HTTPS
origin to its exact loopback AOT (does not test TLS or any real NAS/renderer).
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import ExitStack
from unittest.mock import patch
import httpx
import panel_webmusic_control_fixture as launch
from app import music_native_queue as n

async def exercise(loopback,password):
    async with httpx.AsyncClient(base_url=loopback,trust_env=False,timeout=180) as admin:
        launch.check(await admin.post('/api/login',json={'name':'admin','password':password}),200)
        for name in ('alice','bob'):
            launch.check(await admin.post('/api/users',json={'name':name,'password':name+'demo123456','isAdmin':False}),201)
    async with httpx.AsyncClient(base_url=loopback,trust_env=False,timeout=180) as alice, httpx.AsyncClient(base_url=loopback,trust_env=False,timeout=180) as bob:
        tokens=[]
        for client,name in ((alice,'alice'),(bob,'bob')):
            launch.check(await client.post('/api/login',json={'name':name,'password':name+'demo123456'}),200)
            tokens.append(launch.check(await client.post('/api/tokens',json={'name':'local-fixture','expiresInDays':1}),201)['token'])
        header={'x-ypm-playback-instance':'native_fixture_renderer'}
        device=launch.check(await alice.post('/api/playback/devices',json={'name':'test','platform':'web'}),201)['device']['id']
        state=launch.check(await alice.post('/api/playback/devices/'+device+'/claim',headers=header,json={'takeover':True}),200)['session']
        tracks=[{'id':str(i),'source':'local','name':'song '+str(i),'duration':16000} for i in range(97)]
        launch.check(await alice.post('/api/playback/authority/activate',headers=header,json={'deviceId':device,'expectedRevision':state['revision'],'snapshot':{'tracks':tracks,'index':51,'shuffle':False,'playing':False,'volumePercent':50}}),200)
        users={key:{'id':key*64,'role':'member','groups':[]} for key in ('a','b')}
        origin='https://native-fixture.invalid'
        posts=[]
        class ExactLoopback(httpx.AsyncBaseTransport):
            def __init__(self):self.inner=httpx.AsyncHTTPTransport(retries=0,trust_env=False)
            async def aclose(self):await self.inner.aclose()
            async def handle_async_request(self,req):
                assert req.url.scheme=='https' and req.url.host=='native-fixture.invalid' and not req.url.query
                assert (req.method,req.url.path) in {('GET','/api/v1/me'),('GET','/api/v1/playback/session'),('POST','/api/v1/playback/authority/intent')}
                if req.method=='POST':posts.append(json.loads(req.content)['action'])
                actual=httpx.Request(req.method,loopback+req.url.path,headers=req.headers,stream=req.stream)
                return await self.inner.handle_async_request(actual)
        async def exact(base,**kw):
            assert base==origin and kw['credentials']
            return httpx.AsyncClient(transport=ExactLoopback(),follow_redirects=False,timeout=8)
        with ExitStack() as stack:
            mock=lambda obj,name,**kw:stack.enter_context(patch.object(obj,name,**kw))
            mock(launch.ctl.config,'SESSION_SECRET',new='synthetic'*8);mock(launch.ctl.config,'PANEL_PUBLIC_ORIGIN',new='https://panel.test')
            root=Path(stack.enter_context(TemporaryDirectory()))
            mock(launch.ctl.config,'AUTH_DB_PATH',new=root/'panel.db')
            mock(launch.ctl.config,'SERVICE_ENCRYPTION_KEY',new='synthetic-only'*4)
            mock(n.auth,'is_configured',return_value=True)
            await launch.main.startup()
            cookies={k:n.auth.create_session(u,'') for k,u in users.items()}
            svc=n.store.create_service({'name':'fixture','base_url':origin,'public_url':origin,'adapter_id':'webmusic','visibility':'members'},'d'*64)
            rev={}
            for k,creds in [('a',{'native_scoped_token':tokens[0],'native_scopes':'library,plugin,transport'}),
                            ('b',{'native_token':tokens[1]})]:
                uid=users[k]['id']
                rev[k]=n.store.save_credentials(svc['id'],uid,{'token':'fixture-mcp-not-used',**creds},uid,expected_revision=svc['revision'])
            mock(n,'upstream_client',new=exact);mock(launch.main,'_REQUEST_LIMITER',new=launch.SlidingWindowLimiter())
            async with httpx.AsyncClient(base_url='https://panel.test',transport=httpx.ASGITransport(app=launch.main.app)) as panel:
                async def call(user,body=None):
                    h={'Origin':'https://panel.test','Cookie':n.auth.SESSION_COOKIE+'='+cookies[user],'X-NAS-User-ID':users[user]['id'],'X-NAS-Service-Revision':str(rev[user])}
                    path='/api/services/'+svc['id']+'/music-control/native/'
                    r=await (panel.post(path+'intent',headers=h,json=body) if body else panel.get(path+'queue',headers=h))
                    return launch.check(r,200)
                async def receive(expect):
                    args={'authorityVersion':2,'controlVersion':1,'controlCapabilities':'volume,repeat','controlAdjacent':'1'}
                    rows=launch.check(await alice.get('/api/playback/devices/'+device+'/commands',headers=header,params=args),200)['commands']
                    assert len(rows)==1,('renderer command count',len(rows))
                    row=rows[0];snapshot=row['payload']['session']['snapshot']
                    assert all(snapshot[k]==v for k,v in expect.items()),'projection differs'
                    launch.check(await alice.post('/api/playback/devices/'+device+'/commands/'+row['id']+'/complete',headers=header,json={'result':{'controlOutcome':'accepted_by_player'}}),200)
                q=await call('a');assert (q['account'],q['page'],q['index'])==('alice',1,51)
                assert (await call('b'))['state']=='no_player'
                b={'ticket':q['ticket'],'action':'playQueueAt','index':57,'intentId':'a'*32}
                assert (await call('b',b))['state'] in ('no_player','target_changed')
                assert (await call('a',b))['state']=='applied'
                assert (await call('a',b))['state']=='target_changed'
                await receive({'index':57})
                q=await call('a');assert q['index']==57
                assert (await call('a',{'ticket':q['ticket'],'action':'setShuffle','enabled':True,'intentId':'b'*32}))['state']=='applied'
                await receive({'shuffle':True});assert (await call('a'))['shuffle'] is True
                actions=[
                    ('pause',{}, {'playing':False}), ('play',{}, {'playing':True}),
                    ('next',{}, {'index':58}), ('prev',{}, {'index':57}),
                    ('setVolume',{'volumePercent':73},{'volumePercent':73}),
                    ('seekTo',{'positionMs':3456},{'positionMs':3456}),
                ]
                for i,(action,payload,expected) in enumerate(actions):
                    q=await call('a')
                    assert q['libraryGranted'] and q['pluginGranted'] and q['transport']
                    applied=await call('a',{'ticket':q['ticket'],'intentId':f'{i:032x}','action':action,**payload})
                    assert applied['state']=='applied',(action,applied['state'])
                    await receive(expected)
                assert posts==['playQueueAt','setShuffle',*(a for a,_,_ in actions)]
    print('PASS: real Panel ASGI → webMusic AOT, 2 disposable accounts, PAT identity, composable grants, paged select, shuffle, play/pause/next/prev/volume/seek renderer projections, stale duplicate refused. No real audio.')
if __name__=='__main__':
    launch.exercise=exercise
    launch.run()
