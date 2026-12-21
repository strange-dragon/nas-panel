"""Tests for safe administrator runtime settings persistence."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import auth, runtime_settings


class RuntimeSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "auth.sqlite3"
        self.patch = patch.object(auth.config, "AUTH_DB_PATH", self.database)
        self.patch.start()
        runtime_settings._CACHE = None
        runtime_settings._OVERRIDES = set()
        auth.initialize_store()
        runtime_settings.initialize_store()

    def tearDown(self):
        runtime_settings._CACHE = None
        runtime_settings._OVERRIDES = set()
        self.patch.stop()
        self.temp.cleanup()

    def test_defaults_are_safe_and_bootstrap_values_are_not_editable(self):
        payload = runtime_settings.public_settings()
        self.assertEqual(payload["settings"]["WEATHER_ENABLE"], auth.config.WEATHER_ENABLE)
        editable = {item["key"] for item in payload["editable"]}
        self.assertIn("WEATHER_LAT", editable)
        self.assertIn("ESDE_ROOT", editable)
        self.assertIn("DOCKER_SNAPSHOT_ENABLE", editable)
        self.assertIn("DOCKER_SNAPSHOT_FILE", editable)
        self.assertIn("storage_mounts", payload["read_only"])
        self.assertNotIn("SESSION_SECRET", payload["settings"])
        self.assertNotIn("SESSION_SECRET", {item["key"] for item in payload["editable"]})

    def test_update_is_validated_and_survives_reload(self):
        runtime_settings.update_settings(
            {
                "WEATHER_ENABLE": False,
                "WEATHER_LAT": 1.25,
                "WEATHER_LON": 103.82,
                "WEATHER_CITY": "Singapore",
                "UPDATES_ENABLE": False,
            },
            "admin-id",
        )
        self.assertFalse(runtime_settings.get_bool("WEATHER_ENABLE", True))
        self.assertEqual(runtime_settings.get_text("WEATHER_CITY", ""), "Singapore")
        runtime_settings.update_settings({
            "ESDE_ROOT": "/opt/ES-DE",
            "DOCKER_SNAPSHOT_ENABLE": True,
            "DOCKER_SNAPSHOT_FILE": "/var/lib/nas-panel/inventory.json",
        }, "admin-id")
        self.assertEqual(runtime_settings.get_text("ESDE_ROOT", ""), "/opt/ES-DE")
        self.assertTrue(runtime_settings.get_bool("DOCKER_SNAPSHOT_ENABLE", False))
        runtime_settings._CACHE = None
        runtime_settings.initialize_store()
        self.assertEqual(runtime_settings.public_settings()["settings"]["WEATHER_LON"], 103.82)

    def test_reset_restores_deployment_defaults(self):
        with patch.object(auth.config, "WEATHER_CITY", "Deployment City"):
            runtime_settings.update_settings({"WEATHER_CITY": "Panel City"}, "admin-id")
            self.assertEqual(runtime_settings.get_text("WEATHER_CITY", ""), "Panel City")
            self.assertTrue(runtime_settings.has_override("WEATHER_CITY"))
            runtime_settings.reset_settings(["WEATHER_CITY"], "admin-id")
            self.assertEqual(runtime_settings.get_text("WEATHER_CITY", ""), "Deployment City")
            self.assertFalse(runtime_settings.has_override("WEATHER_CITY"))
            self.assertEqual(runtime_settings.public_settings()["settings"]["WEATHER_CITY"], "Deployment City")

    def test_unknown_secrets_and_invalid_values_are_rejected(self):
        with self.assertRaises(runtime_settings.RuntimeSettingsError):
            runtime_settings.update_settings({"SESSION_SECRET": "nope"}, "admin-id")
        with self.assertRaises(runtime_settings.RuntimeSettingsError):
            runtime_settings.update_settings({"WEATHER_LAT": 91}, "admin-id")
        with self.assertRaises(runtime_settings.RuntimeSettingsError):
            runtime_settings.update_settings({"WEATHER_ENABLE": 1}, "admin-id")
        for name in ("ESDE_ROOT", "DOCKER_SNAPSHOT_FILE"):
            with self.subTest(name=name), self.assertRaises(runtime_settings.RuntimeSettingsError):
                runtime_settings.update_settings({name: "relative/path"}, "admin-id")


if __name__ == "__main__":
    unittest.main()
