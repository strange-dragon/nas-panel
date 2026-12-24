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
from threading import Lock
from typing import Any

import psutil

from .. import config

MB = 1024 * 1024
GB = 1024 ** 3

# 历史窗口与上一采样点，模块级状态（与 BFF 一致）
HISTORY = 40
_cpu_hist: list[int] = []
_net_hist: list[float] = []

class RateCounters:
    """Independent deltas for dashboard refreshes and regular one-minute history."""
    def __init__(self):
        self.cpu = None
        self.net = None

    def read_cpu(self) -> int | None:
        """CPU 使用率。psutil.cpu_times_percent 内部已做增量，但为贴合原语义用 cpu_times 差分。"""
        try:
            t = psutil.cpu_times()
            idle = t.idle + getattr(t, "iowait", 0)
            total = sum(t) - getattr(t, "guest", 0) - getattr(t, "guest_nice", 0)
        except Exception:
            self.cpu = None
            return None
        cur = (idle, total)
        if self.cpu is None:
            self.cpu = cur
            return None
        d_idle = cur[0] - self.cpu[0]
        d_total = cur[1] - self.cpu[1]
        self.cpu = cur
        if not 0 <= d_idle <= d_total or d_total <= 0:
            return None
        return max(0, min(100, round((1 - d_idle / d_total) * 100)))


    def read_net(self) -> dict[str, float] | None:
        """Read the selected NICs (or the old non-loopback total) without inventing rates."""
        try:
            counters = psutil.net_io_counters(pernic=True, nowrap=False)
            names = config.NET_INTERFACES or tuple(name for name in counters if name != "lo")
            # A missing selection never silently switches to a different device or to a bridge.
            if not names or any(name not in counters for name in names):
                self.net = None
                return None
            current = {name: (counters[name].bytes_recv, counters[name].bytes_sent) for name in names}
            if any(type(value) is not int or value < 0 for pair in current.values() for value in pair):
                self.net = None
                return None
        except Exception:
            self.net = None
            return None

        tick = time.monotonic()
        previous = self.net
        self.net = (current, tick)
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

_live_rates = RateCounters()
_cpu_lock = Lock()
_net_lock = Lock()


def read_cpu() -> int | None:
    with _cpu_lock:
        return _live_rates.read_cpu()


def read_net() -> dict[str, float] | None:
    with _net_lock:
        return _live_rates.read_net()


def read_mem() -> dict[str, float] | None:
    try:
        vm = psutil.virtual_memory()
        return {"used": round(vm.used / GB, 1), "total": round(vm.total / GB, 1)}
    except Exception:
        return None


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


def _storage_measurements() -> list[tuple[str, Any, bool]] | None:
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
    measurements: list[tuple[str, Any, bool]] = []

    def usage(path: str):
        if path not in by_path:
            try:
                value = psutil.disk_usage(path)
                by_path[path] = value if 0 <= value.used <= value.total and value.total > 0 else None
            except Exception:
                by_path[path] = None
        return by_path[path]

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
            measurements.append((path, value, False))

    if selected and failed:
        # A subset is not the total capacity the administrator asked to measure.
        return None
    if not selected and not measurements:
        root = usage("/")  # Preserve the existing default fallback; reuse a successful measurement.
        if root is not None:
            measurements.append(("/", root, True))
    return measurements or None


def storage_fields(used: int, total: int) -> dict[str, Any]:
    """Keep old display-unit fields, but aggregate, threshold and divide bytes only."""
    return {"used_bytes": used, "total_bytes": total, "used_percent": round(100 * used / total, 1),
            "used": rounded_tb(used / 1e12), "total": rounded_tb(total / 1e12), "unit": "TB"}


def read_storage() -> dict[str, Any] | None:
    measurements = _storage_measurements()
    if not measurements:
        return None
    pools = []
    for path, value, fallback in measurements:
        pools.append({
            "id": "root" if fallback else (path.replace("/", "_") or "root"),
            "name": "系统盘" if path == "/" else (os.path.basename(path) or path),
            **storage_fields(int(value.used), int(value.total)),
            "warn": 100 * value.used >= 80 * value.total,
        })
    return {"raid": config.RAID_LABEL, "pools": pools}


def read_storage_summary() -> dict[str, float] | None:
    """Use the same filesystems as the admin view without exposing mount metadata."""
    measurements = _storage_measurements()
    if not measurements:
        return None
    total = sum(value.total for _, value, _ in measurements)
    used = sum(value.used for _, value, _ in measurements)
    return {"used_percent": round(used * 100 / total, 1)}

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
    if cpu is not None:
        _cpu_hist.append(cpu)
        if len(_cpu_hist) > HISTORY:
            _cpu_hist.pop(0)
    if net:
        _net_hist.append(net["down"])
        if len(_net_hist) > HISTORY:
            _net_hist.pop(0)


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
