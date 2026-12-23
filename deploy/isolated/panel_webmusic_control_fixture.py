"""Real Panel ASGI + isolated webMusic AOT; synthetic renderer and accounts.
Set NAS_TEST_WEBMUSIC to a locally verified ypm_server executable with its
paired libypm_qjs.so and the runtime libsqlite3 available. No public port, no
provider credential, no production deployment, no claim of audible playback.
The test narrowly substitutes ACL/session/credential storage and allows its
own exact loopback origin; production policy and source are not changed.
"""
import asyncio, json, os, pathlib, re, socket, subprocess, sys, tempfile, time
from contextlib import ExitStack
from unittest.mock import patch
import httpx
ROOT=pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'server'))
from app import main, music_control as ctl
from app.rate_limit import SlidingWindowLimiter

def check(r,status):
    assert r.status_code==status,(r.request.method,r.request.url.path,r.status_code,r.text[:300])
    return r.json()
async def exercise(base,admin_password):
    async with httpx.AsyncClient(base_url=base,trust_env=False,timeout=60) as client:
        check(await client.post('/api/login',json={'name':'admin','password':admin_password}),200)
        for name in ['fixture-alice','fixture-bob']:
            check(await client.post('/api/users',json={'name':name,'password':name+'-synthetic-secret','isAdmin':False}),201)
    async with httpx.AsyncClient(base_url=base,trust_env=False,timeout=60) as alice, httpx.AsyncClient(base_url=base,trust_env=False,timeout=60) as bob:
        for client,name in [(alice,'fixture-alice'),(bob,'fixture-bob')]:
            check(await client.post('/api/login',json={'name':name,'password':name+'-synthetic-secret'}),200)
        tokens=['fixture-'+('a'*40),'fixture-'+('b'*40)]
        for client,token in [(alice,tokens[0]),(bob,tokens[1])]:
            check(await client.post('/api/mcp/config',json={'enabled':True,'readOnly':False,'allowPanelPlayback':True,'panelControlConsent':True,'token':token}),200)
        h={'x-ypm-playback-instance':'test_renderer_instance1'}
        device=check(await alice.post('/api/playback/devices',json={'name':'Test renderer','platform':'web'}),201)['device']['id']
        state=check(await alice.post(f'/api/playback/devices/{device}/claim',json={'takeover':True},headers=h),200)['session']
        tracks=[{'id':i,'source':'local','name':i,'duration':10000} for i in ('one','two','three')]
        state=check(await alice.post('/api/playback/authority/activate',headers=h,json={'deviceId':device,'expectedRevision':state['revision'],'snapshot':{'tracks':tracks,'index':0,'volumePercent':42,'muted':False}}),200)['session']
        s={'id':'fixture','revision':9,'base_url':base,'adapter_id':'webmusic','credential_mode':'per-user'}
        users={'pa':{'id':'pa','role':'member'},'pb':{'id':'pb','role':'member'}}
        async def exact_client(target,**kw):
            assert target==base and kw['credentials'] and kw['limit']==8192
            return httpx.AsyncClient(trust_env=False,follow_redirects=False,timeout=10)
        with ExitStack() as stack:
            def mock(obj,name,**kw):return stack.enter_context(patch.object(obj,name,**kw))
            mock(ctl.config,'SESSION_SECRET',new='synthetic-fixture'*4)
            mock(ctl.config,'PANEL_PUBLIC_ORIGIN',new='https://panel.test')
            mock(ctl.auth,'is_configured',return_value=True)
            mock(ctl.auth,'session_user',side_effect=lambda t:users.get(t))
            mock(ctl.store,'get_service',side_effect=lambda sid, uid:s if sid=='fixture' else None)
            mock(ctl.store,'can_access',return_value=True)
            mock(ctl.store,'load_credentials',side_effect=lambda sid,uid,**kw:{'token':tokens[0 if uid=='pa' else 1]})
            mock(ctl,'credentials_blocked',side_effect=lambda target:target!=base)
            mock(ctl,'upstream_client',new=exact_client)
            mock(main,'_REQUEST_LIMITER',new=SlidingWindowLimiter())
            stack.enter_context(patch.object(ctl.coordinator(),'adapters',asyncio.Semaphore(3)))
            async with httpx.AsyncClient(base_url='https://panel.test',transport=httpx.ASGITransport(app=main.app)) as panel:
                async def call(uid,route,body=None):
                    headers={'origin':'https://panel.test','X-NAS-User-ID':uid,'X-NAS-Service-Revision':'9','Cookie':f'{ctl.auth.SESSION_COOKIE}={uid}'}
                    url='/api/services/fixture/music-control/'+route
                    return check(await (panel.post(url,headers=headers,json=body) if body is not None else panel.get(url,headers=headers)),200)
                target=await call('pa','target'); assert target['state']=='ready',target
                assert {'play','pause','seekTo','setVolume','setRepeat','selectNext'}<=set(target['actions']),target
                assert (await call('pb','target'))['state']=='no_player'
                async def submit(action,extra,n,expected):
                    target=await call('pa','target');assert action in target['actions'],target
                    intent=str(int(time.time()*1000))+'-'+f'{n:032x}'
                    body={'intentId':intent,'action':action,'ticket':target['ticket'],**extra}
                    assert (await call('pb','commands',body))['state']=='target_changed'
                    reply=await call('pa','commands',body);assert reply['status']=='pending',reply
                    assert (await call('pa','commands',body))==reply
                    commands=check(await alice.get(f'/api/playback/devices/{device}/commands',headers=h,params={'authorityVersion':2,'controlVersion':1,'controlCapabilities':'volume,repeat','controlAdjacent':1}),200)['commands']
                    assert len(commands)==1,commands
                    command=commands[0];snap=command['payload']['session']['snapshot']
                    assert all(snap[k]==v for k,v in expected.items()),(action,snap)
                    check(await alice.post(f'/api/playback/devices/{device}/commands/{command["id"]}/complete',headers=h,json={'result':{'controlOutcome':'accepted_by_player'}}),200)
                    receipt=await call('pa','commands/'+intent);assert receipt['status']=='accepted_by_player',receipt
                    assert (await call('pb','commands/'+intent))['state']=='receipt_missing'
                await submit('selectNext',{},1,{'index':1})
                await submit('setVolume',{'volumePercent':65},2,{'volumePercent':65})
                await submit('setRepeat',{'repeatMode':'one'},3,{'repeat':'one'})
                await submit('selectPrevious',{},4,{'index':0})
                await submit('play',{},5,{'playing':True})
                await submit('seekTo',{'positionMs':1500},6,{'positionMs':1500})
                await submit('pause',{},7,{'playing':False})
                check(await alice.post('/api/mcp/config',json={'enabled':True,'readOnly':False,'allowPanelPlayback':False,'panelControlConsent':False,'token':tokens[0]}),200)
                assert (await call('pa','target'))['state']=='not_authorized'
    print('PASS actual Panel ASGI to current webMusic AOT: all seven negotiated controls, idempotent receipts, cross-account separation, grant revocation; synthetic renderer only')

def run(*, startup_timeout=30):
    binary=pathlib.Path(os.environ['NAS_TEST_WEBMUSIC']).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='nas-music-control-') as tmp:
        root=pathlib.Path(tmp)
        for name in ('data','music','web'): (root/name).mkdir()
        with socket.socket() as s:s.bind(('127.0.0.1',0));p=s.getsockname()[1]
        base=f'http://127.0.0.1:{p}'
        env={**os.environ,'YPM_HOST':'127.0.0.1','YPM_PORT':str(p),'YPM_DATA_DIR':str(root/'data'),'YPM_MUSIC_DIR':str(root/'music'),'YPM_WEB_DIR':str(root/'web'),'HOME':str(root),'YPM_QJS_LIB':str(binary.parent/'libypm_qjs.so')}
        with (root/'server.log').open('w+') as log:
            proc=subprocess.Popen([str(binary)],env=env,cwd=root,stdout=log,stderr=log)
            try:
                until=time.monotonic()+startup_timeout;password=None
                while time.monotonic()<until and proc.poll() is None:
                    log.seek(0);m=re.search(r'密码：\s+(\S+)',log.read())
                    if m:
                        try:
                            if httpx.get(base+'/api/me',timeout=2,trust_env=False).status_code==401:password=m.group(1);break
                        except httpx.HTTPError:pass
                    time.sleep(.2)
                assert password is not None, 'isolated server not ready'
                asyncio.run(exercise(base,password))
            finally:
                proc.terminate()
                try:proc.wait(5)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
if __name__=='__main__':run()
