"""Optional native AOT integration. All users, PATs, and renderer sessions are disposable.
Uses the existing launcher, substituting ONLY a transport for one synthetic HTTPS
origin to its exact loopback AOT (does not test TLS or any real NAS/renderer).
"""
import json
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
        launch.check(await alice.post('/api/playback/authority/activate',headers=header,json={'deviceId':device,'expectedRevision':state['revision'],'snapshot':{'tracks':tracks,'index':51,'shuffle':False}}),200)
        users={key:{'id':key,'role':'member'} for key in ('a','b')}
        origin='https://native-fixture.invalid'
        svc={'id':'fixture','adapter_id':'webmusic','credential_mode':'per-user','revision':7,'base_url':origin}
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
            mock(n.auth,'is_configured',return_value=True);mock(n.auth,'session_user',side_effect=lambda c:users.get(c))
            mock(n.store,'get_service',side_effect=lambda s, uid:svc if s=='fixture' else None);mock(n.store,'can_access',return_value=True)
            mock(n.store,'load_music_native_token',side_effect=lambda sid,user,**kw:tokens[0 if user=='a' else 1])
            mock(n.store,'load_music_library_token',return_value=None)  # independent queue-only grant
            mock(n,'upstream_client',new=exact);mock(launch.main,'_REQUEST_LIMITER',new=launch.SlidingWindowLimiter())
            async with httpx.AsyncClient(base_url='https://panel.test',transport=httpx.ASGITransport(app=launch.main.app)) as panel:
                async def call(user,body=None):
                    h={'Origin':'https://panel.test','Cookie':n.auth.SESSION_COOKIE+'='+user,'X-NAS-User-ID':user,'X-NAS-Service-Revision':'7'}
                    path='/api/services/fixture/music-control/native/'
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
                assert posts==['playQueueAt','setShuffle']
    print('PASS: real Panel ASGI → webMusic AOT, 2 disposable accounts, PAT identity, paged select, shuffle, renderer projections, stale duplicate refused. No real audio.')
if __name__=='__main__':
    launch.exercise=exercise
    launch.run()
