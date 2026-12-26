"""Read a deployment-specified, versioned inventory. No host discovery or network I/O."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
import re
import stat
from typing import Any

from .docker_hints import valid_hint, display_port

MAX_BYTES = 4 * 1024 * 1024
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")


def _fields(obj, names):
    if not isinstance(obj, dict) or obj.keys() != names:
        raise ValueError("unexpected fields")


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("repeated fields")
    return result


def _validate(doc: Any, now: datetime) -> str:
    _fields(doc, {"schema_version", "sampled_at", "truncated", "containers"})
    if type(doc["schema_version"]) is not int or doc["schema_version"] not in (1, 2, 3, 4) or type(doc["truncated"]) is not bool:
        raise ValueError("unsupported snapshot")
    stamp = doc["sampled_at"]
    if not isinstance(stamp, str) or not STAMP.fullmatch(stamp):
        raise ValueError("invalid timestamp")
    age = (now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).total_seconds()
    if age < -30:
        raise ValueError("invalid timestamp")
    rows = doc["containers"]
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError("invalid containers")
    seen = set()
    for row in rows:
        _fields(row, {"name", "project", "service", "state", "ports"} | ({"hint"} if doc["schema_version"] >= 2 else set()) | ({"cpu", "mem"} if doc["schema_version"] >= 3 else set()))
        for k in ("name", "project", "service"):
            value = row[k]
            if k != "name" and value is None:
                continue
            if not isinstance(value, str) or not NAME.fullmatch(value):
                raise ValueError("invalid name")
        if row["name"] in seen or (row["service"] and not row["project"]):
            raise ValueError("inconsistent container")
        seen.add(row["name"])
        if row["state"] not in ("running", "stopped") or not isinstance(row["ports"], list) or len(row["ports"]) > 128:
            raise ValueError("invalid container")
        ports = set()
        for p in row["ports"]:
            _fields(p, {"host_port", "container_port", "protocol", "binding"})
            if (p["protocol"] != "tcp" or p["binding"] not in ("any", "loopback", "specific") or
                    any(type(p[k]) is not int or not 1 <= p[k] <= 65535 for k in ("host_port", "container_port"))):
                raise ValueError("invalid mapping")
            key = (p["host_port"], p["container_port"], p["binding"])
            if key in ports:
                raise ValueError("duplicate mapping")
            ports.add(key)
        if doc["schema_version"] >= 3:
            cpu, mem = row["cpu"], row["mem"]
            if cpu is not None and (type(cpu) not in (int,float) or not math.isfinite(cpu) or not 0 <= cpu <= 102400):
                raise ValueError("invalid CPU metric")
            if mem is not None and (type(mem) is not int or not 0 <= mem <= 2**33):
                raise ValueError("invalid memory metric")
            if row["state"] == "stopped" and (cpu is not None or mem is not None):
                raise ValueError("stopped metrics inconsistent")
        if not valid_hint(row.get("hint"), row["ports"], extended=doc["schema_version"] >= 4):
            raise ValueError("invalid service hint")
    return "stale" if age > 180 else "ready"


def read(path: str) -> tuple[str, dict | None]:
    # Deployment owns the path and directory, never a request parameter. Open once,
    # reject a non-regular file, and cap bytes even if its reported size changes.
    if not os.path.isabs(path):
        return "unreachable", None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= MAX_BYTES:
                return "unreachable", None
            with os.fdopen(fd, "rb", closefd=False) as f:
                raw = f.read(MAX_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) != meta.st_size:
            return "unreachable", None
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
        state = _validate(doc, datetime.now(timezone.utc))
        return state, doc if state == "ready" else None
    except (OSError, ValueError, OverflowError, RecursionError):
        return "unreachable", None


def inventory(path: str) -> dict:
    state, doc = read(path)
    if doc is None:
        return {"state": state, "containers": [], "truncated": False}
    rows = [{k: row[k] for k in ("name", "project", "service", "ports")} for row in doc["containers"]
            if row["state"] == "running" and (row["project"] or row["ports"])]
    rows.sort(key=lambda r: (r["project"] or "", r["service"] or "", r["name"]))
    return {"state": state, "containers": rows, "truncated": doc["truncated"]}


def summary(path: str, *, full: bool = False) -> dict:
    state, doc = read(path)
    if doc is None:
        return {"state": state, "scope": "snapshot", "containers": []}
    rows = doc["containers"]
    result = {"state": "partial" if doc["truncated"] else "healthy", "scope": "snapshot", "containers": [
        {"id": r["name"], "name": r["name"], "state": r["state"], "cpu": r.get("cpu"), "mem": r.get("mem"),
         "port": display_port(r["ports"],r.get("hint"))} for r in (rows if full else rows[:24])]}
    if len(rows) > 24:
        result["stopped"] = [{"id": row["name"], "name": row["name"], "state": "stopped"}
                             for row in rows if row["state"] == "stopped"]
    if doc["truncated"]:
        return result  # Never present partial counts as complete.
    projects = {}
    for row in rows:
        if row["project"]:
            p = projects.setdefault(row["project"], {"name": row["project"], "total": 0, "running": 0})
            p["total"] += 1
            p["running"] += int(row["state"] == "running")
    result["counts"] = {"containers_total": len(rows), "running_containers": sum(r["state"] == "running" for r in rows),
                        "compose_projects": len(projects), "unmanaged_containers": sum(r["project"] is None for r in rows)}
    result["compose_projects"] = sorted(projects.values(), key=lambda p: p["name"])[:24]
    return result
