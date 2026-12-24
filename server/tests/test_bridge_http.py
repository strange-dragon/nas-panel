from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock,patch
import httpx
from fastapi import FastAPI

from app import auth,config,main
from app.integrations import browser_session,store
from app.integrations.bridge_http import create_private_bridge_router,COOKIE
from app.integrations.browser_session import BrowserSession

ISSUER="https://auth.example.test"
PANEL="https://panel.example.test"
APP="https://music.example.test"
SECRET="synthetic-gateway-secret-1234567890"
IDP="synthetic-idp-cookie-12345678"
UPSTREAM=BrowserSession("webmusic","ypm_session","synthetic-upstream-cookie-123456","10","per-user")

class PrivateBridgeHttpTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=root/"auth.db",SESSION_SECRET="s"*40,
                          SERVICE_ENCRYPTION_KEY="b"*40,OIDC_ISSUER_URL=ISSUER,PANEL_PUBLIC_ORIGIN=PANEL))
        auth.initialize_store();store.initialize_store()
        claims={"iss":ISSUER,"sub":"fixture-subject","preferred_username":"alice"}
        self.token=auth.create_session(auth.build_user(claims),"synthetic-idtoken",
                         verified_bridge_identity=auth.bridge_identity_from_verified_claims(claims))
        self.service=store.create_service({"name":"music","adapter_id":"webmusic","base_url":"https://music.internal.test",
                         "public_url":APP,"visibility":"members"},"admin")
        app=FastAPI();app.include_router(create_private_bridge_router(secret=SECRET,trusted_networks=["10.20.0.5/32"],enabled_services={self.service["id"]:self.service["revision"]}))
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=("10.20.0.5",123)),
                                      base_url=PANEL,follow_redirects=False)
        self.addAsyncCleanup(self.client.aclose)
        self.login=self.enterContext(patch.object(browser_session,"establish_browser_session",AsyncMock(return_value=UPSTREAM)))
        self.logout=self.enterContext(patch.object(browser_session,"revoke_browser_session",AsyncMock(return_value=True)))

    def headers(self,host=PANEL,origin=PANEL,cookie=None,secret=SECRET,user="alice"):
        h={"x-nasp-gateway-secret":secret,"x-nasp-gateway-idp-cookie":IDP,"x-nasp-gateway-user":user,
           "x-nasp-gateway-origin":host,"Origin":origin,"X-NAS-User-ID":auth.session_user(self.token)["id"]}
        h["Cookie"]=f"{auth.SESSION_COOKIE}={self.token}" if cookie is None else f"{COOKIE}={cookie}"
        return h

    async def launch(self):
        r=await self.client.post("/api/browser-bridge/bind",headers=self.headers(),json={
            "service_id":self.service["id"],"service_revision":self.service["revision"],"binding_revision":None,
            "username":"fixture-user","password":"synthetic-password"})
        self.assertEqual(r.status_code,200,r.text)
        rev=r.json()["binding_revision"]
        self.assertTrue(isinstance(rev,str) and rev.isdigit())
        self.assertNotIn("synthetic-password",r.text)
        status=await self.client.get("/api/browser-bridge/status/"+self.service["id"],headers=self.headers())
        self.assertEqual(status.status_code,200,status.text)
        self.assertEqual(status.json()["binding_revision"],rev)
        self.assertNotIn("synthetic-password",status.text)
        r=await self.client.post("/api/browser-bridge/start",headers=self.headers(),json={"service_id":self.service["id"],"service_revision":self.service["revision"]})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()["action"],APP+"/.nas-panel-bridge/redeem")
        t=r.json()["ticket"]
        r=await self.client.post(APP+"/.nas-panel-bridge/redeem",headers=self.headers(APP),data={"ticket":t})
        self.assertEqual(r.status_code,303,r.text)
        self.assertEqual(r.headers["location"],"/")
        set_cookie=r.headers["set-cookie"]
        self.assertIn("HttpOnly",set_cookie);self.assertIn("Secure",set_cookie);self.assertIn("Path=/",set_cookie)
        self.assertNotIn("Domain=",set_cookie);self.assertNotIn(UPSTREAM.cookie_value,set_cookie)
        return r.cookies[COOKIE],rev,t

    async def test_family_token_rotation_leaves_review_and_browser_binding_intact(self):
        from app.integrations import bridge_activation, runtime
        sid=self.service["id"]; cfg=self.service["revision"]
        activation=bridge_activation.Activation(SECRET,("10.20.0.5/32",),{sid:cfg})
        self.enterContext(patch.object(bridge_activation,"ACTIVE",activation))
        self.enterContext(patch.object(auth,"is_configured",return_value=True))
        claims={"iss":ISSUER,"sub":"subject-b","preferred_username":"bob"}
        b=auth.create_session(auth.build_user(claims),"test-id-token",
                    verified_bridge_identity=auth.bridge_identity_from_verified_claims(claims))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url=PANEL) as panel:
            url="/api/services/"+sid
            ha={"Cookie":f"{auth.SESSION_COOKIE}={self.token}","Origin":PANEL}
            hb={"Cookie":f"{auth.SESSION_COOKIE}={b}","Origin":PANEL}
            async def svc(h):
                r=await panel.get(url,headers=h);self.assertEqual(r.status_code,200,r.text)
                return r.json()["service"]
            alice=await svc(ha); bob=await svc(hb)
            self.assertTrue(alice["browser_bridge"] and bob["browser_bridge"])
            native, binding, _=await self.launch()
            for u in (auth.session_user(self.token),auth.session_user(b)):
                runtime._save_cache(sid,u["id"],cfg,{"state":"ready"})
            write=await panel.put(url+"/credentials",headers=hb,json={"revision":bob["revision"],"credentials":{"token":"fixture-b"}})
            self.assertEqual(write.status_code,200,write.text)
            self.assertIsNotNone(runtime._cached(sid,auth.session_user(self.token)["id"],cfg))
            self.assertIsNone(runtime._cached(sid,auth.session_user(b)["id"],cfg))
            alice2=await svc(ha);bob2=await svc(hb)
            self.assertEqual(alice2["url"],alice["url"]);self.assertEqual(bob2["url"],bob["url"])
            self.assertEqual(alice2["revision"],cfg);self.assertEqual(bob2["config_revision"],cfg)
            self.assertGreater(bob2["revision"],bob["revision"])
            stale=await panel.delete(url+"/credentials",params={"revision":bob["revision"]},headers=hb)
            self.assertEqual(stale.status_code,409)
            self.assertEqual((await panel.delete(url+"/credentials",params={"revision":bob2["revision"]},headers=hb)).status_code,200)
            tomb=await svc(hb);self.assertFalse(tomb["credentials_configured"]);self.assertGreater(tomb["revision"],bob2["revision"])
            self.assertEqual((await self.client.get("/internal/browser-bridge/authorize",headers=self.headers(APP,APP,native))).status_code,204)
            reviewer=auth.create_session({"id":"fixture-reviewer","username":"root","role":"admin","groups":["admins"]},"test-token")
            hdr={"Cookie":f"{auth.SESSION_COOKIE}={reviewer}","Origin":PANEL}
            rev=cfg
            for update in ({"name":"renamed"}, {"icon":"radio"}, {"settings":{"poll_seconds":60}}, {}):
                r=await panel.patch(url,headers=hdr,json={"revision":rev,**update})
                self.assertEqual(r.status_code,200,r.text)
                self.assertEqual(r.json()["service"]["sso_revision"],cfg)
                if update:self.assertGreater(r.json()["service"]["config_revision"],rev)
                else:self.assertEqual(r.json()["service"]["config_revision"],rev)
                rev=r.json()["service"]["config_revision"]
                for h in (ha,hb):self.assertEqual((await svc(h))["url"],"/bridge-launch/"+sid)
                self.assertEqual((await self.client.get("/internal/browser-bridge/authorize",headers=self.headers(APP,APP,native))).status_code,204)
            self.assertEqual((await panel.patch(url,headers=hdr,json={"revision":cfg,"name":"stale"})).status_code,409)
            status=await self.client.get("/api/browser-bridge/status/"+sid,headers=self.headers())
            self.assertEqual(status.json()["binding_revision"],binding)
            pending=await self.client.post("/api/browser-bridge/start",headers=self.headers(),json={"service_id":sid,"service_revision":cfg})
            self.assertEqual(pending.status_code,200,pending.text)
            for groups in (["family"],[]):
                r=await panel.patch(url,headers=hdr,json={"revision":rev,"allowed_groups":groups})
                self.assertEqual(r.status_code,200,r.text)
                rev=r.json()["service"]["config_revision"]
                self.assertEqual(r.json()["service"]["sso_revision"],rev)
            self.assertEqual((await self.client.post(APP+"/.nas-panel-bridge/redeem",headers=self.headers(APP),data={"ticket":pending.json()["ticket"]})).status_code,403)
            self.assertFalse((await svc(ha)).get("browser_bridge"))
            self.assertFalse((await svc(hb)).get("browser_bridge"))
            self.assertEqual((await self.client.get("/internal/browser-bridge/authorize",headers=self.headers(APP,APP,native))).status_code,403)

    async def test_http_full_loop_private_auth_injection_and_logout(self):
        c,rev,t=await self.launch()
        h=self.headers(APP,APP,c)
        r=await self.client.get("/internal/browser-bridge/authorize",headers=h)
        self.assertEqual(r.status_code,204,r.text)
        self.assertEqual(r.headers["x-nasp-upstream-cookie"],f"ypm_session={UPSTREAM.cookie_value}")
        self.assertNotIn(UPSTREAM.cookie_value,r.text)
        replay=await self.client.post(APP+"/.nas-panel-bridge/redeem",headers=self.headers(APP),data={"ticket":t})
        self.assertEqual(replay.status_code,403)
        r=await self.client.post(APP+"/.nas-panel-bridge/logout",headers=h)
        self.assertEqual(r.status_code,200);self.assertIn("Max-Age=0",r.headers["set-cookie"])
        r=await self.client.get("/internal/browser-bridge/authorize",headers=h)
        self.assertEqual(r.status_code,403);self.assertNotIn("x-nasp-upstream-cookie",r.headers)

    async def test_wrong_peer_secret_browser_origin_and_duplicate_cookie_denied(self):
        a=await self.client.post("/api/browser-bridge/start",headers=self.headers(secret="wrong"),json={"service_id":self.service["id"],"service_revision":self.service["revision"]})
        self.assertEqual(a.status_code,403)
        a=await self.client.post("/api/browser-bridge/start",headers=self.headers(origin="https://evil.test"),json={"service_id":self.service["id"],"service_revision":self.service["revision"]})
        self.assertEqual(a.status_code,403)
        h=self.headers(); h["Cookie"]+=f"; {auth.SESSION_COOKIE}=fake"
        a=await self.client.post("/api/browser-bridge/start",headers=h,json={"service_id":self.service["id"],"service_revision":self.service["revision"]})
        self.assertEqual(a.status_code,403)
        app=FastAPI();app.include_router(create_private_bridge_router(secret=SECRET,trusted_networks=["10.20.0.5/32"],enabled_services={self.service["id"]:self.service["revision"]}))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=("10.20.0.6",123)),base_url=PANEL) as bad:
            a=await bad.post("/api/browser-bridge/start",headers=self.headers(),json={"service_id":self.service["id"],"service_revision":self.service["revision"]})
            self.assertEqual(a.status_code,403)
        h=self.headers();h["X-NAS-User-ID"]="b"*64
        a=await self.client.post("/api/browser-bridge/start",headers=h,
                    json={"service_id":self.service["id"],"service_revision":self.service["revision"]})
        self.assertEqual(a.status_code,403)
        self.login.assert_not_awaited()

    async def test_unbind_invalidates_broker_cookie_and_requires_exact_string_revision(self):
        c,rev,_=await self.launch()
        data={"service_id":self.service["id"],"service_revision":self.service["revision"],"binding_revision":int(rev)}
        r=await self.client.post("/api/browser-bridge/unbind",headers=self.headers(),json=data)
        self.assertEqual(r.status_code,403)
        data["binding_revision"]=rev
        r=await self.client.post("/api/browser-bridge/unbind",headers=self.headers(),json=data)
        self.assertEqual(r.status_code,200)
        r=await self.client.get("/internal/browser-bridge/authorize",headers=self.headers(APP,APP,c))
        self.assertEqual(r.status_code,403)

    async def test_no_production_route_registered(self):
        paths={route.path for route in main.app.routes if hasattr(route,"path")}
        self.assertNotIn("/internal/browser-bridge/authorize",paths)
        self.assertNotIn("/api/browser-bridge/bind",paths)

    async def test_service_not_in_reviewed_activation_scope_cannot_bind(self):
        extra=store.create_service({"name":"other","adapter_id":"webmusic","base_url":"https://other.internal.test",
                    "public_url":"https://other.example.test","visibility":"members"},"admin")
        r=await self.client.post("/api/browser-bridge/bind",headers=self.headers(),json={
            "service_id":extra["id"],"service_revision":extra["revision"],"username":"fixture","password":"synthetic-only"})
        self.assertEqual(r.status_code,403)
        self.login.assert_not_awaited()

    async def test_reviewed_bridge_operates_through_real_panel_http_middleware(self):
        from types import MappingProxyType
        from app.integrations.bridge_activation import Activation,install_router
        app=FastAPI()
        app.middleware("http")(main.authentication_and_security)
        active=Activation(SECRET,("10.20.0.5/32",),MappingProxyType({self.service["id"]:self.service["revision"]}))
        self.assertTrue(install_router(app,active))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=("10.20.0.5",123)),
                                     base_url=PANEL,follow_redirects=False) as client:
            old=self.client
            self.client=client
            try:
                with patch.object(auth,"is_configured",return_value=True):
                    c,rev,_=await self.launch()
                    denied=await client.get("/internal/browser-bridge/authorize",headers=self.headers(APP,APP,c,secret="wrong"))
                    self.assertEqual(denied.status_code,403)
                    self.assertNotIn("x-nasp-upstream-cookie",denied.headers)
                    allowed=await client.head("/internal/browser-bridge/authorize",headers=self.headers(APP,APP,c))
                    self.assertEqual(allowed.status_code,204)
                    self.assertEqual(allowed.headers["x-nasp-upstream-cookie"],f"ypm_session={UPSTREAM.cookie_value}")
            finally:
                self.client=old

    async def test_management_rebind_and_revoke_only_own_account(self):
        sid=self.service["id"]
        sr=self.service["revision"]
        status_url="/api/browser-bridge/status/"+sid
        other={"iss":ISSUER,"sub":"fixture-second","preferred_username":"bob"}
        bob=auth.create_session(auth.build_user(other),"synthetic-other-idtoken",
                     verified_bridge_identity=auth.bridge_identity_from_verified_claims(other))

        def headers(who, *, cookie=None):
            token=self.token if who=="alice" else bob
            h=self.headers(host=APP if cookie else PANEL,user=who,cookie=cookie)
            h["X-NAS-User-ID"]=auth.session_user(token)["id"]
            h["x-nasp-gateway-idp-cookie"]=IDP+who
            if cookie is None: h["Cookie"]=f"{auth.SESSION_COOKIE}={token}"
            return h

        async def bind(who, name, previous=None):
            return await self.client.post("/api/browser-bridge/bind",headers=headers(who),
                       json={"service_id":sid,"service_revision":sr,"binding_revision":previous,
                             "username":name,"password":"synthetic-test-password"})
        async def status(who, manage=False):
            h=headers(who)
            if manage: h["X-NAS-Binding-View"]="manage"
            r=await self.client.get(status_url,headers=h)
            self.assertEqual(r.status_code,200,r.text)
            self.assertIn("no-store",r.headers["cache-control"])
            self.assertNotIn("synthetic-test-password",r.text)
            return r.json()
        async def start(who):
            r=await self.client.post("/api/browser-bridge/start",headers=headers(who),
                                     json={"service_id":sid,"service_revision":sr})
            self.assertEqual(r.status_code,200,r.text)
            h=headers(who);h["x-nasp-gateway-origin"]=APP
            rr=await self.client.post(APP+"/.nas-panel-bridge/redeem",headers=h,data={"ticket":r.json()["ticket"]})
            self.assertEqual(rr.status_code,303,rr.text)
            return rr.cookies[COOKIE]
        async def authorize(who, cookie):
            return await self.client.get("/internal/browser-bridge/authorize",headers=headers(who,cookie=cookie))

        def login(adapter, base, username, password):
            return BrowserSession("webmusic","ypm_session","synthetic-upstream-"+username,
                                  {"alice1":"10","alice2":"12","bob1":"11"}[username],"per-user")
        self.login.side_effect=login
        a=(await bind("alice","alice1")).json()["binding_revision"]
        b=(await bind("bob","bob1")).json()["binding_revision"]
        a_old=await start("alice"); b_live=await start("bob")
        # Ordinary launch/status has no account label and never decrypts the login.
        with patch("app.integrations.browser_binding.read_binding",side_effect=AssertionError):
            self.assertNotIn("account_hint",await status("alice"))
        a_status=await status("alice",True)
        self.assertEqual((a_status["account_hint"],a_status["binding_revision"]),("a…1",a))
        self.assertNotIn("alice1",str(a_status))
        self.assertEqual((await status("bob",True))["account_hint"],"b…1")
        # Wrong password does not replace or invalidate a working binding.
        with patch.object(browser_session,"establish_browser_session",
                          AsyncMock(side_effect=browser_session.BrowserSessionError("login_rejected"))):
            self.assertNotEqual((await bind("alice","alice2",a)).status_code,200)
        self.assertEqual((await authorize("alice",a_old)).status_code,204)
        a_new=(await bind("alice","alice2",a)).json()["binding_revision"]
        self.assertNotEqual(a_new,a)
        self.assertEqual((await status("alice",True))["account_hint"],"a…2")
        self.assertNotEqual((await authorize("alice",a_old)).status_code,204)
        self.assertEqual((await authorize("bob",b_live)).status_code,204)
        a_live=await start("alice")
        r=await self.client.post("/api/browser-bridge/unbind",headers=headers("alice"),
                                json={"service_id":sid,"service_revision":sr,"binding_revision":a_new})
        self.assertEqual(r.status_code,200,r.text)
        self.assertFalse((await status("alice",True))["bound"])
        self.assertIsNone((await status("alice",True))["account_hint"])
        self.assertNotEqual((await authorize("alice",a_live)).status_code,204)
        self.assertEqual((await authorize("bob",b_live)).status_code,204)
        self.assertEqual((await status("bob",True))["binding_revision"],b)
        # Loss of access to the encrypted login must not bar the owner from
        # removing their own unusable binding. No additional native login here.
        with patch("app.integrations.browser_binding.read_binding",
                   side_effect=browser_session.BrowserSessionError("binding_unavailable")):
            degraded=await status("bob",True)
            self.assertTrue(degraded["bound"])
            self.assertIsNone(degraded["account_hint"])
            rr=await self.client.post("/api/browser-bridge/unbind",headers=headers("bob"),
                       json={"service_id":sid,"service_revision":sr,"binding_revision":degraded["binding_revision"]})
            self.assertEqual(rr.status_code,200,rr.text)
