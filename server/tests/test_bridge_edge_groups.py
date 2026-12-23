"""Schema 2 narrows Panel bridge authorization to current reviewed edge scope."""
import asyncio
import json
import time
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from app import auth, config, main
from app.integrations import bridge_activation as activation, bridge_lease as lease, browser_binding, browser_session, store
from app.integrations.bridge_http import COOKIE
from app.integrations.browser_session import BrowserSession, BrowserSessionError

ISSUER="https://id.example.test"
PANEL="https://panel.example.test"
APP="https://music.example.test"
SECRET="synthetic-private-gateway"+"x"*32
DEPLOYMENT="e"*32
GROUPS=["admins","family-a","family-b"]
A={"id":"a","role":"member","groups":["family-a"]}
B={"id":"b","role":"member","groups":["family-b"]}
SERVICE={"id":"a"*32,"revision":3,"adapter_id":"webmusic","base_url":"https://music.internal.test",
         "public_url":APP,"visibility":"groups","allowed_groups":["family-a","family-b"],"credential_mode":"per-user"}


class Head:
    def __init__(self,s,groups=GROUPS,version=None):
        now=int(time.time())
        self.record={"config_revision":s["revision"],"grant_epoch":1,"binding_sha256":lease.binding_digest(s,version),
                     "qbit_version":version,"edge_groups":list(groups)}
        self.data={"schema":2,"deployment":DEPLOYMENT,"generation":1,"issued_at":now,"expires_at":now+60,
                   "services":{s["id"]:self.record}}
    def read(self):return json.dumps(self.data).encode()
    def scope(self,groups,*,rotate=True):
        self.data["generation"]+=1
        self.record["edge_groups"]=list(groups)
        if rotate:self.record["grant_epoch"]=self.data["generation"]


class PolicyV2(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(config,PANEL_PUBLIC_ORIGIN=PANEL,SESSION_COOKIE_SECURE=True,
                                         OIDC_ADMIN_GROUPS=["admins"]))
        self.head=Head(SERVICE)
        self.enterContext(patch.object(lease,"_read_head",side_effect=self.head.read))

    def test_strict_default_and_explicit_legacy_are_disjoint(self):
        env={"NASP_BRIDGE_ENABLED":"1","NASP_BRIDGE_GATEWAY_SECRET":SECRET,
             "NASP_BRIDGE_TRUSTED_PEERS":"10.20.0.5/32","NASP_BRIDGE_ACTIVE_DEPLOYMENT":DEPLOYMENT}
        modern=activation.read_activation(env).lease
        legacy=activation.read_activation(env|{"NASP_BRIDGE_ACTIVE_LEGACY_V1":"1"}).lease
        self.assertEqual((modern.schema,legacy.schema),(2,1))
        self.assertIsNone(activation.read_activation(env|{"NASP_BRIDGE_ACTIVE_LEGACY_V1":"0"}))
        self.assertEqual(legacy.inspect(SERVICE)[0],"unknown")
        self.assertEqual(modern.inspect(SERVICE)[0],"active")
        self.head.data["schema"]=1;self.head.record.pop("edge_groups")
        self.assertEqual(lease.ActiveLease(DEPLOYMENT).inspect(SERVICE)[0],"unknown")
        self.assertEqual(legacy.inspect(SERVICE)[0],"active")
        with self.assertRaises(BrowserSessionError):modern.require(SERVICE,A)

    def test_edge_scope_intersects_existing_acl_and_admin_membership(self):
        self.head.scope(["admins","family-a"])
        active=lease.ActiveLease(DEPLOYMENT)
        grant=active.require(SERVICE,A)
        self.assertNotIn("family-a",repr(grant))
        self.assertEqual(active.inspect(SERVICE)[0],"active") # global admin readback only
        for user in (B,{"id":"admin","role":"admin","groups":["unrelated"]},None):
            with self.assertRaises(BrowserSessionError):active.require(SERVICE,user)
        # Edge list cannot silently extend the Panel ACL ceiling.
        self.head.scope(["admins","family-a","unrelated"])
        self.assertEqual(active.inspect(SERVICE)[0],"inactive")
        qbit={**SERVICE,"adapter_id":"qbittorrent","visibility":"admin","allowed_groups":[],"credential_mode":"shared"}
        f=Head(qbit,["admins"],"5.2.0")
        with patch.object(lease,"_read_head",f.read):
            with self.assertRaises(BrowserSessionError):lease.ActiveLease(DEPLOYMENT).require(qbit,A)
            self.assertEqual(lease.ActiveLease(DEPLOYMENT).require(qbit,{"id":"root","role":"admin","groups":["admins"]}).version,"5.2.0")
            f.scope(["admins","family-a"])
            self.assertEqual(lease.ActiveLease(DEPLOYMENT).inspect(qbit)[0],"inactive")

    def test_malformed_group_set_and_same_epoch_scope_change_denied(self):
        for groups in ([],["admins","admins"],["family-a","admins"],["admins","*"],["admins","a b"],
                       ["admins",False],["admins"]+["z"+str(i) for i in range(16)]):
            self.head.record["edge_groups"]=groups
            self.assertEqual(lease.ActiveLease(DEPLOYMENT).inspect(SERVICE)[0],"unknown",repr(groups))
        self.head.record["edge_groups"]=GROUPS
        active=lease.ActiveLease(DEPLOYMENT)
        original=active.require(SERVICE,A)
        self.head.scope(["admins","family-a"],rotate=False)
        self.assertEqual(active.inspect(SERVICE)[0],"unknown")
        self.head.scope(["admins","family-a"])
        next_grant=active.require(SERVICE,A)
        self.assertNotEqual(original,next_grant)
        with self.assertRaises(BrowserSessionError):active.require(SERVICE,B)
        self.head.scope(GROUPS)
        self.assertNotEqual(active.require(SERVICE,B),original)


class ScopedRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        t=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=t/"auth.db",SESSION_SECRET="s"*40,
            SERVICE_ENCRYPTION_KEY="b"*40,OIDC_ISSUER_URL=ISSUER,PANEL_PUBLIC_ORIGIN=PANEL,
            SESSION_COOKIE_SECURE=True,OIDC_ADMIN_GROUPS=["admins"]))
        self.enterContext(patch.object(auth,"is_configured",return_value=True))
        auth.initialize_store();store.initialize_store()
        self.users={}
        for name,group in (("a","family-a"),("b","family-b")):
            claims={"iss":ISSUER,"sub":"subject-"+name,"preferred_username":name,"groups":[group]}
            u=auth.build_user(claims);token=auth.create_session(u,"synthetic-idtoken",
                       verified_bridge_identity=auth.bridge_identity_from_verified_claims(claims))
            self.users[name]=(u,token)
        self.row=store.create_service({"name":"music","adapter_id":"webmusic","base_url":"https://music.internal.test",
                    "public_url":APP,"visibility":"groups","allowed_groups":["family-a","family-b"]},"admin")
        self.sid=self.row["id"];self.request={"service_id":self.sid,"service_revision":self.row["revision"]}
        self.head=Head(self.row)
        self.enterContext(patch.object(lease,"_read_head",side_effect=self.head.read))
        self.active=activation.Activation(SECRET,("10.20.0.5/32",),{},lease=lease.ActiveLease(DEPLOYMENT))
        self.enterContext(patch.object(activation,"ACTIVE",self.active))
        app=FastAPI();activation.install_router(app,self.active)
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app,client=("10.20.0.5",123)),base_url=PANEL)
        self.panel=httpx.AsyncClient(transport=httpx.ASGITransport(main.app),base_url=PANEL)
        self.addAsyncCleanup(self.client.aclose);self.addAsyncCleanup(self.panel.aclose)
        async def login(adapter,base,name,password,**kw):
            self.assertEqual(adapter,"webmusic")
            self.assertIn(name,("a","b"));self.assertEqual(password,"fixture-only")
            return BrowserSession("webmusic","ypm_session","fixture-native-cookie-"+name,"10" if name=="a" else "20","per-user")
        self.login=self.enterContext(patch.object(browser_session,"establish_browser_session",AsyncMock(side_effect=login)))
        self.logout=self.enterContext(patch.object(browser_session,"revoke_browser_session",AsyncMock(return_value=True)))

    def headers(self,name,origin=PANEL,cookie=None):
        u,t=self.users[name]
        return {"x-nasp-gateway-secret":SECRET,"x-nasp-gateway-idp-cookie":"fixture-idp-cookie-"+name+"x"*25,
            "x-nasp-gateway-user":name,"x-nasp-gateway-origin":origin,"Origin":PANEL,
            "X-NAS-User-ID":u["id"],"Cookie":f"{auth.SESSION_COOKIE}={t}" if cookie is None else f"{COOKIE}={cookie}"}

    async def reg(self,name,expect):
        r=await self.panel.get("/api/services/"+self.sid,headers={"Cookie":f"{auth.SESSION_COOKIE}={self.users[name][1]}"})
        self.assertEqual(r.status_code,200,r.text)
        row=r.json()["service"]
        self.assertEqual(bool(row.get("browser_bridge")),expect)
        self.assertEqual(row["config_revision"],self.row["revision"])
        self.assertNotIn("edge_groups",r.text);self.assertNotIn("family-a",r.text);self.assertNotIn("family-b",r.text)
        if expect:self.assertEqual(row["url"],"/bridge-launch/"+self.sid)
        else:self.assertNotEqual(row["url"],"/bridge-launch/"+self.sid)
        return row

    async def bind(self,name):
        return await self.client.post("/api/browser-bridge/bind",headers=self.headers(name),
                json={**self.request,"binding_revision":None,"username":name,"password":"fixture-only"})
    async def start(self,name):
        return await self.client.post("/api/browser-bridge/start",headers=self.headers(name),json=self.request)
    async def redeem(self,name,ticket):
        return await self.client.post(APP+"/.nas-panel-bridge/redeem",headers=self.headers(name,APP),data={"ticket":ticket})
    async def authorize(self,name,cookie):
        return await self.client.get("/internal/browser-bridge/authorize",headers=self.headers(name,APP,cookie))
    async def open(self,name):
        t=await self.start(name);self.assertEqual(t.status_code,200,t.text)
        r=await self.redeem(name,t.json()["ticket"]);self.assertEqual(r.status_code,303,r.text)
        return r.cookies[COOKIE]

    async def test_narrowing_blocks_panel_controls_old_capabilities_and_preserves_local_revoke(self):
        for name in ("a","b"):await self.reg(name,True)
        ba=await self.bind("a");bb=await self.bind("b")
        self.assertEqual(ba.status_code,200,ba.text);self.assertEqual(bb.status_code,200,bb.text)
        ca=await self.open("a");cb=await self.open("b")
        old=(await self.start("b")).json()["ticket"]
        self.head.scope(["admins","family-a"])
        await self.reg("a",True);brow=await self.reg("b",False)
        # The same real authenticated user can still see the service but
        # cannot consume any native password, binding info or old cookie.
        before=self.login.await_count
        for r in (await self.client.get("/api/browser-bridge/status/"+self.sid,headers=self.headers("b")),
                  await self.start("b"),await self.bind("b"),await self.authorize("b",cb),await self.redeem("b",old)):
            self.assertEqual(r.status_code,403,r.text)
            self.assertNotIn("account_hint",r.text);self.assertNotIn("x-nasp-upstream-cookie",r.headers)
        self.assertEqual(self.login.await_count,before)
        self.assertEqual((await self.authorize("a",ca)).status_code,403) # old epoch
        fresh=await self.open("a")
        self.assertEqual((await self.authorize("a",fresh)).status_code,204)
        # B's collector credential mutation changes only B's personal
        # revision; cannot change the reviewed edge set or A's grant.
        r=await self.panel.put("/api/services/"+self.sid+"/credentials",headers={"Cookie":f"{auth.SESSION_COOKIE}={self.users['b'][1]}","Origin":PANEL},
                      json={"revision":brow["revision"],"credentials":{"token":"fixture-b-personal"}})
        self.assertEqual(r.status_code,200,r.text)
        await self.reg("a",True);await self.reg("b",False)
        self.assertEqual((await self.authorize("a",fresh)).status_code,204)
        local=await self.client.post("/api/browser-bridge/unbind",headers=self.headers("b"),
                   json={**self.request,"binding_revision":bb.json()["binding_revision"]})
        self.assertEqual(local.status_code,200,local.text)
        self.assertIsNone(browser_binding.binding_revision(self.sid,self.users["b"][0],expected_service_revision=self.row["revision"]))
        self.head.scope(GROUPS) # new grant, old ticket/cookie still dead
        await self.reg("b",True)
        self.assertEqual((await self.authorize("b",cb)).status_code,403)
        self.assertEqual((await self.redeem("b",old)).status_code,403)
        self.assertEqual((await self.bind("b")).status_code,200)
        newb=await self.open("b")
        self.assertEqual((await self.authorize("b",newb)).status_code,204)

    async def test_narrowing_while_binding_write_rolls_back(self):
        audit=store._audit
        def audited(*a,**kw):
            audit(*a,**kw)
            if a[2]=="browser.binding.saved":self.head.scope(["admins","family-a"])
        with patch.object(store,"_audit",side_effect=audited):
            result=await self.bind("b")
        self.assertEqual(result.status_code,403,result.text)
        self.assertIsNone(browser_binding.binding_revision(self.sid,self.users["b"][0],expected_service_revision=self.row["revision"]))
        self.logout.assert_awaited_once()
