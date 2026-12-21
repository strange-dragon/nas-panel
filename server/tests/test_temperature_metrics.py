import os
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import auth, config, main, snapshot
from app.collectors import system


class TemperatureMetricsTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.sensor = self.directory / "temp"
        self.enterContext(patch.object(config, "SOC_TEMP_FILE", str(self.sensor)))

    def measure(self, content, unit):
        self.sensor.write_bytes(content)
        with patch.object(config, "SOC_TEMP_UNIT", unit):
            return system.read_temp()

    def test_explicit_units_and_legacy_auto(self):
        for value, unit, expected in [
            (b"42000\n", "auto", 42.0), (b"42\n", "auto", 42.0),
            (b"200\n", "millicelsius", 0.2), (b"-5250\n", "millicelsius", -5.25),
            (b"42\n", "celsius", 42.0), (b"  +0\n", "celsius", 0.0),
            (b"-50", "celsius", -50.0), (b"150000", "millicelsius", 150.0),
        ]:
            with self.subTest(value=value, unit=unit):
                self.assertEqual(self.measure(value, unit), expected)

    def test_invalid_format_range_or_oversize_has_no_value(self):
        for value in (b"", b"1.5", b"NaN", b"12_000", b"42\n43", b"42\0", b"42 C",
                      b" " * 64 + b"42", b"151", b"-51"):
            with self.subTest(value=value):
                self.assertIsNone(self.measure(value, "celsius"))
        self.assertIsNone(self.measure(b"500000", "millicelsius"))
        self.assertIsNone(self.measure(b"-999999", "millicelsius"))

    def test_blank_unknown_missing_and_nonregular_paths_do_not_fall_back(self):
        with patch.object(config, "SOC_TEMP_UNIT", "fahrenheit"), patch.object(system.os, "open") as opened:
            self.assertIsNone(system.read_temp())
            opened.assert_not_called()
        with patch.multiple(config, SOC_TEMP_FILE="", SOC_TEMP_UNIT="auto"), patch.object(system.os, "open") as opened:
            self.assertIsNone(system.read_temp())
            opened.assert_not_called()
        with patch.object(config, "SOC_TEMP_UNIT", "auto"):
            self.assertIsNone(system.read_temp())  # file is absent
            self.sensor.mkdir()
            self.assertIsNone(system.read_temp())

    def test_open_and_read_are_bounded_and_fd_is_closed(self):
        with patch.object(config, "SOC_TEMP_UNIT", "millicelsius"), \
             patch.object(system.os, "open", return_value=7) as opened, \
             patch.object(system.os, "fstat", return_value=SimpleNamespace(st_mode=stat.S_IFIFO)), \
             patch.object(system.os, "read") as read, patch.object(system.os, "close") as closed:
            self.assertIsNone(system.read_temp())
            opened.assert_called_once_with(str(self.sensor), os.O_RDONLY | os.O_NONBLOCK)
            read.assert_not_called()
            closed.assert_called_once_with(7)
        with patch.object(config, "SOC_TEMP_UNIT", "millicelsius"), \
             patch.object(system.os, "open", return_value=7), \
             patch.object(system.os, "fstat", return_value=SimpleNamespace(st_mode=stat.S_IFREG)), \
             patch.object(system.os, "read", side_effect=OSError) as read, patch.object(system.os, "close") as closed:
            self.assertIsNone(system.read_temp())
            read.assert_called_once_with(7, 65)
            closed.assert_called_once_with(7)

    def test_only_selected_sysfs_style_symlink_is_read(self):
        self.sensor.write_bytes(b"36875\n")
        (self.directory / "temp-other").write_bytes(b"83000\n")
        chosen = self.directory / "selected"
        chosen.symlink_to(self.sensor)
        with patch.multiple(config, SOC_TEMP_FILE=str(chosen), SOC_TEMP_UNIT="millicelsius"):
            self.assertEqual(system.read_temp(), 36.875)

    def test_panel_temperature_is_sampled_only_for_admin_and_zero_is_valid(self):
        self.sensor.write_bytes(b"0\n")
        self.enterContext(patch.multiple(
            config, AUTH_DB_PATH=self.directory / "auth.sqlite3", SOC_TEMP_UNIT="millicelsius",
            SESSION_SECRET="s" * 40, SERVICE_ENCRYPTION_KEY="k" * 40, WEATHER_ENABLE=False, UPDATES_ENABLE=False))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.enterContext(patch.object(snapshot.zwc, "read_ziwei", return_value=("disabled", None)))
        for name, value in {"read_cpu": None, "read_mem": None, "read_net": None, "host_name": "fixture",
                            "uptime_str": "0m", "push_history": None, "read_storage": None,
                            "cpu_history": [], "net_history": []}.items():
            self.enterContext(patch.object(system, name, return_value=value))
        self.enterContext(patch.object(snapshot.psutil, "cpu_count", return_value=4))
        read_temp = self.enterContext(patch.object(system, "read_temp", wraps=system.read_temp))
        with TestClient(main.app) as client:
            for role, uid in [("member", "b" * 64), ("admin", "a" * 64)]:
                client.cookies.set(auth.SESSION_COOKIE, auth.create_session({"id": uid, "role": role, "groups": []}, ""))
                response = client.get("/api/panel")
                self.assertEqual(response.status_code, 200)
                host = response.json()["system"]
                if role == "member":
                    self.assertTrue(host["restricted"])
                    self.assertTrue(host["public_summary"])
                    self.assertTrue(host["online"])
                    self.assertEqual(host["host"], "fixture")
                    self.assertEqual(host["uptime"], "0m")
                    self.assertEqual(host["ram"], {"percent": None})
                    self.assertNotIn("temp", host)
                    self.assertNotIn("net", host)
                    read_temp.assert_not_called()
                else:
                    self.assertEqual(host["temp"], 0.0)
                    read_temp.assert_called_once_with()