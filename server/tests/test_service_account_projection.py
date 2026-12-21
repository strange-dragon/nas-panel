"""Service health/status projection keeps account auth failures distinct from outages."""
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app import snapshot


HOST = {
    "system": {},
    "monitor": {"cpu": [], "net": []},
    "storage": {"pools": []},
    "updates": None,
    "weather": None,
    "ziwei": None,
}


class ServiceAccountProjectionTests(IsolatedAsyncioTestCase):
    async def test_jellyfin_auth_state_is_not_rendered_as_healthy(self):
        user = {"id": "u" * 64, "role": "admin", "groups": []}
        entries = [{"id": "films", "favorite": False}]
        service = {
            "id": "films", "revision": 1, "name": "Jellyfin", "icon": "film",
            "url": "https://films.test", "adapter_id": "jellyfin",
        }
        manifest = {"dashboard_view": "media", "default_widgets": ["media-grid"]}

        async def collect(current_service, current_user, **kwargs):
            self.assertEqual(current_service["id"], service["id"])
            self.assertEqual(current_user["id"], user["id"])
            return self.data

        for account_state, expected_status in (
            ("credentials_required", "auth"),
            ("invalid_credentials", "auth"),
            ("auth_required", "auth"),
            ("ready", "up"),
            ("partial", "up"),
        ):
            with self.subTest(account_state=account_state):
                self.data = {
                    "adapter": "jellyfin", "state": "healthy",
                    "account_state": account_state,
                    "recent_state": "ready", "recent": [],
                    "continue_state": "ready", "continue": None,
                }
                with patch.object(snapshot.store, "list_services", return_value=entries), \
                     patch.object(snapshot.store, "get_service", return_value=service), \
                     patch.object(snapshot.store, "can_access", return_value=True), \
                     patch.object(snapshot.store, "for_user", return_value=service), \
                     patch.object(snapshot.registry, "get_manifest", return_value=manifest), \
                     patch.object(snapshot, "_host_snapshot", new=AsyncMock(return_value=dict(HOST))), \
                     patch.object(snapshot.runtime, "collect_service_data", new=AsyncMock(side_effect=collect)):
                    result = await snapshot.snapshot(user=user)

                row = result["services"][0]
                self.assertEqual(row["data_state"], account_state)
                self.assertEqual(row["status"], expected_status)
