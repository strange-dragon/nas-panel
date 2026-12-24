"""Only observed downloads changing state generate activity; no upstream downloads."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import time
import json
import unittest
import httpx
from app import config
from app.integrations import store, runtime, owned_services

class DownloadActivityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        t=self.enterContext(TemporaryDirectory())
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=Path(t)/'fixture.db',SERVICE_ENCRYPTION_KEY='x'*48))
        store.initialize_store()
        self.now=int(time.time())
        await store.restore_collection_events(self.now)
        self.a={'id':'admin','role':'admin','groups':[]}
        self.b={'id':'member','role':'member','groups':[]}
        self.s=store.create_service({'name':'Fixture downloader','adapter_id':'qbittorrent','base_url':'https://qbit.test','public_url':'https://downloads.test','visibility':'members'},self.a['id'])

    def observe(self,user,sample,revision=None):
        store.record_download_observation(self.s['id'],self.s['revision'] if revision is None else revision,user['id'],sample)

    async def test_only_same_id_consecutive_transition_not_initial_or_missing(self):
        self.observe(self.a,{'already':True,'running':False})
        self.observe(self.b,{'running':True})
        self.assertEqual(store.collection_activity(self.a),[])
        self.observe(self.a,{'already':True,'new':True})
        self.assertEqual(store.collection_activity(self.a),[])
        self.observe(self.a,{'running':False})
        self.observe(self.a,{'running':True})
        self.observe(self.a,{'running':True})
        self.assertEqual(len(store.collection_activity(self.a)),1)
        self.assertIn('下载完成',store.collection_activity(self.a)[0]['title'])
        self.assertNotIn('running',str(store.collection_activity(self.a)))
        self.assertEqual(store.collection_activity(self.b),[])
        await store.flush_collection_events(self.now)
        await store.restore_collection_events(int(time.time()))
        self.assertEqual(len(store.collection_activity(self.a)),1)
        self.observe(self.a,{'newer':False})
        self.observe(self.a,None)
        self.observe(self.a,{'newer':True})
        self.assertEqual(len(store.collection_activity(self.a)),1)
        self.observe(self.a,{'newer':False})
        self.observe(self.a,{'newer':True},self.s['revision']+1)
        self.assertEqual(len(store.collection_activity(self.a)),1)

    async def test_actual_qbit_adapter_strips_private_sample_before_api_cache(self):
        store.save_credentials(self.s['id'], self.a['id'], {'username':'fixture','password':'synthetic'}, self.a['id'])
        self.s=store.get_service(self.s['id'],self.a['id'])
        torrent='f'*40
        # 128 established seeding tasks must not displace a new download.
        old={format(i,'040x'):{'state':'uploading','progress':1,'name':'historical'} for i in range(128)}
        row={'state':'downloading','progress':.25,'dlspeed':100,'name':'synthetic private title'}
        def reply(req):
            if req.url.path=='/api/v2/auth/login':
                return httpx.Response(204)
            self.assertEqual(req.url.path,'/api/v2/sync/maindata')
            return httpx.Response(200,json={'full_update':True,'torrents':{**old,torrent:row},'server_state':{}})
        async def client(*args,**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(reply))
        with patch.object(runtime,'upstream_client',side_effect=client):
            a=await runtime.collect_service_data(self.s,self.a)
            self.assertNotIn('_download_observation',a)
            self.assertNotIn(torrent,str(a))
            row.update(state='stoppedUP',progress=1)
            runtime._CACHE.clear()
            b=await runtime.collect_service_data(self.s,self.a)
            self.assertNotIn('_download_observation',b)
            self.assertNotIn(torrent,str(b))
            events=store.collection_activity(self.a)
            self.assertEqual(sum('下载完成' in e['title'] for e in events),1)
            self.assertNotIn('synthetic private title',str(events))
            self.assertEqual(store.collection_activity(self.b),[])

    async def test_actual_aria2_completion_and_removed_not_mislabeled(self):
        service=store.create_service({'name':'Aria fixture','adapter_id':'aria2','base_url':'https://aria.test','credential_mode':'shared'},self.a['id'])
        store.save_credentials(service['id'],self.a['id'],{'token':'fixture'},self.a['id'])
        service=store.get_service(service['id'],self.a['id'])
        row={'gid':'a'*16,'status':'active','totalLength':'1000','completedLength':'250','downloadSpeed':'10','files':[]}
        def reply(req):
            request=json.loads(req.content);method=request['method']
            vals={'aria2.getVersion':{'version':'1.37.0','enabledFeatures':[]},'aria2.getGlobalStat':{'downloadSpeed':'10','uploadSpeed':'0','numActive':'1','numWaiting':'0','numStopped':'0'},'aria2.tellActive':[dict(row)] if row['status']=='active' else [],'aria2.tellWaiting':[],'aria2.tellStopped':[dict(row)] if row['status']!='active' else []}
            return httpx.Response(200,json={'jsonrpc':'2.0','id':request['id'],'result':vals[method]})
        async def client(*args,**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(reply))
        with patch.object(owned_services,'upstream_client',side_effect=client):
            await runtime.collect_service_data(service,self.a)
            row.update(status='removed',completedLength='250');runtime._CACHE.clear()
            await runtime.collect_service_data(service,self.a)
            self.assertFalse(any('下载完成' in e['title'] for e in store.collection_activity(self.a)))
            row.update(status='active',completedLength='999');runtime._CACHE.clear()
            await runtime.collect_service_data(service,self.a)
            row.update(status='complete',completedLength='1000');runtime._CACHE.clear()
            await runtime.collect_service_data(service,self.a)
            self.assertEqual(sum('下载完成' in e['title'] for e in store.collection_activity(self.a)),1)

    async def test_qbit_moving_and_checking_preserve_only_previously_unfinished_hash(self):
        store.save_credentials(self.s['id'], self.a['id'], {'username':'fixture','password':'synthetic'}, self.a['id'])
        self.s=store.get_service(self.s['id'],self.a['id'])
        rows={}
        def reply(req):
            if req.url.path=='/api/v2/auth/login': return httpx.Response(204)
            return httpx.Response(200,json={'full_update':True,'torrents':rows,'server_state':{}})
        async def client(*a,**kw): return httpx.AsyncClient(transport=httpx.MockTransport(reply))
        async def poll(state,progress):
            runtime._CACHE.clear()
            rows['f'*40]={'state':state,'progress':progress,'name':'private'}
            result=await runtime.collect_service_data(self.s,self.a)
            self.assertNotIn('_download_observation',result)
        def events(): return sum('下载完成' in e['title'] for e in store.collection_activity(self.a,limit=64))
        with patch.object(runtime,'upstream_client',side_effect=client):
            for i, transitional in enumerate(('moving','checkingDL','checkingUP','checkingResumeData')):
                await poll(transitional,1);await poll('uploading',1)
                self.assertEqual(events(),i)
                await poll('downloading',.9)
                await poll(transitional,1); await poll(transitional,.99)
                self.assertEqual(events(),i)
                await poll('uploading',1); await poll('uploading',1)
                self.assertEqual(events(),i+1)
            # Real absence or failure interrupts continuity; no late false event.
            await poll('downloading',.9);await poll('moving',1)
            rows.clear();runtime._CACHE.clear();await runtime.collect_service_data(self.s,self.a)
            await poll('uploading',1)
            await poll('downloading',.3);await poll('error',.4);await poll('checkingUP',1);await poll('uploading',1)
            self.assertEqual(events(),4)
            self.assertEqual(store.collection_activity(self.b),[])

    async def test_aria_ninth_active_and_waiting_finish_outside_the_preview(self):
        service=store.create_service({'name':'Aria fixture','adapter_id':'aria2','base_url':'https://aria.test','credential_mode':'shared'},self.a['id'])
        store.save_credentials(service['id'],self.a['id'],{'token':'fixture'},self.a['id'])
        service=store.get_service(service['id'],self.a['id'])
        def task(i,status):
            return {'gid':f'{i:016x}','status':status,'totalLength':'1000','completedLength':'999' if status!='complete' else '1000','downloadSpeed':'1','files':[]}
        active=[task(i,'active') for i in range(1,10)]
        waiting=[task(i,'waiting') for i in range(11,21)]
        stopped=[task(i,'complete') for i in range(101,111)]
        requests=[]
        def reply(req):
            q=json.loads(req.content);method=q['id'];p=q['params'][1:];requests.append((method,p))
            if method=='getVersion': value={'version':'1.37.0','enabledFeatures':[]}
            elif method=='getGlobalStat': value={'downloadSpeed':'1','uploadSpeed':'0','numActive':str(len(active)),'numWaiting':str(len(waiting)),'numStopped':str(len(stopped))}
            elif method=='tellActive': value=active
            else:
                off,n,fields=p
                bank,start=(stopped,-1-off) if method=='tellStopped' else (waiting,off)
                self.assertGreaterEqual(start,0)
                if start: self.assertEqual(fields,['gid','status'])
                value=[{k:v for k,v in t.items() if k in fields} for t in bank[start:start+n]]
            return httpx.Response(200,json={'jsonrpc':'2.0','id':method,'result':value})
        async def client(*a,**kw): return httpx.AsyncClient(transport=httpx.MockTransport(reply))
        async def poll():
            runtime._CACHE.clear()
            result=await runtime.collect_service_data(service,self.a)
            self.assertNotIn('_download_observation',result)
            self.assertNotIn(f'{9:016x}',str(result['recent']))
        def events(): return sum('下载完成' in e['title'] for e in store.collection_activity(self.a))
        with patch.object(owned_services,'upstream_client',side_effect=client):
            await poll()
            active.pop();stopped.insert(9,task(9,'complete'))
            await poll(); self.assertEqual(events(),1)
            waiting.pop();stopped.insert(9,task(20,'complete'))
            await poll();await poll();self.assertEqual(events(),2)
            self.assertTrue(any(method=='tellStopped' and params[:2]==[-9,120] for method,params in requests))
            self.assertEqual(store.collection_activity(self.b),[])

    async def test_large_ongoing_queue_observes_immediate_completion_at_any_rank(self):
        ids={f'{i:04}':False for i in range(2048)}
        for rank in (0,127,128,1000,2047):
            before=len(store.collection_activity(self.a,limit=64))
            self.observe(self.a, ids)
            updated={**ids,f'{rank:04}':True}
            self.observe(self.a,updated);self.observe(self.a,updated)
            self.assertEqual(len(store.collection_activity(self.a,limit=64)),before+1)
        self.assertFalse(store.collection_activity(self.b))

    async def test_aria_cross_bank_completion_survives_real_adapter_and_history_flush(self):
        service=store.create_service({'name':'Fixture','adapter_id':'aria2','base_url':'https://aria.test','credential_mode':'shared'},self.a['id'])
        store.save_credentials(service['id'],self.a['id'],{'token':'test'},self.a['id'])
        service=store.get_service(service['id'],self.a['id'])
        phase=0
        gid='1'*16
        def reply(req):
            q=json.loads(req.content);method=q['id']
            def row(status):
                return dict(gid=gid,status=status,totalLength='20',completedLength='20' if status=='complete' else '19',downloadSpeed='0',files=[])
            values={'getVersion':{'version':'1.37.0','enabledFeatures':[]},
                    'getGlobalStat':dict(downloadSpeed='0',uploadSpeed='0',numActive='1',numWaiting='0',numStopped='1'),
                    'tellActive':[row('active')] if phase<=1 else [],'tellWaiting':[],
                    'tellStopped':[row('complete')] if phase>=1 else []}
            return httpx.Response(200,json={'jsonrpc':'2.0','id':method,'result':values[method]})
        async def client(*a,**kw):return httpx.AsyncClient(transport=httpx.MockTransport(reply))
        with patch.object(owned_services,'upstream_client',side_effect=client):
            for phase in range(3):
                runtime._CACHE.clear()
                result=await runtime.collect_service_data(service,self.a)
                self.assertNotIn('_download_observation',result)
                self.assertEqual([(r['status'],r['progress']) for r in result['recent']],
                                 [('active',95)] if phase==0 else [('complete',100)])
                self.assertEqual(sum('下载完成' in e['title'] for e in store.collection_activity(self.a)),min(phase,1))
        await store.flush_collection_events(int(time.time()))
        await store.restore_collection_events(int(time.time()))
        self.assertEqual(sum('下载完成' in e['title'] for e in store.collection_activity(self.a)),1)
        self.assertFalse(store.collection_activity(self.b))

    async def test_ordered_single_poll_crossing_previously_unseen_and_deduplicated(self):
        async def no_extra(*a):raise AssertionError("unexpected RPC")
        gid='0'*16
        sample=await owned_services._aria_activity(no_extra,[dict(gid=gid,status='active')],[],
            [dict(gid=gid,status='complete')],{'waiting':0,'stopped':1},[8,8],ordered=True)
        self.observe(self.a,sample);self.observe(self.a,sample);self.observe(self.a,{gid:True})
        self.assertEqual(sum('下载完成' in e['title'] for e in store.collection_activity(self.a)),1)
        self.observe(self.b,{gid:True});self.assertFalse(store.collection_activity(self.b))

    def test_partial_windows_remember_absent_ids_until_expiry_or_explicit_removal(self):
        from app.integrations.download_sample import WindowSample
        with patch.object(store.time,'monotonic',return_value=100):
            base,_=store.download_transition({}, {'a':False,'b':False,'old':True})
            sample=WindowSample(partial=True,forgotten={'b'})
            next_,hit=store.download_transition(base,sample)
            self.assertFalse(hit);self.assertEqual(set(next_),{'a'})
            self.assertFalse(store.download_transition(next_,{'b':True})[1])
        with patch.object(store.time,'monotonic',return_value=101):
            self.assertTrue(store.download_transition(next_,{'a':True})[1])
        with patch.object(store.time,'monotonic',return_value=101+store._DOWNLOAD_WINDOW_TTL):
            self.assertFalse(store.download_transition(next_,{'a':True})[1])

    async def test_aria_compact_windows_rotate_and_are_isolated_by_user_and_revision(self):
        service={"id":"fake", "revision":1}
        counts={"waiting":129,"stopped":300}
        offsets=owned_services._aria_page_offsets
        self.assertEqual(offsets(service,"A",counts),[8,8])
        self.assertEqual(offsets(service,"B",counts),[8,8])
        self.assertEqual(offsets(service,"A",counts),[128,128])
        self.assertEqual(offsets(service,"A",counts),[8,248])
        self.assertEqual(offsets({**service,"revision":2},"A",counts),[8,8])
        # Failed optional reads never change a known error/removal into completion.
        async def unavailable(*args): raise TimeoutError
        gid='a'*16
        base=[{'gid':gid,'status':'active'}]
        stopped=[{'gid':gid,'status':'complete'}]*8
        self.assertEqual(await owned_services._aria_activity(unavailable,base,[],stopped,counts,[8,8]),{})
