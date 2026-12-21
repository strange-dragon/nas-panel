"""Minimal, read-only admin access to recent service audit events."""
from __future__ import annotations

import asyncio
from contextlib import closing
import re
import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import auth, config

router = APIRouter()
AUDIT_PATH = "/api/admin/audit"
_DEFAULT_LIMIT = 50
_MAX_LIMIT = 100
_MAX_SQLITE_ID = 2**63 - 1
_DECIMAL = re.compile(r"[1-9][0-9]{0,18}")
_ACTOR = re.compile(r"[0-9a-f]{64}")
_SERVICE = re.compile(r"[0-9a-f]{32}")
_ACTIONS = frozenset({
    "service.create", "service.update", "service.delete",
    "service.credentials.user", "service.credentials.shared",
    "provision.bundle.preflight", "provision.bundle.apply",
})
# Do not select details_json or join the service/user tables. Bound text even
# if an older record contains malformed fields.
_CREATED_AT = ("CASE WHEN typeof(created_at) = 'integer' AND created_at BETWEEN 0 AND 253402300799 "
               "THEN created_at END")
_FIELDS = f"""
    SELECT id, substr(actor_id, 1, 65), substr(action, 1, 64),
           substr(service_id, 1, 33), {_CREATED_AT}
    FROM service_audit_events WHERE id > 0
"""


def _audit_error(code: str, status_code: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status_code, headers={"cache-control": "no-store"})


def audit_unavailable() -> JSONResponse:
    return _audit_error("audit_unavailable", 503)


def _query_number(values: list[str], upper: int) -> int | None:
    if not values:
        return None
    if len(values) != 1 or not _DECIMAL.fullmatch(values[0]):
        raise ValueError("invalid audit pagination")
    number = int(values[0])
    if number > upper:
        raise ValueError("invalid audit pagination")
    return number


def _safe_id(value: object, shape: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and shape.fullmatch(value) else None


def _read_page(limit: int, before: int | None, include_record_bounds: bool = False) -> dict:
    # Integer-primary-key keyset paging: a bounded query with no OFFSET,
    # total-count scan, new index, or change to existing audit retention.
    statement, parameters = _FIELDS, (limit + 1,)
    if before is not None:
        statement += " AND id < ?"
        parameters = (before, limit + 1)
    statement += " ORDER BY id DESC LIMIT ?"
    uri = f"{config.AUTH_DB_PATH.absolute().as_uri()}?mode=ro"
    read_bounds = include_record_bounds and before is None
    record_bounds = None
    with closing(sqlite3.connect(uri, uri=True, timeout=0.075)) as db:
        if read_bounds:
            db.execute("BEGIN")
        rows = db.execute(statement, parameters).fetchall()
        if read_bounds and rows:
            # The head page already supplies the newest row by id. When it
            # cannot also supply the oldest, seek to that end of the same read
            # snapshot using the existing primary key. Do not skip bad dates.
            first = rows[-1][-1]
            if len(rows) > limit:
                first = db.execute(
                    f"SELECT {_CREATED_AT} FROM service_audit_events WHERE id > 0 ORDER BY id ASC LIMIT 1"
                ).fetchone()[0]
            record_bounds = {"first_written_at": first, "last_written_at": rows[0][-1]}
    events = [{
        "id": str(identifier),
        "actor_id": _safe_id(actor, _ACTOR),
        "action": action if isinstance(action, str) and action in _ACTIONS else "unknown",
        "service_id": _safe_id(service, _SERVICE),
        "created_at": created_at,
    } for identifier, actor, action, service, created_at in rows[:limit]]
    page = {
        "events": events,
        "count": len(events),
        "next_before": events[-1]["id"] if len(rows) > limit else None,
    }
    if read_bounds:
        page["record_bounds"] = record_bounds
    return page


@router.get(AUDIT_PATH)
async def list_audit_events(request: Request):
    user = request.state.user
    if user.get("role") != "admin":
        return _audit_error("admin_required", 403)
    expected_user = request.headers.get("X-NAS-User-ID")
    if expected_user is not None and expected_user != user["id"]:
        return _audit_error("audit_user_mismatch", 409)
    try:
        limit = _query_number(request.query_params.getlist("limit"), _MAX_LIMIT) or _DEFAULT_LIMIT
        before = _query_number(request.query_params.getlist("before"), _MAX_SQLITE_ID)
        bounds = request.query_params.getlist("include_record_bounds")
        if bounds and (bounds != ["1"] or before is not None):
            raise ValueError("invalid audit bounds request")
    except ValueError:
        return _audit_error("invalid_audit_pagination", 400)

    try:
        page = await asyncio.to_thread(_read_page, limit, before, bool(bounds))
        current = await asyncio.to_thread(
            auth.session_user, request.cookies.get(auth.SESSION_COOKIE), read_only=True,
        )
    except (OSError, sqlite3.Error):
        return audit_unavailable()
    if current != user:
        return _audit_error("unauthorized", 401)
    return JSONResponse(page)
