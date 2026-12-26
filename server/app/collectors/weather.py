"""天气采集器：Open-Meteo 免 key HTTPS，当前值 + 7 天预报。

字段直接对齐前端 WeatherPanel：
  city / temp / cond / high / low / humidity / aqi / updated / forecast[{day,cond,hi,lo}]
AQI 走 Open-Meteo 的 air-quality 端点（同免 key）；拿不到就置 None，前端不显示。
未启用或无网络时返回 None，不使用静态示例。新鲜度和缓存由快照采样器统一管理。
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from .. import config, runtime_settings

# WMO weather code → 中文
_WMO = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴",
    45: "雾", 48: "冻雾",
    51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨",
    56: "冻毛毛雨", 57: "强冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "小阵雨", 81: "阵雨", 82: "强阵雨",
    85: "小阵雪", 86: "大阵雪",
    95: "雷阵雨", 96: "雷暴伴冰雹", 99: "强雷暴",
}
_WEEK = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _cond(code: int | None) -> str:
    return _WMO.get(code, "—") if type(code) is int else "—"


def read_weather() -> dict[str, Any] | None:
    if not runtime_settings.get_bool("WEATHER_ENABLE", config.WEATHER_ENABLE):
        return None
    lat = runtime_settings.get_float("WEATHER_LAT", config.WEATHER_LAT)
    lon = runtime_settings.get_float("WEATHER_LON", config.WEATHER_LON)
    city = runtime_settings.get_text("WEATHER_CITY", config.WEATHER_CITY)
    try:
        with httpx.Client(timeout=8.0) as client:
            r = client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat, "longitude": lon,
                    "current": "temperature_2m,relative_humidity_2m,weather_code,apparent_temperature",
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min",
                    "timezone": "auto", "forecast_days": 7,
                },
            )
            r.raise_for_status()
            d = r.json()
    except Exception:
        return None

    cur = d.get("current") or {}
    daily = d.get("daily") or {}
    times = daily.get("time") or []
    codes = daily.get("weather_code") or []
    hi_arr = daily.get("temperature_2m_max") or []
    lo_arr = daily.get("temperature_2m_min") or []

    forecast = []
    for i, t in enumerate(times[:7]):
        try:
            import datetime as _dt
            wd = _WEEK[_dt.date.fromisoformat(t).weekday()]
        except Exception:
            wd = t[5:] if len(t) >= 5 else t
        forecast.append({
            "day": wd,
            "cond": _cond(codes[i] if i < len(codes) else None),
            "hi": round(hi_arr[i]) if i < len(hi_arr) and hi_arr[i] is not None else None,
            "lo": round(lo_arr[i]) if i < len(lo_arr) and lo_arr[i] is not None else None,
        })

    # AQI（可选，失败不影响主数据）
    aqi = None
    try:
        with httpx.Client(timeout=6.0) as client:
            ar = client.get(
                "https://air-quality-api.open-meteo.com/v1/air-quality",
                params={"latitude": lat, "longitude": lon, "current": "us_aqi"},
            )
            ar.raise_for_status()
            ad = ar.json()
            raw_aqi = (ad.get("current") or {}).get("us_aqi")
            if isinstance(raw_aqi, (int, float)) and not isinstance(raw_aqi, bool):
                aqi = round(raw_aqi)
    except Exception:
        pass

    return {
        "city": city,
        "temp": round(cur.get("temperature_2m", 0)) if cur.get("temperature_2m") is not None else None,
        "cond": _cond(cur.get("weather_code")),
        "high": round(hi_arr[0]) if hi_arr and hi_arr[0] is not None else (forecast[0]["hi"] if forecast else None),
        "low": round(lo_arr[0]) if lo_arr and lo_arr[0] is not None else (forecast[0]["lo"] if forecast else None),
        "humidity": round(cur.get("relative_humidity_2m", 0)) if cur.get("relative_humidity_2m") is not None else None,
        "aqi": aqi,
        "updated": time.strftime("%H:%M"),  # compatibility with older clients
        "updated_at": int(time.time()),
        "forecast": forecast,
    }
