import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch,AsyncMock

from app import auth,config
from app.integrations import browser_session,store,browser_binding
from app.integrations.bridge_gateway import BridgeGateway,AuthenticatedGateway
from app.integrations.browser_session import BrowserSession,BrowserSessionError

ISSUER="https://auth.example.test"
PANEL="https://panel.example.test"
APP="https://music.example.test"
COOKIE_A="synthetic-idp-login-cookie-A"
COOKIE_B="synthetic-idp-login-cookie-B"
S_A=BrowserSession("webmusic","ypm_session","test-cookie-a-abcdefghijkl", "10","per-user")
S_B=BrowserSession("webmusic","ypm_session","test-cookie-b-abcdefghijkl", "20","per-user")

class BridgeGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root/"auth.db",SESSION_SECRET="s"*40,
            SERVICE_ENCRYPTION_KEY="c"*40,OIDC_ISSUER_URL=ISSUER,PANEL_PUBLIC_ORIGIN=PANEL))
        auth.initialize_store();store.initialize_store()
        self.s=store.create_service({"name":"music","adapter_id":"webmusic","base_url":"https://music.internal.test",
                       "public_url":APP,"visibility":"members"},"admin")
        self.u={}
        for name,uid in (("alice","subject-a"),("bob","subject-b")):
            claims={"iss":ISSUER,"sub":uid,"preferred_username":name}
            user=auth.build_user(claims)
            token=auth.create_session(user,"synthetic-id-token",
                                      verified_bridge_identity=auth.bridge_identity_from_verified_claims(claims))
            self.u[name]=(user,token)
        self.g=BridgeGateway()

    async def bind(self,name,cookie,s):
        user,token=self.u[name]
        with patch.object(browser_session,"establish_browser_session",AsyncMock(return_value=s)), \
            patch.object(browser_session,"revoke_browser_session",AsyncMock(return_value=True)):
            rev,cleaned=await self.g.verify_and_bind(token,AuthenticatedGateway(cookie,name,PANEL),self.s["id"],
                     service_revision=self.s["revision"],binding_revision=None,username="fixture-"+name,
                     password="fixture-only")
        self.assertTrue(cleaned)
        return rev

    async def login(self,name,cookie,s):
        await self.bind(name,cookie,s)
        t,origin=self.g.start_from_panel(self.u[name][1], self.s["id"],AuthenticatedGateway(cookie,name,PANEL))
        self.assertEqual(origin,APP)
        with patch.object(browser_session,"establish_browser_session",AsyncMock(return_value=s)):
            c=await self.g.redeem(t,AuthenticatedGateway(cookie,name,APP))
        return c

    async def test_real_db_two_users_binding_and_gateway_isolation(self):
        ca=await self.login("alice",COOKIE_A,S_A)
        cb=await self.login("bob",COOKIE_B,S_B)
        self.assertEqual(self.g.authorize(ca,AuthenticatedGateway(COOKIE_A,"alice",APP)),S_A)
        self.assertEqual(self.g.authorize(cb,AuthenticatedGateway(COOKIE_B,"bob",APP)),S_B)
        for cap,ctx in ((ca,AuthenticatedGateway(COOKIE_B,"bob",APP)),
                        (ca,AuthenticatedGateway(COOKIE_B,"alice",APP)),
                        (cb,AuthenticatedGateway(COOKIE_A,"alice",APP))):
            with self.assertRaises(BrowserSessionError):
                self.g.authorize(cap,ctx)
        self.assertNotIn("subject-a",repr(auth.session_user(self.u["alice"][1])))
        with sqlite3.connect(config.AUTH_DB_PATH) as db:
            self.assertNotIn("subject-a",str(db.execute("SELECT bridge_identity_ciphertext FROM auth_sessions").fetchall()))

    async def test_legacy_panel_session_normal_but_no_bridge_claim(self):
        u,_=self.u["alice"]
        legacy=auth.create_session(u,"legacy")
        self.assertEqual(auth.session_user(legacy),u)
        with self.assertRaisesRegex(BrowserSessionError,"reauthentication_required"):
            self.g.start_from_panel(legacy,self.s["id"],AuthenticatedGateway(COOKIE_A,"alice",PANEL))
        self.assertIsNone(auth.bridge_identity_from_verified_claims({"iss":ISSUER,"sub":"id","name":"alice"}))

    async def test_logout_local_revocation_even_when_native_fails(self):
        ca=await self.login("alice",COOKIE_A,S_A)
        with patch.object(browser_session,"revoke_browser_session",AsyncMock(return_value=False)):
            self.assertFalse(await self.g.logout(ca,AuthenticatedGateway(COOKIE_A,"alice",APP)))
        with self.assertRaises(BrowserSessionError):
            self.g.authorize(ca,AuthenticatedGateway(COOKIE_A,"alice",APP))

    async def test_reject_untrusted_or_wrong_public_origin_before_upstream_auth(self):
        u,t=self.u["alice"]
        with patch.object(browser_session,"establish_browser_session",AsyncMock()) as login:
            for ctx in (AuthenticatedGateway(COOKIE_A,"bob",PANEL),AuthenticatedGateway(COOKIE_A,"alice",APP)):
                with self.assertRaises(BrowserSessionError):
                    await self.g.verify_and_bind(t,ctx,self.s["id"],service_revision=self.s["revision"],
                        binding_revision=None,username="a",password="b")
            login.assert_not_awaited()

    async def test_panel_logout_hook_retires_only_own_session(self):
        a=await self.login("alice",COOKIE_A,S_A)
        b=await self.login("bob",COOKIE_B,S_B)
        self.g.revoke_panel_session(self.u["alice"][1])
        auth.revoke_session(self.u["alice"][1])
        with self.assertRaises(BrowserSessionError):
            self.g.authorize(a,AuthenticatedGateway(COOKIE_A,"alice",APP))
        self.assertEqual(self.g.authorize(b,AuthenticatedGateway(COOKIE_B,"bob",APP)),S_B)
        with patch.object(browser_session,"revoke_browser_session",AsyncMock(return_value=True)) as logout:
            self.assertEqual(await self.g.maintenance(),(1,1))
            logout.assert_awaited_once_with("https://music.internal.test",S_A)
