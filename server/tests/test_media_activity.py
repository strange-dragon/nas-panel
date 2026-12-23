"""Private account-scoped activity from verified read-only service samples only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import time
import json
import unittest
import httpx
from app import config
from app.integrations import store, runtime, owned_services

class MediaActivityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        t=self.enterContext(TemporaryDirectory());self.enterContext(patch.multiple(config,AUTH_DB_PATH=Path(t)/'fixture.db',SERVICE_ENCRYPTION_KEY='x'*48))
        store.initialize_store();await store.restore_collection_events(int(time.time()))
        self.a={'id':'admin','role':'admin','groups':[]};self.b={'id':'member','role':'member','groups':[]}
    def service(self,adapter):
        return store.create_service({'name':'Fixture '+adapter,'adapter_id':adapter,'base_url':'https://fixture.test' if adapter!='es-de' else '', 'public_url':'https://fixture.test' if adapter!='es-de' else None,'visibility':'members' if adapter!='es-de' else 'admin'},self.a['id'])
    async def test_music_events_only_observed_state_changes_and_never_cross_user(self):
        s=self.service('webmusic');sid=s['id'];rev=s['revision']
        def observe(user,sample,revision=rev):store.record_media_observation(sid,revision,user['id'],'webmusic',sample)
        observe(self.a,('track1',True));observe(self.b,('track1',False));self.assertEqual(store.collection_activity(self.a),[])
        observe(self.a,('track1',True));observe(self.a,('track2',False));self.assertEqual(store.collection_activity(self.a),[])
        observe(self.a,('track2',True));observe(self.a,('track3',True));observe(self.a,('track3',True))
        events=store.collection_activity(self.a);self.assertEqual(len(events),2);self.assertIn('播放状态变化',events[0]['title']);self.assertNotIn('track',str(events));self.assertEqual(store.collection_activity(self.b),[])
        observe(self.a,None);observe(self.a,('new',True));observe(self.a,('another',True),rev+1)
        self.assertEqual(len(store.collection_activity(self.a)),2)
        await store.flush_collection_events(int(time.time()));await store.restore_collection_events(int(time.time()))
        self.assertEqual(len(store.collection_activity(self.a)),2)
    async def test_real_jellyfin_observation_only_newer_timestamp_and_private_evidence(self):
        s=self.service('jellyfin');store.save_credentials(s['id'],self.a['id'],{'token':'synthetic'},self.a['id']);s=store.get_service(s['id'],self.a['id'])
        when='2026-12-22T01:00:00Z'
        def reply(req):
            if req.url.path=='/System/Info/Public':return httpx.Response(200,json={'ServerName':'Fixture','Version':'10.11.6','ProductName':'Jellyfin','Id':'a'*32})
            if req.url.path=='/Users/Me':return httpx.Response(200,json={'Id':'b'*32,'Name':'Fixture'})
            items=[] if req.url.params.get('Filters')!='IsPlayed' else [{'Id':'c'*32,'Name':'Private movie','Type':'Movie','UserData':{'Played':True,'LastPlayedDate':when}}]
            return httpx.Response(200,json={'Items':items,'TotalRecordCount':len(items)})
        async def client(*args,**kwargs):return httpx.AsyncClient(transport=httpx.MockTransport(reply))
        with patch.object(runtime,'upstream_client',side_effect=client):
            result=await runtime.collect_service_data(s,self.a);self.assertNotIn('_media_observation',result);self.assertNotIn('_watched_observation',str(result))
            for date in ('2026-12-22T00:00:00Z','2026-12-22T02:00:00Z','2026-12-22T02:00:00Z'):
                when=date;runtime._CACHE.clear();result=await runtime.collect_service_data(s,self.a);self.assertNotIn('_watched_observation',str(result))
            events=[e for e in store.collection_activity(self.a) if '已看记录更新' in e['title']]
            self.assertEqual(len(events),1);self.assertNotIn('Private movie',str(events));self.assertEqual(store.collection_activity(self.b),[])
    async def test_game_record_is_labeled_shared_source(self):
        # Store test: the game adapter exposes lastplayed from its shared gamelist, not account history.
        s=store.create_service({'name':'Game fixture','adapter_id':'es-de','base_url':'','visibility':'admin'},self.a['id']);sid=s['id'];rev=s['revision']
        store.record_media_observation(sid,rev,self.a['id'],'es-de',('20261221T000000',True))
        store.record_media_observation(sid,rev,self.a['id'],'es-de',('20261222T000000',True))
        self.assertEqual(len(store.collection_activity(self.a)),1)
        self.assertIn('共享',store.collection_activity(self.a)[0]['meta'])
        self.assertEqual(store.collection_activity(self.b),[])

    async def test_real_webmusic_mcp_observation_and_no_marker_exposure(self):
        s=self.service('webmusic');store.save_credentials(s['id'],self.a['id'],{'token':'fixture'},self.a['id']);s=store.get_service(s['id'],self.a['id'])
        now={'hasQueue':True,'playing':False,'queueLength':1,'track':{'source':'local','id':'private-track','title':'Private Title'}}
        def reply(req):
            if req.method=='DELETE':return httpx.Response(200)
            b=json.loads(req.content);m=b['method'];p=b.get('params') or {}
            if m=='initialize':res={'protocolVersion':'2025-03-26','serverInfo':{'name':'yesplaymusic','version':'3.1.1-web'}}
            elif m=='notifications/initialized':return httpx.Response(202)
            elif m=='resources/read' and p.get('uri')=='ypm://now-playing':res={'contents':[{'uri':'ypm://now-playing','mimeType':'application/json','text':json.dumps(now)}]}
            elif m=='resources/read':res={'contents':[{'uri':'ypm://queue','mimeType':'application/json','text':json.dumps({'total':1,'tracks':[]})}]}
            elif m=='tools/call':res={'content':[{'type':'text','text':json.dumps({'source':'local','id':'private-track','lines':[]})}]}
            else:raise AssertionError(m)
            return httpx.Response(200,headers={'Mcp-Session-Id':'fixture'},json={'jsonrpc':'2.0','id':b.get('id'),'result':res})
        async def client(*args,**kwargs):return httpx.AsyncClient(transport=httpx.MockTransport(reply))
        with patch.object(owned_services,'upstream_client',side_effect=client):
            a=await runtime.collect_service_data(s,self.a);self.assertEqual(a['now_state'],'ready');self.assertNotIn('_media_observation',a)
            now['playing']=True;runtime._CACHE.clear()
            b=await runtime.collect_service_data(s,self.a);self.assertTrue(b['now'][0]['playing']);self.assertNotIn('_media_observation',b)
            events=[e for e in store.collection_activity(self.a) if '播放状态变化' in e['title']]
            self.assertEqual(len(events),1);self.assertNotIn('Private Title',str(events));self.assertNotIn('private-track',str(events));self.assertEqual(store.collection_activity(self.b),[])
