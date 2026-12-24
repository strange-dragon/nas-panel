import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app import config
from app.integrations import store


class ServiceSchemaVersionTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(temp) / "legacy.db"
        self.enterContext(patch.object(config, "AUTH_DB_PATH", self.path))

    def connect(self):
        return closing(sqlite3.connect(self.path))

    def legacy(self, fail=False):
        with self.connect() as db, db:
            db.execute("""
                CREATE TABLE services (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL,
                    health_state TEXT NOT NULL, health_status_code INTEGER,
                    health_checked_at INTEGER, health_error TEXT, credentials_ciphertext TEXT
                )
            """)
            db.execute("INSERT INTO services VALUES ('stable-id', 'local fixture', 'healthy', 200, 123, NULL, NULL)")
            db.execute("CREATE TABLE sibling_component (name TEXT NOT NULL)")
            db.execute("INSERT INTO sibling_component VALUES ('unchanged')")
            if fail:
                db.execute("""
                    CREATE TRIGGER synthetic_failed_update BEFORE UPDATE ON services
                    BEGIN SELECT RAISE(ABORT, 'synthetic migration failure'); END
                """)

    def test_legacy_upgrade_preserves_rows_and_is_idempotent(self):
        self.legacy()
        store.initialize_store()
        with self.connect() as db, db:
            self.assertEqual(db.execute("SELECT id, name, revision, health_last_success_at FROM services").fetchone(),
                             ("stable-id", "local fixture", 1, None))
            self.assertEqual(db.execute("SELECT version FROM nas_service_schema").fetchone(), (4,))
            self.assertEqual(db.execute("SELECT name FROM sibling_component").fetchone(), ("unchanged",))
            db.execute("UPDATE services SET revision = 2, health_last_success_at = 42")
        store.initialize_store()
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT revision, health_last_success_at FROM services").fetchone(), (2, 42))

    def test_v1_existing_reviews_migrate_as_is_and_personal_epoch_survives_reopen(self):
        store.initialize_store()
        svc=store.create_service({"name":"migration","adapter_id":"webmusic","base_url":"https://up.test",
                                  "public_url":"https://svc.example.test","visibility":"members"},"admin")
        with self.connect() as db, db:
            db.execute("DROP TABLE service_credential_epochs")
            db.execute("UPDATE nas_service_schema SET version=1")
            db.execute("UPDATE services SET revision=9 WHERE id=?", (svc["id"],))
        store.initialize_store()
        uid="account-b";sid=svc["id"]
        self.assertEqual(store.get_service(sid)["revision"],9)
        self.assertEqual(store.get_service(sid,uid)["revision"],9)
        from app.integrations import bridge_activation
        for review, allowed in ((8,False),(9,True)):
            policy=bridge_activation.Activation("test-only",("127.0.0.1/32",),{sid:review})
            with patch.object(bridge_activation,"ACTIVE",policy), patch.object(config,"PANEL_PUBLIC_ORIGIN","https://panel.example.test"):
                user={"id":uid,"role":"member"}
                self.assertEqual(bool(store.get_service_for_user(sid,user).get("browser_bridge")),allowed)
        with patch.object(config,"SERVICE_ENCRYPTION_KEY","test-migration-key"*4):
            self.assertEqual(store.save_credentials(sid,uid,{"token":"test"},uid,expected_revision=9),10)
            self.assertTrue(store.delete_credentials(sid,uid,uid,expected_revision=10))
        store.initialize_store()
        self.assertEqual(store.get_service(sid)["revision"],9)
        self.assertEqual(store.get_service(sid,"account-a")["revision"],9)
        self.assertEqual(store.get_service(sid,uid)["revision"],11)
        self.assertRaises(store.ServiceChanged,store.load_credentials,sid,uid,expected_revision=9)
        with self.connect() as db, db: db.execute("DROP TABLE service_credential_epochs")
        with self.assertRaisesRegex(RuntimeError,"Missing.*epochs"):
            store.initialize_store()

    def test_v3_review_epoch_migrates_exactly_and_v4_is_never_reseeded(self):
        from app import auth
        from app.integrations import bridge_lease
        from tools import panel_backup
        auth.initialize_store()
        store.initialize_store()
        svc=store.create_service({"name":"Legacy","adapter_id":"webmusic","base_url":"https://up.test",
            "public_url":"https://svc.test","visibility":"members"},"admin")
        sid=svc["id"]
        with self.connect() as db,db:
            db.execute("ALTER TABLE services DROP COLUMN sso_revision")
            db.execute("UPDATE services SET revision=7 WHERE id=?",(sid,))
            db.execute("UPDATE nas_service_schema SET version=3")
        legacy={**svc,"revision":7,"config_revision":7}
        legacy.pop("sso_revision")
        digest=bridge_lease.binding_digest(legacy,None)
        panel_backup._verify_sqlite(config.AUTH_DB_PATH,check_restore_compatibility=True)
        store.initialize_store()
        same=store.update_service(sid,{"name":"new"},"admin")
        self.assertEqual(same["sso_revision"],7)
        self.assertEqual(bridge_lease.binding_digest(same,None),digest)
        self.assertNotEqual(same["config_revision"],7)
        store.initialize_store()
        self.assertEqual(store.get_service(sid)["sso_revision"],7)
        panel_backup._verify_sqlite(config.AUTH_DB_PATH,check_restore_compatibility=True)
        for change in ({"settings":{"authelia_groups":["family"]}},
                       {"visibility":"groups","allowed_groups":["family"]},
                       {"base_url":"https://new.test","confirm_credentials_reset":True},
                       {"public_url":"https://new.example.test"},
                       {"adapter_id":"qbittorrent","credential_mode":"shared","confirm_credentials_reset":True}):
            old=store.get_service(sid)
            new=store.update_service(sid,change,"admin")
            self.assertGreater(new["sso_revision"],old["sso_revision"])
            self.assertNotEqual(bridge_lease.binding_digest(new,None),digest)
        with self.connect() as db, db:db.execute("UPDATE services SET sso_revision=revision+1")
        with self.assertRaisesRegex(RuntimeError,"invalid SSO revision"):store.initialize_store()
        with self.assertRaisesRegex(ValueError,"invalid SSO revision"):
            panel_backup._verify_sqlite(config.AUTH_DB_PATH,check_restore_compatibility=True)
        with self.connect() as db, db:db.execute("ALTER TABLE services DROP COLUMN sso_revision")
        with self.assertRaisesRegex(RuntimeError,"SSO revision column"):store.initialize_store()
        with self.assertRaisesRegex(ValueError,"SSO revision column"):
            panel_backup._verify_sqlite(config.AUTH_DB_PATH,check_restore_compatibility=True)

    def test_migration_error_rolls_back_new_columns_and_version_marker(self):
        self.legacy(fail=True)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic migration failure"):
            store.initialize_store()
        with self.connect() as db:
            self.assertNotIn("revision", {x[1] for x in db.execute("PRAGMA table_info(services)")})
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name = 'nas_service_schema'").fetchone())
            self.assertEqual(db.execute("SELECT health_state FROM services").fetchone(), ("healthy",))

    def test_unrecognized_future_version_refuses_migration(self):
        self.legacy()
        with self.connect() as db, db:
            db.execute("CREATE TABLE nas_service_schema (id INTEGER PRIMARY KEY, version INTEGER NOT NULL)")
            db.execute("INSERT INTO nas_service_schema VALUES (1, 99)")
        with self.assertRaisesRegex(RuntimeError, "Unsupported NAS Panel service-store schema version"):
            store.initialize_store()
        with self.connect() as db:
            self.assertNotIn("revision", {x[1] for x in db.execute("PRAGMA table_info(services)")})
            self.assertEqual(db.execute("SELECT version FROM nas_service_schema").fetchone(), (99,))
