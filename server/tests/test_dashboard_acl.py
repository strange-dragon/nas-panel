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
