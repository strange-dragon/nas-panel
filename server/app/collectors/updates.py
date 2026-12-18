"""系统升级检测：Linux apt 查可升级包 / 安全更新；非 Linux 或不可用返回 None。

只读、无副作用：不执行 apt update，只解析已存在的包索引。
返回 {total, security, sample[]}，供 snapshot 派生告警 + 系统卡徽标。
"""
from __future__ import annotations

import os
import platform
import re
import subprocess
import time
from typing import Any

from .. import config

_cache: dict[str, Any] = {}
_cache_at = 0.0
_TTL = 1800.0  # 30 分钟


def _run(argv: list[str], timeout: float = 8.0) -> str | None:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "LC_ALL": "C"})
        return p.stdout if p.returncode == 0 else None
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None


def read_updates() -> dict[str, Any] | None:
    global _cache, _cache_at
    if not config.UPDATES_ENABLE or platform.system() != "Linux":
        return None
    now = time.time()
    if _cache and (now - _cache_at) < _TTL:
        return _cache

    out = _run(["apt", "list", "--upgradable"], timeout=10.0)
    if out is None:
        return None
    lines = [ln for ln in out.splitlines() if "/" in ln and "[upgradable" in ln]
    total = len(lines)
    sample = []
    for ln in lines[:8]:
        name = ln.split("/")[0].strip()
        # 安全源常见标记：security / -security
        is_sec = bool(re.search(r"security", ln, re.I))
        sample.append({"name": name, "security": is_sec})
    # 全量安全计数（不限前 8）
    security = sum(1 for ln in lines if re.search(r"security", ln, re.I))

    result = {"total": total, "security": security, "sample": sample}
    _cache = result
    _cache_at = now
    return result
