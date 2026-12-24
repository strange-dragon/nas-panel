"""Optional, bounded Panel-local outbox. Not a runtime authorization source."""
import json
import re
from . import sso_enrollment_io as io

TABLE = """CREATE TABLE sso_enrollment_requests (
    candidate_id TEXT PRIMARY KEY NOT NULL, request_id TEXT NOT NULL UNIQUE,
    expected_revision INTEGER NOT NULL, verb TEXT NOT NULL, groups_json TEXT NOT NULL,
    actor_id TEXT NOT NULL, queued INTEGER NOT NULL CHECK(queued IN (0,1)),
    created_at INTEGER NOT NULL)"""


def validate(db, *, create=False, check_rows=False):
    row = db.execute("SELECT type,sql FROM main.sqlite_schema WHERE name='sso_enrollment_requests'").fetchone()
    if row is None:
        if create:
            db.execute(TABLE)
        return create
    if (row[0] != 'table' or row[1] != TABLE or db.execute("""SELECT 1 FROM main.sqlite_schema
            WHERE tbl_name='sso_enrollment_requests' AND (type='trigger' OR (type='index' AND sql IS NOT NULL)) LIMIT 1""").fetchone()):
        raise ValueError("Invalid NAS Panel enrollment journal schema")
    if check_rows:
        rows = db.execute("SELECT * FROM main.sso_enrollment_requests LIMIT 257")
        for i, row in enumerate(rows):
            cid,rid,rev,verb,gs,actor,queued,created = tuple(row)
            if (i >= 256 or not io.identifier(cid) or not io.identifier(rid) or not io.revision(rev)
                    or verb not in ("create", "update", "retire", "reenroll") or not isinstance(gs, str) or len(gs)>1024
                    or not isinstance(actor, str) or not re.fullmatch(r"[a-f0-9]{64}", actor)
                    or type(queued) is not int or queued not in (0, 1) or type(created) is not int or created < 0):
                raise ValueError("Invalid NAS Panel enrollment journal entry")
            groups = json.loads(gs)
            if not io.valid_groups(groups) or (verb=="retire") != (not groups):
                raise ValueError("Invalid NAS Panel enrollment journal groups")
    return True
