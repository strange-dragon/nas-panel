"""游戏库采集器：解析 ES-DE 的 gamelist.xml + 封面目录。

ES-DE 本身没有 REST API，gamelist.xml 是库与元数据的权威来源。
  <root>/gamelists/<system>/gamelist.xml  → name/path/image/rating/playcount/lastplayed
  <root>/downloaded_media/<system>/covers/<file>  → 封面（相对 image 字段）
无 ESDE_ROOT 配置或解析失败返回 None，由 snapshot 回退 content.json。
"""
from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .. import config

_cache: dict[str, Any] = {}
_cache_at = 0.0
_TTL = 1800.0


def _img_url(system: str, img: str) -> str:
    """把 gamelist 的 image 路径映射成前端可访问 URL；此处返回本地文件路径标识。"""
    if not img:
        return ""
    root = Path(config.ESDE_ROOT)
    p = Path(img)
    # image 常为 ./downloaded_media/... 或绝对路径
    if p.is_absolute():
        full = p
    else:
        full = (root / p).resolve()
    return str(full)


def read_games() -> dict[str, Any] | None:
    global _cache, _cache_at
    if not config.ESDE_ROOT:
        return None
    root = Path(config.ESDE_ROOT)
    if not root.is_dir():
        return None
    now = time.time()
    if _cache and (now - _cache_at) < _TTL:
        return _cache

    library = []
    total_played = 0
    hero = None
    for gxml in root.glob("gamelists/*/gamelist.xml"):
        system = gxml.parent.name
        try:
            tree = ET.parse(gxml)
        except Exception:
            continue
        for game in tree.getroot().findall("game"):
            name = (game.findtext("name") or "").strip()
            if not name:
                continue
            img = (game.findtext("image") or "").strip()
            try:
                playcount = int(game.findtext("playcount") or 0)
            except ValueError:
                playcount = 0
            total_played += playcount
            rating = game.findtext("rating") or ""
            library.append({
                "id": f"{system}:{name}",
                "title": name,
                "img": _img_url(system, img),
                "system": system,
                "playcount": playcount,
                "rating": rating,
                "path": game.findtext("path") or "",
            })
            if hero is None and img:
                hero = {"title": name, "played": f"{playcount}次",
                        "platform": system.upper(), "img": _img_url(system, img)}

    if not library:
        return None

    # 按游玩次数排序，取前 24 作为封面墙（对齐前端 24 条容量）
    library.sort(key=lambda g: g["playcount"], reverse=True)
    library = library[:24]
    result = {
        "hero": hero or {"title": library[0]["title"], "played": "—",
                         "platform": library[0]["system"].upper(), "img": library[0]["img"]},
        "pick": {"title": library[0]["title"], "desc": "ES-DE 游玩次数最多的游戏",
                 "img": library[0]["img"]},
        "library": library,
    }
    _cache = result
    _cache_at = now
    return result
