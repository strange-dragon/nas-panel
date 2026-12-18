"""用户生辰配置（个人配置，替代写死的示例生日）。

存本地 JSON：server/data/profile.json。默认给示例生辰（面板开箱有数），
用户通过 PUT /api/profile/birth 覆盖，紫微流日即按此生辰计算。

字段：
  date    公历生日 YYYY-M-D，必须真实存在的日历日
  hour    时辰序号 0..12（0 早子、1 丑 … 7 未 … 11 亥、12 晚子）
  gender  男|女
  sihua   quanshu|feixing|zhongzhou

校验口径与紫微 API 一致（拒绝 1994-2-31 这类宽松解析）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

STORE = Path(__file__).resolve().parent.parent / "data" / "profile.json"
DEFAULT: dict[str, Any] = {
    "date": "1994-8-17", "hour": 7, "gender": "男", "sihua": "feixing",
    "configured": False,   # 是否用户显式配置过（示例默认 false）
}
_SIHUA = {"quanshu", "feixing", "zhongzhou"}


def _real_date(s: str) -> bool:
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", str(s or "").strip())
    if not m:
        return False
    y, mo, d = int(m[1]), int(m[2]), int(m[3])
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return False
    # 用 datetime 严格校验（2月31日必须被拒，不能宽松解析）
    import datetime
    try:
        datetime.date(y, mo, d)
        return True
    except ValueError:
        return False


def validate(p: dict) -> tuple[bool, str]:
    """返回 (ok, error)。只校验，不写。"""
    if not isinstance(p, dict):
        return False, "配置必须是 JSON 对象"
    if not _real_date(p.get("date")):
        return False, "date 必须是真实存在的公历日（YYYY-M-D），如 1994-8-17"
    try:
        hour = int(p.get("hour"))
    except (TypeError, ValueError):
        return False, "hour 必须是 0..12 的整数（时辰序号）"
    if not (0 <= hour <= 12):
        return False, "hour 必须在 0..12（0 早子 … 7 未 … 12 晚子）"
    if p.get("gender") not in ("男", "女"):
        return False, "gender 只能是 男 或 女"
    if p.get("sihua") not in _SIHUA:
        return False, "sihua 只能是 " + "/".join(sorted(_SIHUA))
    return True, ""


def load() -> dict[str, Any]:
    """读配置；文件不存在/损坏回退默认。"""
    try:
        raw = json.loads(STORE.read_text(encoding="utf-8"))
        ok, _ = validate(raw)
        if ok:
            return {**DEFAULT, **raw, "configured": True}
    except Exception:
        pass
    return dict(DEFAULT)


def save(p: dict) -> dict[str, Any]:
    """校验后写入；返回落盘后的配置（configured=True）。"""
    ok, err = validate(p)
    if not ok:
        raise ValueError(err)
    data = {
        "date": str(p["date"]).strip(),
        "hour": int(p["hour"]),
        "gender": p["gender"],
        "sihua": p["sihua"],
        "configured": True,
    }
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


def reset() -> dict[str, Any]:
    """恢复默认示例生辰。"""
    try:
        STORE.unlink(missing_ok=True)
    except Exception:
        pass
    return dict(DEFAULT)
