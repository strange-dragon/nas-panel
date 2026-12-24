"""Disposable lookup hints, not a source of truth or authorization.

Only keyed digests and two page offsets are retained. A cached row alone must
never render 'matched'. Losing/resetting these rows just restarts the search.
"""
from __future__ import annotations

from contextlib import closing
import hmac
import json
import sqlite3
import time

from .. import config

TTL = 86400
LIMIT = 2048
TABLE = "panel_media_import_hints"


_CREATE = f"""CREATE TABLE {TABLE} (
        ref TEXT PRIMARY KEY NOT NULL, file_key TEXT NOT NULL, file_start INTEGER NOT NULL,
        lib_start INTEGER NOT NULL, seen INTEGER NOT NULL) WITHOUT ROWID"""
_INDEX = "panel_import_hint_seen"
_INDEX_SQL = f"CREATE INDEX {_INDEX} ON {TABLE}(seen)"


def _usable(db):
    # Optional cache from a backup or older build is not an authority. Skip
    # unexpected shapes/auxiliary objects instead of writing through them.
    rows=db.execute("SELECT name,sql FROM sqlite_schema WHERE tbl_name=?",(TABLE,)).fetchall()
    return {r[0]:r[1] for r in rows} in ({TABLE:_CREATE}, {TABLE:_CREATE,_INDEX:_INDEX_SQL})


def initialize(db):
    try:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name=?",(TABLE,)).fetchone():
            db.execute(_CREATE)
        if _usable(db):
            db.execute(_INDEX_SQL.replace("CREATE INDEX ","CREATE INDEX IF NOT EXISTS ",1))
            _prune(db,int(time.time()))
    except sqlite3.Error:
        pass  # optional schema must not make the primary database unbootable


def _prune(db, now):
    db.execute(f"DELETE FROM {TABLE} WHERE seen NOT BETWEEN ? AND ?",(now-TTL,now))
    db.execute(f"DELETE FROM {TABLE} WHERE ref IN (SELECT ref FROM {TABLE} ORDER BY seen DESC,ref LIMIT -1 OFFSET ?)",(LIMIT,))


def key(*values):
    secret = config.SERVICE_ENCRYPTION_KEY
    if len(secret) < 32:
        return ""
    return hmac.digest(secret.encode(), b"nas-panel/import-hint/v1\0"+json.dumps(
        values,separators=(",",":"),sort_keys=True).encode(), "sha256").hex()


def load(refs):
    refs = [v for v in refs if v]
    if not refs:
        return {}
    now = int(time.time())
    try:
        with closing(sqlite3.connect(config.AUTH_DB_PATH,timeout=.015)) as db:
            if not _usable(db):
                return {}
            rows = db.execute(f"SELECT ref,file_key,file_start,lib_start,seen FROM {TABLE}"
                              f" WHERE ref IN ({','.join('?' for _ in refs)}) AND seen BETWEEN ? AND ?",
                              [*refs,now-TTL,now])
            return {ref:(file_key,f,lib,seen) for ref,file_key,f,lib,seen in rows
                    if type(f) is int and type(lib) is int and 0<=f<=1048576 and 0<=lib<=2147480000
                    and isinstance(file_key,str) and len(file_key)==64}
    except sqlite3.Error:
        return {}


def save(upserts, drops):
    if not upserts and not drops:
        return
    now=int(time.time())
    try:
        with closing(sqlite3.connect(config.AUTH_DB_PATH,timeout=.015)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not _usable(db):
                return
            # Compare-and-delete: a slow failed lookup cannot delete a newer hint.
            db.executemany(f"DELETE FROM {TABLE} WHERE ref=? AND file_key=? AND file_start=? AND lib_start=? AND seen=?",drops)
            db.executemany(f"""INSERT INTO {TABLE} VALUES (?,?,?,?,?)
                ON CONFLICT(ref) DO UPDATE SET file_key=excluded.file_key,file_start=excluded.file_start,
                lib_start=excluded.lib_start,seen=excluded.seen""",[(*row,now) for row in upserts])
            _prune(db,now)
    except sqlite3.Error:
        pass  # busy/read-only DB: live verification still works
