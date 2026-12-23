"""Host-document rules and dynamic authority exercised through the deployed router."""
import asyncio
import json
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
        self.record = {"config_revision":service["revision"], "binding_sha256":lease.binding_digest(service,qbit),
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

    async def test_unobserved_expiry_then_same_epoch_cannot_revive_cookie_or_ticket(self):
        end=int(time.time()) + 2
        self.head.data["expires_at"]=end
        self.assertEqual((await self.bind()).status_code,200)
        old=(await self.redeem(await self.ticket())).cookies[COOKIE]
        delayed=await self.ticket()
        # No status/poll/request observes expiry; the broker sees only the
        # new valid head with the SAME record and grant epoch after a gap.
        await asyncio.sleep(max(0,end + 1.05 - time.time()))
        issued=int(time.time())
        self.assertGreater(issued,end)
        self.head.data.update(generation=2,issued_at=issued,expires_at=issued+30)
        self.assertEqual((await self.authorize(old)).status_code,403)
        self.assertEqual((await self.redeem(delayed)).status_code,403)
        fresh=await self.redeem(await self.ticket())
        self.assertEqual(fresh.status_code,303)
        self.assertEqual((await self.authorize(fresh.cookies[COOKIE])).status_code,204)
