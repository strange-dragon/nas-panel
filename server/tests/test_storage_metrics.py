"""Synthetic mounted filesystems; no opening devices or reading real mount tables."""
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

from app import config
from app.collectors import system


def part(path, *, kind="ext4", device="/dev/fixture"):
    return SimpleNamespace(mountpoint=path, fstype=kind, device=device)


def usage(total=1_000_000_000_000, used=250_000_000_000):
    return SimpleNamespace(total=total, used=used)


class StorageMetricsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(config, "STORAGE_MOUNTS", ()))
        self.mountinfo = self.enterContext(patch.object(system, "_mountinfo", return_value={}))
        self.partitions = self.enterContext(patch.object(system.psutil, "disk_partitions", return_value=[]))
        self.query = self.enterContext(patch.object(system.psutil, "disk_usage", return_value=usage()))

    def test_mountinfo_decodes_kernel_fields_and_declines_ambiguous_stacked_paths(self):
        fixture = r"""25 1 0:41 /@ / rw shared:9 - btrfs /dev/a rw
26 25 0:41 /@home /mnt/with\040space rw - btrfs /dev/a rw
27 25 0:42 / /data rw - ext4 /dev/b rw
28 25 0:43 / /data rw - ext4 /dev/c rw
non-mount gibberish
"""
        self.assertEqual(system._parse_mountinfo(fixture),
                         {"/": ("0:41", "btrfs"), "/mnt/with space": ("0:41", "btrfs")})

    def test_verified_subvolumes_count_once_but_independent_fsgroups_stay_separate(self):
        self.partitions.return_value = [
            part("/home", kind="btrfs"), part("/", kind="btrfs"),
            part("/mnt/data", kind="btrfs"), part("/mnt/bind"),
        ]
        self.mountinfo.return_value = {
            "/": ("0:41", "btrfs"), "/home": ("0:41", "btrfs"),
            "/mnt/data": ("0:42", "btrfs"), "/mnt/bind": ("8:1", "ext4"),
        }
        result = system.read_storage()
        self.assertEqual([p["name"] for p in result["pools"]], ["系统盘", "data", "bind"])
        self.assertEqual(self.query.call_args_list, [call("/"), call("/mnt/data"), call("/mnt/bind")])

    def test_member_and_admin_measure_the_same_filesystems(self):
        self.partitions.return_value = [part("/", kind="btrfs"), part("/home", kind="btrfs"), part("/data")]
        self.mountinfo.return_value = {"/": ("0:4", "btrfs"), "/home": ("0:4", "btrfs")}
        self.query.side_effect = lambda path: usage(4e12, .4e12) if path == "/data" else usage(1e12, .9e12)
        self.assertEqual(system.read_storage_summary(), {"used_percent": 26.0})
        self.assertEqual(len(system.read_storage()["pools"]), 2)
        self.assertNotIn(call("/home"), self.query.call_args_list)

    def test_similar_names_and_same_reported_device_are_not_dedup_evidence(self):
        self.partitions.return_value = [part("/mnt/one"), part("/mnt/two")]
        self.assertEqual(len(system.read_storage()["pools"]), 2)
        self.assertEqual(self.query.call_args_list, [call("/mnt/one"), call("/mnt/two")])

    def test_exact_selection_reads_only_mounted_allowed_paths(self):
        self.partitions.return_value = [part("/"), part("/mnt/ssd"), part("/mnt/hdd"), part("/mnt/network", kind="nfs")]
        with patch.object(config, "STORAGE_MOUNTS", ("/mnt/ssd",)):
            self.assertEqual([p["name"] for p in system.read_storage()["pools"]], ["ssd"])
        self.query.assert_called_once_with("/mnt/ssd")
        self.mountinfo.assert_not_called()
        self.query.reset_mock()
        with patch.object(config, "STORAGE_MOUNTS", ("/mnt/ssd", "/mnt/ssd/unmounted")):
            self.assertIsNone(system.read_storage())
        with patch.object(config, "STORAGE_MOUNTS", ("/mnt/network",)):
            self.assertIsNone(system.read_storage())
        self.query.assert_not_called()

    def test_explicit_failure_never_falls_back_to_system_disk(self):
        self.partitions.return_value = [part("/"), part("/mnt/ssd")]
        self.query.side_effect = OSError
        with patch.object(config, "STORAGE_MOUNTS", ("/mnt/ssd",)):
            self.assertIsNone(system.read_storage())
        self.query.assert_called_once_with("/mnt/ssd")

    def test_same_known_filesystem_can_measure_a_working_selected_alias_once(self):
        self.partitions.return_value = [part("/mnt/first"), part("/mnt/works"), part("/mnt/alias")]
        self.mountinfo.return_value = {p: ("8:2", "ext4") for p in ("/mnt/first", "/mnt/works", "/mnt/alias")}
        self.query.side_effect = [OSError(), usage()]
        with patch.object(config, "STORAGE_MOUNTS", ("/mnt/first", "/mnt/works", "/mnt/alias")):
            result = system.read_storage()
        self.assertEqual([p["name"] for p in result["pools"]], ["works"])
        self.assertEqual(self.query.call_args_list, [call("/mnt/first"), call("/mnt/works")])

    def test_tiny_fallback_root_reuses_stats_and_preserves_positive_capacity(self):
        self.partitions.return_value = [part("/")]
        self.query.return_value = usage(total=20_000_000_000, used=1_000_000_000)
        result = system.read_storage()
        self.query.assert_called_once_with("/")
        self.assertEqual(result["pools"][0]["id"], "root")
        self.assertEqual(result["pools"][0]["total"], .02)
        self.assertEqual(result["pools"][0]["used"], .001)


    def test_metric_history_returns_real_window_and_preserves_missing_samples(self):
        now = system.time.time()
        system._metric_history.clear()
        system._metric_history.extend([
            (now - 90, 10, 1.5),
            (now - 3_700, 20, None),
            (now - 90_000, 99, 9.9),
        ])
        self.assertEqual(system.metric_history("1H")["cpu"], [10])
        day = system.metric_history("24H")
        self.assertEqual(day["cpu"], [10, 20])
        self.assertEqual(day["net"], [1.5])
        self.assertEqual(day["sampleCount"], 2)
        self.assertEqual(day["state"], "fresh")
        with self.assertRaises(ValueError):
            system.metric_history("2H")
