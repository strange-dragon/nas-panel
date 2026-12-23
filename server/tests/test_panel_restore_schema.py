"""Read-only staged database compatibility checks using synthetic SQLite."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import config
from app.integrations import store

from tools import panel_backup


class RestoreSchemaTests(unittest.TestCase):
    def test_legacy_current_future_and_corrupt(self):
        for version in (None, 1, 2, 3, "bad"):
            with self.subTest(version=version), TemporaryDirectory() as tmp:
                root = Path(tmp)
                bundle = root / 'backup'
                bundle.mkdir()
                db_path = bundle / panel_backup.DB
                with closing(sqlite3.connect(db_path)) as db, db:
                    for name in panel_backup.REQUIRED_TABLES:
                        db.execute(f"CREATE TABLE {name}(fixture INTEGER)")
                    if version == 2:
                        db.execute("""CREATE TABLE service_credential_epochs(
                            service_id TEXT NOT NULL, user_id TEXT NOT NULL, epoch INTEGER NOT NULL CHECK(epoch>0),
                            PRIMARY KEY(service_id,user_id)) WITHOUT ROWID""")
                    if version is not None:
                        db.execute("CREATE TABLE nas_service_schema(id INTEGER, version)")
                        db.execute("INSERT INTO nas_service_schema VALUES (1, ?)", (version,))
                before = db_path.read_bytes()
                panel_backup._verify_sqlite(db_path)
                if version in (None, 1, 2):
                    panel_backup._verify_sqlite(db_path, check_restore_compatibility=True)
                else:
                    with self.assertRaisesRegex(ValueError, "schema is incompatible"):
                        panel_backup._verify_sqlite(db_path, check_restore_compatibility=True)
                self.assertEqual(db_path.read_bytes(), before)
                env = bundle / panel_backup.ENV
                env.write_text("# empty synthetic environment\n")
                (bundle / panel_backup.MANIFEST).write_text(json.dumps({
                    "version": panel_backup.VERSION,
                    "files": {
                        db_path.name: panel_backup._fingerprint(db_path),
                        env.name: panel_backup._fingerprint(env),
                    },
                }))
                self.assertEqual(panel_backup.verify_backup(bundle), 2)
                output = root / "stage"
                arguments = dict(directory=bundle, output=output, live_data_dir=root / "unused-live")
                if version in (None, 1, 2):
                    self.assertEqual(panel_backup.stage_backup(**arguments), 1)
                    self.assertEqual((output / "data" / panel_backup.DB).read_bytes(), before)
                    self.assertFalse((output / panel_backup.ENV).exists())
                else:
                    with self.assertRaisesRegex(ValueError, "schema is incompatible"):
                        panel_backup.stage_backup(**arguments)
                    self.assertFalse(output.exists())
                self.assertEqual(db_path.read_bytes(), before)


    def test_malformed_v2_refused_by_stage_and_startup_without_modifying_backup(self):
        columns = "service_id TEXT NOT NULL, user_id TEXT NOT NULL, epoch INTEGER NOT NULL"
        valid_shape = columns + ", PRIMARY KEY(service_id,user_id)"
        for desc, schema, bad_row in (
            ("missing table", None, None),
            ("missing composite key", columns, None),
            ("missing epoch", "service_id TEXT NOT NULL,user_id TEXT NOT NULL,PRIMARY KEY(service_id,user_id)", None),
            ("wrong key", columns + ", PRIMARY KEY(service_id)", None),
            ("nullable user", valid_shape.replace("user_id TEXT NOT NULL", "user_id TEXT"), None),
            ("wrong affinity", valid_shape.replace("epoch INTEGER", "epoch TEXT"), None),
            ("case folding key", valid_shape.replace("KEY(service_id,user_id)", "KEY(service_id,user_id COLLATE NOCASE)"), None),
            ("invalid range", valid_shape, ("service", "user", 0)),
            ("not browser exact", valid_shape, ("service", "user", 2**53)),
            ("non-integer value", valid_shape, ("service", "user", 4.5)),
            ("text epoch", valid_shape, ("service", "user", "bad")),
            ("empty account", valid_shape, ("service", "", 3)),
        ):
            with self.subTest(desc=desc), TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, backup, stage = (root / path for path in ("source", "backup", "stage"))
                source.mkdir()
                path = source / panel_backup.DB
                with patch.object(config, "AUTH_DB_PATH", path):
                    store.initialize_store()
                    with closing(sqlite3.connect(path)) as db, db:
                        for table in ("auth_sessions", "oidc_flows"):
                            db.execute(f"CREATE TABLE {table}(fixture INTEGER)")
                        db.execute("DROP TABLE service_credential_epochs")
                        if schema is not None:
                            db.execute(f"CREATE TABLE service_credential_epochs({schema})")
                            if bad_row:
                                db.execute("INSERT INTO service_credential_epochs VALUES(?,?,?)", bad_row)
                    environment = root / "private.env"
                    environment.write_text("# fixture")
                    panel_backup.create_backup(db=path, data_dir=source, env_file=environment, output=backup)
                    before = (path.read_bytes(), (backup / panel_backup.DB).read_bytes())
                    with self.assertRaisesRegex(ValueError, "schema is incompatible"):
                        panel_backup.stage_backup(directory=backup, output=stage, live_data_dir=source)
                    self.assertFalse(stage.exists())
                    with self.assertRaisesRegex(RuntimeError, "credential epoch"):
                        store.initialize_store()
                    self.assertEqual((path.read_bytes(), (backup / panel_backup.DB).read_bytes()), before)

    def test_cli_stage_start_v1_and_v2_from_unrelated_working_directory(self):
        for version in (1, 2):
            with self.subTest(version=version), TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, backup, stage = (root / path for path in ("source", "backup", "stage"))
                source.mkdir()
                path = source / panel_backup.DB
                with patch.object(config, "AUTH_DB_PATH", path):
                    store.initialize_store()
                    svc = store.create_service({"name":"migration", "adapter_id":"webmusic",
                        "base_url":"https://example.test", "public_url":"https://music.example.test"}, "admin")
                with closing(sqlite3.connect(path)) as db, db:
                    for table in ("auth_sessions", "oidc_flows"):
                        db.execute(f"CREATE TABLE {table}(fixture INTEGER)")
                    db.execute("UPDATE services SET revision=8")
                    if version == 1:
                        db.execute("DROP TABLE service_credential_epochs")
                        db.execute("UPDATE nas_service_schema SET version=1")
                    else:
                        db.execute("INSERT INTO service_credential_epochs VALUES(?,?,?)", (svc["id"], "member", 11))
                environment = root / "private.env"
                environment.write_text("# local synthetic data")
                panel_backup.create_backup(db=path, data_dir=source, env_file=environment, output=backup)
                result = subprocess.run([sys.executable, "-I", str(Path(panel_backup.__file__).resolve()),
                    "stage", str(backup), "--output", str(stage), "--live-data-dir", str(source)],
                    cwd=root, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                with patch.object(config, "AUTH_DB_PATH", stage / "data" / panel_backup.DB):
                    store.initialize_store()
                    self.assertEqual(store.get_service(svc["id"])["revision"], 8)
                    self.assertEqual(store.get_service(svc["id"], "member")["revision"], 8 if version == 1 else 11)
