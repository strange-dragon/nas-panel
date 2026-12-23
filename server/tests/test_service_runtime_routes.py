"""Actual service-route boundaries with local sessions and mock adapter work."""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import auth, config, main, service_runtime_routes as routes
from app.integrations import store


class ServiceRuntimeRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root / "auth.db",
                                         SESSION_SECRET="x" * 40, SERVICE_ENCRYPTION_KEY="y" * 40,
                                         PANEL_PUBLIC_ORIGIN="https://panel.test"))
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

    async def test_game_catalogue_pages_search_filter_and_acl(self):
        from app.integrations import esde
        library = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(config, "ESDE_ROOT", str(library)))
        for system, count in (("arcade", 150), ("nes", 4)):
            path = library / "gamelists" / system / "gamelist.xml"
            path.parent.mkdir(parents=True)
            path.write_text("<gameList>" + "".join(
                f"<game><name>Game {i:03}</name><path>./private-ROM-{i}.zip</path></game>"
                for i in range(count)) + "</gameList>", encoding="utf-8")
        service = store.create_service({"adapter_id": "es-de", "name": "Library", "base_url": "",
            "visibility": "groups", "allowed_groups": ["family"]}, self.users[0]["id"])
        url = f"/api/services/{service['id']}/games"
        async def read(**params):
            response = await self.client.get(url, params=params, headers=self.headers[1])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertNotIn("private-ROM", response.text)
            return response.json()
        with patch.object(esde, "catalogue_page", side_effect=AssertionError("unauthorized scan")):
            self.assertEqual((await self.client.get(url, headers=self.headers[2])).status_code, 404)
            self.assertEqual((await self.client.get(self.url + "/games", headers=self.headers[0])).status_code, 404)
        self.assertEqual((await self.client.get(url, params={"q": "x"*201}, headers=self.headers[1])).status_code, 422)
        self.assertEqual((await self.client.get(url, params={"page": "0"}, headers=self.headers[1])).status_code, 422)
        initial = await read()
        self.assertEqual((initial["matched"], initial["pages"], initial["systems"]), (154, 7, ["arcade", "nes"]))
        ids = []
        for page in range(1, 8):
            result = await read(page=page)
            self.assertEqual(result["page"], page)
            self.assertLessEqual(len(result["games"]), 24)
            ids.extend(row["id"] for row in result["games"])
        self.assertEqual(len(set(ids)), 154)
        found = await read(q=" gAMe 149 ", system="Arcade")
        self.assertEqual([g["title"] for g in found["games"]], ["Game 149"])
        self.assertEqual((await read(q="Game 149", system="nes"))["matched"], 0)
        self.assertEqual((await read(system="nes", page=99))["page"], 1)
        self.assertEqual(len(esde.read_library({}, service["id"])["games"]), 100)
        # Do not release even a successful local page when the instance changed during I/O.
        def changed(*args):
            store.delete_service(service["id"], self.users[0]["id"])
            return initial
        with patch.object(esde, "catalogue_page", side_effect=changed):
            denied = await self.client.get(url, headers=self.headers[1])
            self.assertEqual(denied.status_code, 404)
            self.assertNotIn("Game 149", denied.text)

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
            probe.return_value = {"reachable": True, "health_state": "healthy", "status_code": 200,
                                  "url": "https://internal-fixture.test", "title": "private-fixture-title",
                                  "checked_paths": [{"path": "/fixture-path"}]}
            r = await self.client.post(self.url + "/test", headers=self.headers[0])
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["result"], {"reachable": True, "health_state": "healthy", "status_code": 200})
            self.assertTrue(r.json()["ok"])
            self.assertNotIn("fixture", r.text)
            self.assertEqual(store.get_service(self.service["id"])["health"]["state"], "healthy")

    async def test_manual_health_reports_latest_attempt_and_preserves_same_revision_success(self):
        now = int(time.time())
        path = self.url + "/test"
        with patch.object(routes.service_detector, "probe_service", new_callable=AsyncMock) as probe:
            first = await self.client.get(self.url, headers=self.headers[1])
            self.assertIsNone(first.json()["service"]["health"]["last_success_at"])
            self.assertEqual((await self.client.get(self.url, headers=self.headers[2])).status_code, 404)
            probe.assert_not_awaited()
            for at, state, status, success_at in [
                (now, "auth_required", 401, None),
                (now + 1, "healthy", 200, now + 1),
                (now + 2, "unhealthy", 503, now + 1),
                (now + 3, "redirect", 302, now + 1),
                (now + 4, "healthy", 200, now + 4),
            ]:
                with self.subTest(state=state), patch.object(store.time, "time", return_value=at):
                    probe.return_value = {"reachable": True, "health_state": state, "status_code": status,
                                          "error": "fixture-unfiltered-error"}
                    r = await self.client.post(path, headers=self.headers[0])
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["ok"], state == "healthy")
                    self.assertNotIn("fixture", r.text)
                    health = r.json()["health"]
                    self.assertEqual((health["checked_at"], health["last_success_at"]), (at, success_at))
                    registered = await self.client.get(self.url, headers=self.headers[1])
                    self.assertEqual(registered.json()["service"]["health"], health)
            self.assertEqual(probe.await_count, 5)
            for call in probe.await_args_list:
                self.assertEqual(call.kwargs, {"verify_selected": True})
                self.assertEqual(len(call.args), 2)  # No saved credential argument.

    async def test_health_is_not_reused_after_revision_changes_or_a_stale_completion(self):
        uid, sid = self.users[0]["id"], self.service["id"]
        path = self.url + "/test"
        success = {"reachable": True, "health_state": "healthy", "status_code": 200}
        with patch.object(routes.service_detector, "probe_service", new_callable=AsyncMock, return_value=success) as probe:
            self.assertIsInstance((await self.client.post(path, headers=self.headers[0])).json()["health"]["last_success_at"], int)
            updated = store.update_service(sid, {"settings": {"fixture": True}}, uid)
            self.assertIsNone(updated["health"]["last_success_at"])
            self.assertIsNone(updated["health"]["checked_at"])
            self.assertEqual(updated["health"]["state"], "unknown")
            self.assertEqual((await self.client.post(path, headers=self.headers[0])).status_code, 200)
            before = store.get_service(sid)["health"]
            store.save_credentials(sid, uid, {"token": "synthetic-test-secret"}, uid)
            # Config-only reachability never uses personal credentials.
            self.assertEqual(store.get_service(sid)["health"], before)

            async def finish_after_edit(*args, **kwargs):
                store.update_service(sid, {"visibility": "admin"}, uid)
                return success

            probe.side_effect = finish_after_edit
            r = await self.client.post(path, headers=self.headers[0])
            self.assertEqual((r.status_code, r.json()["error"]), (409, "service_changed"))
            self.assertIsNone(store.get_service(sid)["health"]["last_success_at"])
            self.assertEqual((await self.client.get(self.url, headers=self.headers[1])).status_code, 404)

    async def test_legacy_health_migration_starts_unknown_and_keeps_service_configuration(self):
        sid = self.service["id"]
        with store._connect() as db:
            db.execute("ALTER TABLE services DROP COLUMN health_last_success_at")
            db.execute("""UPDATE services SET health_state='unhealthy', health_checked_at=777, health_status_code=503,
                         health_error='fixture-legacy-private-error' WHERE id=?""", (sid,))
        store.initialize_store()
        store.initialize_store()  # Idempotent with the new column already present.
        after = store.get_service(sid)
        self.assertEqual(after["base_url"], self.service["base_url"])
        self.assertEqual(after["revision"], self.service["revision"])
        self.assertEqual(after["health"], {"state": "unknown", "status_code": None, "error": None,
                                           "checked_at": None, "last_success_at": None})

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
