"""Real private ASGI routes, SQLite and a slow native HTTP peer (no external network)."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from app import auth, config
from app.integrations import browser_binding, browser_session as sessions, store
from app.integrations.bridge_http import COOKIE, create_private_bridge_router

PANEL = "https://panel.example.test"
APP = "https://music.example.test"
SECRET = "synthetic-gateway-secret-1234567890"
TOKEN = "fixture-only-native-cookie-123456"
UPSTREAM = "http://192.168.120.6"


class SlowNativeLogin(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.paths = []
        self.delays = {}
        self.peer_tasks = set()
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=tmp/"auth.db", SESSION_SECRET="s"*40,
            SERVICE_ENCRYPTION_KEY="e"*40, OIDC_ISSUER_URL="https://idp.example.test", PANEL_PUBLIC_ORIGIN=PANEL,
            UPSTREAM_ALLOW_HTTP_CREDENTIALS=True, UPSTREAM_ALLOWED_CIDRS=["192.168.120.6/32"]))
        auth.initialize_store()
        store.initialize_store()
        claims = {"iss": config.OIDC_ISSUER_URL, "sub": "subject-a", "preferred_username": "alice"}
        self.user = auth.build_user(claims)
        self.token = auth.create_session(self.user, "synthetic-idtoken",
                          verified_bridge_identity=auth.bridge_identity_from_verified_claims(claims))
        svc = store.create_service({"name": "test", "adapter_id": "webmusic", "base_url": UPSTREAM,
                    "public_url": APP, "visibility": "members"}, "admin")
        self.service = {"service_id": svc["id"], "service_revision": svc["revision"]}
        # Redirect the physical dial to a local HTTP fixture. All request
        # budgets, pinning, identity checks and private routes remain real.
        server = await asyncio.start_server(self.peer, "127.0.0.1", 0)
        self.addAsyncCleanup(self.stop_peer, server)
        port = server.sockets[0].getsockname()[1]
        class LocalPeer(httpx.AsyncHTTPTransport):
            async def handle_async_request(self, request):
                if str(request.url).split("/")[2] != "192.168.120.6":
                    raise AssertionError("unexpected fixture address")
                request.url = request.url.copy_with(host="127.0.0.1", port=port)
                return await super().handle_async_request(request)
        self.enterContext(patch.object(httpx, "AsyncHTTPTransport", LocalPeer))
        app = FastAPI()
        app.include_router(create_private_bridge_router(secret=SECRET, trusted_networks=["10.20.0.5/32"],
                                                         enabled_services={svc["id"]:svc["revision"]}))
        self.client = httpx.AsyncClient(base_url=PANEL, transport=httpx.ASGITransport(app, client=("10.20.0.5",2345)))
        self.addAsyncCleanup(self.client.aclose)

    async def stop_peer(self, server):
        server.close()
        await server.wait_closed()
        tasks = tuple(self.peer_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def peer(self, reader, writer):
        task = asyncio.current_task()
        self.peer_tasks.add(task)
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("ascii").split("\r\n")
            method, path, _ = head[0].split()
            headers = httpx.Headers(line.split(":",1) for line in head[1:] if line)
            body = await reader.readexactly(int(headers.get("content-length", 0)))
            # Record only path/method and whether the credential policy matched.
            valid = ((method == "POST" and "cookie" not in headers and json.loads(body) ==
                      {"name": "native-alice", "password": "fixture-only"}) if path == "/api/login" else
                     (method == ("GET" if path == "/api/me" else "POST") and not body and
                      headers.get("cookie", "").strip() == f"ypm_session={TOKEN}"))
            self.paths.append((path,valid))
            await asyncio.sleep(self.delays.get(path, 0))
            payload = b'{"user":{"id":10,"name":"native-alice"}}'
            cookie = f"Set-Cookie: ypm_session={TOKEN}; Path=/; HttpOnly\r\n" if path == "/api/login" else ""
            writer.write((f"HTTP/1.1 200 OK\r\n{cookie}Content-Length: {len(payload)}\r\n"
                          "Content-Type: application/json\r\nConnection: close\r\n\r\n").encode() + payload)
            await writer.drain()
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            self.peer_tasks.discard(task)

    def headers(self, host=PANEL):
        return {"x-nasp-gateway-secret": SECRET, "x-nasp-gateway-idp-cookie": "synthetic-idp-cookie-123456",
                "x-nasp-gateway-user": "alice", "x-nasp-gateway-origin":host, "Origin":PANEL,
                "X-NAS-User-ID": self.user["id"], "Cookie": f"{auth.SESSION_COOKIE}={self.token}"}

    async def bind(self):
        return await self.client.post("/api/browser-bridge/bind", headers=self.headers(), json={
            **self.service, "binding_revision":None,"username":"native-alice","password":"fixture-only"})

    async def test_slow_password_beyond_old_read_and_pinned_deadlines(self):
        self.delays["/api/login"] = 12.2  # N150 observed 8.892 s and 12.061 s.
        result = await self.bind()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["verification_logout_confirmed"])
        self.assertEqual(self.paths, [(path,True) for path in ("/api/login","/api/me","/api/logout")])
        self.assertNotIn(TOKEN,result.text)

    async def test_shared_deadline_during_me_retires_once_and_ticket_stays_spent(self):
        self.assertEqual((await self.bind()).status_code,200)
        self.paths.clear()
        start = await self.client.post("/api/browser-bridge/start", headers=self.headers(), json=self.service)
        self.assertEqual(start.status_code,200,start.text)
        url = APP + "/.nas-panel-bridge/redeem"
        form = {"ticket":start.json()["ticket"]}
        # Both protocol stages separately fit; together they exceed the single
        # wall-clock budget. Also hang logout so even best-effort cleanup is bounded.
        # Give the real loopback TCP/HTTP fixture scheduling headroom on a
        # loaded runner, while both separate delays remain below the shared budget.
        self.delays = {"/api/login":1.0, "/api/me":1.5, "/api/logout":4}
        clock = asyncio.get_running_loop().time
        with patch.object(sessions,"_WEBMUSIC_AUTH_BUDGET",2.0), patch.object(sessions,"_WEBMUSIC_CLEANUP_BUDGET",.75):
            began=clock()
            result=await self.client.post(url,headers=self.headers(APP),data=form)
            self.assertLess(clock()-began,4.5)
        self.assertEqual(result.status_code,403,result.text)
        self.assertEqual(result.json(),{"error":"upstream_unavailable"})
        self.assertNotIn("set-cookie",result.headers)
        self.assertEqual((await self.client.post(url,headers=self.headers(APP),data=form)).status_code,403)
        self.assertEqual(self.paths,[(p,True) for p in ("/api/login","/api/me","/api/logout")])

    async def test_verified_binding_reports_unconfirmed_cleanup_without_relogin(self):
        self.delays["/api/logout"] = 4
        with patch.object(sessions, "_WEBMUSIC_CLEANUP_BUDGET", .75):
            result = await self.bind()
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(result.json()["bound"])
        self.assertFalse(result.json()["verification_logout_confirmed"])
        self.assertEqual(self.paths,[(p,True) for p in ("/api/login","/api/me","/api/logout")])

    async def test_unknown_login_receipt_has_no_identity_cleanup_or_binding(self):
        self.delays["/api/login"] = 4
        with patch.object(sessions, "_WEBMUSIC_AUTH_BUDGET", 1.5):
            result = await self.bind()
        self.assertEqual(result.status_code,403,result.text)
        self.assertEqual(result.json(),{"error":"upstream_unavailable"})
        self.assertIsNone(browser_binding.binding_revision(self.service["service_id"], self.user,
                          expected_service_revision=self.service["service_revision"]))
        self.assertEqual(self.paths,[("/api/login",True)])
        self.assertNotIn("set-cookie",result.headers)
