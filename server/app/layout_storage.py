"""Durable per-account layout with a single atomic revision/document pair."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile
from typing import Iterator

from .contracts import LayoutInput

_REVISION = "_nas_panel_layout_version"
UNCONFIGURED_ETAG = '"layout-unconfigured"'


def read_layout(path: Path) -> tuple[dict, str]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {"groups": None, "services": None}, UNCONFIGURED_ETAG
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Invalid stored layout")
    revision = payload.pop(_REVISION, None)
    if not isinstance(revision, str) or len(revision) != 32 or any(c not in "0123456789abcdef" for c in revision):
        # Existing bare layout.json files remain readable without migration.
        revision = hashlib.sha256(raw).hexdigest()
    return LayoutInput.model_validate(payload).model_dump(exclude_unset=True), f'"layout-{revision}"'


@contextmanager
def lock_layout(path: Path) -> Iterator[None]:
    # Keep the lock inode stable while the data file is atomically replaced.
    descriptor = os.open(path.with_name(".layout.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def replace_layout(path: Path, data: dict) -> str:
    revision = secrets.token_hex(16)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".layout-", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump({**data, _REVISION: revision}, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        return f'"layout-{revision}"'
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
