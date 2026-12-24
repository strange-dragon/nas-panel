"""Optional extension; no marker or data in older backups. Pure stdlib."""

GRANTS = "panel_shared_download_grants"
EVENTS = "panel_shared_download_events"
_SCHEMA = {
    GRANTS: "(service_id TEXT PRIMARY KEY NOT NULL, revision INTEGER NOT NULL, grant_id TEXT NOT NULL)",
    EVENTS: "(id TEXT PRIMARY KEY NOT NULL, service_id TEXT NOT NULL, revision INTEGER NOT NULL, grant_id TEXT NOT NULL, at INTEGER NOT NULL)",
}


def schema(db, *, initialize=False, required=False, check_rows=True):
    names = tuple(_SCHEMA)
    existing = dict((r[0], r[1]) for r in db.execute("SELECT name,type FROM sqlite_master WHERE name IN (?,?)", names))
    if not existing:
        if required:raise ValueError("Missing shared observation schema")
        if initialize:
            for name, body in _SCHEMA.items():
                db.execute(f"CREATE TABLE {name} {body}")
        return
    if set(existing) != set(names) or set(existing.values()) != {"table"}:
        raise ValueError("Incomplete shared observation schema")
    for name, body in _SCHEMA.items():
        rows = [tuple(r) for r in db.execute(f"PRAGMA table_xinfo({name})")]
        expected = [(i, cols.split()[0], cols.split()[1], 1, None, int(i == 0),0)
                    for i, cols in enumerate(body[1:-1].split(", "))]
        pk = db.execute("SELECT name FROM pragma_index_list(?) WHERE origin='pk'", (name,)).fetchone()
        keys = [tuple(r) for r in db.execute("SELECT name,coll FROM pragma_index_xinfo(?) WHERE key=1 ORDER BY seqno",(pk[0],))] if pk else []
        if rows != expected or keys != [(expected[0][1], 'BINARY')]:
            raise ValueError("Incompatible shared observation schema")
        # No custom triggers on a table that mediates authorization.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (name,)).fetchone():
            raise ValueError("Unexpected shared observation trigger")
        test = """typeof(revision)!='integer' OR revision NOT BETWEEN 1 AND 9007199254740991 OR typeof(service_id)!='text' OR length(service_id) NOT BETWEEN 1 AND 128
                  OR typeof(grant_id)!='text' OR length(grant_id)!=32 OR grant_id GLOB '*[^0-9a-f]*'"""
        if name == EVENTS:
            test += """ OR typeof(at)!='integer' OR at<=0 OR typeof(id)!='text' OR length(id)!=32 OR id GLOB '*[^0-9a-f]*'"""
        if check_rows and not required and db.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone():
            raise ValueError("Unexpected shared observation data in legacy database")
        if check_rows and db.execute(f"SELECT 1 FROM {name} WHERE {test} LIMIT 1").fetchone():
            raise ValueError("Malformed shared observation state")


def validate_download_revision(db, *, check_rows=True):
    fields = {r[1]: r for r in db.execute("PRAGMA table_xinfo(services)")}
    col = fields.get("download_revision")
    if (not col or tuple(col[2:7]) != ("INTEGER",1,"1",0,0) or "revision" not in fields):
        raise ValueError("SQLite service schema is incompatible: invalid download revision column")
    if check_rows and db.execute("""SELECT 1 FROM services WHERE typeof(revision)!='integer'
            OR typeof(download_revision)!='integer' OR NOT (1<=download_revision AND download_revision<=revision
            AND revision<9007199254740992) LIMIT 1""").fetchone():
        raise ValueError("SQLite service schema is incompatible: invalid download revision")
