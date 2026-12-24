"""Host-document rules and dynamic authority exercised through the deployed router."""
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
from contextlib import ExitStack
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from app import auth, config
from app.integrations import bridge_activation as activation, bridge_lease as lease, browser_binding, store
from app.integrations.bridge_http import COOKIE
from app.integrations import browser_session
# Reuse the real TCP webMusic + private ASGI fixture, not a second fake gateway.
import test_webmusic_auth_budget as native


DEPLOYMENT = "e"*32
SERVICE = {"id":"a"*32, "adapter_id":"webmusic", "revision":3, "base_url":"http://10.0.0.5",
           "public_url":"https://music.example.test", "visibility":"members", "allowed_groups":[],
           "credential_mode":"per-user"}


class Fixture:
    def __init__(self, service, *, qbit=None):
        self.svc = service
        self.now = int(time.time())
        self.record = {"config_revision":lease.login_revision(service), "binding_sha256":lease.binding_digest(service,qbit),
                       "qbit_version":qbit, "grant_epoch":1}
        self.data = {"schema":1, "deployment":DEPLOYMENT, "generation":1,
                     "issued_at":self.now, "expires_at":self.now+60, "services":{service["id"]:self.record}}
    def read(self):
        return json.dumps(self.data).encode()
    def withdraw(self):
        self.data["generation"]+=1
        self.data["services"]={}
    def regrant(self):
        self.data["generation"]+=1
        self.record["grant_epoch"]=self.data["generation"]
        self.data["services"]={self.svc["id"]:self.record}


class LeasePolicy(unittest.TestCase):
    def setUp(self):
        self.f=Fixture(SERVICE)
        self.seen=lease.ActiveLease(DEPLOYMENT,schema=1)
        self.reader=self.enterContext(patch.object(lease,"_read_head",side_effect=self.f.read))

    def state(self, service=SERVICE):
        return self.seen.inspect(service)[0]

    def test_exact_strategy_identity_acl_and_revision(self):
        self.assertEqual(self.state(),"active")
        for k,v in (("adapter_id","qbittorrent"),("revision",9),("public_url","https://other.example.test"),
                    ("base_url","https://other.internal"),("visibility","admin"),("allowed_groups",["new"]),
                    ("credential_mode","shared"),("id","b"*32)):
            self.assertEqual(self.state({**SERVICE,k:v}),"inactive",k)
        self.assertEqual(self.state({**SERVICE,"revision":99,"config_revision":3}),"active")
        qbit={**SERVICE,"adapter_id":"qbittorrent","visibility":"admin","credential_mode":"shared"}
        f=Fixture(qbit,qbit="5.2.0"); self.reader.side_effect=f.read
        self.assertEqual(lease.ActiveLease(DEPLOYMENT,schema=1).require(qbit).version,"5.2.0")

    def test_strict_schema_source_errors_and_clock(self):
        good=self.f.data.copy()
        for k,v in (("schema",True),("other","no"),("deployment","f"*32),("issued_at",self.f.now+1),
                    ("expires_at",self.f.now+61),("expires_at",self.f.now-1),("generation",True)):
            self.f.data={**good,k:v}
            self.assertEqual(self.state(),"unknown",k)
        self.reader.side_effect=lambda: b'{"schema":1,"schema":1}'
        self.assertEqual(self.state(),"unknown")
        self.reader.side_effect=FileNotFoundError()
        self.assertEqual(self.state(),"unknown")

    def test_safe_renewal_and_no_rollback_or_old_epoch_after_revoke(self):
        grant=self.seen.require(SERVICE)
        self.f.data["generation"]+=1
        self.f.data["services"]["d"*32]={**self.f.record,"grant_epoch":2}
        self.assertEqual(self.seen.require(SERVICE),grant)
        self.f.withdraw(); self.assertEqual(self.state(),"inactive")
        self.f.data["generation"]+=1
        self.f.data["services"][SERVICE["id"]]=self.f.record
        self.assertEqual(self.state(),"unknown")
        self.f.regrant()
        self.assertNotEqual(self.seen.require(SERVICE),grant)
        self.f.data["generation"]=2
        self.assertEqual(self.state(),"unknown")

    def test_overlapping_verified_renewal_can_be_read_late_without_affecting_other_grants(self):
        self.f.data.update(issued_at=1000,expires_at=1030)
        with patch.object(lease.time,"time",return_value=1001), patch.object(lease.time,"monotonic",return_value=101.):
            before=self.seen.require(SERVICE)
        self.f.data.update(issued_at=1020,expires_at=1060,generation=2)
        with patch.object(lease.time,"time",return_value=1040), patch.object(lease.time,"monotonic",return_value=140.):
            self.assertEqual(self.seen.require(SERVICE),before)
        # Wall time alone suggests overlap; monotonic issue lies past prior
        # cutoff (wall-clock correction). Treat covered interval as unknown.
        self.f.data.update(issued_at=1050,expires_at=1100,generation=3)
        with patch.object(lease.time,"time",return_value=1051), patch.object(lease.time,"monotonic",return_value=163.):
            self.assertNotEqual(self.seen.require(SERVICE),before)

    def test_same_generation_rewrite_and_clock_repeat_fail_closed(self):
        with patch.object(lease.time,"monotonic",return_value=100):
            self.assertEqual(self.state(),"active")
        with patch.object(lease.time,"monotonic",return_value=161):
            self.assertEqual(self.state(),"unknown")
        self.assertEqual(self.state(),"unknown")
        self.f.data["generation"]=2
        self.assertEqual(self.state(),"active")
        self.f.data["expires_at"]-=1
        self.assertEqual(self.state(),"unknown")

    def test_invalid_dynamic_option_never_uses_static_review(self):
        self.enterContext(patch.multiple(config,PANEL_PUBLIC_ORIGIN=native.PANEL,SESSION_COOKIE_SECURE=True))
        env={"NASP_BRIDGE_ENABLED":"1","NASP_BRIDGE_GATEWAY_SECRET":native.SECRET,
             "NASP_BRIDGE_TRUSTED_PEERS":"10.20.0.5/32","NASP_BRIDGE_ACTIVE_DEPLOYMENT":DEPLOYMENT}
        self.assertIsNotNone(activation.read_activation(env).lease)
        for extra in ({"NASP_BRIDGE_REVIEWED_REVISIONS":'{"'+"a"*32+'":3}'},
                      {"NASP_BRIDGE_QBIT_VERSIONS":"{}"},{"NASP_BRIDGE_ACTIVE_DEPLOYMENT":""}):
            self.assertIsNone(activation.read_activation({**env,**extra}))
        self.assertIsNone(activation.read_activation({**env,"NASP_BRIDGE_ENABLED":"0"}))


class MountedFiles:
    """Actual local kernel FDs and atomic replacements, modeled root mount/UID.

    The isolated namespace acceptance additionally exercises genuine
    root-owned tmpfs and read-only bind. Here only root ownership and mount
    IDs are modeled so the ordinary non-root backend suite can reproduce the
    exact open/read/rename race using real inode/link counts.
    """
    def __init__(self,stack,raw):
        root=Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.mount=root/"run/nas-panel-active";self.mount.mkdir(parents=True)
        self.file=self.mount/"active.json"
        self.action=None;self.when=None;self.count=0;self.old_links=[];self.opens=0
        self.publish(raw)
        self.real_open,self.real_fstat,self.real_stat=os.open,os.fstat,os.stat
        def fstat(fd):
            current=self.real_fstat(fd)
            if self.target(fd) and self.when=="after" and self.action is not None:
                self.count+=1
                if self.count==2:
                    self.trigger(fd)
                    current=self.real_fstat(fd)
            dest=os.readlink(f"/proc/self/fd/{fd}")
            return self.rooted(current) if dest==str(root) or dest.startswith(str(root)+"/") else current
        def open_(name,*args,**kw):
            fd=self.real_open(root if name=="/" else name,*args,**kw)
            if name=="active.json":
                self.opens+=1
                if self.when=="open" and self.action is not None:self.trigger(fd)
            return fd
        def stat_(name,*args,**kw):
            if name=="active.json" and self.when=="stat" and self.action is not None:
                self.trigger(None)
            current=self.real_stat(name,*args,**kw)
            return self.rooted(current) if name=="active.json" and kw.get("dir_fd") is not None else current
        stack.enter_context(patch.object(lease.os,"open",side_effect=open_))
        stack.enter_context(patch.object(lease.os,"fstat",side_effect=fstat))
        stack.enter_context(patch.object(lease.os,"stat",side_effect=stat_))
        stack.enter_context(patch.object(lease,"_check_mount",return_value=2))
        stack.enter_context(patch.object(lease,"_mnt",side_effect=lambda fd:2 if self.target(fd,dir_ok=True) else 1))

    def target(self,fd,dir_ok=False):
        dest=os.readlink(f"/proc/self/fd/{fd}")
        return dest.startswith(str(self.file)) or (dir_ok and dest==str(self.mount))

    @staticmethod
    def rooted(st):
        # Preserve every actual inode, nlink, size, mode and time field.
        attrs=("st_dev","st_ino","st_gid","st_mode","st_size","st_mtime_ns",
               "st_ctime_ns","st_nlink")
        return SimpleNamespace(st_uid=0,**{name:getattr(st,name) for name in attrs})

    def publish(self,raw,mode=0o644):
        tmp=self.mount/"next.json"
        tmp.write_bytes(raw);tmp.chmod(mode);os.replace(tmp,self.file)

    def race(self,when,action):
        self.when=when;self.action=action;self.count=0

    def trigger(self,fd):
        action=self.action;self.action=None
        action()
        if fd is not None:self.old_links.append(self.real_fstat(fd).st_nlink)


class MountedReadRace(unittest.TestCase):
    def setUp(self):
        self.f=Fixture(SERVICE)
        self.enterContext(patch.object(config,"OIDC_ADMIN_GROUPS",["admins"]))
        self.f.data["schema"]=2;self.f.record["edge_groups"]=["admins","family"]
        self.other={**SERVICE,"id":"b"*32,"public_url":"https://other.example.test"}
        self.f.data["services"][self.other["id"]]={**self.f.record,
             "binding_sha256":lease.binding_digest(self.other,None)}
        stack=self.enterContext(ExitStack())
        self.files=MountedFiles(stack,self.f.read())
        self.enterContext(patch.object(lease,"_read_head",lease._read_mounted_head))
        self.reader=lease.ActiveLease(DEPLOYMENT)
        self.old=self.reader.inspect(SERVICE)[1];self.sibling=self.reader.inspect(self.other)[1]
        self.assertIsNotNone(self.old);self.assertIsNotNone(self.sibling)

    def renew(self):
        self.f.data["generation"]+=1
        self.files.publish(self.f.read())

    def test_actual_replace_between_open_fstat_keeps_same_epoch(self):
        self.files.race("open",self.renew)
        self.assertEqual(self.reader.inspect(SERVICE),("active",self.old))
        self.assertEqual(self.files.old_links,[0])
        self.assertEqual(self.reader.inspect(self.other),("active",self.sibling))

    def test_actual_replace_after_read_keeps_same_epoch(self):
        self.files.race("after",self.renew)
        self.assertEqual(self.reader.inspect(SERVICE),("active",self.old))
        self.assertEqual(self.files.old_links,[0])

    def test_final_path_verification_refuses_old_positive_on_withdrawal(self):
        def withdrawn():
            self.f.withdraw();self.files.publish(self.f.read())
        self.files.race("stat",withdrawn)
        self.assertEqual(self.reader.inspect(SERVICE),("inactive",None))
        self.assertEqual(self.reader.inspect(self.other),("inactive",None))
        self.f.regrant();self.files.publish(self.f.read())
        self.assertNotEqual(self.reader.inspect(SERVICE)[1],self.old)

    def test_unlink_and_missing_path_break_continuity_no_fallback(self):
        self.files.race("after",self.files.file.unlink)
        self.assertEqual(self.reader.inspect(SERVICE),("unknown",None))
        self.assertEqual(self.files.old_links,[0])
        self.renew()
        self.assertNotEqual(self.reader.inspect(SERVICE)[1],self.old)

    def test_malformed_or_unsafe_successor_is_not_stale_fallback(self):
        self.files.race("open",lambda:self.files.publish(b"invalid"))
        self.assertEqual(self.reader.inspect(SERVICE),("unknown",None))
        self.renew();self.assertNotEqual(self.reader.inspect(SERVICE)[1],self.old)
        self.files.race("open",lambda:self.files.publish(self.f.read(),0o666))
        self.assertEqual(self.reader.inspect(SERVICE),("unknown",None))

    def test_observed_unsafe_final_path_denies_without_reopening(self):
        before=self.files.opens
        self.files.race("stat",lambda:self.files.publish(self.f.read(),0o666))
        self.assertEqual(self.reader.inspect(SERVICE),("unknown",None))
        self.assertEqual(self.files.opens-before,1)

    def test_second_displaced_inode_has_bounded_denial(self):
        def again():
            self.renew()
            self.files.race("open",self.renew)
        self.files.race("open",again)
        self.assertEqual(self.reader.inspect(SERVICE),("unknown",None))
        self.assertEqual(self.files.old_links,[0,0])
        self.assertNotEqual(self.reader.inspect(SERVICE)[1],self.old)

    def test_successor_expired_breaks_continuity(self):
        def expires():
            self.f.data.update(generation=2,issued_at=self.f.now-61,expires_at=self.f.now-1)
            self.files.publish(self.f.read())
        self.files.race("open",expires)
        self.assertEqual(self.reader.inspect(SERVICE),("unknown",None))
        self.assertEqual(self.files.old_links,[0])


class ReviewedPairSubsetConsumer(unittest.TestCase):
    """A candidate's already-verified subset publication, NOT a root issuer.
    Real atomic filesystem replace and actual production schema2 reader.
    Synthetic mount identity, registrations, ACLs and clock; no edge or app.
    """
    def setUp(self):
        self.enterContext(patch.object(config,"OIDC_ADMIN_GROUPS",["admins"]))
        self.music={**SERVICE}
        self.qbit={**SERVICE,"id":"b"*32,"adapter_id":"qbittorrent","base_url":"https://qbit.internal.test",
                   "public_url":"https://qbit.example.test","visibility":"admin","credential_mode":"shared"}
        self.svcs={"music":self.music,"qbit":self.qbit}
        self.records={}
        for name,svc in self.svcs.items():
            ver=None if name=="music" else "5.2.4"
            self.records[svc["id"]]={"config_revision":lease.login_revision(svc),"binding_sha256":lease.binding_digest(svc,ver),
                "qbit_version":ver,"grant_epoch":10,"edge_groups":["admins","family"] if name=="music" else ["admins"]}
        self.wall,self.mono=1000.,200.
        self.enterContext(patch.object(lease.time,"time",side_effect=lambda:self.wall))
        self.enterContext(patch.object(lease.time,"monotonic",side_effect=lambda:self.mono))
        self.gen=9
        self.files=MountedFiles(self.enterContext(ExitStack()),self.body())
        self.enterContext(patch.object(lease,"_read_head",lease._read_mounted_head))
        self.reader=lease.ActiveLease(DEPLOYMENT)
        self.lagged=lease.ActiveLease(DEPLOYMENT)

    def body(self,*,names=("music","qbit"),new=()):
        self.gen+=1
        for name in new:self.records[self.svcs[name]["id"]]["grant_epoch"]=self.gen
        return json.dumps({"schema":2,"deployment":DEPLOYMENT,"generation":self.gen,"issued_at":int(self.wall),
                           "expires_at":int(self.wall)+40,
                           "services":{self.svcs[n]["id"]:self.records[self.svcs[n]["id"]] for n in names}}).encode()

    def before(self):
        return {n:self.reader.inspect(s)[1] for n,s in self.svcs.items()}

    def tick(self,n=5):
        self.wall+=n;self.mono+=n

    def exercise(self,failed,healthy):
        old=self.before()
        self.assertTrue(all(g is not None for g in old.values()))
        self.assertEqual(self.lagged.inspect(self.svcs[failed])[1],old[failed])
        self.tick();self.files.publish(self.body(names=(healthy,)))
        self.assertEqual(self.reader.inspect(self.svcs[failed]),("inactive",None))
        self.assertEqual(self.reader.inspect(self.svcs[healthy]),("active",old[healthy]))
        self.tick();self.files.publish(self.body(new=(failed,)))
        self.assertEqual(self.reader.inspect(self.svcs[healthy]),("active",old[healthy]))
        self.assertNotEqual(self.reader.inspect(self.svcs[failed])[1],old[failed])
        self.assertNotEqual(self.lagged.inspect(self.svcs[failed])[1],old[failed]) # skipped withdrawal still burns old epoch
        self.assertEqual(self.lagged.inspect(self.svcs[healthy]),("active",old[healthy]))
        family={"role":"member","groups":["family"]}
        self.assertIsNotNone(self.reader.require(self.music,family))
        with self.assertRaises(browser_session.BrowserSessionError):self.reader.require(self.qbit,family)

    def test_webmusic_subset_removed_recovered(self):
        self.exercise("music","qbit")
    def test_qbit_subset_removed_recovered(self):
        self.exercise("qbit","music")
    def test_old_epoch_after_subset_withdrawal_refuses_entire_head(self):
        self.before();self.tick();self.files.publish(self.body(names=("qbit",)))
        self.assertEqual(self.reader.inspect(self.music),("inactive",None))
        self.tick();self.files.publish(self.body()) # stale old epoch must not resurrect
        for svc in self.svcs.values():self.assertEqual(self.reader.inspect(svc),("unknown",None))

    def test_common_expiry_and_missing_authority_still_break_continuity(self):
        old=self.before();self.tick(41)
        for svc in self.svcs.values():self.assertEqual(self.reader.inspect(svc),("unknown",None))
        # Even overlapping epochs may not resurrect pre-gap continuity.
        self.files.publish(self.body(new=("music","qbit")))
        for name,svc in self.svcs.items():self.assertNotEqual(self.reader.inspect(svc)[1],old[name])
        self.files.file.unlink()
        for svc in self.svcs.values():self.assertEqual(self.reader.inspect(svc),("unknown",None))


class DynamicRoutes(unittest.IsolatedAsyncioTestCase):
    headers=native.SlowNativeLogin.headers
    bind=native.SlowNativeLogin.bind
    peer=native.SlowNativeLogin.peer
    stop_peer=native.SlowNativeLogin.stop_peer

    async def asyncSetUp(self):
        await native.SlowNativeLogin.asyncSetUp(self)
        self.row=store.get_service(self.service["service_id"])
        self.head=Fixture(self.row)
        self.enterContext(patch.object(lease,"_read_head",side_effect=self.head.read))
        self.active=activation.Activation(native.SECRET,("10.20.0.5/32",),{},lease=lease.ActiveLease(DEPLOYMENT,schema=1))
        self.enterContext(patch.object(activation,"ACTIVE",self.active))
        app=FastAPI()
        self.assertTrue(activation.install_router(app,self.active))
        self.client=httpx.AsyncClient(base_url=native.PANEL,
                    transport=httpx.ASGITransport(app,client=("10.20.0.5", 2345)))
        self.addAsyncCleanup(self.client.aclose)

    async def ticket(self):
        r=await self.client.post("/api/browser-bridge/start",headers=self.headers(),json=self.service)
        self.assertEqual(r.status_code,200,r.text)
        return r.json()["ticket"]

    async def redeem(self,ticket):
        return await self.client.post(native.APP+"/.nas-panel-bridge/redeem",headers=self.headers(native.APP),
                                      data={"ticket":ticket})

    async def authorize(self,cookie):
        return await self.client.get("/internal/browser-bridge/authorize",headers={
                    **self.headers(native.APP),"Cookie":f"{COOKIE}={cookie}"})

    async def test_live_renewal_withdraw_regrant_does_not_resurrect_old_tickets_or_sessions(self):
        self.assertEqual(activation.active_status(self.row),"active")
        self.assertIsNotNone(activation.launch_path(self.row,self.user))
        r=await self.bind(); self.assertEqual(r.status_code,200,r.text)
        old=(await self.redeem(await self.ticket())).cookies[COOKIE]
        ticket=await self.ticket()
        self.head.data["generation"]=2
        self.assertEqual((await self.authorize(old)).status_code,204)
        self.head.withdraw()
        self.assertEqual(activation.active_status(self.row),"inactive")
        self.assertIsNone(activation.launch_path(self.row,self.user))
        self.assertEqual((await self.authorize(old)).status_code,403)
        self.head.regrant()
        self.assertEqual(activation.active_status(self.row),"active")
        self.assertEqual((await self.redeem(ticket)).status_code,403)
        self.assertEqual((await self.authorize(old)).status_code,403)
        fresh=await self.redeem(await self.ticket())
        self.assertEqual(fresh.status_code,303)
        self.assertEqual((await self.authorize(fresh.cookies[COOKIE])).status_code,204)
        self.head.withdraw()
        # No remote contact or valid lease is required to withdraw one's own binding.
        paths=list(self.paths)
        unbind=await self.client.post("/api/browser-bridge/unbind",headers=self.headers(),
                        json={**self.service,"binding_revision":r.json()["binding_revision"]})
        self.assertEqual(unbind.status_code,200,unbind.text)
        self.assertEqual(self.paths,paths)
        self.assertIsNone(browser_binding.binding_revision(self.row["id"],self.user,expected_service_revision=self.row["revision"]))

    async def test_actual_atomic_renewal_preserves_bound_browser_but_not_withdrawal(self):
        # Real SQLite + ASGI router and native TCP login. Only mount/owner
        # checks modeled to allow the unprivileged suite; replacements and
        # unlinks use actual Linux files and old open inode observations.
        with ExitStack() as stack:
            files=MountedFiles(stack,self.head.read())
            stack.enter_context(patch.object(lease,"_read_head",lease._read_mounted_head))
            self.assertEqual((await self.bind()).status_code,200)
            old=(await self.redeem(await self.ticket())).cookies[COOKIE]
            delayed=await self.ticket()
            def renew():
                self.head.data["generation"]+=1;files.publish(self.head.read())
            files.race("open",renew)
            self.assertEqual((await self.authorize(old)).status_code,204)
            self.assertEqual(files.old_links,[0])
            self.assertEqual((await self.redeem(delayed)).status_code,303)
            def withdraw():
                self.head.withdraw();files.publish(self.head.read())
            files.race("stat",withdraw)
            self.assertEqual((await self.authorize(old)).status_code,403)
            self.head.regrant();files.publish(self.head.read())
            self.assertEqual((await self.authorize(old)).status_code,403)

    async def test_revocation_in_binding_transaction_rolls_back(self):
        audit=store._audit
        def observe(*args,**kwargs):
            audit(*args,**kwargs)
            if args[2]=="browser.binding.saved":
                self.head.withdraw()
        with patch.object(store,"_audit",side_effect=observe):
            r=await self.bind()
        self.assertEqual(r.status_code,403,r.text)
        with store._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM browser_service_bindings").fetchone()[0],0)
        self.assertEqual(self.paths,[(p,True) for p in ("/api/login","/api/me","/api/logout")])

    async def test_slow_native_auth_and_withdrawal_during_identity_lookup(self):
        self.delays["/api/login"]=8.85
        r=await self.bind()
        self.assertEqual(r.status_code,200,r.text)
        self.delays={"/api/me":.4}
        self.paths.clear()
        ticket=await self.ticket()
        task=asyncio.create_task(self.redeem(ticket))
        async with asyncio.timeout(3):
            while not any(p=="/api/me" for p,_ in self.paths):
                await asyncio.sleep(.01)
        self.head.withdraw()
        response=await task
        self.assertEqual(response.status_code,403,response.text)
        self.assertNotIn("set-cookie",response.headers)
        self.assertEqual(self.paths,[(p,True) for p in ("/api/login","/api/me","/api/logout")])
        self.head.regrant()
        self.assertEqual((await self.redeem(ticket)).status_code,403)

    async def test_qbit_requires_admin_verified_version_and_explicit_personal_binding(self):
        q=store.create_service({"name":"downloads","adapter_id":"qbittorrent","base_url":"https://q.internal.test",
              "public_url":"https://q.example.test","visibility":"members","credential_mode":"shared"},"admin")
        f=Fixture(q,qbit="5.2.0")
        self.head.data=f.data
        form={"service_id":q["id"],"service_revision":q["revision"],"binding_revision":None,
              "username":"q-user","password":"fixture-only","shared_instance_confirmed":True}
        self.assertIsNone(activation.launch_path(q,self.user))
        self.assertEqual((await self.client.post("/api/browser-bridge/bind",headers=self.headers(),json=form)).status_code,403)
        claims={"iss":config.OIDC_ISSUER_URL,"sub":"fixture-admin","preferred_username":"admin","groups":["admins"]}
        with patch.object(config,"OIDC_ADMIN_GROUPS",["admins"]):
            user=auth.build_user(claims)
            token=auth.create_session(user,"synthetic-idtoken",verified_bridge_identity=auth.bridge_identity_from_verified_claims(claims))
        self.assertEqual(user["role"],"admin")
        self.assertIsNotNone(activation.launch_path(q,user))
        headers={**self.headers(),"x-nasp-gateway-user":"admin","X-NAS-User-ID":user["id"],
                 "Cookie":f"{auth.SESSION_COOKIE}={token}","x-nasp-gateway-idp-cookie":"independent-admin-idp-fixture"}
        with patch.object(browser_session,"establish_qbit_native_basic",AsyncMock(
                return_value=browser_session.BrowserSession("qbittorrent","SID","fixture-session","","shared-instance"))) as login, \
             patch.object(browser_session,"revoke_browser_session",AsyncMock(return_value=True)):
            missing=await self.client.post("/api/browser-bridge/bind",headers=headers,
                                json={**form,"shared_instance_confirmed":False})
            self.assertEqual(missing.status_code,409)
            login.assert_not_awaited()
            ok=await self.client.post("/api/browser-bridge/bind",headers=headers,json=form)
            self.assertEqual(ok.status_code,200,ok.text)
            login.assert_awaited_once_with(q["base_url"],"q-user","fixture-only",verified_version="5.2.0")
            # The shared collection credential is never the explicit browser account.
            from app import main
            with patch.object(auth,"is_configured",return_value=True):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url=native.PANEL) as ui:
                    creds=await ui.put("/api/services/"+q["id"]+"/credentials",headers=headers,json={
                        "revision":q["revision"],"credentials":{"username":"collector","password":"synthetic-collector"}})
                    self.assertEqual(creds.status_code,200,creds.text)
                    new=(await ui.get("/api/services/"+q["id"],headers=headers)).json()["service"]
            self.assertGreater(new["config_revision"],q["revision"])
            self.assertEqual(new["sso_revision"],q["revision"])
            self.assertEqual(new["url"],"/bridge-launch/"+q["id"])
            status=await self.client.get("/api/browser-bridge/status/"+q["id"],headers=headers)
            self.assertEqual(status.status_code,200,status.text)
            self.assertEqual(status.json()["binding_revision"],ok.json()["binding_revision"])

    async def test_unobserved_expiry_then_same_epoch_cannot_revive_cookie_or_ticket(self):
        # Only the two lease clocks advance deterministically. SQLite, native
        # auth over real TCP and the HTTP broker/one-use ticket clocks stay real.
        # A busy runner must not expire the lease while setting up the old cookie.
        instant=[self.head.now,100.]
        self.enterContext(patch.object(lease,"time",SimpleNamespace(
            time=lambda:instant[0],monotonic=lambda:instant[1])))
        end=self.head.now+2
        self.head.data["expires_at"]=end
        self.assertEqual((await self.bind()).status_code,200)
        old=(await self.redeem(await self.ticket())).cookies[COOKIE]
        delayed=await self.ticket()
        # No status/poll/request observes expiry; the broker sees only the
        # new valid head with the SAME record and grant epoch after a gap.
        instant[0]+=3;instant[1]+=3
        issued=instant[0]
        self.assertGreater(issued,end)
        self.head.data.update(generation=2,issued_at=issued,expires_at=issued+30)
        self.assertEqual((await self.authorize(old)).status_code,403)
        self.assertEqual((await self.redeem(delayed)).status_code,403)
        fresh=await self.redeem(await self.ticket())
        self.assertEqual(fresh.status_code,303)
        self.assertEqual((await self.authorize(fresh.cookies[COOKIE])).status_code,204)
