import asyncio
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, AsyncMock

from app import auth, config
from app.integrations import browser_binding, browser_session, store
from app.integrations.bridge_coordinator import BridgeCoordinator, VerifiedPrincipal
from app.integrations.browser_session import BrowserSession, BrowserSessionError

ISSUER="https://auth.example.test"
ORIGIN="https://music.example.test"
ALICE=VerifiedPrincipal(ISSUER,"subject-a","alice")
BOB=VerifiedPrincipal(ISSUER,"subject-b","bob")
UPSTREAM=BrowserSession("webmusic","ypm_session","synthetic_cookie_value_12345678","10","per-user")

class BridgeCoordinatorTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=root/"auth.db",SESSION_SECRET="a"*40,
            SERVICE_ENCRYPTION_KEY="b"*40,OIDC_ISSUER_URL=ISSUER))
        auth.initialize_store()
        store.initialize_store()
        self.a=auth.build_user({"iss":ISSUER,"sub":ALICE.subject,"preferred_username":"alice"})
        self.b=auth.build_user({"iss":ISSUER,"sub":BOB.subject,"preferred_username":"bob"})
        self.token=auth.create_session(self.a,"synthetic-token")
        self.btoken=auth.create_session(self.b,"synthetic-token-b")
        self.s=store.create_service({"name":"music","adapter_id":"webmusic",
            "base_url":"https://upstream.example.test","public_url":ORIGIN,"visibility":"members"},"admin")
        self.rev=browser_binding.save_verified_binding(self.s["id"],self.a,expected_service_revision=self.s["revision"],
            expected_binding_revision=None,username="fixture-alice",password="fixture-only",verified=UPSTREAM)
        self.coordinator=BridgeCoordinator()

    def issue(self):
        t,origin=self.coordinator.issue(self.token,ALICE,self.s["id"])
        self.assertEqual(origin,ORIGIN)
        return t

    async def redeem(self):
        with patch.object(browser_session,"establish_browser_session",AsyncMock(return_value=UPSTREAM)) as login:
            cookie=await self.coordinator.redeem(self.issue(),ALICE,ORIGIN)
            login.assert_awaited_once_with("webmusic","https://upstream.example.test","fixture-alice","fixture-only")
            return cookie

    async def test_authorize_matches_stable_subject_and_does_not_decrypt_password(self):
        cookie=await self.redeem()
        with patch.object(browser_binding,"read_binding",side_effect=AssertionError("must not decrypt")):
            self.assertEqual(self.coordinator.authorize(cookie,ALICE,ORIGIN),UPSTREAM)
            for principal,origin in ((replace(BOB,preferred_username="alice"),ORIGIN),
                                     (replace(ALICE,issuer="https://other.example.test"),ORIGIN),
                                     (ALICE,"https://other.example.test")):
                with self.assertRaises(BrowserSessionError):
                    self.coordinator.authorize(cookie,principal,origin)
        self.coordinator.end_local(cookie,ALICE,ORIGIN)
        with self.assertRaises(BrowserSessionError):
            self.coordinator.authorize(cookie,ALICE,ORIGIN)

    async def test_logout_removes_authority_even_if_cookie_is_still_present(self):
        cookie=await self.redeem()
        auth.revoke_session(self.token)
        with self.assertRaises(BrowserSessionError):
            self.coordinator.authorize(cookie,ALICE,ORIGIN)

    async def test_revoked_or_edited_target_cannot_reuse_cookie(self):
        cookie=await self.redeem()
        changed=store.update_service(self.s["id"],{"visibility":"admin"},"admin")
        self.assertNotEqual(changed["revision"],self.s["revision"])
        with self.assertRaises(BrowserSessionError):
            self.coordinator.authorize(cookie,ALICE,ORIGIN)

    async def test_unbinding_while_login_is_in_flight_rejects_result(self):
        started,release=asyncio.Event(),asyncio.Event()
        async def login(*args):
            started.set();await release.wait();return UPSTREAM
        with patch.object(browser_session,"establish_browser_session",side_effect=login), \
             patch.object(browser_session,"revoke_browser_session",AsyncMock(return_value=True)):
            task=asyncio.create_task(self.coordinator.redeem(self.issue(),ALICE,ORIGIN))
            await started.wait()
            browser_binding.revoke_binding(self.s["id"],self.a,expected_service_revision=self.s["revision"],
                                            expected_binding_revision=self.rev)
            release.set()
            with self.assertRaises(BrowserSessionError):
                await task

    async def test_wrong_principal_and_host_are_rejected_before_upstream_network(self):
        t=self.issue()
        with patch.object(browser_session,"establish_browser_session",AsyncMock()) as login:
            for principal,origin in ((replace(BOB,preferred_username="alice"),ORIGIN),(ALICE,"https://bad.test")):
                with self.assertRaises(BrowserSessionError):
                    await self.coordinator.redeem(t,principal,origin)
            login.assert_not_awaited()
        with self.assertRaises(BrowserSessionError):
            self.coordinator.issue(self.btoken,BOB,self.s["id"])

    async def test_same_upstream_account_cannot_bind_to_second_panel_user(self):
        with self.assertRaisesRegex(BrowserSessionError,"binding_conflict"):
            browser_binding.save_verified_binding(self.s["id"],self.b,expected_service_revision=self.s["revision"],
                expected_binding_revision=None,username="fixture-alice",password="test",verified=UPSTREAM)
        self.assertIsNone(browser_binding.read_binding(self.s["id"],self.b,expected_service_revision=self.s["revision"]))

    async def test_login_rate_limit_is_scoped_and_does_not_dial(self):
        for _ in range(6):
            self.coordinator.admit_login(self.a["id"],self.s["id"])
        with patch.object(browser_session,"establish_browser_session",AsyncMock()) as login:
            with self.assertRaisesRegex(BrowserSessionError,"rate_limited"):
                await self.coordinator.redeem(self.issue(),ALICE,ORIGIN)
            login.assert_not_awaited()
        self.coordinator.admit_login(self.b["id"],self.s["id"])

    async def test_retired_cleanup_only_targets_original_registered_upstream(self):
        await self.redeem()
        self.coordinator.state.revoke(user_id=self.a["id"],service_id=self.s["id"])
        with patch.object(browser_session,"revoke_browser_session",AsyncMock(return_value=True)) as logout:
            self.assertEqual(await self.coordinator.maintenance(),(1,1))
            logout.assert_awaited_once_with("https://upstream.example.test",UPSTREAM)
        await self.redeem()
        self.coordinator.state.revoke(user_id=self.a["id"],service_id=self.s["id"])
        store.update_service(self.s["id"],{"base_url":"https://different.internal.test","confirm_credentials_reset":True},"admin")
        with patch.object(browser_session,"revoke_browser_session",AsyncMock()) as logout:
            self.assertEqual(await self.coordinator.maintenance(),(1,0))
            logout.assert_not_awaited()
