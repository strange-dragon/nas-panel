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
        self.s=store.get_service(self.s['id'])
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
        service=store.get_service(service['id'])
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
