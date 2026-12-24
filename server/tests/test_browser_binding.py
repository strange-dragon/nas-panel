import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from app import config
from app.integrations import browser_binding as bb, store
from app.integrations.browser_session import BrowserSession, BrowserSessionError

ALICE={"id":"a"*64,"role":"member","groups":[]}
BOB={"id":"b"*64,"role":"member","groups":[]}
ADMIN={"id":"c"*64,"role":"admin","groups":[]}
UPSTREAM=BrowserSession("webmusic","ypm_session","fixture-session-value-long","10","per-user")

class BrowserBindingTest(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root/"auth.db",
            SERVICE_ENCRYPTION_KEY="fixture-browser-test-key-32-bytes-long"))
        store.initialize_store()
        self.s=store.create_service({"name":"music","adapter_id":"webmusic",
            "base_url":"https://music.internal.example","public_url":"https://music.example",
            "visibility":"members"},ADMIN["id"])

    def save(self,user=ALICE,rev=None,service=None,session=UPSTREAM,confirmed=False):
        s=service or self.s
        return bb.save_verified_binding(s["id"],user,expected_service_revision=s["sso_revision"],
            expected_binding_revision=rev,username="fixture-user",password="fixture-private-password",
            verified=session,shared_instance_confirmed=confirmed)

    def read(self,user=ALICE,service=None):
        s=service or self.s
        return bb.read_binding(s["id"],user,expected_service_revision=s["sso_revision"])

    def test_ciphertext_separate_scope_and_account(self):
        r=self.save()
        self.assertIsNone(self.read(BOB))
        a=self.read()
        self.assertEqual(a.revision,r)
        self.assertEqual(a.account_id,"10")
        self.assertNotIn(a.password,repr(a))
        with sqlite3.connect(config.AUTH_DB_PATH) as db:
            row=db.execute("SELECT ciphertext FROM browser_service_bindings").fetchone()
            self.assertNotIn(a.password,row[0])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM service_user_credentials").fetchone()[0],0)
            # Even a copied ciphertext does not decrypt in another user's scope.
            db.execute("UPDATE browser_service_bindings SET user_id=?",(BOB["id"],))
        with self.assertRaisesRegex(BrowserSessionError,"binding_unavailable"):
            self.read(BOB)

    def test_stale_revision_revoke_and_rebind(self):
        r=self.save()
        with self.assertRaisesRegex(BrowserSessionError,"binding_changed"):
            self.save()
        bb.revoke_binding(self.s["id"],ALICE,expected_service_revision=self.s["revision"],expected_binding_revision=r)
        self.assertIsNone(self.read())
        self.assertNotEqual(self.save(),r)

    def test_metadata_update_keeps_binding_target_change_and_delete_clear_it(self):
        r=self.save()
        updated=store.update_service(self.s["id"],{"name":"renamed"},ADMIN["id"])
        self.assertEqual(self.read(service=updated).revision,r)
        changed=store.update_service(updated["id"],{"public_url":"https://new.example"},ADMIN["id"])
        self.assertIsNone(self.read(service=changed))
        self.save(service=changed)
        store.delete_service(changed["id"],ADMIN["id"])
        with sqlite3.connect(config.AUTH_DB_PATH) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM browser_service_bindings").fetchone()[0],0)

    def test_qbit_is_admin_only_and_shared_must_be_explicit(self):
        svc=store.create_service({"name":"qbit","adapter_id":"qbittorrent","base_url":"https://qbit.internal.example",
            "public_url":"https://qbit.example","visibility":"members"},ADMIN["id"])
        qbit=BrowserSession("qbittorrent","SID","fixture-cookie-value-long","","shared-instance")
        with self.assertRaises(BrowserSessionError):
            self.save(ALICE,service=svc,session=qbit,confirmed=True)
        with self.assertRaises(BrowserSessionError):
            self.save(ADMIN,service=svc,session=qbit)
        self.assertTrue(self.save(ADMIN,service=svc,session=qbit,confirmed=True))
        self.assertTrue(self.read(ADMIN,service=svc).shared_instance)
        with self.assertRaises(BrowserSessionError):
            self.read(ALICE,service=svc)
