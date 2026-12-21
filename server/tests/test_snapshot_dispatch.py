"""Dashboard dispatches every registered adapter through the runtime registry."""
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


class SnapshotDispatchTests(IsolatedAsyncioTestCase):
    async def test_rest_and_generic_http_are_not_filtered_by_snapshot(self):
        user = {"id": "u" * 64, "role": "admin", "groups": []}
        entries = [{"id": "rest", "favorite": False}, {"id": "generic", "favorite": False}]
        services = {
            "rest": {
                "id": "rest", "revision": 1, "name": "REST", "icon": "",
                "url": "http://rest.test", "adapter_id": "rest-http",
            },
            "generic": {
                "id": "generic", "revision": 1, "name": "Generic", "icon": "",
                "url": "http://generic.test", "adapter_id": "generic-http",
            },
        }

        async def collect(service, current_user, **kwargs):
            self.assertEqual(current_user["id"], user["id"])
            return {"adapter": service["adapter_id"], "state": "ready"}

        manifests = {"dashboard_view": "home", "default_widgets": []}
        with patch.object(snapshot.store, "list_services", return_value=entries), \
             patch.object(snapshot.store, "get_service", side_effect=lambda sid: services.get(sid)), \
             patch.object(snapshot.store, "can_access", return_value=True), \
             patch.object(snapshot.store, "for_user", side_effect=lambda service, current_user: service), \
             patch.object(snapshot.registry, "get_manifest", return_value=manifests), \
             patch.object(snapshot, "_host_snapshot", new=AsyncMock(return_value=HOST)), \
             patch.object(snapshot.runtime, "collect_service_data", new=AsyncMock(side_effect=collect)) as collector:
            result = await snapshot.snapshot(user=user)

        self.assertEqual({row["adapter_id"] for row in result["services"]},
                         {"rest-http", "generic-http"})
        self.assertEqual(
            {call.args[0]["adapter_id"] for call in collector.await_args_list},
            {"rest-http", "generic-http"},
        )

    async def test_webmusic_queue_and_lyrics_are_projected_to_main_music(self):
        user = {"id": "u" * 64, "role": "admin", "groups": []}
        entries = [{"id": "music", "favorite": False}]
        service = {
            "id": "music", "revision": 1, "name": "webMusic", "icon": "",
            "url": "https://music.test", "adapter_id": "webmusic",
        }
        collected = {
            "adapter": "webmusic", "state": "healthy", "account_state": "ready",
            "now_state": "ready",
            "now": [{"title": "Current", "artist": "Artist", "album": "Album", "playing": True}],
            "queue_state": "ready",
            "queue": [{"title": "Current", "artist": "Artist", "current": True, "duration": 180000}],
            "lyrics_state": "ready",
            "lyrics": [{"text": "第一句", "translation": "First line", "startMs": 0}],
        }

        async def collect(current_service, current_user, **kwargs):
            self.assertEqual(current_service["id"], "music")
            self.assertEqual(current_user["id"], user["id"])
            return collected

        manifests = {"dashboard_view": "music", "default_widgets": ["musicPlayer", "musicQueue"]}
        with patch.object(snapshot.store, "list_services", return_value=entries), \
             patch.object(snapshot.store, "get_service", return_value=service), \
             patch.object(snapshot.store, "can_access", return_value=True), \
             patch.object(snapshot.store, "for_user", side_effect=lambda item, current_user: item), \
             patch.object(snapshot.registry, "get_manifest", return_value=manifests), \
             patch.object(snapshot, "_host_snapshot", new=AsyncMock(return_value=HOST)), \
             patch.object(snapshot.runtime, "collect_service_data", new=AsyncMock(side_effect=collect)):
            result = await snapshot.snapshot(user=user)

        instance = result["music"]["instances"][0]
        self.assertEqual(instance["now"]["title"], "Current")
        self.assertEqual(instance["queue_state"], "ready")
        self.assertEqual(instance["queue"][0]["title"], "Current")
        self.assertEqual(instance["lyrics_state"], "ready")
        self.assertEqual(instance["lyrics"][0]["text"], "第一句")

        # A failed optional bridge must not leave the previous payload looking live.
        collected.update(queue_state="unavailable", lyrics_state="error",
                         queue=[{"title": "stale"}], lyrics=[{"text": "stale"}])
        degraded = await snapshot.snapshot(user=user)
        degraded_instance = degraded["music"]["instances"][0]
        self.assertEqual(degraded_instance["queue_state"], "unavailable")
        self.assertEqual(degraded_instance["queue"], [])
        self.assertEqual(degraded_instance["lyrics_state"], "error")
        self.assertEqual(degraded_instance["lyrics"], [])
