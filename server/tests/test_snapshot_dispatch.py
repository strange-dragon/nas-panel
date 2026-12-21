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
    async def test_game_description_and_download_history_are_projected(self):
        user = {"id": "u" * 64, "role": "admin", "groups": []}
        entries = [{"id": "esde", "name": "Games", "favorite": False}, {"id": "qbit", "name": "qBittorrent", "favorite": False}, {"id": "aria", "name": "Aria2", "favorite": False}]
        services = {
            "esde": {"id": "esde", "revision": 1, "name": "Games", "icon": "", "url": "", "adapter_id": "es-de"},
            "qbit": {"id": "qbit", "revision": 1, "name": "qBittorrent", "icon": "", "url": "https://qbit.test", "adapter_id": "qbittorrent"},
            "aria": {"id": "aria", "revision": 1, "name": "Aria2", "icon": "", "url": "https://aria.test", "adapter_id": "aria2"},
        }

        async def collect(service, current_user, **kwargs):
            del current_user, kwargs
            if service["adapter_id"] == "es-de":
                game = {"id": "rom-1", "title": "Example", "system": "snes", "desc": "snes · 已游玩 7 次", "playcount": 7, "lastplayed": ""}
                return {"adapter": "es-de", "state": "healthy", "games": [game], "last_played": game, "daily_pick": game}
            rows = [{"name": "done.iso", "status": "complete", "progress": 100, "speed": 0, "size": "1.0 GB", "active": False}, {"name": "paused.iso", "status": "paused", "progress": 50, "speed": 0, "size": "1.0 GB", "active": False}]
            return {"adapter": service["adapter_id"], "state": "healthy", "recent": rows, "visible_transfer": {"active_count": 0, "download_speed": 0}, "counts": {"downloading": 0}, "server": {"download_speed": 0}}

        def manifest(adapter):
            return {"dashboard_view": "home", "default_widgets": ["transfer-list"]} if adapter in {"qbittorrent", "aria2"} else {"dashboard_view": "games", "default_widgets": ["game-pick"]}

        with patch.object(snapshot.store, "list_services", return_value=entries), \
             patch.object(snapshot.store, "get_service", side_effect=lambda sid: services.get(sid)), \
             patch.object(snapshot.store, "can_access", return_value=True), \
             patch.object(snapshot.store, "for_user", side_effect=lambda service, current_user: service), \
             patch.object(snapshot.registry, "get_manifest", side_effect=manifest), \
             patch.object(snapshot, "_host_snapshot", new=AsyncMock(return_value=HOST)), \
             patch.object(snapshot.runtime, "collect_service_data", new=AsyncMock(side_effect=collect)):
            result = await snapshot.snapshot(user=user)

        self.assertEqual(result["games"]["instances"][0]["pick"]["desc"], "snes · 已游玩 7 次")
        self.assertEqual(len(result["transfers"]["clients"]), 2)
        self.assertTrue(all(len(client["items"]) == 2 for client in result["transfers"]["clients"]))
        self.assertTrue(all(not row["active"] for client in result["transfers"]["clients"] for row in client["items"]))

    async def test_partial_esde_keeps_bounded_rows_in_top_level_library(self):
        user = {"id": "u" * 64, "role": "admin", "groups": []}
        entries = [{"id": "esde", "name": "Games", "favorite": False}]
        service = {
            "id": "esde", "revision": 1, "name": "Games", "icon": "",
            "url": "", "adapter_id": "es-de",
        }
        game = {
            "id": "rom-1", "title": "Example", "system": "snes",
            "desc": "snes · 已游玩 1 次", "playcount": 1, "lastplayed": "",
        }

        async def collect(current_service, current_user, **kwargs):
            self.assertEqual(current_service["id"], "esde")
            self.assertEqual(current_user["id"], user["id"])
            return {
                "adapter": "es-de", "state": "partial",
                "games": [game], "last_played": game, "daily_pick": game,
            }

        with patch.object(snapshot.store, "list_services", return_value=entries), \
             patch.object(snapshot.store, "get_service", return_value=service), \
             patch.object(snapshot.store, "can_access", return_value=True), \
             patch.object(snapshot.store, "for_user", side_effect=lambda item, current_user: item), \
             patch.object(snapshot.registry, "get_manifest", return_value={
                 "dashboard_view": "games", "default_widgets": ["game-library"],
             }), \
             patch.object(snapshot, "_host_snapshot", new=AsyncMock(return_value=HOST)), \
             patch.object(snapshot.runtime, "collect_service_data", new=AsyncMock(side_effect=collect)):
            result = await snapshot.snapshot(user=user)

        self.assertEqual(result["games"]["library"][0]["title"], "Example")
        self.assertEqual(result["games"]["instances"][0]["library"][0]["desc"], game["desc"])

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
            # Keep the same patched store/runtime fixture for this second dispatch.
            collected.update(queue_state="unavailable", lyrics_state="error",
                             queue=[{"title": "stale"}], lyrics=[{"text": "stale"}])
            degraded = await snapshot.snapshot(user=user)
            degraded_instance = degraded["music"]["instances"][0]
            self.assertEqual(degraded_instance["queue_state"], "unavailable")
            self.assertEqual(degraded_instance["queue"], [])
            self.assertEqual(degraded_instance["lyrics_state"], "error")
            self.assertEqual(degraded_instance["lyrics"], [])

            # A stale current-track list is hidden when its state is no longer ready.
            collected.update(now_state="unavailable", now=[{"title": "stale"}])
            unavailable = await snapshot.snapshot(user=user)
            unavailable_instance = unavailable["music"]["instances"][0]
            self.assertEqual(unavailable_instance["now_state"], "unavailable")
            self.assertIsNone(unavailable_instance["now"])
