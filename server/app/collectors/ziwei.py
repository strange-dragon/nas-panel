"""紫微「今日」采集器：转调本机紫微 API 的 /api/daily（真流日）。

数据流：
  profile（用户生辰）→ /api/daily?date&hour&gender&sihua&targetDate=今天
    → 今日星象（iztro h.daily 真排盘）+ 流日四化 + 方位（地支通识）+ 宜忌（A 级原刻原文映照）
    → 映射成面板紫微卡字段。

红线（继承紫微工程）：宜忌是「查表映照」的产品化极性归类、方位是通识提示、非预测；
API 强制的 limitations 一并透传，前端必须展示（不可剔除）。

缓存：按账号、已配置端点、生辰和目标日隔离，最多 30 分钟。
缺配置、未填写资料或调用失败只返回状态，不回退静态示例。
"""
from __future__ import annotations

import json
import time
from threading import Lock
from datetime import date as _date
from typing import Any
from urllib.parse import urlsplit

import httpx

from .. import config, profile

_cache: dict[str, Any] = {}
_TTL = 1800.0  # 30 分钟（流日按天变，无需秒级）
_RETRY_TTL = 60.0
_MAX_USERS = 32
_MAX_RESPONSE = 512 * 1024
_cache_lock = Lock()


def _cache_key(p: dict, today: str) -> str:
    return f"{p['date']}|{p['hour']}|{p['gender']}|{p['sihua']}|{today}"


def _daily_url(base: str) -> str | None:
    try:
        parsed = urlsplit(base)
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or any(ch in base for ch in "?#\\") or port == 0
            or any(ch.isspace() or ord(ch) < 32 for ch in base)):
        return None
    return base.rstrip("/") + "/api/daily"


def is_configured() -> bool:
    return _daily_url(config.ZIWEI_API) is not None


def read_ziwei(user_id: str) -> tuple[str, dict[str, Any] | None]:
    """Return a safe availability state and only the current user's real chart data."""
    url = _daily_url(config.ZIWEI_API)
    if not url or not user_id:
        return "disabled", None

    p = profile.load(user_id)
    # Do not generate a real personal chart from the example placeholder profile.
    if not p.get("configured"):
        with _cache_lock:
            _cache.pop(user_id, None)
        return "profile_required", None
    today = _date.today().isoformat()
    key = (url, _cache_key(p, today))
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(user_id)
        if cached and cached["key"] == key and now < cached["expires"]:
            # Move the current user's record to the end of the bounded LRU.
            _cache[user_id] = _cache.pop(user_id)
            return cached["result"]
        _cache.pop(user_id, None)

    result = _fetch_chart(url, p, today)
    # A request already sent cannot be recalled, but a changed profile or
    # configured endpoint must never publish or cache the old response.
    current = profile.load(user_id)
    if (not current.get("configured") or _daily_url(config.ZIWEI_API) != url
            or _cache_key(current, _date.today().isoformat()) != key[1]):
        return "unavailable", None
    with _cache_lock:
        _cache.pop(user_id, None)
        _cache[user_id] = {"key": key, "expires": time.monotonic() + (
            _TTL if result[0] == "fresh" else _RETRY_TTL), "result": result}
        while len(_cache) > _MAX_USERS:
            _cache.pop(next(iter(_cache)))
    return result


def _fetch_chart(url: str, p: dict, today: str) -> tuple[str, dict[str, Any] | None]:
    try:
        with httpx.Client(timeout=6.0, follow_redirects=False) as client:
            with client.stream(
                "GET", url,
                params={
                    "date": p["date"], "hour": p["hour"], "gender": p["gender"],
                    "sihua": p["sihua"], "targetDate": today,
                },
            ) as r:
                r.raise_for_status()
                body = bytearray()
                for chunk in r.iter_bytes():
                    if len(body) + len(chunk) > _MAX_RESPONSE:
                        return "unavailable", None
                    body.extend(chunk)
                payload = json.loads(body)
        return _parse_chart(payload, url, p, today)
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, RecursionError):
        return "unavailable", None


def _parse_chart(payload: Any, url: str, p: dict, today: str) -> tuple[str, dict[str, Any] | None]:
    if not isinstance(payload, dict) or payload.get("ok") is not True or not isinstance(payload.get("data"), dict):
        return "unavailable", None
    data = payload["data"]
    chart = data.get("chart") or {}
    daily = data.get("daily") or {}
    interp = data.get("interpretation") or {}
    meta = data.get("meta") or {}
    limitations = meta.get("limitations") or []

    direction = daily.get("direction") or interp.get("direction") or {}
    yiji = daily.get("yiji") or interp.get("yiji") or []

    # The widget renders upstream text and joins limitations; reject malformed
    # objects instead of sending React invalid children or dropping disclaimers.
    def text_fields(record: Any, fields: tuple[str, ...]) -> bool:
        return isinstance(record, dict) and all(
            record.get(field) is None or isinstance(record[field], str) for field in fields
        )

    if (not isinstance(limitations, list) or not limitations
            or not all(isinstance(item, str) and item.strip() for item in limitations)
            or not text_fields(chart, ("daily_ganzhi", "target_date"))
            or not text_fields(daily, ("sign", "summary"))
            or not text_fields(interp, ("note",))
            or not text_fields(direction, ("dir", "branch", "fly_to", "note"))
            or not isinstance(yiji, list)
            or not all(text_fields(row, ("hua", "star", "tendency", "brief", "modern", "text",
                                          "grade", "source", "layer")) for row in yiji)):
        return "unavailable", None

    # 流曜名（真 data）
    star_names = [s.get("name") for s in (chart.get("daily_stars") or []) if s.get("name")]

    # 宜/忌：产品化极性归类（禄权科=宜顺势，忌=宜守静）。
    # 展示一律用固定白话释义 brief（现代口语），A 级原文 text 只留作依据，不直接显示。
    good, bad = [], []
    yiji_lines = []
    for y in yiji:
        hua = y.get("hua", "")
        star = y.get("star", "")
        tendency = y.get("tendency", "")
        brief = y.get("brief") or tendency
        tag = f"{star}{hua}·{brief}"
        (bad if hua == "忌" else good).append(tag)
        yiji_lines.append({
            "hua": hua, "star": star, "tendency": tendency,
            "brief": brief, "modern": y.get("modern", ""),
            "text": y.get("text", ""), "grade": y.get("grade"),
            "source": y.get("source"), "layer": y.get("layer"),
        })

    ganzhi = chart.get("daily_ganzhi", "")
    mutagen = chart.get("daily_mutagen") or []
    native = chart.get("native_chart") or {}
    if not text_fields(native, ("five_elements_class", "chinese_date")):
        return "unavailable", None
    sign = daily.get("sign") or "".join(mutagen[:3]) or ganzhi
    if not isinstance(sign, str) or not sign.strip() or chart.get("target_date", today) != today:
        return "unavailable", None
    result: dict[str, Any] = {
        # —— 今日视图专有字段 ——
        "mode": "daily",
        "date": chart.get("target_date", today),
        "ganzhi": ganzhi,
        "sign": sign,
        "note": daily.get("summary") or "",
        "lucky": direction.get("dir") or "",
        "direction": {
            "dir": direction.get("dir"), "branch": direction.get("branch"),
            "fly_to": direction.get("fly_to"), "note": direction.get("note"),
        },
        "stars": star_names,
        "yiji": yiji_lines,
        "good": good, "bad": bad,
        "goodLabel": "宜", "badLabel": "忌",
        # —— 兼容既有卡字段（静态示例回退用）——
        "month": native.get("five_elements_class") or "",
        "day": (native.get("chinese_date") or "").split()[-1] if native.get("chinese_date") else "",
        "detail": {
            "summary": (interp.get("note") or "") or daily.get("summary") or "",
            "dims": [],  # 今日视图不用四维终身解读
            "limitations": limitations,
            "source": "ziwei-daily-api",
            "configured": p.get("configured", False),
            "birth": f"{p['date']} {p['hour']}时 {p['gender']}",
        },
    }
    # A provider can put diagnostics in fields we normally present as chart
    # text. Do not echo its configured address even if it sends that address
    # back in a successful-looking payload.
    configured_base = url.removesuffix("/api/daily").casefold()
    if configured_base in json.dumps(result, ensure_ascii=False).casefold():
        return "unavailable", None
    return "fresh", result
