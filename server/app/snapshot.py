"""快照聚合：把各采集器结果组装成前端 /api/panel 契约，含缓存与告警派生。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from . import config
from .collectors import system as sysc
from .collectors import docker as dockc
from .collectors import transfers as transf
from .collectors import jellyfin as jf
from .collectors import ziwei as zwc
from .collectors import weather as wxc
from .collectors import updates as updc
from .collectors import games as gmc
from .collectors import music as muc

_cache: dict[str, dict[str, Any]] = {}
_cache_at: dict[str, float] = {}


def read_content() -> dict[str, Any]:
    """天气/紫微/活动/服务/静态告警等由 data/content.json 提供，前端可自行维护。"""
    path = config.DATA_DIR / "content.json"
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _build_alerts(pools: list[dict], docker: list[dict], content: dict, updates: dict | None = None) -> list[dict]:
    """告警只写「要人做什么」，由数据派生，不手写。"""
    out: list[dict] = []
    for p in pools:
        if not p.get("total"):
            continue
        pct = round((p.get("used", 0) / p["total"]) * 100)
        if pct >= 80:
            out.append({
                "id": f"pool-{p['id']}", "tone": "warn", "key": "存储",
                "title": f"{p['name']} 已用 {pct}%，过 90% 会停写入", "act": "清理",
            })
    for d in docker:
        if d.get("state") != "running":
            out.append({
                "id": f"ct-{d['id']}", "tone": "warn", "key": "容器",
                "title": f"{d.get('name', d['id'])} 不在运行状态", "act": "看日志",
            })
    if updates and updates.get("total"):
        sec = updates.get("security") or 0
        title = f"{updates['total']} 个包可升级"
        if sec:
            title += f"（{sec} 个安全更新）"
        out.append({"id": "sys-updates", "tone": "warn" if sec else "info",
                    "key": "系统", "title": title, "act": "升级"})
    for a in (content.get("alerts") or []):
        out.append(a)
    return out


def build_snapshot(user_id: str | None = None) -> dict[str, Any]:
    """同步构建一份快照；有用户上下文的内容按用户隔离。"""
    cpu = sysc.read_cpu()
    mem = sysc.read_mem()
    net = sysc.read_net()
    storage = sysc.read_storage()
    docker = dockc.read_docker()
    transfers = transf.read_transfers()
    media = jf.read_media()
    updates = updc.read_updates()
    weather = wxc.read_weather()
    ziwei = zwc.read_ziwei(user_id)
    games = gmc.read_games()
    music = muc.read_music()
    sysc.push_history(cpu, net)
    content = read_content()

    # 真采集优先，失败/未配置回退到 content.json 静态示例（面板不空）
    weather = weather or content.get("weather")
    ziwei = ziwei or content.get("ziwei")
    games = games or content.get("games")
    music = music or content.get("music")

    pools = storage.get("pools") or []
    total_tb = sum(p.get("total", 0) for p in pools)
    used_tb = sum(p.get("used", 0) for p in pools)
    net_last = net or {"down": (sysc.net_history() or [0])[-1], "up": 0}

    return {
        "system": {
            "host": sysc.host_name(),
            "uptime": sysc.uptime_str(),
            "online": True,
            "cpu": cpu if cpu is not None else ((sysc.cpu_history() or [0])[-1]),
            "cores": __import__("psutil").cpu_count() or 1,
            "temp": sysc.read_temp(),
            "ram": mem,
            "storage": {"used": round(used_tb, 1), "total": round(total_tb, 1)},
            "net": net_last,
            "netCap": config.NET_CAP,
        },
        "monitor": {"cpu": sysc.cpu_history(), "net": sysc.net_history()},
        "storage": storage,
        "docker": docker,
        "transfers": transfers,
        "activity": content.get("activity") or [],
        "alerts": _build_alerts(pools, docker, content, updates),
        "weather": weather,
        "ziwei": ziwei,
        "updates": updates,
        "media": media or content.get("media"),
        "games": games,
        "music": music,
        "services": content.get("services"),
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


async def snapshot(force: bool = False, user_id: str | None = None) -> dict[str, Any]:
    """按用户隔离缓存；采集放到线程池，避免阻塞事件循环。"""
    scope = user_id or "anonymous"
    now = time.time()
    cached = _cache.get(scope)
    cached_at = _cache_at.get(scope, 0.0)
    if not force and cached is not None and (now - cached_at) * 1000 < config.CACHE_MS:
        return cached
    data = await asyncio.to_thread(build_snapshot, user_id)
    _cache[scope] = data
    _cache_at[scope] = now
    return data
