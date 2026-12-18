"""Dashboard and realtime authorization regressions using isolated SQLite."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import auth, config, main
from app.integrations import store, runtime

HOST = {"system": {}, "monitor": {"cpu": [], "net": []}, "storage": {"pools": []},
        "updates": None, "weather": None, "ziwei": None}


class DashboardACLTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        tmp = self.stack.enter_context(TemporaryDirectory())
        self.stack.enter_context(patch.multiple(
            config, AUTH_DB_PATH=Path(tmp) / "auth.sqlite3",
            SESSION_SECRET="test-secret-for-session-at-least-32-bytes",
            SERVICE_ENCRYPTION_KEY="test-secret-for-service-at-least-32-bytes",
            PANEL_PUBLIC_ORIGIN="https://panel.example.com", SNAPSHOT_INTERVAL=0.01))
        self.stack.enter_context(patch.object(auth, "is_configured", return_value=True))
        self.stack.enter_context(patch("app.snapshot._host_snapshot", return_value=HOST.copy()))
        self.client = self.stack.enter_context(TestClient(main.app))
        self.admin = {"id": "a" * 64, "role": "admin", "groups": ["nas-admins"]}
        self.member = {"id": "b" * 64, "role": "member", "groups": ["family"]}
        self.other = {"id": "c" * 64, "role": "member", "groups": ["other"]}
        self.secret = store.create_service({"name": "Private", "base_url": "http://private.internal:8096",
                                           "adapter_id": "jellyfin"}, self.admin["id"])
        self.shared = store.create_service({"name": "Family downloads", "base_url": "http://private-qbit.internal:8080",
                                           "public_url": "https://downloads.example.com",
                                           "adapter_id": "qbittorrent", "visibility": "groups",
                                           "allowed_groups": ["family"]}, self.admin["id"])

    def login(self, user):
        token = auth.create_session(user, "id-token")
        self.client.cookies.set(auth.SESSION_COOKIE, token)
        return token

    def test_service_favorites_are_isolated_and_acl_checked(self):
        self.login(self.member)
        sid = self.shared["id"]
        url = f"/api/services/{sid}/favorite"
        headers = {"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": self.member["id"]}
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": True}).status_code, 200)
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": True}).status_code, 200)
        self.assertTrue(self.client.get("/api/services").json()["services"][0]["favorite"])
        self.assertTrue(self.client.get(f"/api/services/{sid}").json()["service"]["favorite"])
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": "true"}).status_code, 400)
        self.assertEqual(self.client.put(f"/api/services/{self.secret['id']}/favorite", headers=headers, json={"favorite": True}).status_code, 404)
        self.login(self.admin)
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": False}).status_code, 409)
        self.assertFalse(next(x for x in self.client.get("/api/services").json()["services"] if x["id"] == sid)["favorite"])
        self.login(self.other)
        self.assertEqual(self.client.put(url, headers={**headers, "X-NAS-User-ID": self.other["id"]}, json={"favorite": True}).status_code, 404)
        self.login(self.member)
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": False}).status_code, 200)
        self.assertFalse(self.client.get("/api/services").json()["services"][0]["favorite"])
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": True}).status_code, 200)
        store.update_service(sid, {"visibility": "admin"}, self.admin["id"])
        self.assertEqual(self.client.get("/api/services").json()["services"], [])
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": True}).status_code, 404)
        self.assertTrue(store.delete_service(sid, self.admin["id"]))
        with store._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM service_favorites").fetchone()[0], 0)

    def test_dashboard_never_uses_global_credentials_and_filters_registry(self):
        self.login(self.member)
        with patch.object(runtime, "collect_service_data", new_callable=AsyncMock) as collect:
            collect.return_value = {"state": "healthy", "recent": [
                {"name": "owned download", "progress": 50, "speed": 1, "size": "1 GB", "active": True}]}
            response = self.client.get("/api/panel")
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual([x["id"] for x in data["services"]], [self.shared["id"]])
            self.assertNotIn("private-qbit.internal", response.text)
            self.assertNotIn(self.secret["id"], response.text)
            self.assertEqual(data["transfers"]["clients"][0]["items"][0]["name"], "owned download")
            self.assertIsNone(data["media"])
            self.assertIsNone(data["music"])
            self.assertEqual(collect.await_args.args[1]["id"], self.member["id"])
            self.assertEqual(self.client.get(f"/api/services/{self.secret['id']}/data").status_code, 404)
            self.assertEqual(self.client.get("/api/media/jellyfin/legacy").status_code, 404)
            self.assertEqual(self.client.get("/api/media/music/legacy").status_code, 404)
            self.login(self.other)
            response = self.client.get("/api/panel")
            self.assertEqual(response.json()["services"], [])
            self.assertEqual(response.json()["transfers"]["clients"], [])
            self.assertEqual(collect.await_count, 1)

    def test_acl_change_during_collection_discarded(self):
        self.login(self.member)
        async def revoke(service, user, **kwargs):
            store.update_service(service["id"], {"visibility": "admin"}, self.admin["id"])
            return {"state": "healthy", "recent": [{"name": "private", "active": True}]}
        with patch.object(runtime, "collect_service_data", side_effect=revoke):
            data = self.client.get("/api/panel").json()
            self.assertEqual(data["services"], [])
            self.assertEqual(data["transfers"]["clients"], [])

    def test_acl_change_while_collecting_later_service_discards_earlier_result(self):
        self.login(self.member)
        later = store.create_service({"name": "Z downloads", "base_url": "http://later.internal:8080",
                                      "public_url": "https://later.example.com", "adapter_id": "qbittorrent",
                                      "visibility": "members"}, self.admin["id"])
        async def collect(service, user, **kwargs):
            if service["id"] == later["id"]:
                store.update_service(self.shared["id"], {"visibility": "admin"}, self.admin["id"])
            return {"state": "healthy", "recent": [{"name": service["name"], "active": True}]}
        with patch.object(runtime, "collect_service_data", side_effect=collect):
            response = self.client.get("/api/panel")
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual([row["id"] for row in data["services"]], [later["id"]])
            self.assertEqual([row["id"] for row in data["transfers"]["clients"]], [later["id"]])

    def test_runtime_stale_cache_and_inflight_data_are_rejected(self):
        import asyncio
        self.login(self.member)
        sid = self.shared["id"]
        service = store.get_service(sid)
        async def run():
            runtime.clear_service_cache(sid)
            with patch.object(runtime, "_qbittorrent", new_callable=AsyncMock) as collect:
                collect.return_value = {"state": "healthy", "recent": [{"name": "old"}]}
                await runtime.collect_service_data(service, self.member)
                store.save_credentials(sid, self.member["id"], {"password": "new"}, self.member["id"])
                with self.assertRaises(store.ServiceChanged):
                    await runtime.collect_service_data(service, self.member)
                fresh = store.get_service(sid)
                async def change(*args):
                    store.save_credentials(sid, self.member["id"], {}, self.member["id"])
                    return {"state": "healthy", "recent": [{"name": "stale"}]}
                collect.side_effect = change
                with self.assertRaises(store.ServiceChanged):
                    await runtime.collect_service_data(fresh, self.member, refresh=True)
                collect.side_effect = None
                collect.return_value = {"state": "credentials_required"}
                data = await runtime.collect_service_data(store.get_service(sid), self.member)
                self.assertEqual(data["state"], "credentials_required")
            runtime.clear_service_cache(sid)
        asyncio.run(run())

    def test_credentials_reject_stale_form_and_require_reset_confirmation(self):
        self.login(self.admin)
        sid = self.shared["id"]
        before = store.get_service(sid)
        headers = {"origin": config.PANEL_PUBLIC_ORIGIN}
        response = self.client.patch(f"/api/services/{sid}", headers=headers,
                                     json={"base_url": "http://changed.internal:8080"})
        self.assertEqual(response.status_code, 409)
        response = self.client.patch(f"/api/services/{sid}", headers=headers,
                     json={"base_url": "http://changed.internal:8080", "confirm_credentials_reset": True})
        self.assertEqual(response.status_code, 200)
        self.login(self.member)
        response = self.client.put(f"/api/services/{sid}/credentials", headers=headers,
                    json={"credentials": {"password": "old"}, "revision": before["revision"]})
        self.assertEqual(response.status_code, 409)
        response = self.client.put(f"/api/services/{sid}/credentials", headers=headers,
                    json={"credentials": {"password": "new"}, "revision": store.get_service(sid)["revision"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(store.load_credentials(sid, self.member["id"]), {"password": "new"})

    def test_layout_write_cannot_cross_accounts_after_cookie_switch(self):
        self.login(self.other)
        with patch("app.main._atomic_json_write") as write, patch("app.main._user_data_dir") as directory:
            payload = {"groups": [], "services": []}
            headers = {"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": self.member["id"]}
            response = self.client.put("/api/layout", json=payload, headers=headers)
            self.assertEqual(response.status_code, 409)
            write.assert_not_called()
            headers["X-NAS-User-ID"] = self.other["id"]
            response = self.client.put("/api/layout", json=payload, headers=headers)
            self.assertEqual(response.status_code, 200)
            directory.assert_called_once_with(self.other)
            write.assert_called_once()

    def test_static_paths_confined_to_dist_and_unknown_api_is_json_404(self):
        self.login(self.member)
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "dist"
            root.mkdir()
            (root / "index.html").write_text("panel shell")
            (root / "assets").mkdir()
            (root / "assets" / "main.js").write_text("bundle")
            outside = Path(tmp) / "secret.js"
            outside.write_text("outside-secret")
            (root / "assets" / "leak.js").symlink_to(outside)
            (root / "assets" / ".env").write_text("secret")
            with patch.object(config, "WEB_DIST", root):
                self.assertEqual(self.client.get("/").text, "panel shell")
                self.assertEqual(self.client.get("/assets/main.js").text, "bundle")
                for path in ("/assets/leak.js", "/assets/.env", "/assets/%2e%2e/%2e%2e/secret.js", "/secret.js"):
                    self.assertEqual(self.client.get(path).status_code, 404)
                response = self.client.get("/api/unknown-endpoint")
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json(), {"error": "not_found"})

    def test_esde_health_does_not_call_http_and_empty_library_is_healthy(self):
        self.login(self.admin)
        sid = store.create_service({"name":"Games", "adapter_id":"es-de", "base_url":"https://games.example.com"}, self.admin["id"])["id"]
        with TemporaryDirectory() as tmp, patch.object(config, "ESDE_ROOT", tmp):
            with patch("app.main.service_detector.probe_service", new_callable=AsyncMock) as probe:
                response = self.client.post(f"/api/services/{sid}/test", headers={"origin": config.PANEL_PUBLIC_ORIGIN})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()["ok"])
                self.assertEqual(response.json()["result"]["library_state"], "empty")
                probe.assert_not_awaited()

    def test_anonymous_dashboard_and_media_denied(self):
        self.assertEqual(self.client.get("/api/panel").status_code, 401)
        self.assertEqual(self.client.get("/api/media/jellyfin/legacy").status_code, 401)

    def test_websocket_revocation_stops_subsequent_snapshots(self):
        token = self.login(self.member)
        with patch("app.main.snapshot", new_callable=AsyncMock) as snap:
            snap.return_value = {"system": {"restricted": True}}
            with self.client.websocket_connect("/api/ws", headers={
                "origin": config.PANEL_PUBLIC_ORIGIN,
                "cookie": f"{auth.SESSION_COOKIE}={token}"}) as ws:
                self.assertEqual(ws.receive_json()["key"], "system")
                auth.revoke_session(token)
                with self.assertRaises(WebSocketDisconnect) as closed:
                    ws.receive_json()
                self.assertEqual(closed.exception.code, 4401)


if __name__ == "__main__":
    unittest.main()
