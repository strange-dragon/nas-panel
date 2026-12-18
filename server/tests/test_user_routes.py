"""Contract tests through FastAPI middleware and real isolated per-user storage."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from app import auth, config, main, profile


class UserRouteContracts(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root / "auth.db", DATA_DIR=root / "data",
                          SESSION_SECRET="x" * 40, PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.enterContext(patch.object(profile, "BASE", root / "profiles"))
        await main.startup()
        self.users = [{"id": digit * 64, "role": "member", "groups": []} for digit in ("1", "2")]
        self.headers = [{"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": user["id"],
                         "cookie": f"{auth.SESSION_COOKIE}={auth.create_session(user, '')}"}
                        for user in self.users]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test")
        self.addAsyncCleanup(self.client.aclose)

    async def test_layout_preserves_empty_entries_and_extension_fields_without_cross_user_reads(self):
        body = {"groups": [{"id": "card", "extension": {"flags": [True, None]}}],
                "services": [], "rev": 7, "experiment": "retained"}
        self.assertEqual((await self.client.put("/api/layout", headers=self.headers[0], json=body)).json(),
                         {"ok": True, "groups": 1, "services": 0})
        self.assertEqual((await self.client.get("/api/layout", headers=self.headers[0])).json(), body)
        self.assertEqual((await self.client.get("/api/layout", headers=self.headers[1])).json(),
                         {"groups": None, "services": None})
        empty = {"groups": [], "services": []}
        self.assertEqual((await self.client.put("/api/layout", headers=self.headers[0], json=empty)).status_code, 200)
        self.assertEqual((await self.client.get("/api/layout", headers=self.headers[0])).json(), empty)

    async def test_layout_rejects_wrong_shapes_without_overwriting(self):
        empty = {"groups": [], "services": []}
        self.assertEqual((await self.client.put("/api/layout", headers=self.headers[0], json=empty)).status_code, 200)
        for body in ([], {"groups": [None], "services": []}, {"groups": [], "services": [], "rev": True},
                     {"groups": [{}] * 257, "services": []}, {"groups": [], "services": [{}] * 513}):
            with self.subTest(body_type=type(body).__name__):
                r = await self.client.put("/api/layout", headers=self.headers[0], json=body)
                self.assertEqual(r.status_code, 400)
                self.assertEqual(r.json(), {"error": "groups/services required"})
        self.assertEqual((await self.client.get("/api/layout", headers=self.headers[0])).json(), empty)

    async def test_malformed_and_non_json_values_are_not_echoed(self):
        for body in (b'{"payload":"form-data"', b'{"groups":[1e999]}', b'{"groups":["\\uD800"]}',
                     b'{"groups":' + b'[' * 17 + b'0' + b']' * 17 + b'}'):
            response = await self.client.put("/api/layout", headers=self.headers[0], content=body)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {"error": "invalid_json"})

    async def test_limits_apply_to_declared_and_streamed_bytes(self):
        r = await self.client.put("/api/profile/birth", headers=self.headers[0], content=b" " * 4097)
        self.assertEqual(r.status_code, 413)
        async def chunks():
            for _ in range(5):
                yield b" " * 1024
        r = await self.client.put("/api/profile/birth", headers=self.headers[0], content=chunks())
        self.assertNotIn("content-length", r.request.headers)
        self.assertEqual(r.status_code, 413)
        self.assertEqual(r.json(), {"error": "request_body_too_large"})
        r = await self.client.put("/api/layout", headers=self.headers[0], content=b" " * (256 * 1024 + 1))
        self.assertEqual(r.status_code, 413)

    async def test_birth_read_binds_user_and_stale_form_is_rejected(self):
        url = "/api/profile/birth"
        body = {"date": "2000-02-29", "hour": 0, "gender": "女", "sihua": "feixing"}
        initial = await self.client.get(url, headers=self.headers[0])
        self.assertEqual(initial.headers["X-NAS-User-ID"], self.users[0]["id"])
        self.assertFalse(initial.json()["configured"])
        self.assertEqual((await self.client.put(url, headers=self.headers[0], json=body)).status_code, 200)
        self.assertEqual((await self.client.get(url, headers=self.headers[0])).json(), {**body, "configured": True})
        stale = {**self.headers[1], "X-NAS-User-ID": initial.headers["X-NAS-User-ID"]}
        r = await self.client.put(url, headers=stale, json=body)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json(), {"error": "profile_user_mismatch"})
        self.assertFalse((await self.client.get(url, headers=self.headers[1])).json()["configured"])

    async def test_profile_does_not_coerce_invalid_hours_or_dates(self):
        url = "/api/profile/birth"
        body = {"date": "2000-02-29", "hour": 0, "gender": "女", "sihua": "feixing"}
        for update in ({"hour": True}, {"hour": 1.4}, {"hour": "5"}, {"hour": 13},
                       {"date": "2001-02-29"}, {"sihua": "unknown"}, {"gender": []}):
            with self.subTest(update=update):
                r = await self.client.put(url, headers=self.headers[0], json={**body, **update})
                self.assertEqual(r.status_code, 400)
                self.assertEqual(r.json()["error"], "invalid_birth_profile")
        self.assertFalse((await self.client.get(url, headers=self.headers[0])).json()["configured"])
