"""Actual service-route boundaries with local sessions and mock adapter work."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import auth, config, main, service_runtime_routes as routes
from app.integrations import store


class ServiceRuntimeRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root / "auth.db",
                                         SESSION_SECRET="x" * 40, PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        await main.startup()
        self.users = [
            {"id": "a" * 64, "role": "admin", "groups": []},
            {"id": "b" * 64, "role": "member", "groups": ["family"]},
            {"id": "c" * 64, "role": "member", "groups": ["other"]},
        ]
        self.headers = [{
            "origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": user["id"],
            "cookie": f"{auth.SESSION_COOKIE}={auth.create_session(user, '')}",
        } for user in self.users]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test")
        self.addAsyncCleanup(self.client.aclose)
        self.service = store.create_service({"adapter_id": "jellyfin", "name": "Test",
            "base_url": "https://media.internal.test", "public_url": "https://media.panel.test",
            "visibility": "groups", "allowed_groups": ["family"]}, self.users[0]["id"])
        self.url = "/api/services/" + self.service["id"]

    async def test_summary_and_overview_keep_acl_with_stable_envelopes(self):
        data = {"adapter": "jellyfin", "state": "healthy", "recent": []}
        with patch.object(routes.integration_runtime, "collect_service_data", new_callable=AsyncMock,
                          return_value=data) as collect:
            r = await self.client.get(self.url + "/data", headers=self.headers[2])
            self.assertEqual(r.status_code, 404)
            collect.assert_not_awaited()
            r = await self.client.get(self.url + "/data?refresh=1", headers=self.headers[1])
            self.assertEqual(r.json(), {"data": data})
            collect.assert_awaited_once_with(self.service, self.users[1], refresh=True)
        r = await self.client.get(self.url + "/overview", headers=self.headers[1])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("media-grid", r.json()["widgets"])
        self.assertNotIn("base_url", r.json()["service"])
        self.assertEqual((await self.client.get(self.url + "/overview", headers=self.headers[2])).status_code, 404)

    async def test_bad_collection_result_is_not_presented_as_data(self):
        for result in (None, [], {"state": False}):
            with patch.object(routes.integration_runtime, "collect_service_data", new_callable=AsyncMock, return_value=result):
                r = await self.client.get(self.url + "/data", headers=self.headers[1])
                self.assertEqual((r.status_code, r.json()["error"]), (502, "invalid_service_data_response"))

    async def test_health_only_updates_with_valid_probe_and_authorized_role(self):
        with patch.object(routes.service_detector, "probe_service", new_callable=AsyncMock) as probe:
            r = await self.client.post(self.url + "/test", headers=self.headers[1])
            self.assertEqual(r.status_code, 403)
            probe.assert_not_awaited()
            probe.return_value = {"reachable": True, "health_state": None}
            r = await self.client.post(self.url + "/test", headers=self.headers[0])
            self.assertEqual((r.status_code, r.json()["error"]), (502, "invalid_service_health_response"))
            self.assertEqual(store.get_service(self.service["id"])["health"]["state"], "unknown")
            probe.return_value = {"reachable": True, "health_state": "healthy", "status_code": 200}
            r = await self.client.post(self.url + "/test", headers=self.headers[0])
            self.assertEqual(r.json(), {"ok": True, "result": probe.return_value})
            self.assertEqual(store.get_service(self.service["id"])["health"]["state"], "healthy")

    async def test_image_has_no_cache_and_only_supported_media_type(self):
        with patch.object(routes.integration_runtime, "jellyfin_artwork", new_callable=AsyncMock) as artwork:
            url = self.url + "/media/item"
            self.assertEqual((await self.client.get(url, headers=self.headers[2])).status_code, 404)
            artwork.assert_not_awaited()
            artwork.return_value = (b"fixture", "application/octet-stream")
            self.assertEqual((await self.client.get(url, headers=self.headers[1])).status_code, 404)
            artwork.return_value = (b"image-fixture", "image/png")
            r = await self.client.get(url, headers=self.headers[1])
            self.assertEqual((r.status_code, r.content), (200, b"image-fixture"))
            self.assertEqual(r.headers["content-type"], "image/png")
            self.assertEqual(r.headers["cache-control"], "no-store")
            self.assertEqual(r.headers["x-content-type-options"], "nosniff")
