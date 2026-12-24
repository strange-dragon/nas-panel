"""Local readiness checks, separate from process liveness."""
from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import auth

router = APIRouter()
PROBE_PATHS = frozenset({"/api/health", "/api/ready"})
_PROBE_TIMEOUT = 0.25
_CACHE_TTL = 2.0
_SQLITE_BUSY_TIMEOUT = 0.075
_REQUIRED_TABLES = frozenset({
    "auth_sessions", "oidc_flows", "services", "service_user_credentials",
    "panel_shared_download_grants","panel_shared_download_events","service_favorites", "service_audit_events", "service_credential_epochs",
})


def _database_issue(path: Path) -> str | None:
    # SQLITE_OPEN_READONLY prevents creating a missing DB, initializing tables,
    # or modifying records. Check only schema names, not account data.
    try:
        uri = f"{path.absolute().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=_SQLITE_BUSY_TIMEOUT)) as connection:
            tables = {name for (name,) in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table'"
            )}
            if not _REQUIRED_TABLES.union({"nas_service_schema"}).issubset(tables):return "database_uninitialized"
            if connection.execute("SELECT id,version FROM nas_service_schema").fetchall()!=[(1,5)]:return "database_uninitialized"
            from .shared_download_schema import schema
            try:
                from .sso_revision_schema import validate_sso_revision
                validate_sso_revision(connection,check_rows=False)
                from .shared_download_schema import validate_download_revision
                validate_download_revision(connection,check_rows=False)
                schema(connection,required=True,check_rows=False)
            except ValueError:return "database_uninitialized"
    except (OSError, ValueError, sqlite3.Error):
        return "database_unavailable"
    return None


class ReadinessProbe:
    """Check on demand, coalesce requests, and do not queue behind stalling I/O."""

    def __init__(self, path: Path):
        self._path = path
        self._probe: asyncio.Task[str | None] | None = None
        self._cached: tuple[float, str | None] | None = None

    async def _refresh(self) -> str | None:
        issue = await asyncio.to_thread(_database_issue, self._path)
        self._cached = (time.monotonic() + _CACHE_TTL, issue)
        return issue

    async def issue(self) -> str | None:
        if self._cached is not None and time.monotonic() < self._cached[0]:
            return self._cached[1]
        if self._probe is None or self._probe.done():
            self._probe = asyncio.create_task(self._refresh())
        try:
            # Timing out or disconnecting one HTTP client must not cancel the
            # shared task or let requests queue up more filesystem workers.
            return await asyncio.wait_for(asyncio.shield(self._probe), timeout=_PROBE_TIMEOUT)
        except TimeoutError:
            return "database_unavailable"


@router.get("/api/health")
async def health():
    """Liveness endpoint; does not require OIDC or an initialized database."""
    return JSONResponse({"ok": True})


@router.get("/api/ready")
async def ready(request: Request):
    probe: ReadinessProbe | None = getattr(request.app.state, "readiness", None)
    if probe is None:
        issue = "initializing"
    elif not auth.is_configured():
        issue = "authentication_unconfigured"
    else:
        issue = await probe.issue()
    if issue:
        return JSONResponse({"ok": False, "reason": issue}, status_code=503)
    return JSONResponse({"ok": True})
