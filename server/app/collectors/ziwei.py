"""紫微「今日」采集器：转调本机紫微 API 的 /api/daily（真流日）。

数据流：
  profile（用户生辰）→ /api/daily?date&hour&gender&sihua&targetDate=今天
    → 今日星象（iztro h.daily 真排盘）+ 流日四化 + 方位（地支通识）+ 宜忌（A 级原刻原文映照）
    → 映射成面板紫微卡字段。

红线（继承紫微工程）：宜忌是「查表映照」的产品化极性归类、方位是通识提示、非预测；
API 强制的 limitations 一并透传，前端必须展示（不可剔除）。

缓存：按 (生辰 + 目标日) 做 key，缓存 30 分钟；用户改生辰或跨天自动失效。
缺配置或调用失败返回 None，由 snapshot 回退到 content.json 静态示例。
"""
from __future__ import annotations

import time
from datetime import date as _date
from typing import Any

import httpx

from .. import config, profile

_cache: dict[str, Any] = {}
_TTL = 1800.0  # 30 分钟（流日按天变，无需秒级）


def _cache_key(p: dict, today: str) -> str:
    return f"{p['date']}|{p['hour']}|{p['gender']}|{p['sihua']}|{today}"


def read_ziwei(user_id: str | None = None) -> dict[str, Any] | None:
    """返回当前用户的紫微「今日」卡数据；未配置或失败返回 None。"""
    global _cache
    if not config.ZIWEI_API or not user_id:
        return None

    p = profile.load(user_id)
    # Do not generate a real personal chart from the example placeholder profile.
    if not p.get("configured"):
        return None
    today = _date.today().isoformat()
    key = (user_id, _cache_key(p, today))
    now = time.time()
    cached = _cache  # Read key and value from the same immutable-by-replacement record.
    if cached.get("key") == key and (now - cached["at"]) < _TTL:
        return cached["data"]

    try:
        with httpx.Client(timeout=6.0) as client:
            r = client.get(
                f"{config.ZIWEI_API}/api/daily",
                params={
                    "date": p["date"], "hour": p["hour"], "gender": p["gender"],
                    "sihua": p["sihua"], "targetDate": today,
                },
            )
            r.raise_for_status()
            payload = r.json()
    except Exception:
        return None

    if not payload.get("ok"):
        return None
    data = payload.get("data") or {}
    chart = data.get("chart") or {}
    daily = data.get("daily") or {}
    interp = data.get("interpretation") or {}
    meta = data.get("meta") or {}
    limitations = meta.get("limitations") or []

    direction = daily.get("direction") or interp.get("direction") or {}
    yiji = daily.get("yiji") or interp.get("yiji") or []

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
    result: dict[str, Any] = {
        # —— 今日视图专有字段 ——
        "mode": "daily",
        "date": chart.get("target_date", today),
        "ganzhi": ganzhi,
        "sign": daily.get("sign") or "".join(mutagen[:3]) or ganzhi,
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
    _cache = {"key": key, "at": now, "data": result}
    return result
