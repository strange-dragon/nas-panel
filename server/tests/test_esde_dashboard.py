"""Regression tests for the ES-DE library → dashboard state contract."""
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app import snapshot
from app.integrations import esde


HOST = {
    "system": {}, "monitor": {"cpu": [], "net": []}, "storage": {"pools": []},
    "updates": None, "weather": None, "ziwei": None,
}
SERVICE = {"id": "esde", "revision": 1, "name": "ES-DE", "icon": "gamepad",
           "url": "", "adapter_id": "es-de", "settings": {}}
USER = {"id": "u" * 64, "role": "admin", "groups": []}
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aSMsAAAAASUVORK5CYII="
)


class EsdeDashboardTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(esde.config, "ESDE_ROOT", str(self.root)))
        self.enterContext(patch.object(esde.runtime_settings, "get_text", side_effect=lambda key, default: default))

    def write_gamelist(self, system, content):
        path = self.root / "gamelists" / system / "gamelist.xml"
        path.parent.mkdir(parents=True)
        path.write_text(content, encoding="utf-8")

    def write_library(self):
        self.write_gamelist("snes", """
            <gameList>
              <game><path>./Collection/Fixture.v1.zip</path><name>Played Game</name>
                <playcount>7</playcount><lastplayed>20261220T160000</lastplayed></game>
              <game><path>./Other/Fixture.v1.zip</path><name>No Cover</name></game>
            </gameList>
        """)
        self.cover = self.root / "downloaded_media" / "snes" / "covers" / "Collection" / "Fixture.v1.png"
        self.cover.parent.mkdir(parents=True)
        self.cover.write_bytes(PNG)

    async def dashboard_games(self):
        async def collect(service, user, **kwargs):
            return await snapshot.runtime._collect_esde(service, user["id"], service["revision"])

        # Real filesystem reader/runtime adapter and snapshot, without other services.
        with (
            patch.object(snapshot.store, "list_services", return_value=[SERVICE]),
            patch.object(snapshot.store, "get_service", return_value=SERVICE),
            patch.object(snapshot.store, "can_access", return_value=True),
            patch.object(snapshot.store, "for_user", return_value=SERVICE),
            patch.object(snapshot.store, "collection_activity", return_value=[]),
            patch.object(snapshot, "_host_snapshot", new=AsyncMock(return_value=dict(HOST))),
            patch.object(snapshot.runtime, "collect_service_data", new=AsyncMock(side_effect=collect)),
        ):
            return (await snapshot.snapshot(user=USER))["games"]

    async def test_normal_library_uses_esde_default_cover_without_xml_image(self):
        self.write_library()
        result = await self.dashboard_games()
        instance = result["instances"][0]
        self.assertEqual(instance["state"], "healthy")
        played, uncovered = instance["library"]
        self.assertEqual((played["title"], played["played"], played["platform"]), ("Played Game", 7, "snes"))
        game_id = played["id"].removeprefix("esde:")
        self.assertRegex(played["img"], f"^/api/services/esde/media/{game_id}\\?v=[0-9a-f]{{20}}$")
        self.assertEqual(esde.find_game_image(game_id), self.cover.resolve())
        self.assertEqual(esde.read_game_image(self.cover, {}), PNG)
        self.assertEqual(instance["hero"], played)
        self.assertIn(instance["pick"], instance["library"])
        self.assertIn("已游玩", instance["pick"]["desc"])
        self.assertEqual(uncovered["title"], "No Cover")
        self.assertIsNone(uncovered["img"])
        self.assertNotIn(str(self.root), json.dumps(result))
        self.assertNotIn("Fixture.v1", json.dumps(result))

    async def test_saved_play_record_changes_dashboard_and_detail_without_expiring_index(self):
        self.write_library()
        before=(await self.dashboard_games())["instances"][0]
        self.assertEqual((before["hero"]["title"],before["hero"]["played"]),("Played Game",7))
        # Save a previously unplayed game after initial dashboard collection.
        # Keep XML in its existing gamelist and don't expire the index.
        path=self.root/"gamelists"/"snes"/"gamelist.xml"
        path.write_text(path.read_text().replace("<name>No Cover</name>",
            "<name>No Cover</name><playcount>1</playcount><lastplayed>20261221T120000</lastplayed>"))
        expected=next(g for g in before["library"] if g["title"]=="No Cover")["id"].removeprefix("esde:")
        after=(await self.dashboard_games())["instances"][0]
        detail=esde.game_detail({},"esde",expected)
        self.assertEqual((after["hero"]["title"],after["hero"]["played"],after["hero"]["lastplayed"]),
                         (detail["title"],detail["play_count"],detail["lastplayed"]))
        self.assertEqual(after["hero"]["id"],"esde:"+expected)
        self.assertEqual(detail["lastplayed"],"20261221T120000")

    async def test_partially_corrupt_library_retains_readable_rows_and_cover(self):
        self.write_library()
        self.write_gamelist("gba", "<gameList><")
        result = await self.dashboard_games()
        instance = result["instances"][0]
        self.assertEqual(instance["state"], "partial")
        self.assertEqual([row["title"] for row in result["library"]], ["Played Game", "No Cover"])
        self.assertEqual([row["title"] for row in instance["library"]], ["Played Game", "No Cover"])
        self.assertTrue(instance["hero"]["img"])
        self.assertIsNotNone(instance["pick"])

    async def test_valid_empty_and_unreadable_are_not_confused(self):
        for system, xml, expected in (("empty", "<gameList/>", "empty"), ("broken", "<gameList><", "unavailable")):
            with self.subTest(expected=expected):
                root = self.root / system
                listing = root / "gamelists" / "snes" / "gamelist.xml"
                listing.parent.mkdir(parents=True)
                listing.write_text(xml, encoding="utf-8")
                with patch.object(esde.config, "ESDE_ROOT", str(root)):
                    result = await self.dashboard_games()
                instance = result["instances"][0]
                self.assertEqual(instance["state"], expected)
                self.assertEqual(instance["library"], [])
                self.assertEqual(result["library"], [])
                self.assertIsNone(instance["hero"])
                self.assertIsNone(instance["pick"])
