"""Real production ASGI router, sessions, SQLite and files; only mount identity is synthetic."""
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from app import auth, config, main, sso_enrollment_io as io, sso_enrollment_routes as routes
from app.integrations import store

PANEL = "https://panel.test"
BASE = "/api/admin/sso-enrollment"
CID = "c" * 32


class SsoEnrollment(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.proj, self.inbox = tmp/"projection", tmp/"inbox"
        self.proj.mkdir(); self.inbox.mkdir(mode=0o700)
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=tmp/"db", SESSION_SECRET="s"*44,
            PANEL_PUBLIC_ORIGIN=PANEL, SERVICE_ENCRYPTION_KEY="k"*44))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.enterContext(patch.dict(os.environ, NASP_SSO_ENROLLMENT_ENABLED="1"))
        self.enterContext(patch.object(main, "_REQUEST_LIMITER", main.SlidingWindowLimiter()))
        # Only replace directory mount acquisition and the projection UID/readonly
        # assertions. File opening/no-follow/atomic publish and JSON/CAS are real.
        @contextmanager
        def directory(_, *, projection):
            fd=os.open(self.proj if projection else self.inbox, io.FLAGS|os.O_DIRECTORY)
            try: yield fd
            finally: os.close(fd)
        self.enterContext(patch.object(io, "directory", directory))
        check=io.checked_node
        def checked_node(fd, *, directory, mode, owner, readonly):
            return check(fd,directory=directory,mode=mode,owner=os.geteuid(),readonly=False)
        self.enterContext(patch.object(io, "checked_node", checked_node))
        auth.initialize_store(); store.initialize_store()
        self.admin = {"id":"a"*64,"username":"admin","role":"admin","groups":["admin"]}
        self.member = {"id":"b"*64,"username":"member","role":"member","groups":["family"]}
        self.token = auth.create_session(self.admin, "synthetic")
        self.mt = auth.create_session(self.member, "synthetic")
        self.s = store.create_service({"name":"music","base_url":"https://music.test", "adapter_id":"webmusic"}, self.admin["id"])
        self.c = {"candidate_id":CID,"service_id":self.s["id"],"config_revision":self.s["revision"],"adapter_id":"webmusic","label":"客厅音乐",
                "allowed_groups":["admin","family"],"required_groups":["admin"],"groups":[],"state":"available","revision":0}
        self.catalog()
        self.body={"candidate_id":CID,"expected_revision":0,"verb":"create","groups":["admin","family"]}
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url=PANEL)
        self.addAsyncCleanup(self.client.aclose)

    def project(self,name,v):
        p=self.proj/name;p.write_text(json.dumps(v,ensure_ascii=False));p.chmod(0o644)
    def catalog(self):
        self.project("catalog.json",{"version":1,"candidates":[self.c]})
    def headers(self,member=False):
        return {"X-NAS-User-ID":(self.member if member else self.admin)["id"],"Origin":PANEL,
                "Cookie":auth.SESSION_COOKIE+"="+(self.mt if member else self.token)}
    async def post(self,**overrides):
        return await self.client.post(BASE+"/proposals",headers=self.headers(),json=self.body|overrides)
    async def view(self):
        r=await self.client.get(BASE,headers=self.headers())
        self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.headers["cache-control"],"no-store")
        return r.json()["items"][0]
    def ack(self,p,**extra):
        v=json.loads(p.read_text())
        self.project("receipt-"+v["request_id"]+".json", {"version":1,"request_id":v["request_id"],
                     "candidate_id":CID,"state":"candidate_not_applied","code":"ok","revision":v["expected_revision"]+1}|extra)
        p.unlink()

    async def test_match_reason_admin_only_without_target_disclosure(self):
        self.assertEqual((await self.view())["service_match"], "matched")
        self.c["config_revision"] += 1
        self.catalog()
        changed=await self.view()
        self.assertEqual((changed["service_match"], changed["service_available"]), ("review_required",False))
        self.assertNotIn(self.s["id"], json.dumps(changed))
        self.assertNotIn("music.test", json.dumps(changed))
        self.assertEqual((await self.post()).status_code,409)
        self.c["service_id"]="e"*32
        self.catalog()
        self.assertEqual((await self.view())["service_match"],"missing")
        self.assertEqual((await self.client.get(BASE,headers=self.headers(True))).status_code,403)

    async def test_matched_application_observation_is_display_only_and_bounded(self):
        self.assertEqual((await self.view())["application_observation"],{"state":"unknown","freshness":"unknown"})
        with store._connect() as db:
            db.execute("""UPDATE services SET health_state=?, health_checked_at=?,health_error=?
                WHERE id=?""",("healthy",590,"private-text",self.s["id"]))
        with store._connect() as db:
            import time
            db.execute("UPDATE services SET health_checked_at=? WHERE id=?",(int(time.time()),self.s["id"]))
        row=await self.view()
        self.assertEqual(row["application_observation"],{"state":"healthy","freshness":"recent"})
        self.assertEqual(row["active"],"unknown")
        self.assertNotIn("private-text",json.dumps(row))
        with store._connect() as db:
            db.execute("UPDATE services SET health_checked_at=health_checked_at-121 WHERE id=?",(self.s["id"],))
        self.assertEqual((await self.view())["application_observation"],{"state":"healthy","freshness":"historical"})
        with store._connect() as db:
            db.execute("UPDATE services SET health_checked_at=? WHERE id=?",(int(time.time())+300,self.s["id"]))
        self.assertEqual((await self.view())["application_observation"],{"state":"unknown","freshness":"unknown"})
        self.c["config_revision"]+=1
        self.catalog()
        self.assertNotIn("application_observation",await self.view())
        self.assertEqual((await self.post()).status_code,409)

    async def test_automatic_status_needs_exact_desired_revision_and_live_epoch(self):
        from types import SimpleNamespace
        def projection(revision,state,epoch=None):
            self.project("auto-apply.json",{"version":1,"candidate_id":CID,"revision":revision,
                                          "state":state,"epoch":epoch})
        projection(0,"ready")
        self.assertEqual((await self.view())["auto_apply"],"ready")
        self.assertEqual((await self.post()).status_code,202)
        path,=self.inbox.glob("*.json");self.ack(path)
        self.c.update(state="staged",revision=1,groups=["admin","family"]);self.catalog()
        self.assertEqual((await self.view())["auto_apply"],"unknown")
        projection(1,"applying")
        self.assertEqual((await self.post(verb="update",expected_revision=1,groups=["admin"])).status_code,409)
        projection(1,"applied",11)
        lease=SimpleNamespace(inspect=lambda service:("active",SimpleNamespace(epoch=10)))
        with patch.object(routes.bridge_activation,"ACTIVE",SimpleNamespace(lease=lease)):
            row=await self.view()
            self.assertEqual((row["active"],row["auto_apply"]),("active","admission_unconfirmed"))
            self.assertEqual((await self.post(verb="update",expected_revision=1,groups=["admin"])).status_code,409)
            lease.inspect=lambda service:("active",SimpleNamespace(epoch=11))
            self.assertEqual((await self.view())["auto_apply"],"applied")
            self.assertEqual((await self.post(verb="update",expected_revision=1,groups=["admin"])).status_code,202)
        path,=self.inbox.glob("*.json");self.ack(path)
        self.c.update(revision=2,groups=["admin"],config_revision=self.c["config_revision"]+1);self.catalog()
        projection(2,"applied",12)
        self.assertFalse((await self.view())["service_available"])
        self.assertEqual((await self.post(verb="update",expected_revision=2,groups=["admin","family"])).status_code,409)
        self.assertEqual((await self.post(verb="retire",expected_revision=2,groups=[])).status_code,202)

    async def test_dual_status_global_pending_and_stale_revision_fence(self):
        # Actual SQLite services, real ASGI route, typed projection files.
        # Runtime epoch observation is isolated in this display/queue test.
        q=store.create_service({"name":"qbit","base_url":"https://qbit.test","adapter_id":"qbittorrent",
                                "visibility":"admin","credential_mode":"shared"},self.admin["id"])
        c1=self.c|{"state":"staged","revision":1,"groups":["admin","family"]}
        c2={"candidate_id":"d"*32,"service_id":q["id"],"config_revision":q["revision"],
            "adapter_id":"qbittorrent","label":"下载","allowed_groups":["admin"],"required_groups":["admin"],
            "groups":["admin"],"revision":1,"state":"staged"}
        self.project("catalog.json",{"version":1,"candidates":[c1,c2]})
        def project(state,other=None):
            rows=[{"candidate_id":c["candidate_id"],"revision":c["revision"],"state":state,
                   "epoch":99 if state=="applied" else None} for c in (c1,c2)]
            if other:rows[1].update(other)
            self.project("auto-apply.json",{"version":2,"maintenance_scope":"all_managed_routes","items":rows})
        async def all_rows():
            r=await self.client.get(BASE,headers=self.headers())
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["maintenance_scope"],"all_managed_routes")
            return r.json()["items"]
        import time
        with store._connect() as db:
            for svc,state in ((self.s,"healthy"),(q,"unhealthy")):
                db.execute("UPDATE services SET health_state=?,health_checked_at=? WHERE id=?",(state,int(time.time()),svc["id"]))
        with patch.object(routes,"active_observation",return_value=("active",99)):
            project("blocked")
            rows=await all_rows()
            self.assertEqual([row["application_observation"]["state"] for row in rows],["healthy","unhealthy"])
            self.assertEqual([row["active"] for row in rows],["unknown","unknown"])
            for phase in ("applying","blocked","disabled"):
                project(phase)
                rows=await all_rows()
                self.assertEqual([row["auto_apply"] for row in rows],[phase,phase])
                self.assertEqual([row["active"] for row in rows],["unknown","unknown"])
                self.assertEqual((await self.post(verb="retire",expected_revision=1,groups=[])).status_code,409)
            project("applied")
            self.assertEqual([row["active"] for row in await all_rows()],["active","active"])
            project("applied",{"revision":0})
            rows=await all_rows()
            self.assertEqual([row["auto_apply"] for row in rows],["unknown","unknown"])
            self.assertEqual([row["active"] for row in rows],["unknown","unknown"])
            self.assertEqual((await self.post(verb="retire",expected_revision=1,groups=[])).status_code,409)
            project("applied",{"epoch":100})
            r=await self.client.get(BASE,headers=self.headers())
            self.assertEqual(r.status_code,503)
            project("applying",{"state":"ready"})
            self.assertEqual((await self.client.get(BASE,headers=self.headers())).status_code,503)
        project("applied")
        with patch.object(routes,"active_observation",side_effect=lambda service:("active",99 if service["id"]==self.s["id"] else 100)):
            rows=await all_rows()
            self.assertEqual([row["auto_apply"] for row in rows],["applied","admission_unconfirmed"])
            self.assertEqual([row["active"] for row in rows],["active","unknown"])

    async def test_automatic_invalid_projection_and_blocked_state_refuse_delivery(self):
        self.project("auto-apply.json",{"version":1,"candidate_id":CID,"revision":0,
                                       "state":"blocked","epoch":None})
        self.assertEqual((await self.view())["auto_apply"],"blocked")
        self.assertEqual((await self.post()).status_code,409)
        self.project("auto-apply.json",{"version":1,"candidate_id":CID,"revision":0,
                                       "state":"ready","epoch":1})
        self.assertEqual((await self.client.get(BASE,headers=self.headers())).status_code,503)
        self.assertEqual((await self.post()).status_code,503)
        self.assertEqual(list(self.inbox.iterdir()),[])

    async def test_permission_account_origin_default_and_no_io(self):
        with patch.dict(os.environ,NASP_SSO_ENROLLMENT_ENABLED="0"),patch.object(io,"catalog",side_effect=AssertionError):
            self.assertEqual((await self.client.get(BASE,headers=self.headers())).json(),{"mode":"disabled","items":[]})
            self.assertEqual((await self.post()).status_code,403)
        write=BASE+"/proposals"
        self.assertEqual((await self.client.get(BASE)).status_code,401)
        for method,url in (("GET",BASE),("POST",write)):
            self.assertEqual((await self.client.request(method,url,headers=self.headers(True),json=self.body)).status_code,403)
        for h,code in (({"X-NAS-User-ID":self.member["id"]},409),({"Origin":"https://foreign.test"},403),({"Content-Type":"text/plain"},415)):
            self.assertEqual((await self.client.post(write,headers=self.headers()|h,json=self.body)).status_code,code)
        self.assertEqual((await self.client.post(write,headers=list(self.headers().items())+[("Origin",PANEL)],json=self.body)).status_code,403)
        self.assertEqual(list(self.inbox.iterdir()),[])

    async def test_lifecycle_real_files_and_sql_no_service_mutation(self):
        before=store.get_service(self.s["id"])
        initial=await self.view(); self.assertEqual(initial["active"],"unknown");self.assertNotIn("service_id",initial)
        for verb,rv,groups,state in (("create",0,["admin","family"],"staged"),("update",1,["admin"],"staged"),("retire",2,[],"retired")):
            got=await self.post(verb=verb,expected_revision=rv,groups=groups)
            self.assertEqual((got.status_code,got.json()),(202,{"state":"queued","applied":False}))
            path,=self.inbox.glob("*.json")
            v=json.loads(path.read_text());self.assertEqual(v,self.body|{"request_id":path.stem,"version":1,"verb":verb,"expected_revision":rv,"groups":groups})
            self.assertEqual((await self.view())["last_proposal"]["state"],"queued")
            self.ack(path)
            self.c.update(state=state,revision=rv+1,groups=groups);self.catalog()
            view=await self.view();self.assertEqual((view["last_proposal"]["state"],view["state"],view["active"]),("candidate_not_applied",state,"unknown"))
        self.assertEqual((await self.post(expected_revision=3)).status_code,409)
        self.assertEqual(store.get_service(self.s["id"]),before)

    async def test_dual_reenroll_asgi_to_host_and_back(self):
        # HTTP middleware, both SQLite stores, directory transport, journal,
        # checksums, two real renderers and root reconciliation run together.
        # Container/IdP native IO is the existing explicitly modeled fixture.
        import time
        from types import SimpleNamespace
        import test_enrollment_dual_auto as native
        from app.integrations import bridge_lease as leases
        p=native.fixture.policy()
        self.enterContext(patch.object(config,"OIDC_ADMIN_GROUPS",p["admin_groups"]))
        q=store.create_service({"name":"q","base_url":"https://q.test","adapter_id":"qbittorrent",
                                "visibility":"admin","credential_mode":"shared"},self.admin["id"])
        regs=[self.s,q]
        for c,s in zip(p["candidates"],regs):
            c.update(service_id=s["id"],config_revision=s["revision"])
            with store._connect() as db:
                db.execute("UPDATE services SET base_url=?,public_url=?,visibility=?,allowed_groups_json=?,credential_mode=? WHERE id=?",
                           (c["base_url"],c["public_url"],c["visibility"],json.dumps(c["panel_groups"]),c["credential_mode"],s["id"]))
        worker=native.DualAutoTest();self.addCleanup(worker.doCleanups)
        with patch.object(native.fixture,"policy",return_value=p):worker.setUp()
        self.proj,self.inbox=worker.real.public,worker.real.inbox
        lease=leases.ActiveLease(p["deployment"]);now=int(time.time())
        head={"schema":2,"deployment":p["deployment"],"generation":1,"issued_at":now,"expires_at":now+60,"services":{}}
        self.enterContext(patch.object(leases,"_read_head",side_effect=lambda:json.dumps(head).encode()))
        self.enterContext(patch.object(routes.bridge_activation,"ACTIVE",SimpleNamespace(lease=lease)))
        for i,verb,rev,groups in ((0,"create",0,["admin","family"]),(1,"create",0,["admin"]),(0,"retire",1,[]),
                                  (0,"reenroll",2,["admin"]),(0,"retire",3,[]),(1,"retire",1,[]),(1,"reenroll",2,["admin"])):
            c=p["candidates"][i]
            if verb=="reenroll":
                listing=await self.client.get(BASE,headers=self.headers())
                self.assertTrue(listing.json()["items"][i]["allow_reenroll"])
            response=await self.post(candidate_id=c["candidate_id"],verb=verb,expected_revision=rev,groups=groups)
            self.assertEqual(response.status_code,202,(i,verb,response.text))
            self.assertEqual(native.a.reconcile(worker.host,worker.uid)["processed"],1)
            j=worker.job();want=j["desired"]
            # Model only the issuer's public fixture head; authorization reader is real.
            now=int(time.time());gen=j["epoch"] if j["epoch"] is not None else head["generation"]+1
            head.update(generation=gen,issued_at=now,expires_at=now+60,services={})
            for pc,r in zip(p["candidates"],want):
                if r["state"]!="staged":continue
                with routes.readonly() as db:s=routes.selected_service(db,pc)
                head["services"][s["id"]]={"config_revision":pc["config_revision"],"binding_sha256":leases.binding_digest(s,pc["qbit_version"]),
                    "grant_epoch":gen,"qbit_version":pc["qbit_version"],"edge_groups":r["groups"]}
            rows=(await self.client.get(BASE,headers=self.headers())).json()["items"]
            self.assertEqual(rows[i]["last_proposal"]["state"],"candidate_not_applied")
            self.assertEqual(rows[i]["revision"],rev+1)
            self.assertEqual(rows[i]["auto_apply"],"retired_closed" if verb=="retire" else "applied")
            self.assertEqual(rows[i]["active"],"inactive" if verb=="retire" else "active")
        self.assertEqual([r["state"] for r in worker.view()["items"]],["retired_closed","applied"])
        self.assertTrue(worker.cursor)

    async def test_reenroll_verified_retirement_only_and_fail_closed(self):
        import time
        from types import SimpleNamespace
        from app.integrations import bridge_lease as leases
        deploy="d"*32; lease=leases.ActiveLease(deploy)
        self.enterContext(patch.object(routes.bridge_activation,"ACTIVE",SimpleNamespace(lease=lease)))
        now=int(time.time());gen=7
        head={"schema":2,"deployment":deploy,"generation":gen,"issued_at":now-100,"expires_at":now-55,"services":{}}
        rid="a"*32
        self.c.update(state="retired",revision=2,allow_reenroll=True,retirement_receipt=rid);self.catalog()
        self.project("auto-apply.json",{"version":1,"candidate_id":CID,"revision":2,"state":"retired_closed","epoch":None})
        receipt={"version":1,"request_id":rid,"candidate_id":CID,"revision":2,"code":"ok","state":"candidate_not_applied"}
        body={"verb":"reenroll","expected_revision":2,"groups":["admin"]}
        raw=self.enterContext(patch.object(leases,"_read_head",side_effect=lambda:json.dumps(head).encode()))
        # Cannot recover from missing/cross-service/stale receipt or an unreadable/positive head.
        self.assertNotIn("allow_reenroll",await self.view());self.assertEqual((await self.post(**body)).status_code,409)
        for bad in (receipt|{"candidate_id":"f"*32},receipt|{"revision":1}):
            self.project("receipt-"+rid+".json",bad)
            self.assertNotIn((await self.post(**body)).status_code,(200,202))
        self.project("receipt-"+rid+".json",receipt)
        raw.side_effect=FileNotFoundError
        self.assertNotIn("allow_reenroll",await self.view());self.assertEqual((await self.post(**body)).status_code,409)
        raw.side_effect=lambda:json.dumps(head).encode()
        head["services"]={self.s["id"]:{}}
        self.assertNotIn("allow_reenroll",await self.view());self.assertEqual((await self.post(**body)).status_code,409)
        head["services"]={}
        self.assertTrue((await self.view())["allow_reenroll"])
        self.assertEqual((await self.post(**(body|{"verb":"create"}))).status_code,409)
        self.assertEqual((await self.post(**(body|{"groups":["outside"]}))).status_code,409)
        self.assertEqual((await self.client.post(BASE+"/proposals",headers=self.headers(True),json=self.body|body)).status_code,403)
        result=await asyncio.gather(self.post(**body),self.post(**body));self.assertEqual(sorted(r.status_code for r in result),[202,409])
        self.assertNotIn("allow_reenroll",await self.view())
        path,=self.inbox.glob("*.json");self.assertEqual(json.loads(path.read_bytes())["verb"],"reenroll")
        path.unlink()
        self.assertEqual((await self.view())["last_proposal"]["state"],"uncertain")
        self.assertEqual((await self.post(**body)).status_code,409)

    async def test_concurrency_uncertain_and_rejected(self):
        responses=await asyncio.gather(self.post(),self.post())
        self.assertEqual(sorted(r.status_code for r in responses),[202,409])
        p,=self.inbox.glob("*.json"); v=json.loads(p.read_text()); p.unlink()
        self.assertEqual((await self.view())["last_proposal"]["state"],"uncertain")
        self.assertEqual((await self.post()).status_code,409)
        path="receipt-"+v["request_id"]+".json"
        self.project(path,{"version":1,"request_id":v["request_id"],"candidate_id":"f"*32,"state":"rejected","code":"group_scope","revision":0})
        self.assertEqual((await self.view())["last_proposal"]["state"],"uncertain")
        self.project(path,{"version":1,"request_id":v["request_id"],"candidate_id":CID,"state":"rejected","code":"group_scope","revision":0})
        self.assertEqual((await self.post()).json()["error"],"duplicate_proposal")
        self.assertEqual((await self.post(groups=["admin"])).status_code,202)

    async def test_assignment_changes_and_strict_wire(self):
        for o,code in (({"verb":"update"},409),({"candidate_id":"d"*32},409),({"expected_revision":1},409),
                       ({"expected_revision":True},400),({"groups":[]},409),({"groups":["family"]},409),
                       ({"groups":["admin","outside"]},409),({"groups":["admin","admin"]},400),
                       ({"groups":["family","admin"]},400),({"base_url":"not accepted"},400),({"applied":True},400)):
            self.assertEqual((await self.post(**o)).status_code,code,o)
        data=json.dumps(self.body)[:-1]+',"verb":"retire"}'
        reply=await self.client.post(BASE+"/proposals",content=data,headers=self.headers()|{"Content-Type":"application/json"})
        self.assertEqual(reply.status_code,400)
        self.c["adapter_id"]="qbittorrent";self.catalog()
        self.assertFalse((await self.view())["service_available"])
        self.assertEqual((await self.post()).status_code,409)
        qb=store.create_service({"adapter_id":"qbittorrent","base_url":"https://qb.test","name":"qb"},self.admin["id"])
        self.c["service_id"]=qb["id"];self.catalog()
        self.assertEqual((await self.post()).status_code,409)
        self.assertEqual((await self.post(groups=["admin"])).status_code,202)

    async def test_delivery_failure_does_not_resend_or_show_active(self):
        with patch.object(io,"publish",side_effect=OSError):
            self.assertEqual((await self.post()).status_code,503)
        row=await self.view()
        self.assertEqual((row["last_proposal"]["state"],row["active"]),("uncertain","unknown"))
        self.assertEqual((await self.post()).status_code,409)
        self.assertEqual(list(self.inbox.iterdir()),[])

    async def test_projection_invalid_or_link_never_exposes_or_issues(self):
        p=self.proj/"catalog.json";alt=self.proj/"untrusted";p.rename(alt);p.symlink_to(alt)
        self.assertEqual((await self.client.get(BASE,headers=self.headers())).status_code,503)
        self.assertEqual((await self.post()).status_code,503)
        self.assertEqual(list(self.inbox.iterdir()),[])
        p.unlink();os.link(alt,p)
        self.assertEqual((await self.post()).status_code,503)
        self.assertEqual(list(self.inbox.iterdir()),[])

    async def test_session_revoked_between_parse_and_reservation(self):
        # Revoke after middleware but before the mutation's SQLite reservation.
        before=routes.identity
        def revoke_once(req):
            val=before(req)
            if val is None: auth.revoke_session(self.token)
            return val
        with patch.object(routes,"identity",side_effect=revoke_once):
            self.assertEqual((await self.post()).status_code,401)
        self.assertEqual(list(self.inbox.iterdir()),[])

    async def test_config_rotation_hides_stale_candidate_not_personal_revision(self):
        store.update_service(self.s["id"],{"name":"新名称"},self.admin["id"])
        self.assertTrue((await self.view())["service_available"])
        store.update_service(self.s["id"],{"public_url":"https://changed.test"},self.admin["id"])
        self.assertFalse((await self.view())["service_available"])
        self.assertEqual((await self.post()).status_code,409)
        self.assertFalse(list(self.inbox.iterdir()))

    async def test_existing_schema3_read_only_then_snapshot_roundtrip_and_corruption(self):
        from contextlib import closing
        import sqlite3
        from tools import panel_backup as backup
        root=self.proj.parent
        data=root/"data";data.mkdir(mode=0o700)
        env=root/"panel.env";env.write_text("SYNTHETIC=1\n")
        # GET does not create a journal or mutate even an older schema 3 deployment.
        self.assertIsNone((await self.view())["last_proposal"])
        with closing(store._connect()) as db:
            self.assertEqual(db.execute("SELECT version FROM nas_service_schema").fetchone()[0],5)
            self.assertIsNone(db.execute("SELECT name FROM sqlite_schema WHERE name='sso_enrollment_requests'").fetchone())
        def backup_stage(name):
            b=root/(name+"-bundle");s=root/(name+"-stage")
            backup.create_backup(db=config.AUTH_DB_PATH,data_dir=data,env_file=env,output=b)
            backup.stage_backup(directory=b,output=s,live_data_dir=data)
            return s/"data"/backup.DB
        original=backup_stage("legacy")
        with closing(sqlite3.connect(original)) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_schema WHERE name='sso_enrollment_requests'").fetchone())
        self.assertEqual((await self.post()).status_code,202)
        staged=backup_stage("current")
        with patch.object(config,"AUTH_DB_PATH",staged):
            v=await self.view()
            self.assertEqual(v["last_proposal"]["state"],"queued")
            self.assertEqual((await self.post()).status_code,409)
            self.assertEqual(v["active"],"unknown")
        with closing(store._connect()) as db, db:
            db.execute("UPDATE sso_enrollment_requests SET verb='invalid'")
        with self.assertRaisesRegex(ValueError,"enrollment journal"):
            backup_stage("malformed")
        self.assertFalse((root/"malformed-stage").exists())

    async def test_real_host_queue_and_panel_proposals_round_trip(self):
        # Shared protocol regression: real Panel ASGI/SQLite and root tool's
        # filesystem/SQLite/renderer, without deploying a live proxy. Mount
        # ownership is emulated by this one-UID test; the runner separately
        # observes disposable Docker closed generations.
        from app import enrollment_files
        from test_host_enrollment import policy
        state = self.inbox.parent / "host"
        state.mkdir(mode=0o700)
        self.proj.chmod(0o755)
        host = enrollment_files.Host(state, self.proj, self.inbox, os.getuid(), os.getuid())
        p = policy()
        pc = p["candidates"][0]
        pc.update(candidate_id=self.c["candidate_id"], service_id=self.s["id"], config_revision=self.s["revision"])
        with store._connect() as db:
            db.execute("UPDATE services SET base_url=?,public_url=?,visibility=?,allowed_groups_json=?,credential_mode=? WHERE id=?",
                       (pc["base_url"], pc["public_url"], pc["visibility"], json.dumps(pc["panel_groups"]), pc["credential_mode"], pc["service_id"]))
        host.enroll(p)
        self.assertTrue((await self.view())["service_available"])
        for verb, rev, groups, state_name in [("create", 0, ["admin", "family"], "staged"),
                                               ("update", 1, ["admin"], "staged"),
                                               ("retire", 2, [], "retired")]:
            self.assertEqual((await self.post(verb=verb, expected_revision=rev, groups=groups)).status_code, 202)
            self.assertEqual((await self.view())["last_proposal"]["state"], "queued")
            self.assertEqual(host.poll(), ["candidate_not_applied"])
            row = await self.view()
            self.assertEqual((row["state"], row["revision"], row["active"]), (state_name, rev+1, "unknown"))
            self.assertEqual(row["last_proposal"]["state"], "candidate_not_applied")
        self.assertFalse(list(self.inbox.iterdir()))
        self.assertEqual(json.loads((state/"desired.json").read_bytes())["stage"], "candidate_not_applied")
