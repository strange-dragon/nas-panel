"""Exercise the actual adapter HTTP requests with synthetic upstream accounts."""
import unittest
from unittest.mock import patch
import httpx
from app.integrations import browser_session as bs

BASE = "https://fixture.invalid"
TOKEN = "synthetic_session_cookie_12345"

class AdapterSessions(unittest.IsolatedAsyncioTestCase):
    async def run_login(self, adapter, handler, user="alice", base=BASE):
        async def factory(*args, **kwargs):
            return await self.client(handler, args, kwargs)
        with patch.object(bs, "upstream_client", side_effect=factory):
            return await bs.establish_browser_session(adapter, base, user, "fixture-only-password")

    async def client(self, handler, args, kwargs):
        self.assertTrue(kwargs["credentials"])
        self.assertEqual(kwargs["limit"], 128 * 1024)
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)

    async def test_webmusic_real_contract_and_no_secret_repr(self):
        for name, uid in (("alice", 1), ("bob", 2)):
            requests = []
            def handler(req):
                requests.append(req)
                if req.url.path == "/api/login":
                    self.assertEqual(req.method, "POST")
                    self.assertNotIn("cookie", req.headers)
                    self.assertIn(name.encode(), req.content)
                    return httpx.Response(200, json={"user": {"name": name, "id": uid}},
                        headers=[("Set-Cookie", f"ypm_session={TOKEN}{uid}; Path=/; HttpOnly; SameSite=Lax"),
                                 ("Set-Cookie", "other=untrusted; Path=/")])
                self.assertEqual(req.url.path, "/api/me")
                self.assertEqual(req.headers["cookie"], f"ypm_session={TOKEN}{uid}")
                return httpx.Response(200, json={"user": {"name": name, "id": uid}})
            result = await self.run_login("webmusic", handler, user=name)
            self.assertEqual(result.account_id, str(uid))
            self.assertEqual(result.account_scope, "per-user")
            self.assertNotIn(TOKEN, repr(result))
            self.assertEqual(len(requests), 2)

    async def test_webmusic_rejects_wrong_account_and_missing_cookie(self):
        for cookie, me, login_id in ((None, "alice", 1),
                    (f"ypm_session={TOKEN}; Path=/", "bob", 1),
                    (f"ypm_session={TOKEN}; Path=/", "alice", 2),
                    (f"ypm_session={TOKEN}; Domain=fixture.invalid; Path=/", "alice", 1)):
            def handler(req):
                if req.url.path.endswith("login"):
                    return httpx.Response(200, json={"user": {"name":"alice","id":login_id}},
                                          headers={"set-cookie":cookie} if cookie else {})
                return httpx.Response(200, json={"user":{"name":me,"id":1}})
            with self.assertRaises(bs.BrowserSessionError):
                await self.run_login("webmusic", handler)

    async def test_webmusic_rejects_redirect_and_rate_limit_without_retry(self):
        for code in (302, 401, 429):
            calls = []
            def handler(req):
                calls.append(req.url.host)
                return httpx.Response(code, headers={"Location":"https://other.invalid/"})
            with self.assertRaises(bs.BrowserSessionError):
                await self.run_login("webmusic", handler)
            self.assertEqual(calls, ["fixture.invalid"])

    async def test_qbit_versions_and_actual_cookie_name(self):
        for status, cookie, text in ((200, "SID", "Ok."), (204, "QBT_SID_8080", "")):
            def handler(req):
                self.assertEqual(req.headers["origin"], BASE)
                self.assertEqual(req.headers["referer"], BASE + "/")
                if req.url.path == "/api/v2/app/version" and "cookie" not in req.headers:
                    return httpx.Response(403)
                if req.url.path.endswith("login"):
                    self.assertIn(b"username=alice", req.content)
                    return httpx.Response(status, text=text,
                                          headers={"Set-Cookie":f"{cookie}={TOKEN}; Path=/; HttpOnly"})
                self.assertEqual(req.url.path, "/api/v2/app/version")
                self.assertEqual(req.headers["cookie"], f"{cookie}={TOKEN}")
                return httpx.Response(200, text="v5.2.1")
            result = await self.run_login("qbittorrent", handler)
            self.assertEqual(result.cookie_name, cookie)
            self.assertEqual(result.account_scope, "shared-instance")
            self.assertFalse(result.account_id)

    async def test_qbit_invalid_session_and_legacy_login_failure(self):
        for code, text, cookie, check in ((200, "Fails.", "SID", "v5.0"), (204, "", "wrong", "v5.0"),
                (204, "", "SID", "<html>login</html>")):
            def handler(req):
                if req.url.path == "/api/v2/app/version" and "cookie" not in req.headers:
                    return httpx.Response(403)
                if req.url.path.endswith("login"):
                    return httpx.Response(code, text=text, headers={"set-cookie":f"{cookie}={TOKEN}; Path=/"})
                return httpx.Response(200, text=check)
            with self.assertRaises(bs.BrowserSessionError):
                await self.run_login("qbittorrent", handler)

    async def test_new_session_is_retired_when_identity_check_fails(self):
        for adapter, cookie, login_path, check_path, logout_path in (
            ("webmusic", "ypm_session", "/api/login", "/api/me", "/api/logout"),
            ("qbittorrent", "SID", "/api/v2/auth/login", "/api/v2/app/version", "/api/v2/auth/logout"),
        ):
            for failure in ("wrong", "transport", "logout_transport"):
                with self.subTest(adapter=adapter, failure=failure):
                    calls = []
                    def handler(req):
                        calls.append(req.url.path)
                        if adapter == "qbittorrent" and req.url.path == check_path and "cookie" not in req.headers:
                            return httpx.Response(403)
                        if req.url.path == login_path:
                            return httpx.Response(200 if adapter == "webmusic" else 204,
                                json={"user":{"name":"alice","id":1}} if adapter == "webmusic" else None,
                                headers=[("Set-Cookie",f"{cookie}={TOKEN}; Path=/"),
                                         ("Set-Cookie","unrelated=never_forward; Path=/")])
                        self.assertEqual(req.headers["cookie"], f"{cookie}={TOKEN}")
                        if req.url.path == check_path:
                            if failure == "transport":
                                raise httpx.ReadTimeout("fixture only")
                            return httpx.Response(200, json={"user":{"name":"bob","id":2}},
                                headers={"Set-Cookie":"unrelated=also_never_forward; Path=/"})
                        self.assertEqual(req.url.path, logout_path)
                        self.assertEqual(req.method, "POST")
                        if failure == "logout_transport":
                            raise httpx.ReadTimeout("fixture only")
                        return httpx.Response(204)
                    with self.assertRaisesRegex(bs.BrowserSessionError, "^(session_unverified|upstream_unavailable)$"):
                        await self.run_login(adapter, handler)
                    self.assertEqual(calls, ([check_path] if adapter == "qbittorrent" else []) +
                                     [login_path, check_path, logout_path])

    async def test_qbit_bypass_refuses_to_send_password(self):
        for cookie in (None, f"SID={TOKEN}; Path=/; HttpOnly"):
            calls = []
            def handler(req):
                calls.append(req.url.path)
                self.assertNotIn(b"fixture-only-password", req.content)
                if req.url.path == "/api/v2/app/version":
                    self.assertNotIn("cookie", req.headers)
                    return httpx.Response(200, text="v5.3.0",
                                          headers={"Set-Cookie":cookie} if cookie else {})
                self.assertEqual(req.url.path, "/api/v2/auth/logout")
                self.assertEqual(req.headers["cookie"], f"SID={TOKEN}")
                return httpx.Response(204)
            with self.assertRaisesRegex(bs.BrowserSessionError, "^upstream_auth_bypassed$"):
                await self.run_login("qbittorrent", handler)
            self.assertEqual(calls, ["/api/v2/app/version"] + (["/api/v2/auth/logout"] if cookie else []))

    async def test_unsupported_adapter_and_subpath_never_dial(self):
        with patch.object(bs, "upstream_client") as dial:
            for adapter, base in (("generic-http", BASE), ("webmusic", BASE + "/music")):
                with self.assertRaises(bs.BrowserSessionError):
                    await bs.establish_browser_session(adapter, base, "alice", "fixture-password")
            dial.assert_not_called()

    async def test_production_transport_denial_is_safe(self):
        with patch.object(bs, "upstream_client", side_effect=ValueError("secret-containing internal error")):
            with self.assertRaisesRegex(bs.BrowserSessionError, "^upstream_unavailable$"):
                await bs.establish_browser_session("webmusic", BASE, "alice", "fixture-password")

    async def test_qbit_logout_confirmation_checks_original_sid_and_never_basic(self):
        session=bs.BrowserSession("qbittorrent","QBT_SID_8443",TOKEN,"","shared-instance")
        for stale,expected in ((403,True),(401,True),(200,False),(503,False),("timeout",False)):
            with self.subTest(stale=stale):
                calls=[]
                def handler(req):
                    calls.append((req.method,req.url.path))
                    self.assertEqual(req.headers["cookie"],f"{session.cookie_name}={TOKEN}")
                    self.assertEqual(req.headers["origin"],BASE)
                    self.assertEqual(req.headers["referer"],BASE+"/")
                    self.assertNotIn("authorization",req.headers)
                    if req.url.path.endswith("logout"):
                        return httpx.Response(200,headers={"set-cookie":f"{session.cookie_name}=unrelated-new-token; Path=/"})
                    if stale=="timeout":raise httpx.ReadTimeout("fixture")
                    return httpx.Response(stale)
                async def client(*args,**kwargs):
                    return httpx.AsyncClient(transport=httpx.MockTransport(handler),follow_redirects=False)
                with patch.object(bs,"upstream_client",side_effect=client):
                    self.assertEqual(await bs.revoke_browser_session(BASE,session),expected)
                self.assertEqual(calls,[("POST","/api/v2/auth/logout"),("GET","/api/v2/app/version")])

    async def test_qbit_logout_failed_post_does_not_retry_or_confirm(self):
        calls=[]
        session=bs.BrowserSession("qbittorrent","SID",TOKEN,"","shared-instance")
        async def client(*args,**kw):
            def handler(req):calls.append(req.url.path);return httpx.Response(503)
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(bs,"upstream_client",side_effect=client):
            self.assertFalse(await bs.revoke_browser_session(BASE,session))
        self.assertEqual(calls,["/api/v2/auth/logout"])
