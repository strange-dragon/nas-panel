"""Ordinary Panel session lifecycle against the live ASGI SSE route, offline."""
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import auth, config, main

WAIT = 3.0
ORIGIN = "https://panel.test"
USER = {"id": "a" * 64, "role": "member", "groups": ["family"]}
FIRST = b'event: services\ndata: [{"name": "Family library"}]\n\n'
RECONNECTED = b'event: services\ndata: [{"name": "Current services"}]\n\n'


class SseSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root / "auth.sqlite3", PANEL_PUBLIC_ORIGIN=ORIGIN,
                                         SESSION_SECRET="x" * 40, SESSION_TTL_SECONDS=60, SNAPSHOT_INTERVAL=0.01))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.now = 100_000
        self.enterContext(patch.object(auth, "time", SimpleNamespace(time=lambda: self.now)))
        await main.startup()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url=ORIGIN)
        self.addAsyncCleanup(self.client.aclose)

    @staticmethod
    def cookie(token):
        return f"{auth.SESSION_COOKIE}={token}"

    @asynccontextmanager
    async def stream(self, token):
        """Observe individual ASGI response messages; HTTPX buffers open SSE bodies."""
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()
        incoming.put_nowait({"type": "http.request", "body": b"", "more_body": False})
        # This harness models receive-side http.disconnect (ASGI 2.3);
        # ASGI 2.4+ signals closed connections through a failing send instead.
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1", "method": "GET", "scheme": "https",
            "path": "/api/stream", "raw_path": b"/api/stream", "query_string": b"", "root_path": "",
            "headers": [(b"host", b"panel.test"), (b"accept", b"text/event-stream"),
                        (b"cookie", self.cookie(token).encode("ascii"))],
            "server": ("panel.test", 443), "client": ("127.0.0.1", 12345),
        }
        task = asyncio.create_task(main.app(scope, incoming.get, outgoing.put))
        try:
            yield outgoing
        finally:
            incoming.put_nowait({"type": "http.disconnect"})
            await asyncio.wait_for(task, WAIT)

    async def read_start(self, outgoing, expected):
        start = await asyncio.wait_for(outgoing.get(), WAIT)
        self.assertEqual((start["type"], start["status"]), ("http.response.start", 200))
        headers = dict(start["headers"])
        self.assertTrue(headers[b"content-type"].startswith(b"text/event-stream"))
        self.assertEqual(headers[b"cache-control"], b"no-store")
        event = await asyncio.wait_for(outgoing.get(), WAIT)
        self.assertEqual((event["type"], event["body"], event["more_body"]), ("http.response.body", expected, True))

    async def read_end(self, outgoing):
        end = await asyncio.wait_for(outgoing.get(), WAIT)
        self.assertEqual((end["type"], end.get("body", b""), end.get("more_body", False)),
                         ("http.response.body", b"", False))

    def snapshots(self):
        second_started, finish_second = asyncio.Event(), asyncio.Event()
        names = iter(("Family library", "Refreshed family library"))

        async def collect(*, user):
            self.assertEqual(user, USER)
            name = next(names)
            if name == "Refreshed family library":
                second_started.set()
                await finish_second.wait()
            return {"services": [{"name": name}]}

        return collect, second_started, finish_second

    async def test_panel_sign_out_ends_stream_and_new_session_reconnects(self):
        token = auth.create_session(USER, "")
        collect, second_started, finish_second = self.snapshots()
        with patch.object(main, "snapshot", side_effect=collect) as snapshot:
            async with self.stream(token) as outgoing:
                await self.read_start(outgoing, FIRST)
                await asyncio.wait_for(second_started.wait(), WAIT)
                response = await self.client.post("/api/auth/logout",
                                                  headers={"origin": ORIGIN, "cookie": self.cookie(token)})
                self.assertEqual(response.json(), {"ok": True, "logout_url": None})
                self.assertIsNone(auth.session_user(token))
                finish_second.set()
                await self.read_end(outgoing)
            self.assertEqual(snapshot.await_count, 2)

        new_token = auth.create_session(USER, "")
        with patch.object(main, "snapshot", new_callable=AsyncMock,
                          return_value={"services": [{"name": "Current services"}]}) as snapshot:
            async with self.stream(new_token) as outgoing:
                await self.read_start(outgoing, RECONNECTED)
            self.assertGreaterEqual(snapshot.await_count, 1)
            self.assertTrue(all(call.kwargs == {"user": USER} for call in snapshot.await_args_list))

    async def test_local_session_expiry_ends_an_open_stream(self):
        token = auth.create_session(USER, "")
        collect, second_started, finish_second = self.snapshots()
        with patch.object(main, "snapshot", side_effect=collect) as snapshot:
            async with self.stream(token) as outgoing:
                await self.read_start(outgoing, FIRST)
                await asyncio.wait_for(second_started.wait(), WAIT)
                self.now += config.SESSION_TTL_SECONDS
                finish_second.set()
                await self.read_end(outgoing)
            self.assertEqual(snapshot.await_count, 2)
        self.assertIsNone(auth.session_user(token))
