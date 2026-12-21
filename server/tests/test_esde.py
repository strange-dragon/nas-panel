"""ES-DE adapter filesystem boundary and payload tests."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.integrations import esde


class EsdeAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.gamelist = self.root / "gamelists" / "snes" / "gamelist.xml"
        self.gamelist.parent.mkdir(parents=True)
        self.cover = self.root / "downloaded_media" / "snes" / "covers" / "game.png"
        self.cover.parent.mkdir(parents=True)
        self.cover.write_bytes(b"fake-png")
        self.gamelist.write_text(
            "<gameList><game><name>Example Game</name>"
            "<image>../../downloaded_media/snes/covers/game.png</image>"
            "<playcount>7</playcount><rating>0.8</rating>"
            "</game></gameList>", encoding="utf-8"
        )
        self.patch = patch.object(esde.config, "ESDE_ROOT", str(self.root))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_library_returns_opaque_ids_and_protected_image_urls(self):
        data = esde.read_library({}, "service-123")
        self.assertEqual(data["state"], "healthy")
        self.assertEqual(data["counts"]["games"], 1)
        game = data["games"][0]
        self.assertEqual(game["title"], "Example Game")
        self.assertEqual(game["playcount"], 7)
        self.assertTrue(game["image_url"].startswith("/api/services/service-123/media/"))
        self.assertNotIn(str(self.cover), str(data))

    def test_valid_empty_index_reports_true_zero(self):
        self.gamelist.write_text("<gameList/>")
        result = esde.read_library()
        self.assertEqual(result["state"], "empty")
        self.assertEqual(result["counts"], {"games": 0})

    def test_failed_xml_does_not_report_a_zero_total(self):
        self.gamelist.write_text("<gameList><")
        result = esde.read_library()
        self.assertEqual(result["state"], "unavailable")
        self.assertNotIn("counts", result)
        self.assertNotIn(str(self.root), repr(result))
        with patch.object(esde, "_iter_games", side_effect=AssertionError("cached failure should be reused")):
            self.assertEqual(esde.read_library()["state"], "unavailable")

    def test_partly_readable_library_does_not_report_a_total(self):
        bad = self.gamelist.parent.parent / "bad" / "gamelist.xml"
        bad.parent.mkdir()
        bad.write_text("<unexpected/>")
        result = esde.read_library()
        self.assertEqual(result["state"], "partial")
        self.assertEqual([game["title"] for game in result["games"]], ["Example Game"])
        self.assertNotIn("counts", result)

    def test_bounded_scan_does_not_report_a_total(self):
        self.gamelist.write_text("<gameList><game><name>A</name></game>"
                                 "<game><name>B</name></game></gameList>")
        with patch.object(esde, "_MAX_GAMES", 1):
            result = esde.read_library()
        self.assertEqual(result["state"], "partial")
        self.assertEqual(len(result["games"]), 1)
        self.assertNotIn("counts", result)

    def test_stable_rom_ids_and_daily_pick(self):
        self.gamelist.write_text(
            "<gameList><game><path>./a.rom</path><name>Same Name</name>"
            "<playcount>1</playcount><lastplayed>20260101T000000</lastplayed></game>"
            "<game><path>./b.rom</path><name>Same Name</name>"
            "<playcount>2</playcount><lastplayed>20260201T000000</lastplayed></game></gameList>")
        result = esde.read_library({}, "one")
        self.assertEqual(len({row["id"] for row in result["games"]}), 2)
        self.assertEqual(result["last_played"]["playcount"], 2)
        self.assertEqual(result["daily_pick"]["id"], esde.read_library({}, "one")["daily_pick"]["id"])
        self.assertIn("已游玩", result["daily_pick"]["desc"])
        self.assertEqual(esde._daily_date({"timezone": "UTC"}), esde.datetime.now(esde.ZoneInfo("UTC")).date().isoformat())
        with patch.object(esde, "_iter_games", side_effect=AssertionError("index should be reused")):
            self.assertIsNone(esde.find_game_image(result["games"][0]["id"]))

    def test_image_lookup_is_confined_to_esde_root(self):
        game = esde.read_library({}, "service-123")["games"][0]
        self.assertEqual(esde.find_game_image(game["id"]), self.cover.resolve())

    def test_rejects_symlinked_artwork_outside_root(self):
        outside = self.root.parent / (self.root.name + "-outside.png")
        outside.write_bytes(b"not-private")
        link = self.root / "downloaded_media" / "snes" / "covers" / "outside.png"
        link.symlink_to(outside)
        self.gamelist.write_text(
            "<gameList><game><name>Outside Link</name>"
            "<image>../../downloaded_media/snes/covers/outside.png</image>"
            "</game></gameList>", encoding="utf-8"
        )
        game = esde.read_library({}, "service-123")["games"][0]
        self.assertFalse(game["has_image"])
        self.assertNotIn("image_url", game)
        outside.unlink()

    def test_rejects_absolute_or_parent_library_subdirectories(self):
        for subdir in ("../outside", str(self.root.parent)):
            with self.subTest(subdir=subdir), self.assertRaises(ValueError):
                esde.read_library({"library_subdir": subdir}, "service-123")

    def test_artwork_bytes_require_format_and_instance_boundary(self):
        with self.assertRaises(ValueError):
            esde.read_game_image(self.cover, {})
        self.cover.write_bytes(b"\x89PNG\r\n\x1a\nvalid")
        self.assertEqual(esde.read_game_image(self.cover, {}), self.cover.read_bytes())
        other = self.root / "other"
        other.mkdir()
        with self.assertRaises(ValueError):
            esde.read_game_image(self.cover, {"library_subdir": "other"})

    def test_missing_root_is_reported_as_configuration_error(self):
        with patch.object(esde.config, "ESDE_ROOT", ""):
            with self.assertRaisesRegex(ValueError, "ESDE_ROOT"):
                esde.read_library({}, "service-123")


if __name__ == "__main__":
    unittest.main()
