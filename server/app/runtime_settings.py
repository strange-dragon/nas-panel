"""Safe administrator-editable runtime settings.

Deployment/bootstrap secrets deliberately stay outside this store.  Only small,
non-secret presentation and collector switches are persisted in the panel
database, and values are validated before they can affect a collector.
"""
from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
import threading
import time
from typing import Any

from . import auth, config


class RuntimeSettingsError(ValueError):
    """A submitted setting is not part of the safe runtime contract."""


_SETTING_DEFS: dict[str, dict[str, Any]] = {
    "DOWNLOAD_ACTIVITY_BACKGROUND": {
        "kind":"bool","default":"DOWNLOAD_ACTIVITY_BACKGROUND","label":"后台下载活动",
        "description":"个人凭据仅在有效会话中采样；管理员逐项授权的共享下载实例也可在无人登录时采样。关闭此总开关将撤销无人登录授权。",
    },
    "METRICS_HISTORY_ENABLE": {
        "kind": "bool", "default": "METRICS_HISTORY_ENABLE",
        "label": "后台资源历史", "description": "每分钟采集 CPU 和网络下载速率；不轮询磁盘、温度或服务。关闭后不再记录新样本。",
    },
    "WEATHER_ENABLE": {
        "kind": "bool",
        "default": "WEATHER_ENABLE",
        "label": "天气采集",
        "description": "显示首页天气与空气质量。关闭后不会请求天气服务。",
    },
    "WEATHER_LAT": {
        "kind": "float",
        "default": "WEATHER_LAT",
        "minimum": -90.0,
        "maximum": 90.0,
        "label": "天气纬度",
        "description": "Open-Meteo 查询纬度，范围 -90 到 90。",
    },
    "WEATHER_LON": {
        "kind": "float",
        "default": "WEATHER_LON",
        "minimum": -180.0,
        "maximum": 180.0,
        "label": "天气经度",
        "description": "Open-Meteo 查询经度，范围 -180 到 180。",
    },
    "WEATHER_CITY": {
        "kind": "text",
        "default": "WEATHER_CITY",
        "maximum": 120,
        "label": "天气城市",
        "description": "仅用于首页显示，不会参与地理编码。",
    },
    "UPDATES_ENABLE": {
        "kind": "bool",
        "default": "UPDATES_ENABLE",
        "label": "系统更新提示",
        "description": "读取本机已安装包索引并显示更新提示。",
    },
    "ESDE_ROOT": {
        "kind": "path",
        "default": "ESDE_ROOT",
        "maximum": 512,
        "label": "ES-DE 游戏目录",
        "description": "ES-DE 根目录；只读扫描游戏列表与封面，留空表示不启用。",
    },
    "DOCKER_SNAPSHOT_ENABLE": {
        "kind": "bool",
        "default": "DOCKER_SNAPSHOT_ENABLE",
        "label": "Docker 只读清单",
        "description": "启用导出的 Docker 快照；不会连接 Docker Socket 或修改容器。",
    },
    "DOCKER_SNAPSHOT_FILE": {
        "kind": "path",
        "default": "DOCKER_SNAPSHOT_FILE",
        "maximum": 512,
        "label": "Docker 快照文件",
        "description": "容器清单快照的绝对路径；文件应以只读方式挂载到面板。",
    },
}
_SAFE_NAMES = tuple(_SETTING_DEFS)
_CACHE: dict[str, Any] | None = None
_OVERRIDES: set[str] = set()
_LOCK = threading.RLock()
# Primitive fallbacks keep collectors deterministic when a test or a malformed
# environment temporarily replaces a deployment value with an invalid object.
_FALLBACKS: dict[str, Any] = {
    "DOWNLOAD_ACTIVITY_BACKGROUND": False,
    "METRICS_HISTORY_ENABLE": True,
    "WEATHER_ENABLE": True,
    "WEATHER_LAT": 22.54,
    "WEATHER_LON": 114.06,
    "WEATHER_CITY": "Shenzhen, CN",
    "UPDATES_ENABLE": True,
    "ESDE_ROOT": "",
    "DOCKER_SNAPSHOT_ENABLE": False,
    "DOCKER_SNAPSHOT_FILE": "",
}


def _defaults() -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name, definition in _SETTING_DEFS.items():
        raw = getattr(config, definition["default"], _FALLBACKS[name])
        try:
            values[name] = _normalise(name, raw)
        except RuntimeSettingsError:
            values[name] = _FALLBACKS[name]
    return values


def _normalise(name: str, value: Any) -> Any:
    definition = _SETTING_DEFS.get(name)
    if definition is None:
        raise RuntimeSettingsError(f"不可修改配置项：{name}")
    kind = definition["kind"]
    if kind == "bool":
        if not isinstance(value, bool):
            raise RuntimeSettingsError(f"{name} 必须是布尔值")
        return value
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RuntimeSettingsError(f"{name} 必须是数字")
        result = float(value)
        if not math.isfinite(result):
            raise RuntimeSettingsError(f"{name} 必须是有限数字")
        if not definition["minimum"] <= result <= definition["maximum"]:
            raise RuntimeSettingsError(
                f"{name} 必须在 {definition['minimum']} 到 {definition['maximum']} 之间"
            )
        return result
    if kind == "path":
        if not isinstance(value, str):
            raise RuntimeSettingsError(f"{name} 必须是路径")
        result = value.strip()
        if len(result) > definition["maximum"]:
            raise RuntimeSettingsError(f"{name} 不能超过 {definition['maximum']} 个字符")
        if any(ord(char) < 0x20 for char in result):
            raise RuntimeSettingsError(f"{name} 包含不可用控制字符")
        if not result:
            return ""
        candidate = Path(result).expanduser()
        if not candidate.is_absolute():
            raise RuntimeSettingsError(f"{name} 必须是绝对路径，或留空")
        return str(candidate)
    if kind == "text":
        if not isinstance(value, str):
            raise RuntimeSettingsError(f"{name} 必须是文本")
        result = value.strip()
        if len(result) > definition["maximum"]:
            raise RuntimeSettingsError(f"{name} 不能超过 {definition['maximum']} 个字符")
        if any(ord(char) < 0x20 and char not in "\t" for char in result):
            raise RuntimeSettingsError(f"{name} 包含不可用控制字符")
        return result
    raise RuntimeSettingsError(f"{name} 的类型定义无效")


def _ensure_loaded() -> None:
    global _CACHE
    with _LOCK:
        if _CACHE is not None:
            return
        try:
            initialize_store()
        except (OSError, sqlite3.Error):
            # Collectors still work with deployment defaults if the database is
            # temporarily unavailable.  The API reports the database error on write.
            _CACHE = _defaults()


def initialize_store() -> None:
    """Create the tiny settings table and load only validated values."""
    global _CACHE, _OVERRIDES
    defaults = _defaults()
    with auth._db() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS panel_runtime_settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at INTEGER NOT NULL,
                updated_by TEXT NOT NULL
            )"""
        )
        # A deployment-side disabled default also retires previous grants on restart.
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(
            "SELECT key, value_json FROM panel_runtime_settings"
        ).fetchall()
        raw_switch=next((r["value_json"] for r in rows if r["key"]=="DOWNLOAD_ACTIVITY_BACKGROUND"),None)
        if not (raw_switch == "true" if raw_switch is not None else defaults["DOWNLOAD_ACTIVITY_BACKGROUND"]):
            _revoke_shared(db)
    loaded = dict(defaults)
    overrides: set[str] = set()
    for row in rows:
        name = str(row["key"])
        if name not in _SETTING_DEFS:
            continue
        try:
            value = _normalise(name, json.loads(row["value_json"]))
        except (RuntimeSettingsError, TypeError, ValueError, json.JSONDecodeError):
            continue
        loaded[name] = value
        overrides.add(name)
    with _LOCK:
        _CACHE = loaded
        _OVERRIDES = overrides


def get_value(name: str) -> Any:
    """Return an effective value, falling back to deployment configuration."""
    if name not in _SETTING_DEFS:
        raise RuntimeSettingsError(f"未知配置项：{name}")
    _ensure_loaded()
    with _LOCK:
        assert _CACHE is not None
        # Deployment environment values remain the source of truth until an
        # administrator explicitly persists this key. This preserves test and
        # operator overrides without requiring a process restart.
        return _CACHE[name] if name in _OVERRIDES else _defaults()[name]


def editable_names() -> tuple[str, ...]:
    """Return the safe keys that may be changed by an administrator."""
    return _SAFE_NAMES


def has_override(name: str) -> bool:
    """Whether an administrator explicitly persisted this key."""
    if name not in _SETTING_DEFS:
        raise RuntimeSettingsError(f"未知配置项：{name}")
    _ensure_loaded()
    with _LOCK:
        return name in _OVERRIDES


def get_bool(name: str, fallback: bool) -> bool:
    value = get_value(name)
    return value if isinstance(value, bool) else fallback


def get_float(name: str, fallback: float) -> float:
    value = get_value(name)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else fallback


def get_text(name: str, fallback: str) -> str:
    value = get_value(name)
    return value if isinstance(value, str) else fallback


def public_settings() -> dict[str, Any]:
    """Return only safe fields intended for the administrator settings UI."""
    _ensure_loaded()
    defaults = _defaults()
    with _LOCK:
        assert _CACHE is not None
        values = {
            name: _CACHE[name] if name in _OVERRIDES else defaults[name]
            for name in _SETTING_DEFS
        }
    return {
        "settings": values,
        "defaults": defaults,
        "editable": [
            {
                "key": name,
                "label": _SETTING_DEFS[name]["label"],
                "description": _SETTING_DEFS[name]["description"],
                "type": _SETTING_DEFS[name]["kind"],
            }
            for name in _SAFE_NAMES
        ],
        "restart_required": [],
        "read_only": {
            # These are deployment boundaries, not editable settings. They are
            # intentionally shown as an admin-only summary so an operator can
            # understand what the collectors will inspect without changing mounts.
            "storage_mounts": list(getattr(config, "STORAGE_MOUNTS", ())),
            "network_interfaces": list(getattr(config, "NET_INTERFACES", ())),
        },
        "bootstrap_managed": [
            "OIDC_ISSUER_URL",
            "OIDC_CLIENT_ID",
            "OIDC_CLIENT_SECRET",
            "OIDC_REDIRECT_URI",
            "PANEL_PUBLIC_ORIGIN",
            "SESSION_SECRET",
            "SERVICE_ENCRYPTION_KEY",
        ],
    }


def _revoke_shared(db):
    # Global opt-out is an epoch boundary, including a rapid off/on toggle.
    # During bootstrap standalone settings tests may precede service initialization.
    from .shared_downloads import forget_views
    forget_views()
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='panel_shared_download_grants'").fetchone():
        db.execute("DELETE FROM panel_shared_download_grants")
        db.execute("DELETE FROM panel_shared_download_events")


def reset_settings(names: list[str] | tuple[str, ...] | set[str], updated_by: str) -> dict[str, Any]:
    """Remove persisted overrides and restore deployment defaults atomically."""
    if not isinstance(names, (list, tuple, set)) or not names:
        raise RuntimeSettingsError("keys 必须是非空配置项列表")
    ordered = list(dict.fromkeys(names))
    if any(not isinstance(name, str) or name not in _SETTING_DEFS for name in ordered):
        raise RuntimeSettingsError("keys 包含不可恢复的配置项")
    _ensure_loaded()
    global _CACHE
    with _LOCK:
        with auth._db() as db:
            if "DOWNLOAD_ACTIVITY_BACKGROUND" in ordered and not _defaults()["DOWNLOAD_ACTIVITY_BACKGROUND"]:
                db.execute("BEGIN IMMEDIATE")
                _revoke_shared(db)
            placeholders = ",".join("?" for _ in ordered)
            db.execute(
                f"DELETE FROM panel_runtime_settings WHERE key IN ({placeholders})",
                ordered,
            )
        defaults = _defaults()
        if _CACHE is None:
            _CACHE = dict(defaults)
        for name in ordered:
            _CACHE[name] = defaults[name]
            _OVERRIDES.discard(name)
        return dict(_CACHE)


def update_settings(values: dict[str, Any], updated_by: str) -> dict[str, Any]:
    """Validate and atomically persist safe runtime values."""
    if not isinstance(values, dict) or not values:
        raise RuntimeSettingsError("settings 必须是非空对象")
    changes = {name: _normalise(name, value) for name, value in values.items()}
    _ensure_loaded()
    actor = str(updated_by or "unknown").strip()[:128] or "unknown"
    now = int(time.time())
    global _OVERRIDES
    with _LOCK:
        with auth._db() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS panel_runtime_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL,
                    updated_by TEXT NOT NULL
                )"""
            )
            if changes.get("DOWNLOAD_ACTIVITY_BACKGROUND") is False:
                db.execute("BEGIN IMMEDIATE")
                _revoke_shared(db)
            for name, value in changes.items():
                db.execute(
                    """INSERT INTO panel_runtime_settings(key, value_json, updated_at, updated_by)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(key) DO UPDATE SET
                         value_json=excluded.value_json,
                         updated_at=excluded.updated_at,
                         updated_by=excluded.updated_by""",
                    (name, json.dumps(value, ensure_ascii=False, allow_nan=False), now, actor),
                )
        assert _CACHE is not None
        _CACHE.update(changes)
        _OVERRIDES.update(changes)
        return dict(_CACHE)
