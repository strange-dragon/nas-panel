"""音乐采集器：OpenSubsonic 兼容 API（Navidrome / Ampache / Gonic 等）。

用 getAlbumList2 拿专辑墙，getNowPlaying 拿当前播放（没有正在播放则 None）。
Subsonic 鉴权可用密码明文或 token 盐方式；此处用 user+key 走 apiKey 兼容参数
（Navidrome 支持），若服务只认 token 可在 MUSIC_KEY 填 password 并设置 MUSIC_AUTH=password。
无配置或失败返回 None，由 snapshot 回退 content.json。
"""
from __future__ import annotations

import os
import time
from typing import Any

import httpx

from .. import config

_cache: dict[str, Any] = {}
_cache_at = 0.0
_TTL = 60.0


def _auth_params() -> dict[str, str]:
    base = {"u": config.MUSIC_USER, "v": "1.16.1", "c": "nas-panel", "f": "json"}
    auth = os.getenv("MUSIC_AUTH", "token").strip().lower()
    if auth == "password":
        base["p"] = config.MUSIC_KEY
    else:
        base["apiKey"] = config.MUSIC_KEY
    return base


def _cover(album_id: str) -> str:
    if not album_id:
        return ""
    return (f"{config.MUSIC_API}/rest/getCoverArt"
            f"?id={album_id}&size=300&{_auth_params_str()}")


def _auth_params_str() -> str:
    from urllib.parse import urlencode
    return urlencode(_auth_params())


def _fmt_dur(ms: int | None) -> str:
    s = int((ms or 0) / 1000)
    return f"{s // 60}:{s % 60:02d}"


def read_music() -> dict[str, Any] | None:
    global _cache, _cache_at
    if not config.MUSIC_API or not config.MUSIC_USER or not config.MUSIC_KEY:
        return None
    now = time.time()
    if _cache and (now - _cache_at) < _TTL:
        return _cache

    base = config.MUSIC_API + "/rest"
    try:
        with httpx.Client(timeout=5.0) as client:
            albums_r = client.get(f"{base}/getAlbumList2.view",
                                  params={**_auth_params(), "type": "recent", "size": 24})
            albums_r.raise_for_status()
            np_r = client.get(f"{base}/getNowPlaying.view", params=_auth_params())
            np_r.raise_for_status()
    except Exception:
        return None

    def unwrap(resp, key):
        try:
            return (resp.json().get("subsonic-response") or {}).get(key) or {}
        except Exception:
            return {}

    album_list = unwrap(albums_r, "albumList2").get("album") or []
    albums = [{
        "id": a.get("id", ""),
        "title": a.get("name", ""),
        "artist": a.get("artist", ""),
        "img": _cover(a.get("id", "")),
    } for a in album_list[:24]]

    now_playing = unwrap(np_r, "nowPlaying").get("entry") or []
    now_obj = None
    queue = []
    for i, e in enumerate(now_playing):
        if i == 0:
            now_obj = {
                "title": e.get("title", ""),
                "artist": e.get("artist", ""),
                "album": e.get("album", ""),
                "cover": _cover(e.get("coverArt") or e.get("id", "")),
                "qual": "OpenSubsonic",
                "source": config.MUSIC_API,
                "elapsed": _fmt_dur(e.get("elapsedMs") or 0),
                "duration": _fmt_dur(e.get("duration") and e["duration"] * 1000),
                "progress": round((e.get("elapsedMs") or 0) / max((e.get("duration") or 1) * 1000, 1) * 100),
            }
        queue.append({
            "id": e.get("id", f"q{i}"),
            "title": e.get("title", ""),
            "artist": e.get("artist", ""),
            "dur": _fmt_dur(e.get("duration") and e["duration"] * 1000),
        })
    queue = queue[:20]

    if not albums:
        return None
    result = {
        "now": now_obj,
        "queue": queue,
        "lyrics": [],          # OpenSubsonic 歌词需 getLyrics 单独取，前端无词时不显示
        "output": {"device": "OpenSubsonic", "path": config.MUSIC_API, "volume": 0},
        "albums": albums,
    }
    _cache = result
    _cache_at = now
    return result
