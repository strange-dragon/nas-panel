"""Read-only validation shared by migrations, readiness and staged restore."""


def validate_sso_revision(db, *, check_rows=True):
    fields = {r[1]: r for r in db.execute("PRAGMA table_xinfo(services)")}
    column = fields.get("sso_revision")
    if (column is None or column[2].upper() != "INTEGER" or column[3] != 1
            or column[4] != "1" or column[5] != 0 or column[6] != 0 or "revision" not in fields):
        raise ValueError("SQLite service schema is incompatible: missing or invalid SSO revision column")
    if check_rows and db.execute("""SELECT 1 FROM services WHERE typeof(revision)!='integer'
            OR typeof(sso_revision)!='integer' OR NOT (1<=sso_revision AND sso_revision<=revision
            AND revision<9007199254740992) LIMIT 1""").fetchone():
        raise ValueError("SQLite service schema is incompatible: invalid SSO revision")
