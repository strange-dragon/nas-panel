"""系统指标采集：CPU / 内存 / 网络 / 存储 / 温度。

对齐原 nas-panel-bff.mjs 的数据契约：
- read_cpu() -> int | None   百分比
- read_mem() -> {used, total} GB 或 None
- read_net() -> {down, up} MB/s
- read_storage() -> {raid, pools:[{id,name,used,total,unit,warn}]}
"""
from __future__ import annotations

import os
import time
from typing import Any

import psutil

from .. import config

MB = 1024 * 1024
GB = 1024 ** 3

# 历史窗口与上一采样点，模块级状态（与 BFF 一致）
HISTORY = 40
_cpu_hist: list[int] = []
_net_hist: list[float] = []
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


def read_storage() -> dict[str, Any]:
    """数据盘容量。过滤系统伪文件系统与 snap/docker 内部挂载。"""
    pools: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        parts = psutil.disk_partitions(all=False)
    except Exception:
        parts = []
    for p in parts:
        fstype = (p.fstype or "").lower()
        if fstype and fstype not in ("ext4", "btrfs", "xfs", "zfs", "f2fs", "apfs", "ntfs", "fuseblk"):
            continue
        if p.mountpoint.startswith(_SKIP_MNTS):
            continue
        key = p.mountpoint
        if key in seen:
            continue
        seen.add(key)
        try:
            u = psutil.disk_usage(p.mountpoint)
            total = u.total / 1e12
            if total < 0.05:  # 小于 50GB 的分区忽略，避免碎片化
                continue
            used = u.used / 1e12
            pct = round(used / total * 100)
            pools.append({
                "id": key.replace("/", "_") or "root",
                "name": "系统盘" if key == "/" else (os.path.basename(key) or key),
                "used": round(used, 1),
                "total": round(total, 1),
                "unit": "TB",
                "warn": pct >= 80,
            })
        except Exception:
            continue
    if not pools:
        try:
            u = psutil.disk_usage("/")
            total, used = u.total / 1e12, u.used / 1e12
            pools = [{
                "id": "root", "name": "系统盘",
                "used": round(used, 1), "total": round(total, 1),
                "unit": "TB", "warn": round(used / total * 100) >= 80,
            }]
        except Exception:
            pools = []
    return {"raid": config.RAID_LABEL, "pools": pools}


def read_temp() -> float | None:
    if not config.SOC_TEMP_FILE:
        return None
    try:
        with open(config.SOC_TEMP_FILE, "r", encoding="utf-8") as f:
            raw = int(f.read().strip())
        return raw / 1000.0 if raw > 200 else float(raw)
    except Exception:
        return None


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
