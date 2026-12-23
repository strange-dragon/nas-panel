"""Read-only v2 credential epoch checks, shared by startup and offline staging."""
from __future__ import annotations

import sqlite3


def validate_credential_epochs(db: sqlite3.Connection, *, required: bool) -> None:
    table = 'service_credential_epochs'
    obj = db.execute("SELECT type FROM main.sqlite_schema WHERE name=?", (table,)).fetchone()
    if obj is None:
        if required:
            raise ValueError("Missing NAS Panel credential epochs; restore a complete backup")
        return  # genuine legacy database, before the v2 migration
    shape = {r[1]: (r[2].upper(), r[3], r[5], r[6])
             for r in db.execute("PRAGMA main.table_xinfo(service_credential_epochs)")}
    # PRAGMA gives declared type, NOT NULL, PK ordinal and hidden/generated flag.
    expected = {"service_id": ("TEXT", 1, 1, 0), "user_id": ("TEXT", 1, 2, 0),
                "epoch": ("INTEGER", 1, 0, 0)}
    if obj[0] != 'table' or shape != expected:
        raise ValueError("Invalid NAS Panel credential epochs table or composite key")
    pk = db.execute("SELECT name FROM pragma_index_list(?) WHERE origin='pk'", (table,)).fetchone()
    if not pk or [tuple(r) for r in db.execute(
            "SELECT name,coll FROM pragma_index_xinfo(?) WHERE key=1 ORDER BY seqno", (pk[0],)
    )] != [('service_id', 'BINARY'), ('user_id', 'BINARY')]:
        raise ValueError("Invalid NAS Panel credential epochs key collation")
    # SQLite INTEGER affinity alone admits text and floating-point values.
    # Keep the same range used by the allocator and sent exactly to browsers.
    if db.execute("""SELECT 1 FROM main.service_credential_epochs
                     WHERE typeof(epoch) != 'integer' OR epoch NOT BETWEEN 1 AND 9007199254740991
                       OR typeof(service_id) != 'text' OR service_id=''
                       OR typeof(user_id) != 'text' OR user_id='' LIMIT 1""").fetchone():
        raise ValueError("Invalid NAS Panel credential epoch value")
