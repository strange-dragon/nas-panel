import unittest
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor

from app.integrations.bridge_state import BridgeState, BridgeScope
from app.integrations.browser_session import BrowserSession, BrowserSessionError

SCOPE = BridgeScope("alice", "provider-alice", "session-hash-a", "svc", 1, 1,
                    "https://music.example.test", "webmusic", "10",upstream_origin="https://music.internal.test")
UPSTREAM = BrowserSession("webmusic", "ypm_session", "fixture-cookie-value-long", "10", "per-user")

class BridgeStateTests(unittest.TestCase):
    def setUp(self):
        self.now=0
        self.state=BridgeState(clock=lambda:self.now)

    def active(self, scope=SCOPE):
        ticket=self.state.issue(scope)
        a=self.state.consume(ticket, scope, provider_username=scope.provider_username)
        return self.state.finish(a, scope, provider_username=scope.provider_username, upstream=UPSTREAM)

    def test_ticket_one_use_and_opaque_session(self):
        ticket=self.state.issue(SCOPE)
        with ThreadPoolExecutor(max_workers=8) as pool:
            def take(_):
                try: return self.state.consume(ticket,SCOPE,provider_username=SCOPE.provider_username)
                except BrowserSessionError: return None
            results=list(pool.map(take, range(8)))
        accepted=[r for r in results if r]
        self.assertEqual(len(accepted),1)
        cookie=self.state.finish(accepted[0],SCOPE,provider_username=SCOPE.provider_username,upstream=UPSTREAM)
        self.assertNotIn(UPSTREAM.cookie_value,cookie)
        self.assertEqual(self.state.authorize(cookie,SCOPE,provider_username=SCOPE.provider_username),UPSTREAM)
        with self.assertRaises(BrowserSessionError):
            self.state.finish(accepted[0],SCOPE,provider_username=SCOPE.provider_username,upstream=UPSTREAM)

    def test_wrong_identity_origin_config_and_credential_scope_denied(self):
        cookie=self.active()
        for field,value in (("user_id","bob"),("panel_session_digest","session-b"),("service_id","s2"),
                            ("service_revision",2),("credential_revision",2),
                            ("public_origin","https://different.example.test"),("upstream_account_id","20")):
            with self.assertRaises(BrowserSessionError):
                self.state.authorize(cookie,replace(SCOPE,**{field:value}),provider_username=SCOPE.provider_username)
        with self.assertRaises(BrowserSessionError):
            self.state.authorize(cookie,SCOPE,provider_username="provider-bob")

    def test_expiry_and_revoke_in_flight(self):
        ticket=self.state.issue(SCOPE)
        self.now=46
        with self.assertRaises(BrowserSessionError):
            self.state.consume(ticket,SCOPE,provider_username=SCOPE.provider_username)
        ticket=self.state.issue(SCOPE)
        a=self.state.consume(ticket,SCOPE,provider_username=SCOPE.provider_username)
        self.state.revoke(user_id=SCOPE.user_id,service_id=SCOPE.service_id)
        with self.assertRaises(BrowserSessionError):
            self.state.finish(a,SCOPE,provider_username=SCOPE.provider_username,upstream=UPSTREAM)
        c=self.active()
        self.now+=901
        with self.assertRaises(BrowserSessionError):
            self.state.authorize(c,SCOPE,provider_username=SCOPE.provider_username)

    def test_finish_rejects_changed_binding_or_other_upstream_account(self):
        for changed, upstream in ((replace(SCOPE,credential_revision=2),UPSTREAM),
                                    (SCOPE,replace(UPSTREAM,account_id="20"))):
            ticket=self.state.issue(SCOPE)
            a=self.state.consume(ticket,SCOPE,provider_username=SCOPE.provider_username)
            with self.assertRaises(BrowserSessionError):
                self.state.finish(a,changed,provider_username=SCOPE.provider_username,upstream=upstream)

    def test_capacity_fail_closed_and_scope_validation(self):
        state=BridgeState(clock=lambda:self.now,capacity=1)
        state.issue(SCOPE)
        with self.assertRaisesRegex(BrowserSessionError,"bridge_busy"):
            state.issue(SCOPE)
        self.now=46
        with self.assertRaises(BrowserSessionError):
            state.issue(replace(SCOPE,public_origin="http://example.test"))
        with self.assertRaises(BrowserSessionError):
            state.issue(replace(SCOPE,adapter_id="qbittorrent",upstream_account_id=""))
        self.assertTrue(state.issue(SCOPE))

    def test_one_user_service_cannot_exhaust_global_ticket_capacity(self):
        for _ in range(6):
            self.state.issue(SCOPE)
        with self.assertRaisesRegex(BrowserSessionError,"bridge_busy"):
            self.state.issue(SCOPE)
        self.assertTrue(self.state.issue(replace(SCOPE,user_id="bob",provider_username="bob")))

    def test_active_session_slides_idle_ttl_with_absolute_cap(self):
        c=self.active()
        for _ in range(71):
            self.now+=600
            self.assertEqual(self.state.authorize(c,SCOPE,provider_username=SCOPE.provider_username),UPSTREAM)
        self.now=43201
        with self.assertRaises(BrowserSessionError):
            self.state.authorize(c,SCOPE,provider_username=SCOPE.provider_username)
        self.assertEqual(self.state.take_retired(),[(SCOPE,UPSTREAM)])
        self.assertEqual(self.state.take_retired(),[])

    def qbit(self,user="alice"):
        return replace(SCOPE,user_id=user,provider_username="provider-"+user,panel_session_digest="hash-"+user,
                       adapter_id="qbittorrent",upstream_account_id="",shared_instance_confirmed=True,
                       upstream_origin="https://qb.internal.test")

    def qbit_session(self,scope,session):
        ticket=self.state.issue(scope)
        attempt=self.state.consume(ticket,scope,provider_username=scope.provider_username)
        return self.state.finish(attempt,scope,provider_username=scope.provider_username,upstream=session)

    def test_qbit_shared_management_has_independent_native_sid_cleanup(self):
        a,b=self.qbit(),self.qbit("bob")
        sa=BrowserSession("qbittorrent","SID","native-fixture-sid-one","","shared-instance")
        sb=replace(sa,cookie_value="native-fixture-sid-two")
        ca=self.qbit_session(a,sa);cb=self.qbit_session(b,sb)
        self.state.revoke(user_id=a.user_id,service_id=a.service_id)
        with self.assertRaises(BrowserSessionError):self.state.authorize(ca,a,provider_username=a.provider_username)
        self.assertEqual(self.state.take_retired(),[(a,sa)])
        self.assertEqual(self.state.authorize(cb,b,provider_username=b.provider_username),sb)
        self.assertFalse(self.state.reserve_qbit_retirement(b.upstream_origin,sb))
        self.assertTrue(self.state.reserve_qbit_retirement(a.upstream_origin,sa))
        self.assertFalse(self.state.reserve_qbit_retirement(a.upstream_origin,sa))
        self.state.release_qbit_retirement(a.upstream_origin,sa)

    def test_qbit_unexpected_reused_sid_denied_while_live_or_retiring(self):
        a,b=self.qbit(),self.qbit("bob")
        sa=BrowserSession("qbittorrent","QBT_SID_8443","native-fixture-sid-one","","shared-instance")
        ca=self.qbit_session(a,sa)
        self.assertTrue(self.state.native_cookie_guarded(b.upstream_origin,sa))
        with self.assertRaisesRegex(BrowserSessionError,"session_unverified"):self.qbit_session(b,sa)
        self.assertEqual(self.state.authorize(ca,a,provider_username=a.provider_username),sa)
        self.assertFalse(self.state.reserve_qbit_retirement(a.upstream_origin,sa))
        self.state.discard(ca,a)
        self.assertTrue(self.state.reserve_qbit_retirement(a.upstream_origin,sa))
        with self.assertRaisesRegex(BrowserSessionError,"session_unverified"):self.qbit_session(b,sa)
        sb=replace(sa,cookie_value="native-fixture-sid-two")
        cb=self.qbit_session(b,sb)
        self.assertEqual(self.state.authorize(cb,b,provider_username=b.provider_username),sb)
        self.state.release_qbit_retirement(a.upstream_origin,sa)
        self.assertFalse(self.state.native_cookie_guarded(a.upstream_origin,sa))


class QbitRetirementTests(unittest.IsolatedAsyncioTestCase):
    async def test_broker_does_not_send_duplicate_native_logout_or_admit_sid_in_flight(self):
        import asyncio
        from unittest.mock import patch
        from app.integrations import browser_session
        from app.integrations.bridge_coordinator import BridgeCoordinator
        state=BridgeState(clock=lambda:0)
        coordinator=BridgeCoordinator(state=state)
        origin="https://qb.internal.test"
        a=replace(SCOPE,adapter_id="qbittorrent",upstream_account_id="",shared_instance_confirmed=True,upstream_origin=origin)
        b=replace(a,user_id="bob",provider_username="provider-bob",panel_session_digest="bob-session")
        sa=BrowserSession("qbittorrent","SID","native-fixture-sid-A","","shared-instance")
        sb=replace(sa,cookie_value="native-fixture-sid-B")
        def issue(scope,sid):
            t=state.issue(scope);pending=state.consume(t,scope,provider_username=scope.provider_username)
            return state.finish(pending,scope,provider_username=scope.provider_username,upstream=sid)
        cb=issue(b,sb)
        started,finish=asyncio.Event(),asyncio.Event()
        calls=[]
        async def native(base,session):
            calls.append((base,session));started.set()
            await finish.wait()
            return True
        with patch.object(browser_session,"revoke_browser_session",side_effect=native):
            task=asyncio.create_task(coordinator.retire_native(origin,sa))
            await started.wait()
            self.assertFalse(await coordinator.retire_native(origin,sa))
            self.assertFalse(await coordinator.retire_native(origin,sb))
            with self.assertRaisesRegex(BrowserSessionError,"session_unverified"):
                issue(a,sa)
            self.assertEqual(state.authorize(cb,b,provider_username=b.provider_username),sb)
            finish.set();self.assertTrue(await task)
        self.assertEqual(calls,[(origin,sa)])
        self.assertFalse(state.native_cookie_guarded(origin,sa))
