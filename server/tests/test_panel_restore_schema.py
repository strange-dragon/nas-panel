"""Read-only staged database compatibility checks using synthetic SQLite."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from tools import panel_backup


class RestoreSchemaTests(unittest.TestCase):
    def test_legacy_current_future_and_corrupt(self):
        for version in (None, 1, 2, "bad"):
            with self.subTest(version=version), TemporaryDirectory() as tmp:
                root = Path(tmp)
                bundle = root / 'backup'
                bundle.mkdir()
                db_path = bundle / panel_backup.DB
                with closing(sqlite3.connect(db_path)) as db, db:
                    for name in panel_backup.REQUIRED_TABLES:
                        db.execute(f"CREATE TABLE {name}(fixture INTEGER)")
                    if version is not None:
                        db.execute("CREATE TABLE nas_service_schema(id INTEGER, version)")
                        db.execute("INSERT INTO nas_service_schema VALUES (1, ?)", (version,))
                before = db_path.read_bytes()
                panel_backup._verify_sqlite(db_path)
                if version in (None, 1):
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
                if version in (None, 1):
                    self.assertEqual(panel_backup.stage_backup(**arguments), 1)
                    self.assertEqual((output / "data" / panel_backup.DB).read_bytes(), before)
                    self.assertFalse((output / panel_backup.ENV).exists())
                else:
                    with self.assertRaisesRegex(ValueError, "schema is incompatible"):
                        panel_backup.stage_backup(**arguments)
                    self.assertFalse(output.exists())
                self.assertEqual(db_path.read_bytes(), before)
