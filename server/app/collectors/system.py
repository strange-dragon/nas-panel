"""系统指标采集：CPU / 内存 / 网络 / 存储 / 温度。

对齐原 nas-panel-bff.mjs 的数据契约：
- read_cpu() -> int | None   百分比
- read_mem() -> {used, total} GB 或 None
- read_net() -> {down, up} MB/s
- read_storage() -> {raid, pools:[{id,name,used,total,unit,warn}]} 或 None
"""
from __future__ import annotations

import os
import re
import stat
import time
from collections import deque
from typing import Any

import psutil

from .. import config

MB = 1024 * 1024
GB = 1024 ** 3

# 历史窗口与上一采样点，模块级状态（与 BFF 一致）
HISTORY = 40
_cpu_hist: list[int] = []
_net_hist: list[float] = []

# Long-range charts are served from a bounded in-process ring buffer. We retain
# one point every 15 seconds for up to seven days, rather than fabricating
# longer windows by stretching the short live series.
_METRIC_INTERVAL = 15.0
_METRIC_RETENTION = 7 * 24 * 60 * 60
_metric_history: deque[tuple[float, int | None, float | None]] = deque(
    maxlen=int(_METRIC_RETENTION / _METRIC_INTERVAL) + 1
)
_metric_last_tick = 0.0
_prev_cpu: tuple[int, int] | None = None  # (idle, total) 累计节拍
_prev_net: tuple[dict[str, tuple[int, int]], float] | None = None  # counters by NIC, monotonic time


def read_cpu() -> int | None:
    """CPU 使用率。psutil.cpu_times_percent 内部已做增量，但为贴合原语义用 cpu_times 差分。"""
    global _prev_cpu
    try:
        t = psutil.cpu_times()
        idle = int(t.idle + getattr(t, "iowait", 0))
        total = int(sum(t)) or 1
    except Exception:
        return None
    cur = (idle, total)
    if _prev_cpu is None:
        _prev_cpu = cur
        return None
    d_idle = cur[0] - _prev_cpu[0]
    d_total = cur[1] - _prev_cpu[1]
    _prev_cpu = cur
    if d_total <= 0:
        return None
    return max(0, min(100, round((1 - d_idle / d_total) * 100)))


def read_mem() -> dict[str, float] | None:
    try:
        vm = psutil.virtual_memory()
        return {"used": round(vm.used / GB, 1), "total": round(vm.total / GB, 1)}
    except Exception:
        return None


def read_net() -> dict[str, float] | None:
    """Read the selected NICs (or the old non-loopback total) without inventing rates."""
    global _prev_net
    try:
        counters = psutil.net_io_counters(pernic=True, nowrap=False)
        names = config.NET_INTERFACES or tuple(name for name in counters if name != "lo")
        # A missing selection never silently switches to a different device or to a bridge.
        if not names or any(name not in counters for name in names):
            _prev_net = None
            return None
        current = {name: (counters[name].bytes_recv, counters[name].bytes_sent) for name in names}
        if any(type(value) is not int or value < 0 for pair in current.values() for value in pair):
            _prev_net = None
            return None
    except Exception:
        _prev_net = None
        return None

    tick = time.monotonic()
    previous = _prev_net
    _prev_net = (current, tick)
    if previous is None:
        return None
    last, when = previous
    elapsed = tick - when
    if elapsed <= 0 or current.keys() != last.keys():
        return None
    deltas = [(rx - last[name][0], tx - last[name][1]) for name, (rx, tx) in current.items()]
    # A reset on one NIC makes this interval invalid even if another NIC masks it in the total.
    if any(rx < 0 or tx < 0 for rx, tx in deltas):
        return None
    down = sum(rx for rx, _ in deltas) / MB / elapsed
    up = sum(tx for _, tx in deltas) / MB / elapsed
    return {"down": round(down, 1), "up": round(up, 1)}

_SKIP_MNTS = ("/snap", "/var/lib/docker", "/proc", "/sys", "/dev")
_LOCAL_FS = {"ext4", "btrfs", "xfs", "zfs", "f2fs", "apfs", "ntfs", "fuseblk"}
_MOUNT_INFO_LIMIT = 4 * 1024 * 1024


def _parse_mountinfo(raw: str) -> dict[str, tuple[str, str]]:
    """Use the kernel's filesystem identity, not similar names, sizes, or labels."""
    candidates: dict[str, set[tuple[str, str]]] = {}
    for ln in raw.splitlines():
        left, sep, right = ln.partition(" - ")
        fields, fs = left.split(), right.split()
        if not sep or len(fields) < 6 or len(fs) < 3 or not re.fullmatch(r"\d+:\d+", fields[2]):
            continue
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        candidates.setdefault(mount, set()).add((fields[2], fs[0].lower()))
    # Stacked mounts with different identities are ambiguous; do not merge them.
    return {mount: next(iter(identities)) for mount, identities in candidates.items() if len(identities) == 1}


def _mountinfo() -> dict[str, tuple[str, str]]:
    try:
        # Kernel mount metadata only. No blkid/SMART calls or opening block devices.
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as file:
            data = file.read(_MOUNT_INFO_LIMIT + 1)
        return _parse_mountinfo(data) if len(data) <= _MOUNT_INFO_LIMIT else {}
    except OSError:
        return {}


def rounded_tb(value: float) -> float:
    """Keep the existing precision while never rounding detected capacity to fake zero."""
    one = round(value, 1)
    return one if one or not value else round(value, 4) or round(value, 12)


def read_storage() -> dict[str, Any] | None:
    """Measure only eligible local mounts, and each verified filesystem at most once."""
    selected = config.STORAGE_MOUNTS
    try:
        parts = psutil.disk_partitions(all=False)
    except Exception:
        parts = []
    eligible: dict[str, str] = {}
    for part in parts:
        path, fstype = part.mountpoint, (part.fstype or "").lower()
        if (fstype and fstype not in _LOCAL_FS) or any(path == stem or path.startswith(stem + "/") for stem in _SKIP_MNTS):
            continue
        eligible.setdefault(path, fstype)

    if selected and any(path not in eligible for path in selected):
        # An explicit selection never falls back to another disk or an autofs path.
        return None
    paths = selected or tuple(sorted(eligible, key=lambda path: path != "/"))
    identities = _mountinfo() if len(paths) > 1 else {}
    measured: set[tuple] = set()
    failed: set[tuple] = set()
    by_path: dict[str, Any] = {}
    pools: list[dict[str, Any]] = []

    def usage(path: str):
        if path not in by_path:
            try:
                value = psutil.disk_usage(path)
                by_path[path] = value if 0 <= value.used <= value.total and value.total > 0 else None
            except Exception:
                by_path[path] = None
        return by_path[path]

    def add_pool(path: str, value, *, fallback: bool = False):
        total, used = value.total / 1e12, value.used / 1e12
        pools.append({
            "id": "root" if fallback else (path.replace("/", "_") or "root"),
            "name": "系统盘" if path == "/" else (os.path.basename(path) or path),
            "used": rounded_tb(used), "total": rounded_tb(total), "unit": "TB",
            "warn": round(used / total * 100) >= 80,
        })

    for path in paths:
        identity = identities.get(path)
        key = ("fs", *identity) if identity and identity[1] == eligible[path] else ("mount", path)
        if key in measured:
            continue
        value = usage(path)
        if value is None:
            failed.add(key)
            continue
        measured.add(key)
        failed.discard(key)
        if selected or value.total >= 50_000_000_000:
            add_pool(path, value)

    if selected and failed:
        # A subset is not the total capacity the administrator asked to measure.
        return None
    if not selected and not pools:
        root = usage("/")  # Preserve the existing default fallback; reuse a successful measurement.
        if root is not None:
            add_pool("/", root, fallback=True)
    return {"raid": config.RAID_LABEL, "pools": pools} if pools else None


def read_storage_summary() -> dict[str, float] | None:
    """Return one aggregate capacity percentage without exposing mount metadata."""
    selected = config.STORAGE_MOUNTS
    try:
        parts = psutil.disk_partitions(all=False)
    except Exception:
        parts = []
    eligible = []
    for part in parts:
        path, fstype = part.mountpoint, (part.fstype or "").lower()
        if (fstype and fstype not in _LOCAL_FS) or any(path == stem or path.startswith(stem + "/") for stem in _SKIP_MNTS):
            continue
        eligible.append(path)
    if selected and any(path not in eligible for path in selected):
        return None
    paths = selected or tuple(sorted(set(eligible), key=lambda path: path != "/"))
    total = used = 0.0
    measured: set[str] = set()
    for path in paths:
        if path in measured:
            continue
        measured.add(path)
        try:
            value = psutil.disk_usage(path)
        except Exception:
            return None
        if value.total <= 0 or value.used < 0 or value.used > value.total:
            return None
        if selected or value.total >= 50_000_000_000:
            total += float(value.total)
            used += float(value.used)
    if total <= 0:
        return None
    return {"used_percent": max(0.0, min(100.0, round(used * 100 / total, 1)))}

_SENSOR_MAX_BYTES = 64
_SENSOR_UNITS = {"auto", "celsius", "millicelsius"}
_SENSOR_VALUE = re.compile(rb"[+-]?[0-9]{1,8}")


def read_temp() -> float | None:
    """Read only the configured sensor; never discover alternate devices."""
    path, unit = config.SOC_TEMP_FILE, config.SOC_TEMP_UNIT
    if not path or unit not in _SENSOR_UNITS:
        return None
    try:
        # Sysfs symlinks resolve to regular files. Do not block opening a FIFO.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            value = os.read(fd, _SENSOR_MAX_BYTES + 1)
        finally:
            os.close(fd)
    except OSError:
        return None

    token = value.strip()
    if len(value) > _SENSOR_MAX_BYTES or not _SENSOR_VALUE.fullmatch(token):
        return None
    raw = int(token)
    celsius = raw / 1000.0 if unit == "millicelsius" or (unit == "auto" and raw > 200) else float(raw)
    # Reject corrupt values and sentinels rather than reporting false temperatures.
    return celsius if -50 <= celsius <= 150 else None


def push_history(cpu: int | None, net: dict[str, float] | None) -> None:
    global _metric_last_tick
    if cpu is not None:
        _cpu_hist.append(cpu)
        if len(_cpu_hist) > HISTORY:
            _cpu_hist.pop(0)
    if net:
        _net_hist.append(net["down"])
        if len(_net_hist) > HISTORY:
            _net_hist.pop(0)

    now = time.time()
    if now - _metric_last_tick >= _METRIC_INTERVAL:
        _metric_history.append((now, cpu, net.get("down") if net else None))
        _metric_last_tick = now


def metric_history(window: str = "1H", limit: int = 180) -> dict[str, Any]:
    """Return real bounded history for the requested window.

    Missing samples remain missing instead of being converted to zero. The
    endpoint is read-only and only exposes CPU/network series.
    """
    seconds = {"1H": 60 * 60, "24H": 24 * 60 * 60, "7D": 7 * 24 * 60 * 60}.get(window)
    if seconds is None:
        raise ValueError("unsupported metric window")
    now = time.time()
    rows = [row for row in _metric_history if now - row[0] <= seconds]
    if len(rows) > limit:
        step = (len(rows) - 1) / (limit - 1)
        rows = [rows[round(index * step)] for index in range(limit)]
    return {
        "window": window,
        "capturedAt": rows[-1][0] if rows else None,
        "cpu": [row[1] for row in rows if row[1] is not None],
        "net": [row[2] for row in rows if row[2] is not None],
        "sampleCount": len(rows),
        "state": "fresh" if rows else "unavailable",
    }


def cpu_history() -> list[int]:
    return _cpu_hist.copy()


def net_history() -> list[float]:
    return _net_hist.copy()


def uptime_str() -> str | None:
    try:
        sec = int(time.time() - psutil.boot_time())
    except Exception:
        return None
    return f"{sec // 86400}d {(sec % 86400) // 3600}h"


def host_name() -> str:
    try:
        import socket
        return socket.gethostname()
    except Exception:
        return "NAS"
