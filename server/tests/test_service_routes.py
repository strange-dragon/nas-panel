"""Service control-plane API contracts using real auth/ACL, with mock detection."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import auth, config, main, service_routes


class ServiceRouteContracts(unittest.IsolatedAsyncioTestCase):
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
        self.config = {"name": "Family music", "base_url": "https://music.private.test",
                       "public_url": "https://music.test", "adapter_id": "webmusic", "visibility": "groups",
                       "allowed_groups": ["family"], "settings": {"ui": {"quality": "standard"}}}

    async def create(self, **extra):
        r = await self.client.post("/api/services", headers=self.headers[0], json={**self.config, **extra})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["service"]

    async def test_registry_lifecycle_and_group_projection(self):
        service = await self.create()
        url = "/api/services/" + service["id"]
        r = await self.client.get(url, headers=self.headers[1])
        self.assertEqual(r.status_code, 200)
        member = r.json()["service"]
        self.assertEqual(member["url"], self.config["public_url"])
        self.assertTrue({"base_url", "settings", "created_by", "allowed_groups"}.isdisjoint(member))
        admin = (await self.client.get(url, headers=self.headers[0])).json()["service"]
        self.assertEqual(admin["base_url"], self.config["base_url"])
        self.assertEqual(admin["settings"], self.config["settings"])
        self.assertEqual((await self.client.get(url, headers=self.headers[2])).json(), {"error": "service_not_found"})
        self.assertEqual((await self.client.get("/api/services", headers=self.headers[2])).json(), {"services": []})
        r = await self.client.patch(url, headers=self.headers[0], json={"name":"Updated", "revision": service["revision"]})
        self.assertEqual(r.status_code, 200, r.text)
        r = await self.client.patch(url, headers=self.headers[0], json={"name":"Stale", "revision": service["revision"]})
        self.assertEqual((r.status_code, r.json()["error"]), (409, "service_changed"))
        r = await self.client.get("/api/services", headers=self.headers[1])
        self.assertEqual([row["name"] for row in r.json()["services"]], ["Updated"])
        self.assertEqual((await self.client.delete(url, headers=self.headers[1])).status_code, 403)
        self.assertEqual((await self.client.delete(url, headers=self.headers[0])).json(), {"ok": True})
        self.assertEqual((await self.client.get(url, headers=self.headers[1])).status_code, 404)

    async def test_create_checks_role_then_schema_without_echoing_values(self):
        for index, status in ((1, 403), (0, 400)):
            r = await self.client.post("/api/services", headers=self.headers[index], content=b'{broken')
            self.assertEqual(r.status_code, status)
        for update in ({"name": {"unexpected": "not-for-error-output"}}, {"adapter_id": []},
                       {"visibility": "public"}, {"allowed_groups": ["a"] * 65},
                       {"settings": []}, {"credentials": {"token": "not-for-error-output"}}):
            r = await self.client.post("/api/services", headers=self.headers[0], json={**self.config, **update})
            self.assertEqual(r.status_code, 400, r.text)
            self.assertEqual(r.json()["error"], "invalid_service")
            self.assertNotIn("not-for-error-output", r.text)
        self.assertEqual((await self.client.get("/api/services", headers=self.headers[0])).json(), {"services": []})

    async def test_create_defaults_and_patch_explicit_clear_do_not_coerce(self):
        r = await self.client.post("/api/services", headers=self.headers[0],
                                   json={"name": "Default", "base_url": "https://app.test"})
        self.assertEqual(r.status_code, 201, r.text)
        row = r.json()["service"]
        self.assertEqual((row["adapter_id"], row["visibility"], row["public_url"]), ("generic-http", "admin", None))
        service = await self.create(visibility="admin")
        url = "/api/services/" + service["id"]
        for update in ({"revision": True}, {"revision": "1"}, {"name": None},
                       {"confirm_credentials_reset": "true"}, {"public_url": 0}):
            r = await self.client.patch(url, headers=self.headers[0], json=update)
            self.assertEqual((r.status_code, r.json()["error"]), (400, "invalid_service"))
        r = await self.client.patch(url, headers=self.headers[0], json={"public_url": None, "settings": None})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["service"]["public_url"])
        self.assertEqual(r.json()["service"]["settings"], {})

    async def test_discovery_access_and_contract_do_not_start_rejected_requests(self):
        url = "/api/services/discover"
        probe = AsyncMock(return_value={"adapter_id": "webmusic", "reachable": True})
        with patch.object(service_routes.service_detector, "probe_service", probe):
            rejected = [
                (self.headers[1], {"url": "https://music.test"}, 403, "admin_required"),
                (self.headers[0], {"url": 123}, 400, "url_required"),
                (self.headers[0], {"url": "https://music.test", "adapter_id": ["webmusic"]}, 400, "unsafe_or_invalid_service_url"),
            ]
            for headers, body, status, error in rejected:
                r = await self.client.post(url, headers=headers, json=body)
                self.assertEqual((r.status_code, r.json()["error"]), (status, error))
            probe.assert_not_awaited()
            body = {"url": "https://music.test", "adapter_id": "webmusic"}
            r = await self.client.post(url, headers=self.headers[0], json=body)
            self.assertEqual(r.json(), {"adapter_id":"webmusic", "reachable": True})
            probe.assert_awaited_once_with(body["url"], body["adapter_id"])

    async def test_limits_for_streamed_discovery_and_service_registration(self):
        async def chunks():
            for _ in range(5):
                yield b" " * 1024
        with patch.object(service_routes.service_detector, "probe_service", new_callable=AsyncMock) as probe:
            r = await self.client.post("/api/services/discover", headers=self.headers[0], content=chunks())
            self.assertNotIn("content-length", r.request.headers)
            self.assertEqual((r.status_code, r.json()["error"]), (413, "request_body_too_large"))
            probe.assert_not_awaited()
        r = await self.client.post("/api/services", headers=self.headers[0], content=b" " * (64 * 1024 + 1))
        self.assertEqual((r.status_code, r.json()["error"]), (413, "request_body_too_large"))

    async def test_docker_inventory_is_admin_only(self):
        url = "/api/services/discover/docker/inventory"
        payload = {"state": "ready", "containers": [], "truncated": False}
        with patch.object(service_routes, "read_docker_inventory", return_value=payload) as source:
            self.assertEqual((await self.client.get(url, headers=self.headers[1])).status_code, 403)
            source.assert_not_called()
            stale = await self.client.get(url, headers={**self.headers[0], "X-NAS-User-ID": self.users[1]["id"]})
            self.assertEqual((stale.status_code, stale.json()), (409, {"error": "inventory_user_mismatch"}))
            unbound = {key: value for key, value in self.headers[0].items() if key != "X-NAS-User-ID"}
            self.assertEqual((await self.client.get(url, headers=unbound)).status_code, 409)
            source.assert_not_called()
            response = await self.client.get(url, headers=self.headers[0])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), payload)
            self.assertEqual(response.headers["cache-control"], "no-store")
            source.assert_called_once_with()

    async def test_docker_discovery_still_routes_to_the_static_admin_endpoint(self):
        with patch.object(service_routes, "dockc_discover_web_services", return_value={"available": True, "services": []}) as source:
            url = "/api/services/discover/docker"
            self.assertEqual((await self.client.get(url, headers=self.headers[1])).status_code, 403)
            source.assert_not_called()
            self.assertEqual((await self.client.get(url, headers=self.headers[0])).json(),
                             {"available": True, "services": []})
            source.assert_called_once()
