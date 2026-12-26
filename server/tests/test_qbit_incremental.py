"""Bounded native sync with a real pinned response limiter and scoped SID."""
import json
import sys
import unittest
from collections import OrderedDict
from unittest.mock import patch

import httpx

from app.integrations import runtime
from app.integrations.upstream import PinnedTransport
from tests.test_large_transfer_collection import Stream, SERVICE, CREDENTIALS


class QbitIncremental(unittest.IsolatedAsyncioTestCase):
    async def test_6000_initial_then_native_delta(self):
        rows={f"{i:040x}":{"name":f"task-{i}","state":"downloading" if i<5 else "stoppedUP",
              "progress":.996 if i<5 else 1,"dlspeed":1024 if i<5 else 0,"size":1234,"added_on":i,
              "private_padding":"x"*400} for i in range(6000)}
        calls=[]
        byte_counts=[]
        rid=[0]
        def handler(req):
            path=req.url.path
            calls.append(path)
            if path.endswith("/login"):
                rid[0]+=1
                return httpx.Response(204,headers={"Set-Cookie":f"SID=temporary{rid[0]}; Path=/"},stream=Stream(b""))
            self.assertEqual(req.headers.get("cookie"),f"SID=temporary{rid[0]}")
            self.assertTrue(path.endswith("/maindata"))
            if "rid" not in req.url.params:
                value={"full_update":True,"rid":1,"torrents":rows,"server_state":{"dl_info_speed":5120,"up_info_speed":20}}
            else:
                self.assertEqual(req.url.params["rid"],"1")
                value={"rid":2,"torrents":{"0"*40:{"progress":1,"state":"stoppedUP","dlspeed":0}},
                       "torrents_removed":[f"{5999:040x}"],"server_state":{"dl_info_speed":4096}}
            body=json.dumps(value).encode()
            byte_counts.append(len(body))
            return httpx.Response(200,headers={"Content-Type":"application/json","Content-Length":str(len(body))},stream=Stream(body))
        async def client(*a,**kw):
            return httpx.AsyncClient(transport=PinnedTransport(httpx.URL("https://qbit.test"),"192.0.2.1",
                limit=kw.get("limit",2*1024*1024),inner=httpx.MockTransport(handler)))
        with patch.object(runtime,"upstream_client",side_effect=client),patch.object(runtime,"_QBIT_SYNC",OrderedDict()),patch.object(runtime,"_QBIT_PAGED",OrderedDict()):
            a=await runtime._qbittorrent(SERVICE,"user",CREDENTIALS,activity_sample=True)
            self.assertEqual(a["state"],"healthy")
            self.assertEqual(a["counts"]["visible_torrents"],6000)
            self.assertFalse(a["_download_observation"]["0"*40])
            b=await runtime._qbittorrent(SERVICE,"user",CREDENTIALS,activity_sample=True)
            self.assertEqual(b["counts"],{"visible_torrents":5999,"downloading":4,"seeding":0,"completed":5995})
            self.assertEqual(b["server"]["upload_speed"],20)
            self.assertTrue(b["_download_observation"]["0"*40])
            self.assertNotIn(f"{5999:040x}",b["_download_observation"])
            self.assertNotIn("private_padding",repr(runtime._QBIT_SYNC))
            self.assertNotIn("temporary",repr(b))
            self.assertEqual(calls.count("/api/v2/auth/login"),1)
            self.assertGreater(byte_counts[0],2*1024*1024)
            self.assertLess(byte_counts[1],1024)
            def deep_size(obj,seen):
                if id(obj) in seen:return 0
                seen.add(id(obj))
                total=sys.getsizeof(obj)
                if isinstance(obj,dict):
                    total+=sum(deep_size(k,seen)+deep_size(v,seen) for k,v in obj.items())
                elif isinstance(obj,(list,tuple)):
                    total+=sum(deep_size(x,seen) for x in obj)
                return total
            size=deep_size(runtime._QBIT_SYNC,set())
            self.assertLess(size,5*1024*1024)
            print(f"qB initial wire {byte_counts[0]} bytes; delta {byte_counts[1]} bytes; retained cache deep size {size} bytes")
            c=await runtime._qbittorrent(SERVICE,"other",CREDENTIALS,activity_sample=True)
            self.assertEqual(c["counts"]["visible_torrents"],6000)
            self.assertEqual(calls.count("/api/v2/auth/login"),2)
            self.assertEqual(len(runtime._QBIT_SYNC),2)
            runtime.clear_service_cache(SERVICE["id"],"user")
            self.assertEqual(len(runtime._QBIT_SYNC),1)

    async def test_invalid_delta_resync_and_expired_session(self):
        phase=0
        paths=[]
        tid="a"*40
        def handler(req):
            nonlocal phase
            if req.url.path.endswith("/login"):
                phase+=1
                paths.append("login")
                return httpx.Response(204,headers={"Set-Cookie":f"SID=session{phase}; Path=/"})
            paths.append(req.url.params.get("rid","full"))
            if paths[-1]=="1":
                return httpx.Response(200,json={"rid":2,"torrents":{"b"*40:{"dlspeed":1234}}})
            if paths[-1]=="2":
                return httpx.Response(403)
            return httpx.Response(200,json={"full_update":True,"rid":1 if phase==1 and len(paths)==2 else 2,
                "torrents":{tid:{"state":"downloading","progress":.3,"name":"safe"}}})
        async def client(*a,**kw):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(runtime,"upstream_client",side_effect=client),patch.object(runtime,"_QBIT_SYNC",OrderedDict()),patch.object(runtime,"_QBIT_PAGED",OrderedDict()):
            for _ in range(3):
                result=await runtime._qbittorrent(SERVICE,"user",CREDENTIALS,activity_sample=True)
                self.assertEqual(result["state"],"healthy")
                self.assertEqual(result["counts"]["visible_torrents"],1)
            self.assertEqual(paths,["login","full","1","full","2","login","full"])
            with patch.object(runtime,"_QBIT_SYNC_TTL",0):
                result=await runtime._qbittorrent(SERVICE,"user",CREDENTIALS,activity_sample=True)
                self.assertEqual(result["state"],"healthy")
                self.assertEqual(paths[-2:],["login","full"])

    def test_global_cache_bound_and_malformed_delta(self):
        with patch.object(runtime,"_QBIT_SYNC",OrderedDict()),patch.object(runtime,"_QBIT_SYNC_MAX_ROWS",2):
            for i in range(3):
                runtime._qbit_save_sync((i,),"sid",1,{f"{i:040x}":{"state":"downloading","progress":0}}, {},0)
            self.assertEqual(list(runtime._QBIT_SYNC),[(1,),(2,)])
            base=("sid",1,{"a"*40:{"state":"downloading","progress":0}},{},0)
            self.assertEqual(runtime._qbit_apply_sync({"rid":1},base)[1],base[2])
            with self.assertRaises(ValueError):
                runtime._qbit_apply_sync({"rid":1,"torrents":{"a"*40:{"progress":.1}}},("sid",2,base[2],{},0))
            for malformed in ({"rid":1,"torrents":{"a"*40:{"progress":.1}}},
                              {"rid":2,"torrents_removed":["a"*40],"torrents":{"a"*40:{"progress":.1}}},
                              {"rid":2,"torrents":{"b"*40:{"state":"downloading"}}},
                              {"rid":2,"torrents_removed":["c"*40]}):
                with self.assertRaises(ValueError):
                    runtime._qbit_apply_sync(malformed,base)
