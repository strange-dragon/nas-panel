"""HTTP route -> real SQLite session/ACL -> mock client answering only fixed upstream reads."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from app import auth, config, main
from app.integrations import store, transfer_browser as browser


class TransferBrowser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root / "db", SESSION_SECRET="x"*40,
                                         SERVICE_ENCRYPTION_KEY="y"*40, PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.enterContext(patch.object(main, "_REQUEST_LIMITER", main.SlidingWindowLimiter()))
        await main.startup()
        self.users = [{"id": c*64, "role": "admin" if c == "a" else "member",
                       "groups": ["home"] if c == "b" else []} for c in "abc"]
        self.h = [{"cookie": f"{auth.SESSION_COOKIE}={auth.create_session(u, '')}",
                   "X-NAS-User-ID": u["id"]} for u in self.users]
        self.panel = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="https://panel.test")
        self.addAsyncCleanup(self.panel.aclose)
        self.calls = []
        async def upstream(base, **kwargs):
            self.assertTrue(kwargs["credentials"]); self.assertEqual(kwargs["limit"], 1024*1024)
            def handler(r):
                self.assertEqual(r.url.host, "download.test")
                self.calls.append(r)
                return self.handle(r)
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.enterContext(patch.object(browser, "upstream_client", side_effect=upstream))

    def make(self, adapter="qbittorrent"):
        self.s = store.create_service({"name":"fixture","adapter_id":adapter,
            "visibility":"groups","allowed_groups":["home"],"public_url":"https://ui.test","base_url":"https://download.test/prefix"}, self.users[0]["id"])
        self.url = "/api/services/" + self.s["id"] + "/transfer-jobs"
        if adapter == "aria2":
            self.cred({"token":"shared-test"}, 0)
        else:
            self.cred({"username":"my-user","password":"private-test"}, 1)
            self.cred({"username":"other-user","password":"another-test"}, 0)

    def cred(self, values, n):
        store.save_credentials(self.s["id"], self.users[n]["id"], values, self.users[n]["id"])

    async def read(self, **query):
        return await self.panel.get(self.url, params=query, headers=self.h[1])

    def qb(self, r):
        if r.url.path.endswith("/auth/login"):
            self.assertIn(b"my-user", r.content)
            self.assertEqual(r.method,"POST")
            return httpx.Response(204, headers={"set-cookie":"SID=temporary; Path=/prefix; HttpOnly"})
        self.assertEqual(r.headers.get("cookie"), "SID=temporary")
        self.assertEqual(r.method, "GET")
        if r.url.path.endswith("/app/version"):
            return httpx.Response(200,text=self.version)
        self.assertEqual(r.url.path,"/prefix/api/v2/torrents/info")
        off = int(r.url.params["offset"])
        self.assertEqual(r.url.params["limit"],"21")
        return httpx.Response(200,json=[{"name":"/home/private/job-"+str(i), "state":self.st, "progress":0.75,
            "dlspeed":1048576, "size":500_000_000, "magnet_uri":"private-test", "save_path":"never-print"}
            for i in range(off,min(26,off+21))])

    async def test_qbit_page_lookahead_numbers_and_safe_only(self):
        self.make(); self.st = "downloading"; self.handle=self.qb
        response = await self.read()
        self.assertIn("no-store", response.headers["cache-control"])
        a = response.json(); self.assertEqual(len(a["items"]),20); self.assertEqual(a["next"],"q:20")
        self.assertEqual(a["items"][0],{"name":"job-0","status":"downloading","progress":75,"speed":1.0,"size":"0.5 GB"})
        b = (await self.read(cursor=a["next"])).json()
        self.assertEqual((len(b["items"]),b["items"][0]["name"],b["next"]),(6,"job-20",None))
        for text in ["private-test", "/home", "never-print", "SID", "magnet"]:
            self.assertNotIn(text, response.text)

    async def test_qbit_native_filters_and_v4_v5(self):
        self.make(); self.handle=self.qb
        for kind, version, state, native in [("paused","v4.6.8","pausedDL","paused"),
            ("paused","v5.2.0","stoppedUP","stopped"),("error","", "missingFiles","errored"),
            ("active","","downloading","active"),("complete","","uploading","completed")]:
            with self.subTest(kind=kind,version=version):
                self.version,self.st=version,state
                self.assertEqual((await self.read(filter=kind)).json()["state"],"ready")
                self.assertEqual(self.calls[-1].url.params["filter"],native)
        self.st="downloading"
        self.assertEqual((await self.read(filter="error")).json(), {"state":"unavailable"})

    def aria(self, r):
        self.assertEqual((r.method,r.url.path),("POST","/prefix/jsonrpc"))
        q=json.loads(r.content); method = q["method"]
        self.assertEqual(q["params"][0],"token:shared-test")
        self.assertNotIn("uris",q["params"][-1])
        if method == "aria2.tellActive":
            offset, count, states=0,100,["active"]*3
        elif method == "aria2.tellWaiting":
            offset,count=q["params"][1:3]; states=["waiting"]*72 + ["paused"]*25
        elif method == "aria2.tellStopped":
            negative,count=q["params"][1:3]; self.assertLess(negative,0)
            offset=-negative-1;states=["complete","error","removed"]
        else:
            self.fail("only fixed read methods allowed")
        if method != "aria2.tellActive": self.assertLessEqual(count,65)
        return httpx.Response(200,json={"id":q["id"],"jsonrpc":"2.0","result":[{
            "gid":f"{1000*int(method=='aria2.tellWaiting')+2000*int(method=='aria2.tellStopped')+offset+n:016x}", "status":st,"totalLength":"100","completedLength":"40","downloadSpeed":"0",
            "files":[{"path":f"/private/{st}-{offset+n}","uris":[{"uri":"private-test"}]}]}
            for n,st in enumerate(states[offset:offset+count])]})

    async def test_aria_sparse_filters_have_honest_continuation_and_stop_order(self):
        self.make("aria2");self.handle=self.aria
        a=(await self.read(filter="paused")).json()
        self.assertEqual(a,{"state":"ready","items":[],"next":"w:64"})
        b=(await self.read(filter="paused",cursor=a["next"])).json()
        self.assertEqual((len(b["items"]),b["items"][0]["name"],b["next"]),(20,"paused-72","w:92"))
        c=(await self.read(filter="paused",cursor=b["next"])).json()
        self.assertEqual((len(c["items"]),c["next"]),(5,None))
        for f in ("active","complete","error"):
            r=await self.read(filter=f)
            self.assertEqual({row["status"] for row in r.json()["items"]},{f})
            self.assertNotIn("private",r.text); self.assertNotIn("gid",r.text)
        collected=[];cursor=""
        for _ in range(15):
            data=(await self.read(cursor=cursor)).json()
            collected.extend(row["name"] for row in data["items"])
            cursor=data["next"]
            if not cursor: break
        self.assertIsNone(cursor)
        self.assertEqual((len(collected),len(set(collected))),(103,103))

    async def test_aria_all_one_latest_row_for_same_gid(self):
        self.make("aria2")
        def handle(req):
            q=json.loads(req.content);method=q["id"]
            status = {"tellActive":"active","tellWaiting":None,"tellStopped":"complete"}[method]
            row={"status":status,"gid":"af"*8 if status=="active" else "AF"*8,"downloadSpeed":"0",
                 "completedLength":"94" if status=="active" else "100","totalLength":"100","files":[]}
            return httpx.Response(200,json={"jsonrpc":"2.0","id":method,"result":[row] if status else []})
        self.handle=handle
        self.assertEqual([(r["status"],r["progress"]) for r in (await self.read()).json()["items"]],[("complete",100)])

    async def test_no_upstream_on_acl_bad_query_missing_creds(self):
        self.make()
        self.assertEqual((await self.panel.get(self.url,headers=self.h[2])).status_code,404)
        self.assertEqual((await self.panel.get(self.url,headers={**self.h[1],"X-NAS-User-ID":"other"})).status_code,409)
        for p in ({"cursor":"w:3"},{"cursor":"q:9999999999"},{"filter":"any"},{"method":"delete"}):
            self.assertEqual((await self.read(**p)).status_code,400)
        self.cred({},1)
        self.assertEqual((await self.read()).json(),{"state":"credentials_required"})
        self.assertEqual(self.calls,[])

    async def test_pending_page_discarded_on_credential_or_acl_change(self):
        self.make()
        for n in (1,2):
            async def pending(*_):
                if n == 1: self.cred({},1)
                else: store.update_service(self.s["id"],{"visibility":"admin","allowed_groups":[]},self.users[0]["id"])
                return {"state":"ready","items":[{"name":"must-not-leak"}],"next":None}
            with patch.object(browser,"page",side_effect=pending):
                r=await self.read()
                self.assertIn(r.status_code,(404,409))
                self.assertNotIn("must-not-leak",r.text)

    async def test_session_revocation_and_page_rate_limit(self):
        self.make()
        with patch.dict(main._RATE_LIMITS, transfer_pages=1):
            async def pending(*_):
                auth.revoke_session(self.h[1]["cookie"].split("=",1)[1])
                return {"state":"ready","items":[{"name":"must-not-leak"}],"next":None}
            with patch.object(browser,"page",side_effect=pending):
                r=await self.read()
                self.assertEqual(r.status_code,401)
                self.assertNotIn("must-not-leak",r.text)
            self.h[1]["cookie"]=f"{auth.SESSION_COOKIE}={auth.create_session(self.users[1], '')}"
            r=await self.read()
            self.assertEqual(r.status_code,429); self.assertIn("retry-after", r.headers)

    async def test_invalid_credentials_errors_and_genuine_empty_are_distinct(self):
        self.make("aria2")
        def answer(payload):
            def handler(r):
                return httpx.Response(200,json={"id":json.loads(r.content)["id"],"jsonrpc":"2.0",**payload})
            return handler
        for payload, state in [({"error":{"message":"Unauthorized"}}, "invalid_credentials"),
                               ({"result":[{"secret":"never-print"}]}, "unavailable"),
                               ({"result":[]}, "ready")]:
            self.handle=answer(payload)
            data=await self.read(filter="complete")
            self.assertEqual(data.json()["state"], state)
            self.assertNotIn("never-print", data.text)
            if state == "ready":
                self.assertEqual(data.json().get("items"),[])
        with patch.object(browser, "credentials_blocked", return_value=True):
            self.assertEqual((await self.read()).json(), {"state":"http_credentials_blocked"})

    def link_media(self):
        m = store.create_service({"name":"Jellyfin fixture","adapter_id":"jellyfin",
            "visibility":"groups","allowed_groups":["home"],"public_url":"https://media-ui.test",
            "base_url":"https://media.test","credential_mode":"per-user"},self.users[0]["id"])
        store.save_credentials(m["id"],self.users[1]["id"],{"token":"personal-media"},self.users[1]["id"])
        store.update_service(self.s["id"],{"settings":{"import_mapping":{"jellyfin_id":m["id"],
            "download_root":"/download","library_root":"/media"}}},self.users[0]["id"])
        return m

    def complete_qb(self,r):
        if r.url.path.endswith("/auth/login"):
            return httpx.Response(204,headers={"set-cookie":"SID=temporary; Path=/prefix"})
        if r.url.path.endswith("/torrents/info"):
            return httpx.Response(200,json=[{"name":"identical-title","state":"uploading","progress":1,
                "dlspeed":0,"size":100,"hash":f"{i:040x}","save_path":"/download"}
                for i in range(5)])
        self.assertTrue(r.url.path.endswith("/torrents/files"))
        self.assertEqual(r.headers["cookie"],"SID=temporary")
        index=int(r.url.params["hash"],16)
        return httpx.Response(200,json=[{"name":name,"progress":1} for name in [
            "folder/real.mkv", "different/real.mkv", "../media/real.mkv", "incomplete.mkv"][index:index+1]])

    def media_client(self, *, revoke=None):
        from app.integrations import media_import
        calls=[]
        async def factory(base, **kwargs):
            self.assertEqual(base,"https://media.test")
            self.assertTrue(kwargs["credentials"])
            def handle(r):
                calls.append(r)
                self.assertEqual(r.headers["authorization"].removeprefix('MediaBrowser Client="NAS Panel", Token="').removesuffix('"'),"personal-media")
                if r.url.path=="/Users/Me":
                    return httpx.Response(200,json={"Id":"1"*32})
                self.assertEqual(r.url.path,"/Items")
                self.assertEqual(r.url.params["UserId"],"1"*32)
                self.assertEqual(r.url.params["Limit"],"100")
                if revoke: revoke()
                return httpx.Response(200,json={"Items":[{"Type":"Movie","Path":"/media/folder/real.mkv",
                    "Name":"secret-library-title"}, {"Type":"Movie","Path":"/media/not-the-same/incomplete.mkv"}]})
            return httpx.AsyncClient(transport=httpx.MockTransport(handle))
        self.enterContext(patch.object(media_import,"upstream_client",side_effect=factory))
        return calls

    async def test_unattended_scanning_large_library_and_33_files_no_page_visits(self):
        from app.activity_observer import DownloadObserver
        from app.integrations import media_import, runtime
        from unittest.mock import AsyncMock
        self.make();media=self.link_media();sid=self.s["id"];uid=self.users[1]["id"];obs=DownloadObserver()
        def qb(req):
            if req.url.path.endswith("/auth/login"):return httpx.Response(204)
            if req.url.path.endswith("/info"):
                return httpx.Response(200,json=[{"state":"uploading","progress":1,"size":100,"dlspeed":0,
                    "hash":"a"*40,"save_path":"/download","name":"whole task"}])
            return httpx.Response(200,json=[{"progress":1,"name":f"clip-{i}.mkv"} for i in range(33)])
        self.handle=qb; offsets=[]
        async def upstream(*a,**kw):
            def handle(req):
                if req.url.path=="/Users/Me":return httpx.Response(200,json={"Id":"b"*32})
                offset=int(req.url.params["StartIndex"]);offsets.append(offset)
                return httpx.Response(200,json={"Items":[{"Type":"Movie","Path":"/media/clip-32.mkv" if i==999 else f"/other/{i}.mkv"}
                    for i in range(offset,min(offset+100,1000))]})
            return httpx.AsyncClient(transport=httpx.MockTransport(handle))
        self.enterContext(patch.object(media_import,"upstream_client",side_effect=upstream))
        self.enterContext(patch.object(runtime,"collect_service_data",new_callable=AsyncMock))
        self.enterContext(patch.object(obs,"enabled",return_value=True))
        await obs.tick();self.assertFalse(self.calls) # existing mapping not opted in
        cfg=store.get_service(sid)["settings"];cfg["import_mapping"]["background"]=True
        store.update_service(sid,{"settings":cfg},self.users[0]["id"])
        for _ in range(3):await obs.tick()
        self.assertEqual(offsets,list(range(0,1001,100)))
        # First actual UI request re-reads BOTH authorized sources using the
        # validated positive location, rather than needing 21 rounds of per-file catalogue scans.
        r=(await self.read(filter="complete")).json()["items"][0]
        self.assertEqual(r["import_state"],"matched");self.assertEqual(r["import_progress"],{
            "file_start":32,"file_count":1,"files_total":33,"library_start":900,"library_count":100})
        self.assertEqual(offsets[-1],900)
        token=self.h[1]["cookie"].split("=",1)[1];auth.revoke_session(token)
        before=(len(self.calls),len(offsets));await obs.tick()
        self.assertEqual((len(self.calls),len(offsets)),before)

    async def test_background_rotates_catalogue_pages_and_task_indices_without_manual_input(self):
        from app.integrations import media_import
        self.make();self.link_media();sid=self.s["id"];user=self.users[1]
        settings=store.get_service(sid)["settings"];settings["import_mapping"]["background"]=True
        store.update_service(sid,{"settings":settings},self.users[0]["id"])
        reads=[];jobs=[]
        def handler(req):
            if req.url.path.endswith("/auth/login"):return httpx.Response(204)
            if req.url.path.endswith("/info"):
                off=int(req.url.params["offset"]);reads.append(off)
                return httpx.Response(200,json=[{"state":"uploading","progress":1,"size":1,"dlspeed":0,
                    "hash":f"{i:040x}","save_path":"/download","name":"job"} for i in range(off,min(26,off+21))])
            jobs.append(int(req.url.params["hash"],16))
            return httpx.Response(200,json=[{"progress":1,"name":"file.mkv"}])
        self.handle=handler;self.media_client()
        digest=auth._hash(self.h[1]["cookie"].split("=",1)[1])
        for _ in range(10):
            count=len(jobs)
            await media_import.background_step(digest,user,store.get_service(sid,user["id"]),lambda:True)
            self.assertLessEqual(len(jobs)-count,4)
        self.assertEqual(reads[:4],[0,20,0,0])  # fourth slot prioritizes newest completions
        self.assertEqual(set(jobs),set(range(26)))
        self.assertGreaterEqual(reads.count(20),3)

    async def test_shared_background_index_1_20_100_large_completed_jobs(self):
        from app.integrations import media_import,media_index,import_hints
        from contextlib import closing
        from unittest.mock import patch
        self.make();m=self.link_media();sid=self.s["id"];user=self.users[1]
        settings=store.get_service(sid)["settings"];settings["import_mapping"]["background"]=True
        store.update_service(sid,{"settings":settings},self.users[0]["id"])
        session=auth._hash(self.h[1]["cookie"].split("=",1)[1])
        jobs=1;seen_offsets=[];file_reads=[];sorts=[];visible=True
        def handler(req):
            if req.url.path.endswith("/auth/login"):return httpx.Response(204)
            if req.url.path.endswith("/info"):
                start=int(req.url.params["offset"]);sorts.append(req.url.params["sort"])
                return httpx.Response(200,json=[{"state":"uploading","progress":1,"size":1,"dlspeed":0,
                    "hash":f"{i:040x}","save_path":"/download","name":f"Task {i}"}
                    for i in range(start,min(jobs,start+21))])
            j=int(req.url.params["hash"],16);file_reads.append(j)
            return httpx.Response(200,json=[{"progress":1,"name":f"folder{j}/clip-{i}.mkv"} for i in range(33)])
        self.handle=handler
        async def upstream(*a,**kw):
            def reply(req):
                if req.url.path=="/Users/Me":return httpx.Response(200,json={"Id":"1"*32})
                start=int(req.url.params["StartIndex"]);seen_offsets.append(start)
                return httpx.Response(200,json={"Items":[{"Type":"Movie","Path":
                    f"/media/folder{i-(1000-jobs)}/clip-32.mkv" if visible and i>=1000-jobs
                    else f"/media/unrelated/{i}.mp4"} for i in range(start,min(start+100,1000))]})
            return httpx.AsyncClient(transport=httpx.MockTransport(reply))
        self.enterContext(patch.object(media_import,"upstream_client",side_effect=upstream))
        summary=[]
        clock=10_000
        self.enterContext(patch.object(media_index,"monotonic",side_effect=lambda:clock))
        for jobs,max_turns in ((1,3),(20,8),(100,40)):
            # Each case starts with a new independent service generation and no
            # hints, including from the previous case's smaller population.
            store.update_service(sid,{"name":"Run "+str(jobs)},self.users[0]["id"])
            with closing(store._connect()) as db,db:db.execute(f"DELETE FROM {import_hints.TABLE}")
            seen_offsets.clear();file_reads.clear();sorts.clear()
            for turn in range(1,max_turns+1):
                previous=len(file_reads)
                clock+=60  # simulate the scheduled minute rather than a frozen clock
                await media_import.background_step(session,user,store.get_service(sid,user["id"]),lambda:True)
                self.assertLessEqual(len(file_reads)-previous,4)
                with closing(store._connect()) as db:
                    count=db.execute(f"SELECT count(*) FROM {import_hints.TABLE}").fetchone()[0]
                if count==jobs:break
            self.assertEqual(count,jobs)
            self.assertEqual(seen_offsets[:11],list(range(0,1001,100)))
            self.assertEqual(seen_offsets,[i%1100 for i in range(0,100*len(seen_offsets),100)])
            self.assertLessEqual(len(seen_offsets),{1:11,20:11,100:66}[jobs])
            self.assertEqual(set(sorts),{"completion_on"})
            summary.append((jobs,turn,len(file_reads),len(seen_offsets)))
            # Last page actual ASGI read: an index alone can never yield matched.
            response=await self.read(filter="complete",cursor="" if jobs<=20 else "q:80")
            rows=response.json()["items"]
            self.assertIn("matched",{r["import_state"] for r in rows})
            self.assertTrue(all(r.get("import_state")!="matched" or r["import_progress"]["file_start"]==32 for r in rows))
            self.assertNotIn("/media",response.text);self.assertNotIn("/download",response.text)
        print("background import benchmark (jobs, turns, file reads, media reads):",summary)
        # Even if a cached candidate remains, the current upstream path may
        # disappear; require live evidence, not cache success.
        visible=False
        r=await self.read(filter="complete",cursor="q:80",check=next(x["import_ref"] for x in rows if x["import_state"]=="matched"))
        self.assertIn("rechecking",{x["import_state"] for x in r.json()["items"]})
        seen_offsets.clear();file_reads.clear()
        # A second login session for exactly the same owner starts its own index.
        other=auth.create_session(user,"")
        await media_import.background_step(auth._hash(other),user,store.get_service(sid,user["id"]),lambda:True)
        self.assertEqual(seen_offsets,[0,100,200,300])
        self.assertNotIn("/media",repr(media_index._indices))
        self.assertNotIn("/download",repr(media_index._indices))
        for index in media_index._indices.values():
            self.assertTrue(all(isinstance(h,bytes) and len(h)==32 for _,paths,_ in index.pages.values() for h in paths))

    async def test_same_media_service_cross_user_and_same_scope_concurrent_index_reads(self):
        import asyncio
        from app.integrations import media_import,media_index,import_hints
        from contextlib import closing
        self.make();m=self.link_media();sid=self.s["id"]
        admin,member=self.users[:2]
        store.save_credentials(m["id"],admin["id"],{"token":"admin-media"},admin["id"])
        settings=store.get_service(sid)["settings"];settings["import_mapping"]["background"]=True
        store.update_service(sid,{"settings":settings},admin["id"])
        self.handle=lambda req: (httpx.Response(204) if req.url.path.endswith("/auth/login") else
            httpx.Response(200,json=[{"state":"uploading","progress":1,"size":1,"dlspeed":0,
                "hash":"a"*40,"save_path":"/download","name":"same shared task name"}]) if req.url.path.endswith("/info") else
            httpx.Response(200,json=[{"progress":1,"name":"same.mkv"}]))
        entered=asyncio.Event();release=asyncio.Event();seen=[];blocking=True
        async def factory(*a,**kw):
            async def reply(req):
                token=req.headers["authorization"].split('Token="')[1].split('"')[0]
                if req.url.path=="/Users/Me":
                    return httpx.Response(200,json={"Id":("a" if token=="admin-media" else "b")*32})
                seen.append(token)
                if blocking and token=="admin-media":
                    entered.set();await release.wait()
                return httpx.Response(200,json={"Items":[{"Type":"Movie","Path":"/media/same.mkv"}] if token in {"admin-media","new-member-media"} else []})
            return httpx.AsyncClient(transport=httpx.MockTransport(reply))
        self.enterContext(patch.object(media_import,"upstream_client",side_effect=factory))
        def digest_for(n):
            return auth._hash(self.h[n]["cookie"].split("=",1)[1])
        async def observe(n):
            u=self.users[n]
            await media_import.background_step(digest_for(n),u,store.get_service(sid,u["id"]),lambda:True)
        first=asyncio.create_task(observe(0))
        try:
            await asyncio.wait_for(entered.wait(),2)
            await asyncio.gather(observe(0),observe(1))
            self.assertEqual(seen,["admin-media","personal-media"])
        finally:
            release.set();await first
        blocking=False
        a=await self.panel.get(self.url,params={"filter":"complete"},headers=self.h[0])
        b=await self.read(filter="complete")
        self.assertEqual(a.json()["items"][0]["import_state"],"matched")
        self.assertEqual(b.json()["items"][0]["import_state"],"no_match_batch")
        self.assertNotEqual(a.json()["items"][0]["import_ref"],b.json()["items"][0]["import_ref"])
        store.save_credentials(m["id"],member["id"],{"token":"new-member-media"},member["id"])
        await observe(1)
        self.assertIn("new-member-media",seen)  # independently collected, never reused A's page
        self.assertEqual((await self.read(filter="complete")).json()["items"][0]["import_state"],"matched")

    async def test_background_index_discards_revoked_credentials_mid_media_read(self):
        from app.integrations import media_import,import_hints
        from contextlib import closing
        self.make();m=self.link_media();sid=self.s["id"];user=self.users[1]
        settings=store.get_service(sid)["settings"];settings["import_mapping"]["background"]=True
        store.update_service(sid,{"settings":settings},self.users[0]["id"])
        self.handle=self.complete_qb
        medcalls=self.media_client(revoke=lambda:store.save_credentials(m["id"],user["id"],{},user["id"]))
        token=self.h[1]["cookie"].split("=",1)[1]
        await media_import.background_step(auth._hash(token),user,store.get_service(sid,user["id"]),lambda:True)
        self.assertEqual(len(medcalls),2)
        with closing(store._connect()) as db:
            self.assertFalse(db.execute(f"SELECT 1 FROM {import_hints.TABLE}").fetchone())

    async def test_background_revocation_before_next_read_no_late_evidence(self):
        from app.integrations import media_import
        self.make();media=self.link_media();sid=self.s["id"];user=self.users[1]
        settings=store.get_service(sid)["settings"];settings["import_mapping"]["background"]=True
        updated=store.update_service(sid,{"settings":settings},self.users[0]["id"])
        def revoked(req):
            if req.url.path.endswith("/auth/login"):
                store.update_service(media["id"],{"visibility":"admin"},self.users[0]["id"])
                return httpx.Response(204)
            raise AssertionError("continued after ACL change")
        self.handle=revoked
        await media_import.background_step("digest",user,store.get_service(sid,user["id"]),lambda:True)
        self.assertEqual(len(self.calls),1)

    async def test_import_evidence_exact_files_and_media_acl(self):
        self.make(); m=self.link_media(); self.handle=self.complete_qb
        medcalls=self.media_client()
        r=await self.read(filter="complete"); self.assertEqual(r.status_code,200)
        self.assertEqual([i["import_state"] for i in r.json()["items"]],
            ["matched","no_match_batch","not_checked","no_match_batch","queued"])
        self.assertEqual(len(medcalls),2)
        self.assertEqual(len([c for c in self.calls if c.url.path.endswith("/files")]),4)
        for secret in ("/media","/download","secret-library-title","personal-media","hash"):
            self.assertNotIn(secret,r.text)
        self.calls.clear(); medcalls.clear()
        self.assertTrue(all("import_state" not in i for i in (await self.read()).json()["items"]))
        self.assertEqual(medcalls,[])
        store.update_service(m["id"],{"visibility":"admin","allowed_groups":[]},self.users[0]["id"])
        r=await self.read(filter="complete")
        self.assertTrue(all("import_state" not in i for i in r.json()["items"]))
        self.assertEqual(medcalls,[])

    async def test_import_revoked_while_reading_suppresses_result(self):
        self.make(); m=self.link_media(); self.handle=self.complete_qb
        self.media_client(revoke=lambda:store.update_service(m["id"],{"visibility":"admin","allowed_groups":[]},
            self.users[0]["id"]))
        r=await self.read(filter="complete")
        self.assertEqual(r.status_code,409)
        self.assertNotIn("matched",r.text)

    async def test_aria_import_uses_selected_complete_file_and_no_scan(self):
        self.make("aria2"); self.link_media()
        medcalls=self.media_client()
        def completed(r):
            q=json.loads(r.content)
            self.assertEqual(q["method"],"aria2.tellStopped")
            return httpx.Response(200,json={"id":q["id"],"jsonrpc":"2.0","result":[{
                "gid":"1"*16,"status":"complete","totalLength":"100","completedLength":"100",
                "downloadSpeed":"0","files":[{"path":"/download/folder/real.mkv","length":"100",
                "completedLength":"100","selected":"true"}]}]})
        self.handle=completed
        r=await self.read(filter="complete")
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()["items"][0]["import_state"],"matched")
        self.assertEqual(len(medcalls),2)
        self.assertNotIn("/download",r.text)

    async def test_rotates_20_tasks_and_rechecks_specific_identity_not_row_number(self):
        self.make(); self.link_media()
        seen=[]; order=list(range(20))
        def completed(r):
            if r.url.path.endswith("/auth/login"):
                return httpx.Response(204,headers={"set-cookie":"SID=temporary; Path=/prefix"})
            if r.url.path.endswith("/torrents/info"):
                return httpx.Response(200,json=[{"name":"duplicate","state":"uploading","progress":1,
                    "dlspeed":0,"size":100,"hash":f"{i:040x}","save_path":"/download"} for i in order])
            index=int(r.url.params["hash"],16);seen.append(index)
            return httpx.Response(200,json=[{"name":"folder/real.mkv","progress":1}])
        self.handle=completed; self.media_client()
        refs=[]
        for n in range(5):
            response=await self.read(filter="complete"); rows=response.json()["items"]
            self.assertEqual(response.status_code,200)
            self.assertEqual([i for i,r in enumerate(rows) if r["import_state"]=="matched"],list(range(4*n,4*n+4)))
            if not refs: refs=[r["import_ref"] for r in rows]
            self.assertEqual([r["import_ref"] for r in rows],refs)
        self.assertEqual(seen,list(range(20)))
        order.reverse()
        selected=await self.read(filter="complete",check=refs[19])
        self.assertEqual(selected.json()["items"][0]["import_state"],"matched")
        self.assertEqual(seen,list(range(20))+[19])
        order.remove(19)
        self.assertEqual((await self.read(filter="complete",check=refs[19])).status_code,409)
        order[1]=order[0] # ambiguous IDs have no check selector
        self.assertEqual((await self.read(filter="complete",check=refs[18])).status_code,409)
        self.assertEqual((await self.read(filter="all",check=refs[18])).status_code,400)
        self.assertEqual((await self.read(filter="complete",check="../file")).status_code,400)
        self.assertEqual(len(seen),21)

    async def test_multi_file_multimedia_page_aria_exact_match_and_credential_scope(self):
        from app.integrations import media_import
        self.make("aria2");target=self.link_media()
        def completed(r):
            q=json.loads(r.content)
            return httpx.Response(200,json={"id":q["id"],"jsonrpc":"2.0","result":[{
                "gid":"a"*16,"status":"complete","totalLength":"3300","completedLength":"3300",
                "downloadSpeed":"0","files":[{"path":f"/download/e{i:02}.mkv","length":"100",
                "completedLength":"100","selected":"true"} for i in range(33)]}]})
        self.handle=completed
        offsets=[]; visible=True
        async def factory(base, **_):
            def handle(r):
                if r.url.path=="/Users/Me":
                    return httpx.Response(200,json={"Id":"b"*32})
                self.assertEqual(r.url.path,"/Items");self.assertEqual(r.url.params["UserId"],"b"*32)
                index=int(r.url.params["StartIndex"]);offsets.append(index)
                self.assertIn(index,[0,100])
                return httpx.Response(200,json={"Items":([{"Type":"Movie","Path":f"/media/other/e{i:02}.mkv"}
                          for i in range(100)] if not index else ([{"Type":"Episode","Path":"/media/e32.mkv"}] if visible else []))})
            return httpx.AsyncClient(transport=httpx.MockTransport(handle))
        self.enterContext(patch.object(media_import,"upstream_client",side_effect=factory))
        response=await self.read(filter="complete")
        ref=response.json()["items"][0]["import_ref"]
        for state in ["no_match_batch","no_match_batch","matched"]:
            response=await self.read(filter="complete",check=ref)
            self.assertEqual(response.json()["items"][0]["import_state"],state)
            for secret in ["/download","/media","aaaaaaa","personal-media","e32.mkv"]:
                self.assertNotIn(secret,response.text)
        self.assertEqual(offsets,[0,100,0,100])
        # The confirmed file/page is a durable lookup hint, never a cached
        # assertion. A worker restart forgets selectors/cursors but not evidence.
        media_import._cursors.clear()
        for _ in range(3):
            response=await self.read(filter="complete",check=ref)
            self.assertEqual(response.json()["items"][0]["import_state"],"matched")
        self.assertEqual(offsets,[0,100,0,100,100,100,100])
        # If Jellyfin stops returning the file, an old positive cannot persist.
        visible=False
        response=await self.read(filter="complete",check=ref)
        self.assertEqual(response.json()["items"][0]["import_state"],"rechecking")
        self.assertEqual(offsets[-1],100)
        response=await self.read(filter="complete",check=ref)
        self.assertEqual(response.json()["items"][0]["import_state"],"no_match_batch")
        self.assertEqual(offsets[-1],0)
        before=offsets.copy()
        # An independent Panel session cannot replay the previous session's selector.
        fresh=auth.create_session(self.users[1],"")
        stale=await self.panel.get(self.url,params={"filter":"complete","check":ref},headers={
            **self.h[1],"cookie":f"{auth.SESSION_COOKIE}={fresh}"})
        self.assertEqual(stale.status_code,409)
        store.save_credentials(target["id"],self.users[1]["id"],{"token":"replacement"},self.users[1]["id"])
        self.assertEqual((await self.read(filter="complete",check=ref)).status_code,409)
        self.assertEqual(offsets,before)

    async def test_durable_witness_needs_same_current_path_and_live_visible_library(self):
        from app.integrations import import_hints
        from contextlib import closing
        self.make();self.link_media()
        self.media_client()
        moved=False
        def handle(r):
            if r.url.path.endswith("/files") and int(r.url.params["hash"],16)==0 and moved:
                return httpx.Response(200,json=[{"name":"renamed/real.mkv","progress":1}])
            return self.complete_qb(r)
        self.handle=handle
        r=(await self.read(filter="complete")).json()["items"][0]
        self.assertEqual(r["import_state"],"matched")
        # Stored rows have no title, upstream/task ID, credential or file path.
        with closing(store._connect()) as db:
            row=db.execute(f"SELECT * FROM {import_hints.TABLE}").fetchone()
            self.assertEqual([len(row[x]) for x in ("ref","file_key")],[64,64])
            self.assertEqual(len(row),5)
        moved=True
        r=(await self.read(filter="complete",check=r["import_ref"])).json()["items"][0]
        self.assertEqual(r["import_state"],"source_changed")
        self.assertNotIn("real.mkv",str(r))
        with closing(store._connect()) as db:
            self.assertFalse(db.execute(f"SELECT 1 FROM {import_hints.TABLE}").fetchone())

    async def test_same_task_two_panel_accounts_are_independent_even_same_media_account(self):
        self.make();target=self.link_media();self.handle=self.complete_qb
        store.save_credentials(target["id"],self.users[0]["id"],{"token":"personal-media"},self.users[0]["id"])
        calls=self.media_client()
        async def scoped(n, **params):
            return await self.panel.get(self.url,params={"filter":"complete",**params},headers=self.h[n])
        a=(await scoped(0)).json()["items"];b=(await scoped(1)).json()["items"]
        self.assertEqual(a[0]["import_state"],b[0]["import_state"])
        self.assertNotEqual(a[0]["import_ref"],b[0]["import_ref"])
        calls.clear()
        self.assertEqual((await scoped(0,check=b[0]["import_ref"])).status_code,409)
        self.assertEqual((await scoped(1,check=a[0]["import_ref"])).status_code,409)
        self.assertEqual(calls,[])
        self.assertEqual((await scoped(1,check=b[0]["import_ref"])).json()["items"][0]["import_state"],"matched")
        self.calls.clear();calls.clear()
        store.delete_credentials(target["id"],self.users[1]["id"],self.users[1]["id"])
        response=await scoped(1)
        self.assertEqual(response.json()["items"][0]["import_state"],"media_credentials_required")
        self.assertNotIn("import_ref",response.text);self.assertEqual(calls,[])
        self.assertFalse(any(r.url.path.endswith("/files") for r in self.calls))

    async def test_invalid_mapping_target_rejected_on_write(self):
        self.make()
        with self.assertRaises(ValueError):
            store.update_service(self.s["id"],{"settings":{"import_mapping":{"jellyfin_id":self.s["id"],
                "download_root":"/download","library_root":"/media"}}},self.users[0]["id"])
        self.assertFalse(store.get_service(self.s["id"])["settings"].get("import_mapping"))
