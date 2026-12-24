from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from app import auth, config
from app.integrations import store, import_hints as h
from tools.panel_backup import _verify_sqlite


class HintCache(TestCase):
    def setUp(self):
        path=Path(self.enterContext(TemporaryDirectory()))/'auth.db'
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=path,SERVICE_ENCRYPTION_KEY='x'*40))
        auth.initialize_store()
        store.initialize_store()

    def test_legacy_recreation_backup_ttl_bounds_and_corrupt_cache(self):
        def verify():
            _verify_sqlite(config.AUTH_DB_PATH,check_restore_compatibility=True)
        row=('a'*64,'b'*64,32,100)
        with closing(store._connect()) as db,db:
            db.execute(f'DROP TABLE {h.TABLE}')
        verify()
        store.initialize_store();store.initialize_store()
        with patch.object(h,'LIMIT',2),patch.object(h.time,'time',return_value=100000):
            h.save([row,('c'*64,'d'*64,0,0),('e'*64,'f'*64,0,0)],[])
            with closing(store._connect()) as db:
                self.assertEqual(db.execute(f'SELECT count(*) FROM {h.TABLE}').fetchone()[0],2)
            self.assertEqual(h.load([row[0]])[row[0]],(*row[1:],100000))
            verify()
        with patch.object(h.time,'time',return_value=100000+h.TTL+1):
            self.assertFalse(h.load([row[0]]))
            store.initialize_store()
            with closing(store._connect()) as db:
                self.assertEqual(db.execute(f'SELECT count(*) FROM {h.TABLE}').fetchone()[0],0)
        with closing(store._connect()) as db,db:
            db.execute(f'DROP TABLE {h.TABLE}')
            db.execute(f'CREATE TABLE {h.TABLE}(old INTEGER)')
        store.initialize_store()
        h.save([row],[])
        self.assertFalse(h.load([row[0]]))
