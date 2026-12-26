import unittest
import json
from collections import OrderedDict
from unittest.mock import patch

import httpx

from app.integrations import runtime, owned_services, transfer_browser, media_index, media_import
from app.integrations.upstream import PinnedTransport

SERVICE={"id":"large","base_url":"https://qbit.test","revision":1}
CREDENTIALS={"username":"test","password":"secret"}

class Stream(httpx.AsyncByteStream):
    def __init__(self, body):
        self.body=body
    async def __aiter__(self):
        yield self.body
    async def aclose(self):
        pass

def response(value):
    body=json.dumps(value).encode()
    return httpx.Response(200,headers={"Content-Type":"application/json","Content-Length":str(len(body))},stream=Stream(body))

class LargeQbitTests(unittest.IsolatedAsyncioTestCase):
    async def test_oversized_sync_falls_back_to_bounded_pages_and_remembers_mode(self):
        # Actual byte limiter, not a fabricated error from the collector.
        count=6000
        all_rows=[{"hash":f"{i:040x}","name":f"task-{i}","state":"downloading" if i<5 else "stoppedUP",
                  "progress":.996 if i<5 else 1,"dlspeed":1024 if i<5 else 0,
                  "size":1234,"added_on":i,"private_padding":"x"*400} for i in range(count)]
        calls=[]
        def handler(req):
            calls.append(req.url.path)
            if req.url.path.endswith("/login"):
                return httpx.Response(204,headers={"Set-Cookie":"SID=temporary; Path=/"},stream=Stream(b""))
            self.assertEqual(req.headers.get("cookie"),"SID=temporary")
            if req.url.path.endswith("/maindata"):
                return response({"full_update":True,"torrents":{r["hash"]:r for r in all_rows}})
            if req.url.path.endswith("/transfer/info"):
                return response({"dl_info_speed":1234,"up_info_speed":10})
            self.assertTrue(req.url.path.endswith("/torrents/info"))
            self.assertEqual(req.url.params["sort"],"hash")
            limit,offset=int(req.url.params["limit"]),int(req.url.params["offset"])
            self.assertLessEqual(limit,512)
            return response(all_rows[offset:offset+limit])
        async def client(*args,**kwargs):
            return httpx.AsyncClient(transport=PinnedTransport(httpx.URL("https://qbit.test"),"192.0.2.1",
                limit=2*1024*1024,inner=httpx.MockTransport(handler)))
        with patch.object(runtime,"upstream_client",side_effect=client), patch.object(runtime,"_QBIT_PAGED",OrderedDict()):
            r=await runtime._qbittorrent(SERVICE,"user",CREDENTIALS,activity_sample=True)
            self.assertEqual(r["state"],"healthy")
            self.assertEqual(r["counts"],{"visible_torrents":6000,"downloading":5,"seeding":0,"completed":5995})
            self.assertEqual(r["visible_transfer"],{"active_count":5,"download_speed":5120})
            self.assertEqual(r["recent"][0]["progress"],99.6)
            self.assertEqual(r["sample_mode"],"paginated")
            self.assertFalse(r["_download_observation"].partial)
            self.assertNotIn("private_padding",repr(r))
            self.assertEqual(calls.count("/api/v2/sync/maindata"),1)
            self.assertEqual(calls.count("/api/v2/torrents/info"),12)
            # Same account and revision still authenticates, but does not retry giant sync.
            r=await runtime._qbittorrent(SERVICE,"user",CREDENTIALS)
            self.assertEqual(r["state"],"healthy")
            self.assertEqual(calls.count("/api/v2/sync/maindata"),1)
            self.assertEqual(calls.count("/api/v2/auth/login"),2)

    async def test_draft_verification_can_fallback_without_reusing_saved_hint(self):
        from app.integrations.upstream import UpstreamResponseTooLarge
        from app.integrations import store
        calls=[]
        async def client(*args,**kwargs):
            def handler(req):
                path=req.url.path
                calls.append(path)
                if path.endswith("/login"):return httpx.Response(204)
                if path.endswith("/maindata"):
                    raise UpstreamResponseTooLarge("fixture ceiling",request=req)
                if path.endswith("/torrents/info"):
                    return httpx.Response(200,json=[{"hash":"a"*40,"state":"downloading","progress":.5}])
                if path.endswith("/transfer/info"):return httpx.Response(200,json={})
                if path.endswith("/app/version"):return httpx.Response(200,text="v5.2.0")
                self.fail("unexpected upstream path")
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        draft={"id":SERVICE["id"],"adapter_id":"qbittorrent","base_url":SERVICE["base_url"]}
        user={"id":"admin"}
        with patch.object(runtime,"upstream_client",side_effect=client),patch.object(runtime,"_QBIT_PAGED",OrderedDict()),patch.object(store,"can_access",return_value=True):
            saved=runtime._qbit_paged_key(SERVICE,"admin",CREDENTIALS)
            runtime._qbit_mark_paged(saved)
            before=dict(runtime._QBIT_PAGED)
            for _ in range(2):
                evidence={}
                self.assertEqual(await runtime.verify_draft_credentials(draft,user,CREDENTIALS,evidence=evidence),"verified")
                self.assertEqual(evidence,{"observed_version":"v5.2.0"})
            self.assertEqual(dict(runtime._QBIT_PAGED),before)
            self.assertEqual(calls.count("/api/v2/sync/maindata"),2)
            self.assertEqual(calls.count("/api/v2/torrents/info"),2)

    async def test_repeating_page_never_reports_full_count(self):
        row={"hash":"a"*40,"name":"partial","state":"downloading","progress":.996,"dlspeed":0,"size":1,"added_on":1}
        async def client(*args,**kwargs):
            def handler(req):
                if req.method=="POST":return httpx.Response(204)
                return httpx.Response(200,json=[row])
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(runtime,"upstream_client",side_effect=client),patch.object(runtime,"_QBIT_PAGED",OrderedDict()),patch.object(runtime,"_QBIT_PAGE",1):
            runtime._qbit_mark_paged(runtime._qbit_paged_key(SERVICE,"user",CREDENTIALS))
            r=await runtime._qbittorrent(SERVICE,"user",CREDENTIALS,activity_sample=True)
            self.assertEqual(r["state"],"partial")
            self.assertNotIn("counts",r);self.assertNotIn("visible_transfer",r)
            self.assertTrue(r["_download_observation"].partial)
            self.assertEqual(r["recent"][0]["progress"],99.6)

    async def test_progress_before_completion_all_collectors(self):
        item={"gid":"a"*16,"status":"active","totalLength":"1000","completedLength":"996","downloadSpeed":"0"}
        self.assertEqual(owned_services._task(item)["progress"],99.6)
        item["completedLength"]="999"
        self.assertEqual(owned_services._task(item)["progress"],99.9)
        item["completedLength"]="1000"
        self.assertEqual(owned_services._task(item)["progress"],100)
        self.assertEqual(runtime._qbit_summary({},[{"state":"downloading","progress":.9999}])["recent"][0]["progress"],99.9)
        async def client(*a,**kw):
            def handler(req):
                if req.method=="POST":return httpx.Response(204)
                return httpx.Response(200,json=[{"name":"test","state":"downloading","progress":.996,"dlspeed":0,"size":1}])
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(transfer_browser,"upstream_client",side_effect=client):
            r=await transfer_browser.page({**SERVICE,"adapter_id":"qbittorrent"},CREDENTIALS,"all",("q",0,0))
            self.assertEqual(r["items"][0]["progress"],99.6)


class SparseImportPending(unittest.IsolatedAsyncioTestCase):
    async def test_pending_task_matches_page_seen_on_other_task_turn(self):
        # Tiny page TTL models a large library whose matching page expires
        # before the target download has another file-read slot.
        clock=1000
        def current():return clock
        def fake_save(upserts,drops):saved.extend(upserts)
        saved=[]
        scope="one"
        with patch.object(media_index,"_indices",OrderedDict()),patch.object(media_index,"monotonic",side_effect=current),patch.multiple(media_index,TTL=15,PAGES_PER_STEP=1),patch.object(media_import.import_hints,"save",side_effect=fake_save):
            async def visible(service,creds,offsets,check,**kwargs):
                return {o:({"/media/match.mkv"} if o==100 else set(),True,100) for o in offsets}
            with patch.object(media_import,"visible_pages",side_effect=visible):
                first=media_import.BackgroundImportScan(scope,("q",0,0),lambda:None,"hintscope")
                first.files={"target":("target-ref",[(0,1,{first.fingerprint("/media/match.mkv"):"witness"})],False,None,1)}
                await first.correlate([],{},{});self.assertFalse(saved)
                clock+=60
                second=media_import.BackgroundImportScan(scope,("q",0,20),lambda:None,"hintscope")
                second.files={"other":("other-ref",[(0,1,{second.fingerprint("/media/other.mkv"):"other"})],False,None,1)}
                await second.correlate([],{},{});self.assertEqual(saved,[("target-ref","witness",0,100)])
                self.assertNotIn(("target",0),media_index._indices[scope].pending)
                clock+=60
                self.assertIsNone(media_index.candidate(media_index._indices[scope],{first.fingerprint("/media/match.mkv"):1}))
                self.assertEqual(len(saved),1)

class TransferSnapshot(unittest.IsolatedAsyncioTestCase):
    async def test_aria_summary_total_is_not_preview_length(self):
        from unittest.mock import AsyncMock
        from app import snapshot
        user={"id":"u"*64,"role":"admin","groups":[]}
        service={"id":"aria","revision":1,"name":"Aria2","icon":"","url":"https://aria.test","adapter_id":"aria2"}
        sample={"adapter":"aria2","state":"healthy","counts":{"downloading":12,"waiting":0,"stopped":100},
                "server":{"download_speed":1024},"recent":[{"name":f"task{i}","status":"active","progress":99.6,"speed":0,"size":"1 GB","active":True} for i in range(8)]}
        host={"system":{},"monitor":{"cpu":[],"net":[]},"storage":{"pools":[]},"updates":None,"weather":None,"ziwei":None}
        with patch.object(snapshot.store,"list_services",return_value=[{**service,"favorite":False}]), patch.object(snapshot.store,"get_service",return_value=service), patch.object(snapshot.store,"can_access",return_value=True), patch.object(snapshot.store,"for_user",side_effect=lambda s,u:s), patch.object(snapshot.registry,"get_manifest",return_value={"dashboard_view":"home","default_widgets":["transfer-list"]}),patch.object(snapshot,"_host_snapshot",new=AsyncMock(return_value=host)),patch.object(snapshot.runtime,"collect_service_data",new=AsyncMock(return_value=sample)),patch.object(snapshot.store,"collection_activity",return_value=[]):
            result=await snapshot.snapshot(user=user)
        client=result["transfers"]["clients"][0]
        self.assertEqual(client["total_count"],112)
        self.assertEqual(client["active_count"],12)
        self.assertEqual(client["items"][0]["progress"],99.6)
