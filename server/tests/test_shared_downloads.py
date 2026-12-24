import asyncio
from contextlib import closing
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from app import auth,config,main,runtime_settings,shared_downloads as shared
from app.activity_observer import DownloadObserver
from app.integrations import runtime,store
from app.health import _database_issue
from tools.panel_backup import _verify_sqlite


class SharedDownloads(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.path=root/'db'
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=self.path,SESSION_SECRET='x'*48,SERVICE_ENCRYPTION_KEY='y'*48,PANEL_PUBLIC_ORIGIN='https://panel.test',DOWNLOAD_ACTIVITY_BACKGROUND=False))
        self.enterContext(patch.object(auth,"is_configured",return_value=True))
        self.enterContext(patch.object(main,"_REQUEST_LIMITER",main.SlidingWindowLimiter()))
        auth.initialize_store();store.initialize_store();runtime_settings.initialize_store()
        self.admin={"id":"a"*64,"role":"admin","groups":[]}
        self.alice={"id":"b"*64,"role":"member","groups":["media"]}
        self.bob={"id":"c"*64,"role":"member","groups":["games"]}
        self.url="https://panel.test"
        self.panel=httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url=self.url)
        self.addAsyncCleanup(self.panel.aclose)
        self.s=self.make("qbittorrent","shared")
        self.path_api=f"/api/services/{self.s['id']}/shared-download-observation"
        self.observer=DownloadObserver()
        self.progress=0.2;self.calls=[]
        self.side_effect=None
        async def factory(base,**kw):
            def respond(req):
                self.calls.append(req.url.path)
                if req.url.path=="/api/v2/auth/login":
                    self.assertIn(b"share",req.content)
                    if self.side_effect:self.side_effect()
                    return httpx.Response(204)
                self.assertEqual(req.url.path,"/api/v2/sync/maindata")
                return httpx.Response(200,json={"full_update":True,"server_state":{},"torrents":{
                    **getattr(self,"other_tasks",{}),"d"*40:{"state":"uploading" if self.progress==1 else "downloading","progress":self.progress,"name":"private-task-name"}}})
            return httpx.AsyncClient(transport=httpx.MockTransport(respond))
        self.enterContext(patch.object(runtime,"upstream_client",side_effect=factory))

    def make(self,adapter,mode):
        s=store.create_service({"adapter_id":adapter,"credential_mode":mode,"name":"shared-instance",
            "visibility":"groups","allowed_groups":["media"],"base_url":"https://downloads.test","public_url":"https://ui.test"},self.admin["id"])
        store.save_credentials(s["id"],self.admin["id"],{"username":"share","password":"share"} if adapter=="qbittorrent" else {"token":"share"},self.admin["id"])
        return store.get_service(s["id"])

    async def api(self,body=None,who=None,path=None,rev=None):
        who=who or self.admin
        token=auth.create_session(who,"")
        try:
            if body is not None and "view" not in body:
                state=await self.panel.get(path or self.path_api,headers={"cookie":auth.SESSION_COOKIE+"="+token,
                    "X-NAS-User-ID":who["id"],"X-NAS-Service-Revision":str(rev or self.s["revision"])})
                if state.status_code!=200:return state
                body={**body,"view":state.json()["view"]}
            return await self.panel.request("PUT" if body is not None else "GET",path or self.path_api,json=body,headers={
                "cookie":auth.SESSION_COOKIE+"="+token,"origin":self.url,"X-NAS-User-ID":who["id"],
                "X-NAS-Service-Revision":str(rev or self.s["revision"])})
        finally:auth.revoke_session(token)

    async def enable(self):
        runtime_settings.update_settings({"DOWNLOAD_ACTIVITY_BACKGROUND":True},self.admin["id"])
        r=await self.api({"enabled":True,"expected":None});self.assertEqual(r.status_code,200,r.text)
        return r.json()["grant"]

    def event_count(self):
        with closing(store._connect()) as db:return db.execute("SELECT count(*) FROM panel_shared_download_events").fetchone()[0]

    async def test_offline_shared_only_gated_two_accounts_and_restart(self):
        await self.observer.tick();self.assertEqual(self.calls,[])
        denied=await self.api({"enabled":True,"expected":None});self.assertEqual(denied.status_code,409)
        runtime_settings.update_settings({"DOWNLOAD_ACTIVITY_BACKGROUND":True},"admin");await self.observer.tick();self.assertEqual(self.calls,[])
        self.assertEqual((await self.api(who=self.alice)).status_code,403)
        per=self.make("qbittorrent","per-user")
        self.assertEqual((await self.api({"enabled":True,"expected":None},path=f"/api/services/{per['id']}/shared-download-observation",rev=per["revision"])).status_code,409)
        grant=await self.enable()
        self.assertEqual(auth.activity_observer_sessions(),[])
        # Shared slot only: fail if the personal credential loader is called, not even once.
        with patch.object(store,"load_credentials",side_effect=AssertionError("no personal slot")):
            await self.observer.tick(); self.assertEqual(self.event_count(),0)
            self.progress=1;await self.observer.tick();await self.observer.tick()
        self.assertEqual(self.calls.count("/api/v2/sync/maindata"),3);self.assertEqual(self.event_count(),1)
        self.assertIn("共享实例",str(store.collection_activity(self.alice)));self.assertNotIn("私",str(store.collection_activity(self.alice)))
        self.assertNotIn("private-task-name",str(store.collection_activity(self.alice)))
        self.assertFalse(store.collection_activity(self.bob));self.assertTrue(store.collection_activity(self.admin))
        store.initialize_store();self.assertTrue(store.collection_activity(self.alice))
        self.assertEqual((await self.api({"enabled":False,"expected":"0"*32})).status_code,409)
        self.assertEqual((await self.api({"enabled":False,"expected":grant})).status_code,200)
        self.assertEqual(self.event_count(),0);self.assertFalse(store.collection_activity(self.alice))
        await self.observer.tick();self.assertEqual(len(self.calls),6)
        self.assertNotEqual(await self.enable(),grant);await self.observer.tick();self.assertEqual(self.event_count(),0)

    async def test_large_shared_queue_tracks_completion_after_512_unfinished(self):
        self.other_tasks={format(i,"040x"):{"state":"downloading","progress":.7} for i in range(512)}
        await self.enable();await self.observer.tick()
        self.assertEqual(self.event_count(),0)
        self.progress=1
        await self.observer.tick();await self.observer.tick()
        self.assertEqual(self.event_count(),1)
        self.assertIn("下载完成",str(store.collection_activity(self.alice)))
        self.assertFalse(store.collection_activity(self.bob))
        store.initialize_store()
        self.assertEqual(self.event_count(),1)

    async def test_disable_between_login_and_summary_and_stale_acl(self):
        grant=await self.enable()
        self.side_effect=lambda: runtime_settings.update_settings({"DOWNLOAD_ACTIVITY_BACKGROUND":False},"admin")
        await self.observer.tick();self.assertEqual(self.calls,["/api/v2/auth/login"]);self.assertEqual(self.event_count(),0)
        self.side_effect=None;self.assertNotEqual(await self.enable(),grant)
        await self.observer.tick();self.progress=1;await self.observer.tick()
        self.assertEqual(self.event_count(),1)
        old=store.list_services(self.alice)
        store.update_service(self.s["id"],{"allowed_groups":["games"]},self.admin["id"])
        self.assertFalse(store.collection_activity(self.alice,visible_services=old))
        self.assertFalse(store.collection_activity(self.bob));self.assertEqual(shared.grants(),[])
        n=len(self.calls);await self.observer.tick();self.assertEqual(len(self.calls),n)

    async def test_v2_upgrade_and_v3_missing_both_or_malformed_refused(self):
        with closing(store._connect()) as db,db:
            for n in ["panel_shared_download_grants","panel_shared_download_events"]:db.execute("DROP TABLE "+n)
            db.execute("UPDATE nas_service_schema SET version=2")
        _verify_sqlite(self.path,check_restore_compatibility=True);store.initialize_store()
        with closing(store._connect()) as db,db:self.assertEqual(db.execute("SELECT version FROM nas_service_schema").fetchone()[0],5)
        self.assertIsNone(_database_issue(self.path));_verify_sqlite(self.path,check_restore_compatibility=True)
        with closing(store._connect()) as db,db:db.execute("ALTER TABLE panel_shared_download_grants ADD COLUMN unexpected INTEGER")
        self.assertIsNotNone(_database_issue(self.path))
        with self.assertRaises(ValueError):store.initialize_store()
        with self.assertRaises(ValueError):_verify_sqlite(self.path,check_restore_compatibility=True)
        with closing(store._connect()) as db,db:
            for n in ["panel_shared_download_grants","panel_shared_download_events"]:db.execute("DROP TABLE "+n)
        self.assertIsNotNone(_database_issue(self.path))
        with self.assertRaises(ValueError):store.initialize_store()
        with self.assertRaises(ValueError):_verify_sqlite(self.path,check_restore_compatibility=True)

    async def test_aria_without_sessions_minimal_fields_and_actual_dashboard_acl(self):
        import json
        from app.integrations import owned_services
        s=self.make("aria2","shared")
        runtime_settings.update_settings({"DOWNLOAD_ACTIVITY_BACKGROUND":True},"admin")
        path=f"/api/services/{s['id']}/shared-download-observation"
        self.assertEqual((await self.api({"enabled":True,"expected":None},path=path,rev=s["revision"])).status_code,200)
        methods=[];done=False
        async def aria(base,**kw):
            def rpc(req):
                data=json.loads(req.content);m=data["id"];methods.append(m)
                self.assertEqual(data["params"][0],"token:share")
                if m=="getVersion":r={"version":"1.37.0","enabledFeatures":[]}
                elif m=="getGlobalStat":r={"downloadSpeed":"0","uploadSpeed":"0","numActive":str(int(not done)),"numWaiting":"0","numStopped":str(int(done))}
                else:
                    self.assertEqual(data["params"][-1],["gid","status"])
                    r=[{"gid":"ad"*8,"status":"complete" if done else "active"}] if (done and m=="tellStopped" or not done and m=="tellActive") else []
                return httpx.Response(200,json={"jsonrpc":"2.0","id":m,"result":r})
            return httpx.AsyncClient(transport=httpx.MockTransport(rpc))
        with patch.object(owned_services,"upstream_client",side_effect=aria),patch.object(store,"load_credentials",side_effect=AssertionError):
            self.assertEqual(auth.activity_observer_sessions(),[])
            await self.observer.tick();done=True;await self.observer.tick()
            await DownloadObserver().tick();self.assertEqual(len(methods),15)
        self.assertEqual(self.event_count(),1)
        with patch.object(runtime,"collect_service_data",return_value={"state":"unavailable"}):
            for u,visible in [(self.alice,True),(self.bob,False)]:
                r=await self.api(who=u,path="/api/panel");self.assertEqual(r.status_code,200,r.text[:160])
                activity=r.json()["activity"]
                self.assertEqual(any(e["id"].startswith("shared-completion-") for e in activity),visible)
                self.assertNotIn("ad"*8,str(activity));self.assertNotIn("token:share",str(activity))
        store.save_credentials(s["id"],self.admin["id"],{"token":"rotated"},self.admin["id"])
        self.assertFalse(shared.grants());self.assertEqual(self.event_count(),0)

    async def test_rename_keeps_consent_events_and_queued_personal_history_after_restart(self):
        sid=self.s["id"]; grant=await self.enable()
        await self.observer.tick();self.progress=1;await self.observer.tick()
        # Durable/queued personal events from a different downloader share no
        # account or grant; the SQLite flush occurs AFTER the metadata edit.
        per=self.make("qbittorrent","per-user");pid=per["id"];aid=self.alice["id"]
        store.save_credentials(pid,aid,{"username":"alice","password":"fixture"},aid)
        generation=store.get_service(pid,aid)["activity_revision"]
        for done in [False,True]:
            store.record_download_observation(pid,generation,aid,{"p":done})
        before=store.get_service(sid)
        with closing(store._connect()) as db,db:
            db.execute("ALTER TABLE services DROP COLUMN download_revision")
            db.execute("UPDATE nas_service_schema SET version=4")
        _verify_sqlite(self.path,check_restore_compatibility=True)
        store.initialize_store()
        for i in range(2):
            shared_row=store.update_service(sid,{"name":"新版"+str(i)},self.admin["id"])
            store.update_service(pid,{"name":"个人新版"+str(i)},self.admin["id"])
        self.assertEqual(shared_row["download_revision"],before["revision"])
        self.assertGreater(shared_row["config_revision"],shared_row["download_revision"])
        self.assertEqual(shared.grants(),[(sid,before["revision"],grant)])
        self.assertEqual((await self.api(rev=shared_row["config_revision"])).json()["grant"],grant)
        self.assertEqual((await self.api(rev=before["revision"])).status_code,409)
        import time
        await store.flush_collection_events(int(time.time()));store.initialize_store()
        await store.restore_collection_events(int(time.time()))
        history=str(store.collection_activity(self.alice))
        self.assertIn("新版1 下载完成",history);self.assertIn("个人新版1 下载完成",history)
        self.assertNotIn("个人新版1",str(store.collection_activity(self.admin)))
        self.assertFalse(store.collection_activity(self.bob))
        store.save_credentials(pid,aid,{"username":"new","password":"fixture"},aid)
        self.assertNotIn("个人新版1",str(store.collection_activity(self.alice)))
        self.assertIn("新版1 下载完成",str(store.collection_activity(self.alice)))
        for groups in (["games"],["media"]):
            store.update_service(sid,{"allowed_groups":groups},self.admin["id"])
            self.assertFalse(shared.grants());self.assertFalse(self.event_count())
        self.assertGreater(store.get_service(sid)["download_revision"],before["revision"])
        with closing(store._connect()) as db,db:
            db.execute("UPDATE services SET download_revision=revision+1")
        with self.assertRaisesRegex(RuntimeError,"invalid download revision"):store.initialize_store()
        with self.assertRaisesRegex(ValueError,"invalid download revision"):_verify_sqlite(self.path,check_restore_compatibility=True)
        with closing(store._connect()) as db,db:db.execute("ALTER TABLE services DROP COLUMN download_revision")
        self.assertIsNotNone(_database_issue(self.path))
        with self.assertRaisesRegex(RuntimeError,"download revision column"):store.initialize_store()

    async def test_global_optout_purges_consent_and_history_without_revivals(self):
        await self.enable();await self.observer.tick();self.progress=1;await self.observer.tick()
        self.assertEqual(self.event_count(),1)
        runtime_settings.update_settings({"DOWNLOAD_ACTIVITY_BACKGROUND":False},"admin")
        with closing(store._connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM panel_shared_download_grants").fetchone()[0],0)
        self.assertEqual(self.event_count(),0)
        runtime_settings.update_settings({"DOWNLOAD_ACTIVITY_BACKGROUND":True},"admin")
        store.initialize_store();self.assertFalse(shared.grants());self.assertFalse(store.collection_activity(self.alice))
        start=len(self.calls);await self.observer.tick();self.assertEqual(len(self.calls),start)

    async def test_scheduler_rotates_more_than_one_shared_page(self):
        runtime_settings.update_settings({"DOWNLOAD_ACTIVITY_BACKGROUND":True},"admin")
        instances=[self.s]+[self.make("qbittorrent","shared") for _ in range(10)]
        for s in instances:
            p=f"/api/services/{s['id']}/shared-download-observation"
            self.assertEqual((await self.api({"enabled":True,"expected":None},path=p,rev=s["revision"])).status_code,200)
        seen=[]
        async def count(ticket):seen.append(ticket[0])
        with patch.object(shared,"observe",side_effect=count):
            await self.observer.tick();self.assertEqual(len(seen),8)
            await self.observer.tick();self.assertEqual(len(set(seen)),11)
            await self.observer.tick();self.assertEqual(seen[:8],seen[11:])

    async def test_unused_view_cannot_reenable_after_grant_aba_global_toggle_or_logout(self):
        runtime_settings.update_settings({"DOWNLOAD_ACTIVITY_BACKGROUND":True},"admin")
        token=auth.create_session(self.admin,"")
        self.addCleanup(auth.revoke_session,token)
        headers={"cookie":auth.SESSION_COOKIE+"="+token,"origin":self.url,"X-NAS-User-ID":self.admin["id"],"X-NAS-Service-Revision":str(self.s["revision"])}
        async def read():return (await self.panel.get(self.path_api,headers=headers)).json()
        async def write(value):
            return await self.panel.put(self.path_api,headers=headers,json={"enabled":not value["grant"],"expected":value["grant"],"view":value["view"]})
        stale=await read();new=await read()
        granted=await write(new);self.assertEqual(granted.status_code,200,granted.text)
        revoked=await write(granted.json());self.assertEqual(revoked.status_code,200)
        self.assertEqual((await write(stale)).status_code,409)
        before_global=await read()
        runtime_settings.update_settings({"DOWNLOAD_ACTIVITY_BACKGROUND":False},"admin")
        runtime_settings.update_settings({"DOWNLOAD_ACTIVITY_BACKGROUND":True},"admin")
        self.assertEqual((await write(before_global)).status_code,409)
        # A different session for the same administrator cannot replay the old view.
        before_logout=await read()
        self.assertEqual((await self.api({"enabled":True,"expected":None,"view":before_logout["view"]})).status_code,409)
        still_valid=await read()
        connect=store._connect
        def revoke_before_write_lock():
            auth.revoke_session(token)
            return connect()
        with patch.object(store,"_connect",side_effect=revoke_before_write_lock):
            self.assertEqual((await write(still_valid)).status_code,403)
        self.assertEqual(shared.grants(),[])
