"""Use fixture indexes and mocked process output; no host package manager runs."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import subprocess
import time
import unittest
from unittest.mock import patch

from app import config, snapshot
from app.collectors import updates


class UpdatesCollectorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.sync = self.root / "sync"
        self.sync.mkdir()
        for name in ("core", "extra"):
            (self.sync / (name + ".db")).write_text("fixture", encoding="utf-8")
        self.enterContext(patch.object(updates, "_PACMAN_DB_ROOT", self.root))
        self.enterContext(patch.multiple(updates, _cache={}, _cache_at=0.0))
        self.enterContext(patch.object(config, "UPDATES_ENABLE", True))
        self.enterContext(patch.object(updates.platform, "system", return_value="Linux"))
        self.release = self.enterContext(patch.object(updates.platform, "freedesktop_os_release",
                                                       return_value={"ID": "cachyos", "ID_LIKE": "arch"}))

    def runner(self, query, *, distro_repos="core\nextra\n", configured_path=None):
        def run(argv, *args, **kwargs):
            if argv == ["pacman-conf", "DBPath"]:
                return subprocess.CompletedProcess(argv, 0, configured_path or str(self.root) + "\n", "")
            if argv == ["pacman-conf", "--repo-list"]:
                return subprocess.CompletedProcess(argv, 0, distro_repos, "")
            self.assertEqual(argv, ["pacman", "--dbpath", str(self.root), "-Qu", "--color", "never"])
            if isinstance(query, Exception):
                raise query
            return subprocess.CompletedProcess(argv, *query)
        return patch.object(updates.subprocess, "run", side_effect=run)

    def test_cachyos_uses_local_indexes_and_leaves_arch_security_unclassified(self):
        with self.runner((0, "linux-cachyos 6.9.1-1 -> 6.9.2-1\nheld 1 -> 2 [ignored]\n", "")) as run:
            result = updates.read_updates()
            self.assertEqual((result["provider"], result["index_status"], result["total"]), ("pacman", "local", 1))
            self.assertIsNone(result["security"])
            self.assertTrue(result["oldest_index_at"].endswith("+00:00"))
            self.assertEqual(result["sample"], [{"name": "linux-cachyos", "security": None}])
            self.assertEqual(updates.read_updates(), result)
            self.assertEqual(run.call_count, 3)
            self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")

    def test_pacman_exit_one_without_output_is_empty_only_with_complete_current_cache(self):
        with self.runner((1, "", "")) as run:
            result = updates.read_updates()
            self.assertEqual(result["total"], 0)
            self.assertEqual(result["sample"], [])
            self.assertEqual(run.call_count, 3)

    def test_query_errors_and_unknown_output_are_not_true_empty(self):
        cases = [(1, "", "error: index unavailable"), (1, "partial output", ""),
                 (2, "", ""), (0, "unrecognized line", ""), (0, "", "warning: cannot read DB"),
                 FileNotFoundError(), subprocess.TimeoutExpired("pacman", 10)]
        for query in cases:
            with self.subTest(query=query), self.runner(query):
                self.assertIsNone(updates.read_updates())

    def test_oldest_index_controls_stale_status_without_running_package_query(self):
        oldest = time.time() - updates._MAX_INDEX_AGE - 60
        os.utime(self.sync / "extra.db", (oldest, oldest))
        with self.runner((0, "", "")) as run:
            result = updates.read_updates()
            self.assertIsNone(result["total"])
            self.assertEqual(result["index_status"], "stale")
            self.assertEqual(run.call_count, 2)
        alerts = snapshot._build_alerts([], [], result)
        self.assertEqual(alerts[0]["tone"], "warn")
        self.assertIn("过期", alerts[0]["title"])

    def test_missing_index_or_custom_database_path_is_not_a_valid_zero(self):
        (self.sync / "extra.db").unlink()
        with self.runner((1, "", "")) as run:
            self.assertIsNone(updates.read_updates())
            self.assertEqual(run.call_count, 2)
        (self.sync / "extra.db").symlink_to(self.sync / "core.db")
        with self.runner((1, "", "")) as run:
            self.assertIsNone(updates.read_updates())
            self.assertEqual(run.call_count, 2)
        with self.runner((1, "", ""), configured_path="/custom/pacman") as run:
            self.assertIsNone(updates.read_updates())
            self.assertEqual(run.call_count, 1)

    def test_debian_derivatives_keep_apt_and_unsupported_systems_do_not_probe(self):
        self.release.return_value = {"ID": "linuxmint", "ID_LIKE": "ubuntu debian"}
        output = "Listing... Done\nlinux-image/stable-security 6.0-2 amd64 [upgradable from: 6.0-1]\n"
        with patch.object(updates.subprocess, "run", return_value=subprocess.CompletedProcess(
                ["apt", "list", "--upgradable"], 0, output, "WARNING: unstable CLI")) as run:
            self.assertEqual(updates.read_updates(),
                             {"total": 1, "security": 1, "sample": [{"name": "linux-image", "security": True}],
                              "provider": "apt", "index_status": "age_unknown"})
            self.assertEqual(run.call_args.args[0], ["apt", "list", "--upgradable"])
            self.release.return_value = {"ID": "fedora"}
            self.assertIsNone(updates.read_updates())
            self.assertEqual(run.call_count, 1)

    def test_disabled_or_non_linux_does_not_launch_queries(self):
        with patch.object(updates.subprocess, "run") as run:
            with patch.object(config, "UPDATES_ENABLE", False):
                self.assertIsNone(updates.read_updates())
            with patch.object(updates.platform, "system", return_value="Darwin"):
                self.assertIsNone(updates.read_updates())
            run.assert_not_called()
