"""Real zeroes and absent measurements are different dashboard states."""
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import config, snapshot
from app.collectors import system, updates


class MissingMeasurements(unittest.TestCase):
    def test_fast_host_does_not_substitute_zero_or_previous_point_for_missing_values(self):
        with patch.multiple(system, _cpu_hist=[], _net_hist=[]), \
             patch.object(system, "read_cpu", side_effect=[None, 0, None]), \
             patch.object(system, "read_net", side_effect=[None, {"down": 0, "up": 0}, None]), \
             patch.object(system, "read_mem", return_value=None), \
             patch.object(system, "uptime_str", return_value=None), \
             patch.object(snapshot.psutil, "cpu_count", return_value=None):
            cold = snapshot._fast_host()
            idle = snapshot._fast_host()
            failed = snapshot._fast_host()
        self.assertIsNone(cold["system"]["cpu"])
        self.assertIsNone(cold["system"]["net"])
        self.assertIsNone(cold["system"]["ram"])
        self.assertIsNone(cold["system"]["uptime"])
        self.assertIsNone(cold["system"]["cores"])
        self.assertEqual(cold["monitor"], {"cpu": [], "net": []})
        self.assertEqual(idle["system"]["cpu"], 0)
        self.assertEqual(idle["system"]["net"], {"down": 0, "up": 0})
        self.assertIsNone(failed["system"]["cpu"])
        self.assertIsNone(failed["system"]["net"])
        self.assertEqual(failed["monitor"], {"cpu": [0], "net": [0]})

    def test_failed_memory_and_boot_queries_do_not_produce_host_metrics(self):
        with patch.object(system.psutil, "virtual_memory", side_effect=OSError), \
             patch.object(system.psutil, "boot_time", side_effect=OSError):
            self.assertIsNone(system.read_mem())
            self.assertIsNone(system.uptime_str())

    def test_missing_or_failed_apt_is_not_an_up_to_date_result(self):
        with patch.object(config, "UPDATES_ENABLE", True), \
             patch.object(updates.platform, "system", return_value="Linux"), \
             patch.object(updates, "_provider", return_value="apt"), \
             patch.multiple(updates, _cache={}, _cache_at=0.0), \
             patch.object(updates.subprocess, "run", side_effect=[
                 FileNotFoundError(), subprocess.TimeoutExpired("apt", 10),
                 SimpleNamespace(returncode=100, stdout="Listing..."),
                 SimpleNamespace(returncode=0, stdout="Listing... Done\n"),
             ]) as run:
            for _ in range(3):
                self.assertIsNone(updates.read_updates())
            self.assertEqual(updates.read_updates(), {"total": 0, "security": 0, "sample": [], "provider": "apt", "index_status": "age_unknown"})
            self.assertEqual(updates.read_updates(), {"total": 0, "security": 0, "sample": [], "provider": "apt", "index_status": "age_unknown"})
            self.assertEqual(run.call_count, 4)
            self.assertEqual(run.call_args.args[0], ["apt", "list", "--upgradable"])
