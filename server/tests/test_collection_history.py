"""Synthetic persisted activity: no upstream calls, private account/ACL projection."""
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import config
from app.integrations import store


class CollectionHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(temp) / 'auth.db'
        self.enterContext(patch.object(config, 'AUTH_DB_PATH', self.path))
        store.initialize_store()
        self.now = int(time.time())
        await store.restore_collection_events(self.now)
        self.owner = {'id': 'owner', 'role': 'admin', 'groups': []}
        self.member = {'id': 'member', 'role': 'member', 'groups': []}
        self.svc = store.create_service({'name': 'Fixture', 'base_url': 'https://fixture.invalid', 'adapter_id': 'jellyfin', 'public_url':'https://fixture.example', 'visibility': 'members'}, self.owner['id'])

    def record(self, user, state):
        store.record_collection_status(self.svc['id'], self.svc['revision'], {'state': state, 'token':'never-save'}, user_id=user['id'])

    async def test_batch_restart_and_revision_isolation(self):
        with patch.object(store.time, 'time', return_value=self.now):
            self.record(self.owner, 'healthy')
            self.record(self.owner, 'healthy')
            self.record(self.member, 'invalid_credentials')
            self.assertEqual(len(store._COLLECTION_PENDING), 2)
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM panel_collection_events').fetchone()[0], 0)
            await store.flush_collection_events(self.now)
            self.assertFalse(store._COLLECTION_PENDING)
            await store.restore_collection_events(self.now)
            self.assertFalse(store._COLLECTION_STATUS)
            self.assertEqual(len(store.collection_activity(self.owner)), 1)
            self.assertEqual(len(store.collection_activity(self.member)), 1)
            self.assertIn('invalid_credentials', store.collection_activity(self.member)[0]['title'])
            self.assertNotIn('invalid_credentials', str(store.collection_activity(self.owner)))
            with sqlite3.connect(self.path) as db:
                self.assertNotIn('never-save', str(db.execute('SELECT * FROM panel_collection_events').fetchall()))
            store.update_service(self.svc['id'], {'name':'Changed'}, self.owner['id'])
            self.assertEqual(store.collection_activity(self.member), [])
            self.assertEqual(store.collection_activity(self.owner), [])
            store.delete_service(self.svc['id'], self.owner['id'])
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM panel_collection_events').fetchone()[0], 0)

    async def test_bounded_retention_and_failure_does_not_drop_unsaved(self):
        with patch.object(store.time, 'time', return_value=self.now):
            self.record(self.owner, {'raw':'private'})
            self.assertEqual(store._COLLECTION_EVENTS[-1]['state'], 'unknown')
            for n in range(520):
                self.record(self.owner, 'unavailable' if n%2 else 'healthy')
            self.assertEqual(len(store._COLLECTION_EVENTS), 512)
            self.assertEqual(len(store._COLLECTION_PENDING), 512)
            with patch.object(store, '_write_collection_events', side_effect=sqlite3.OperationalError('busy')):
                await store.flush_collection_events(self.now)
            self.assertEqual(len(store._COLLECTION_PENDING), 512)
            await store.flush_collection_events(self.now)
            self.assertFalse(store._COLLECTION_PENDING)
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM panel_collection_events').fetchone()[0], 512)
            later = self.now + store._COLLECTION_RETENTION + 1
            await store.restore_collection_events(later)
            self.assertFalse(store._COLLECTION_EVENTS)
            await store.flush_collection_events(later)
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM panel_collection_events').fetchone()[0], 0)
