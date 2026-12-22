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
