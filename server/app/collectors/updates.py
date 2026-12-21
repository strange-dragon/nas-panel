"""Read-only package visibility from the Panel process's OS and local package indexes."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import time
from typing import Any

from .. import config, runtime_settings

_cache: dict[str, Any] = {}
_cache_at = 0.0
_TTL = 1800.0
_ARCH = {"arch", "cachyos", "endeavouros", "manjaro", "artix", "garuda"}
_DEBIAN = {"debian", "ubuntu", "linuxmint", "pop", "devuan", "raspbian", "kali"}
_PACMAN_DB_ROOT = Path("/var/lib/pacman")
_MAX_INDEX_AGE = 7 * 24 * 60 * 60
_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,79}$")
_UPGRADE = re.compile(r"^([A-Za-z0-9@._+-]+)\s+\S+\s+->\s+\S+(?:\s+(\[ignored\]))?$")


def _provider() -> str | None:
    try:
        info = platform.freedesktop_os_release()
    except OSError:
        return None
    identifiers = {info.get("ID", "").lower(), *info.get("ID_LIKE", "").lower().split()}
    if identifiers & _ARCH:
        return "pacman"
    if identifiers & _DEBIAN:
        return "apt"
    return None


def _run(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "LC_ALL": "C"})
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None


def _output(argv: list[str], timeout: float) -> str | None:
    result = _run(argv, timeout)
    if result is not None and result.returncode == 0 and not result.stderr.strip():
        return result.stdout
    return None


def _apt_result() -> dict[str, Any] | None:
    result = _run(["apt", "list", "--upgradable"], 10.0)
    # Apt may warn that its CLI is unstable; keep successful output as before.
    if result is None or result.returncode != 0:
        return None
    lines = [ln for ln in result.stdout.splitlines() if "/" in ln and "[upgradable" in ln]
    packages = [{"name": ln.split("/")[0].strip(), "security": bool(re.search(r"security", ln, re.I))}
                for ln in lines]
    return {"total": len(packages), "security": sum(int(row["security"]) for row in packages),
            "sample": packages[:8], "provider": "apt", "index_status": "age_unknown"}


def _oldest_pacman_index() -> float | None:
    db_path = _output(["pacman-conf", "DBPath"], 3.0)
    # Do not follow a custom package database directory that could be on another mount.
    if db_path is None or Path(db_path.strip()) != _PACMAN_DB_ROOT:
        return None
    repo_list = _output(["pacman-conf", "--repo-list"], 3.0)
    repos = set(repo_list.split()) if repo_list else set()
    if not 1 <= len(repos) <= 64 or any(not _REPO.fullmatch(name) for name in repos):
        return None
    try:
        sync = _PACMAN_DB_ROOT / "sync"
        for directory in (*reversed(_PACMAN_DB_ROOT.parents), _PACMAN_DB_ROOT, sync):
            if not stat.S_ISDIR(directory.lstat().st_mode):
                return None
        stats = [(sync / (name + ".db")).lstat() for name in repos]
        if any(not stat.S_ISREG(info.st_mode) or info.st_size == 0 for info in stats):
            return None
        return min(info.st_mtime for info in stats)
    except OSError:
        return None


def _pacman_result(now: float) -> dict[str, Any] | None:
    oldest = _oldest_pacman_index()
    if oldest is None:
        return None
    # This is the oldest local repository file's mtime, not a claim about remote packages.
    checked = datetime.fromtimestamp(oldest, tz=timezone.utc).isoformat()
    if now - oldest >= _MAX_INDEX_AGE or oldest > now + 300:
        return {"total": None, "security": None, "sample": [], "provider": "pacman",
                "index_status": "stale", "oldest_index_at": checked}

    result = _run(["pacman", "--dbpath", str(_PACMAN_DB_ROOT), "-Qu", "--color", "never"], 10.0)
    if result is None or result.stderr.strip():
        return None
    if result.returncode != 0 and (result.returncode != 1 or result.stdout.strip()):
        return None
    # Pacman 7.1 pacman_query(): exit 1 also means no package matched the query.
    # Require an intact configured cache plus empty stdout/stderr to accept that case.
    packages = []
    for ln in result.stdout.splitlines():
        if not ln.strip():
            continue
        item = _UPGRADE.fullmatch(ln.strip())
        if not item:
            return None
        if not item[2]:  # Held/ignored packages aren't candidates for the normal upgrade.
            packages.append({"name": item[1], "security": None})
    return {"total": len(packages), "security": None, "sample": packages[:8], "provider": "pacman",
            "index_status": "local", "oldest_index_at": checked}


def read_updates() -> dict[str, Any] | None:
    global _cache, _cache_at
    if not runtime_settings.get_bool("UPDATES_ENABLE", config.UPDATES_ENABLE) or platform.system() != "Linux":
        return None
    provider = _provider()
    if provider is None:
        return None
    tick = time.monotonic()
    if _cache.get("provider") == provider and tick - _cache_at < _TTL:
        return _cache
    result = _pacman_result(time.time()) if provider == "pacman" else _apt_result()
    if result is not None:
        _cache = result
        _cache_at = tick
    return result
