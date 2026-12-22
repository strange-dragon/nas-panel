"""Use only synthetic SQLite, login, and service credentials."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import auth, config
from app.integrations import store
from tools import panel_backup


class PanelBackupTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.data = self.base / "data"
        self.data.mkdir()
        self.db = self.data / "live.sqlite3"
        self.env = self.base / "effective.env"
        self.session_key = "test-session-key-used-only-by-this-fixture"
        self.credential_key = "test-service-key-used-only-by-this-fixture"
        self.env.write_text(
            f"SESSION_SECRET={self.session_key}\nSERVICE_ENCRYPTION_KEY={self.credential_key}\n",
            encoding="utf-8",
        )
        self.settings = patch.multiple(
            config, AUTH_DB_PATH=self.db, SESSION_SECRET=self.session_key, SERVICE_ENCRYPTION_KEY=self.credential_key,
        )
        self.settings.start()
        self.addCleanup(self.settings.stop)
        auth.initialize_store()
        store.initialize_store()
        self.output = self.base / "backup"
        self.user = {"id": "a" * 64, "role": "member", "groups": ["family"]}
        self.other = {"id": "b" * 64, "role": "member", "groups": ["family"]}

    def create(self, output=None, db=None, env=None):
        return panel_backup.create_backup(db=db or self.db, env_file=env or self.env,
                                          data_dir=self.data, output=output or self.output)

    def stage(self, output=None, *, include_env=False, directory=None):
        return panel_backup.stage_backup(directory=directory or self.output, output=output or self.base / "stage",
                                         live_data_dir=self.data, include_env=include_env)

    def test_online_wal_snapshot_and_isolated_recovery(self):
        layout_path = self.data / "users" / self.user["id"] / "layout.json"
        layout_path.parent.mkdir(parents=True)
        layout_path.write_text('{"groups": [], "services": []}\n', encoding="utf-8")
        profile_path = self.data / "profiles" / (self.user["id"] + ".json")
        profile_path.parent.mkdir()
        profile_path.write_text('{"configured": true}\n', encoding="utf-8")
        (self.data / "content.json").write_text("{}", encoding="utf-8")
        (self.data / "layout.json").write_text("old global layout", encoding="utf-8")
        (layout_path.parent / "layout.json.tmp").write_text("unfinished", encoding="utf-8")

        with closing(sqlite3.connect(self.db)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            writer.execute("PRAGMA wal_autocheckpoint=0")
            # Keep an actual WAL read transaction open while the independent
            # auth/store connections commit. An idle connection alone need not
            # retain the WAL file, depending on SQLite checkpoint/close timing.
            writer.execute("BEGIN")
            writer.execute("SELECT count(*) FROM services").fetchone()
            token = auth.create_session(self.user, "test-oidc-id-token")
            service_id = store.create_service(
                {"name": "Fixture", "base_url": "https://media.example.test", "adapter_id": "jellyfin"},
                self.user["id"],
            )["id"]
            self.assertTrue(store.save_credentials(service_id, self.user["id"], {"token": "first"}, self.user["id"]))
            self.assertTrue(store.save_credentials(service_id, self.other["id"], {"token": "second"}, self.other["id"]))
            self.assertGreater(Path(str(self.db) + "-wal").stat().st_size, 0)
            self.assertEqual(self.create(), 5)
            self.assertTrue(store.save_credentials(service_id, self.user["id"], {"token": "changed"}, self.user["id"]))
            self.assertEqual(store.load_credentials(service_id, self.user["id"]), {"token": "changed"})

        self.assertEqual(panel_backup.verify_backup(self.output), 5)
        manifest = json.loads((self.output / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["files"]), {
            "auth.sqlite3", "panel.env", "content.json", f"users/{self.user['id']}/layout.json",
            f"profiles/{self.user['id']}.json",
        })
        self.assertNotIn(self.credential_key, str(manifest))
        self.assertEqual((self.output / "panel.env").read_bytes(), self.env.read_bytes())
        self.assertEqual((self.output / layout_path.relative_to(self.data)).read_bytes(), layout_path.read_bytes())
        self.assertEqual((self.output / profile_path.relative_to(self.data)).read_bytes(), profile_path.read_bytes())
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o700)
        for path in self.output.rglob("*"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)

        # Read the staged SQLite copy, never the snapshot or live database.
        stage = self.base / "stage"
        self.assertEqual(self.stage(stage), 4)
        self.assertEqual({file.relative_to(stage).as_posix() for file in stage.rglob("*") if file.is_file()}, {
            "data/auth.sqlite3", "data/content.json", f"data/users/{self.user['id']}/layout.json",
            f"data/profiles/{self.user['id']}.json",
        })
        self.assertEqual((stage / "data" / layout_path.relative_to(self.data)).read_bytes(), layout_path.read_bytes())
        self.assertEqual((stage / "data" / profile_path.relative_to(self.data)).read_bytes(), profile_path.read_bytes())
        self.assertEqual(stat.S_IMODE(stage.stat().st_mode), 0o700)
        for path in stage.rglob("*"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)
        recovered = stage / "data" / "auth.sqlite3"
        with patch.object(config, "AUTH_DB_PATH", recovered):
            self.assertEqual(auth.session_user(token), self.user)
            self.assertEqual(auth.session_logout_hint(token), "test-oidc-id-token")
            self.assertEqual(store.load_credentials(service_id, self.user["id"]), {"token": "first"})
            self.assertEqual(store.load_credentials(service_id, self.other["id"]), {"token": "second"})
            self.assertEqual(store.load_credentials(service_id, "c" * 64), {})
            with patch.object(config, "SERVICE_ENCRYPTION_KEY", "an-intentionally-wrong-encryption-key"):
                with self.assertRaisesRegex(ValueError, "SERVICE_ENCRYPTION_KEY"):
                    store.load_credentials(service_id, self.user["id"])
            self.assertEqual(store.load_credentials(service_id, self.user["id"]), {"token": "first"})

    def test_tampered_backup_and_path_mismatch_are_rejected(self):
        self.create()
        manifest_file = self.output / "manifest.json"
        original = manifest_file.read_bytes()
        manifest = json.loads(original)
        manifest["files"]["../outside"] = {"bytes": 0, "sha256": ""}
        manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unexpected path"):
            panel_backup.verify_backup(self.output)
        manifest_file.write_bytes(original)
        extra = self.output / "unlisted"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "do not match"):
            panel_backup.verify_backup(self.output)
        extra.unlink()
        env = self.output / "panel.env"
        env.write_bytes(b"x" * env.stat().st_size)
        with self.assertRaisesRegex(ValueError, "checksum"):
            panel_backup.verify_backup(self.output)

    def test_no_overwrite_and_failed_snapshot_leaves_no_output(self):
        self.output.mkdir()
        sentinel = self.output / "existing"
        sentinel.write_text("unchanged", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            self.create()
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "unchanged")
        with self.assertRaisesRegex(ValueError, "outside"):
            self.create(output=self.data / "nested")
        wrong_db = self.base / "not-panel.sqlite3"
        with closing(sqlite3.connect(wrong_db)) as db:
            db.execute("CREATE TABLE unrelated (value TEXT)")
        unused = self.base / "unused"
        with self.assertRaisesRegex(ValueError, "not an initialized"):
            self.create(output=unused, db=wrong_db)
        self.assertFalse(unused.exists())

    def test_source_and_bundle_symlinks_are_rejected(self):
        profiles = self.data / "profiles"
        profiles.mkdir()
        link = profiles / (self.user["id"] + ".json")
        link.symlink_to(self.env)
        with self.assertRaisesRegex(ValueError, "symbolic links"):
            self.create()
        self.assertFalse(self.output.exists())
        link.unlink()
        self.create()
        env = self.output / "panel.env"
        env.unlink()
        env.symlink_to(self.env)
        with self.assertRaisesRegex(ValueError, "symbolic links"):
            panel_backup.verify_backup(self.output)

    def test_staging_does_not_reuse_live_backup_or_existing_paths(self):
        self.create()
        live_file = self.data / "sentinel"
        live_file.write_text("live fixture")
        for target in (self.data, self.data / "stage", Path("/" + str(self.data)) / "stage",
                       self.output, self.output / "stage"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.stage(target)
        for source in (self.data, self.data / "backup"):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "live data"):
                self.stage(directory=source)
        stage = self.base / "stage"
        stage.mkdir()
        existing = stage / "sentinel"
        existing.write_text("existing fixture")
        with self.assertRaises(FileExistsError):
            self.stage(stage)
        self.assertEqual(existing.read_text(), "existing fixture")
        self.assertEqual(live_file.read_text(), "live fixture")
        self.assertFalse((self.data / "stage").exists())
        self.assertFalse((self.output / "stage").exists())
        self.assertEqual(panel_backup.verify_backup(self.output), 2)

    def test_staging_rejects_symlinked_sources_and_destinations(self):
        cases = self.data / "users" / self.user["id"]
        cases.mkdir(parents=True)
        (cases / "layout.json").write_text("{}")
        outside = self.base / "outside"
        outside.mkdir()
        self.create()
        stage = self.base / "stage"
        stage.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(FileExistsError):
            self.stage(stage)
        with self.assertRaises(OSError):
            self.stage(stage / "child")
        link = self.base / "source-link"
        link.symlink_to(self.output, target_is_directory=True)
        with self.assertRaises(OSError):
            self.stage(self.base / "unused", directory=link)
        nested = self.output / "users" / self.user["id"]
        (nested / "layout.json").unlink()
        nested.rmdir()
        nested.symlink_to(cases, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "non-regular entries"):
            self.stage(self.base / "unused")
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.base / "unused").exists())

    def test_staging_verifies_omitted_environment_and_cleans_partial_outputs(self):
        self.create()
        env = self.output / "panel.env"
        preserved = env.read_bytes()
        env.write_bytes(b"x" * len(preserved))
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.stage()
        self.assertFalse((self.base / "stage").exists())
        env.write_bytes(preserved)
        # Matching the inventory checksum is not enough if the SQLite file is invalid.
        staged_db = self.output / "auth.sqlite3"
        staged_db.write_bytes(b"synthetic placeholder is not a database")
        manifest_path = self.output / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest["files"]["auth.sqlite3"] = panel_backup._fingerprint(staged_db)
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaises(sqlite3.Error):
            self.stage(include_env=True)
        self.assertFalse((self.base / "stage").exists())

    def test_cli_reports_verification_without_printing_secrets(self):
        cli = [sys.executable, str(Path(panel_backup.__file__).resolve())]
        args = ["create", "--db", str(self.db), "--data-dir", str(self.data), "--env-file", str(self.env),
                "--output", str(self.output)]
        result = subprocess.run(cli + args, check=True, text=True, capture_output=True)
        self.assertIn("2 files; SQLite integrity OK", result.stdout)
        self.assertNotIn(self.credential_key, result.stdout + result.stderr)
        result = subprocess.run(cli + ["verify", str(self.output)], check=True, text=True, capture_output=True)
        self.assertIn("Backup verified", result.stdout)
        stage = self.base / "cli-stage"
        args = ["stage", str(self.output), "--output", str(stage), "--live-data-dir", str(self.data)]
        result = subprocess.run(cli + args, check=True, text=True, capture_output=True)
        self.assertIn("Recovery copy staged: 1 files", result.stdout)
        self.assertNotIn(self.credential_key, result.stdout + result.stderr)
        self.assertFalse((stage / "panel.env").exists())
        second = self.base / "cli-stage-with-env"
        args = ["stage", str(self.output), "--output", str(second), "--live-data-dir", str(self.data), "--include-env"]
        result = subprocess.run(cli + args, check=True, text=True, capture_output=True)
        self.assertIn("Recovery copy staged: 2 files", result.stdout)
        self.assertNotIn(self.credential_key, result.stdout + result.stderr)
        self.assertEqual((second / "panel.env").read_bytes(), self.env.read_bytes())
        self.assertEqual(stat.S_IMODE((second / "panel.env").stat().st_mode), 0o600)
        result = subprocess.run(cli + args, check=False, text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("already exists", result.stderr)
        self.assertNotIn(self.credential_key, result.stdout + result.stderr)
