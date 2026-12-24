"""Opt-in local systemd oneshot. No Docker CLI, listener or third-party modules."""
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import runpy
import signal
import socket
import subprocess
import sys
import tempfile
import time
import math
from datetime import datetime, timezone

# The installed helper sits beside collect.py. In a source checkout use the
# exact same stdlib-only module as the Panel; never load a file from a snapshot.
helper = Path(__file__).resolve().with_name("docker_hints.py")
if not helper.is_file() and tuple(helper.parent.parts[-2:]) == ("deploy", "docker-inventory"):
    helper = helper.parents[2] / "server/app/collectors/docker_hints.py"
_rules = runpy.run_path(str(helper))
infer_hint, valid_hint = _rules["infer_hint"], _rules["valid_hint"]

DIRECTORY = Path("/run/nas-panel-inventory")
SOCKET = "/run/docker.sock"
# The extra record lets us distinguish exactly-full from truncated lists.
LIST_PATH = "/containers/json?all=1&limit=201"
MAX_BODY = 4 * 1024 * 1024
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", re.ASCII)


class LocalEngine(http.client.HTTPConnection):
    def __init__(self, path, timeout=3):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def read_engine(path=SOCKET):
    connection = LocalEngine(path)
    try:
        connection.request("GET", LIST_PATH, headers={"Connection": "close"})
        reply = connection.getresponse()
        if reply.status != 200 or (reply.length is not None and reply.length > MAX_BODY):
            raise ValueError("unavailable inventory")
        raw = reply.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY or (reply.length is not None and reply.length != 0):
            raise ValueError("incomplete or oversized inventory")
        return json.loads(raw)
    finally:
        connection.close()


def name(value):
    return value if isinstance(value, str) and SAFE_NAME.fullmatch(value) else None


def binding(value):
    # Match direct inventory: only explicit, unscoped IP literals are classified.
    if not isinstance(value, str) or not value or "%" in value:
        return None
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return "any" if addr.is_unspecified else "loopback" if addr.is_loopback else "specific"


STATS_LIMIT = 256 * 1024
STATS_COUNT = 8
CONTAINER_ID = re.compile(r"[a-f0-9]{64}", re.ASCII)


def read_stats(container_id, timeout, path=SOCKET):
    if not isinstance(container_id, str) or not CONTAINER_ID.fullmatch(container_id):
        return None
    connection = LocalEngine(path, timeout=timeout)
    try:
        connection.request("GET", f"/containers/{container_id}/stats?stream=false&one-shot=true", headers={"Connection": "close"})
        reply = connection.getresponse()
        if reply.status != 200 or (reply.length is not None and reply.length > STATS_LIMIT):
            return None
        raw = reply.read(STATS_LIMIT + 1)
        if len(raw) > STATS_LIMIT or (reply.length is not None and reply.length != 0):
            return None
        return json.loads(raw)
    except (ValueError, OSError, http.client.HTTPException, RecursionError):
        return None
    finally:
        connection.close()


def resource_metrics(stats):
    """Only export validated CPU percentage and RAM MiB, never raw engine statistics."""
    cpu = mem = None
    if not isinstance(stats, dict):
        return cpu, mem
    try:
        current = stats.get("cpu_stats") or {}
        previous = stats.get("precpu_stats") or {}
        cur = current["cpu_usage"]["total_usage"]
        pre = previous["cpu_usage"]["total_usage"]
        sys_cur, sys_pre = current["system_cpu_usage"], previous["system_cpu_usage"]
        cores = current.get("online_cpus") or len(current["cpu_usage"].get("percpu_usage") or [])
        if all(type(n) is int for n in (cur,pre,sys_cur,sys_pre,cores)) and 0 <= pre <= cur and 0 < sys_pre < sys_cur and 1 <= cores <= 1024:
            value = (cur-pre)/(sys_cur-sys_pre)*cores*100
            if math.isfinite(value) and 0 <= value <= cores*100:
                cpu=round(value,1)
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        pass
    try:
        usage = (stats.get("memory_stats") or {}).get("usage")
        if type(usage) is int and 0 <= usage <= 2**53:
            mem = round(usage / (1024*1024))
    except (AttributeError, TypeError, OverflowError):
        pass
    return cpu, mem


def collect_metrics(rows, deadline):
    result = {}
    # Cap total extra work; a slow daemon must not block the base inventory or wake it.
    for row in rows[:200]:
        if len(result) >= STATS_COUNT or time.monotonic() >= deadline:
            break
        if not isinstance(row, dict) or row.get("State") != "running" or not isinstance(row.get("Names"), list):
            continue
        cname = next((n for n in (name(v.removeprefix("/")) for v in row["Names"] if isinstance(v,str)) if n), None)
        cid = row.get("Id")
        if not cname or not isinstance(cid, str) or not CONTAINER_ID.fullmatch(cid) or cname in result:
            continue
        remaining = deadline - time.monotonic()
        if remaining <= .05:
            break
        result[cname] = resource_metrics(read_stats(cid, min(.35, remaining)))
    return result


def make_snapshot(rows, sampled_at, metrics=None):
    if not isinstance(rows, list):
        raise ValueError("expected container list")
    truncated = len(rows) > 200
    records = {}
    for row in rows[:200]:
        if not isinstance(row, dict) or not isinstance(row.get("Names"), list):
            raise ValueError("invalid inventory record")
        # Linked aliases can contain another slash; never use IDs as names.
        names = [name(n.removeprefix("/")) for n in row["Names"] if isinstance(n, str)]
        cname = next((n for n in names if n), None)
        if not cname or cname in records:
            truncated = True
            continue
        labels = row.get("Labels") or {}
        if not isinstance(labels, dict):
            raise ValueError("invalid inventory labels")
        project = name(labels.get("com.docker.compose.project"))
        service = name(labels.get("com.docker.compose.service")) if project else None
        if not isinstance(row.get("State"), str):
            raise ValueError("invalid inventory state")
        ports = set()
        mappings = row.get("Ports") or []
        if not isinstance(mappings, list):
            raise ValueError("invalid inventory ports")
        for mapping in mappings:
            if not isinstance(mapping, dict):
                raise ValueError("invalid inventory port")
            if mapping.get("Type") != "tcp" or "PublicPort" not in mapping:
                continue
            host, container = mapping["PublicPort"], mapping.get("PrivatePort")
            scope = binding(mapping.get("IP"))
            if (not all(type(n) is int and 1 <= n <= 65535 for n in (host, container))
                    or scope is None):
                truncated = True
                continue
            item = (host, container, scope)
            if len(ports) == 128 and item not in ports:
                truncated = True
                continue
            ports.add(item)
        records[cname] = {
            "name": cname, "project": project, "service": service,
            "state": "running" if row["State"] == "running" else "stopped",
            "ports": [{"host_port": h, "container_port": c, "protocol": "tcp", "binding": s}
                      for h, c, s in sorted(ports)],
        }
        hint = infer_hint(row)
        records[cname]["hint"] = hint if valid_hint(hint, records[cname]["ports"], extended=True) else None
        if metrics is not None:
            cpu, mem = metrics.get(cname, (None, None)) if row["State"] == "running" else (None, None)
            records[cname].update(cpu=cpu,mem=mem)
    version = 3 if metrics is not None else 2
    if any(r["hint"] and r["hint"].keys() - {"adapter", "ipv4", "ipv6", "hostname"} for r in records.values()):
        version = 4  # Extra discovery fields only; metrics remain optional at collection time.
        for record in records.values():
            record.setdefault("cpu", None)
            record.setdefault("mem", None)
    return {"schema_version": version, "sampled_at": sampled_at, "truncated": truncated,
            "containers": [records[n] for n in sorted(records)]}


def write_snapshot(directory, snapshot):
    payload = json.dumps(snapshot, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"
    if len(payload) > MAX_BODY:
        raise ValueError("oversized snapshot")
    # RuntimeDirectory belongs to the collector; no user-controlled path components.
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".inventory-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(payload)
            output.flush()
            os.fchmod(output.fileno(), 0o640)
        os.replace(tmp, directory / "inventory.json")
    finally:
        Path(tmp).unlink(missing_ok=True)


def main():
    started = time.monotonic()
    # A socket can be listening while dockerd is stopped. Don't intentionally wake it.
    # No docker.service/.socket Wants/Requires; production input is not configurable.
    status = subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", "docker.service"],
                            timeout=2, check=False)
    if status.returncode != 0:
        return
    rows = read_engine()
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    # The exporter writes schema v2 unless explicitly upgraded to resource stats.
    # Older deployed consumers still work without modification.
    metrics = collect_metrics(rows, min(started + 5.8, time.monotonic() + 1.8)) if os.getenv("NAS_PANEL_INVENTORY_STATS") == "1" else None
    write_snapshot(DIRECTORY, make_snapshot(rows, stamp, metrics))


if __name__ == "__main__":
    def deadline(_signum, _frame):
        raise TimeoutError("deadline")
    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(7)  # total deadline, including chunked responses
    try:
        main()
    except (ValueError, OSError, http.client.HTTPException, subprocess.SubprocessError, RecursionError):
        sys.exit("Docker inventory unavailable; previous sample retained.")
