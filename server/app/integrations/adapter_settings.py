"""Typed write-time checks for settings already used by adapters."""
from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath
from typing import Any
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_LIBRARY_KEY = "library_subdir"
_LIBRARY_MAX = 240


def settings_schema(adapter_id: str) -> dict | None:
    if adapter_id == "rest-http":
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "pattern": r"^/[A-Za-z0-9._~/-]{0,255}$", "default": "/"},
                "access_mode": {"type": "string", "enum": ["public", "bearer", "basic"], "default": "public"},
                "authelia_groups": {"type": "array", "maxItems": 32, "items": {"type": "string", "minLength": 1, "maxLength": 128}},
                "mapping": {"type": "object", "maxProperties": 16, "additionalProperties": {"type": "string", "pattern": r"^\$\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){0,7}$"}},
            },
            "additionalProperties": False,
        }
    if adapter_id != "es-de":
        return None
    return {
        "type": "object",
        "properties": {
            _LIBRARY_KEY: {
                "type": "string",
                "minLength": 1,
                "maxLength": _LIBRARY_MAX,
                "format": "relative-posix-directory",
                "default": ".",
            },
            "timezone": {
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
                "default": "system",
                "description": "每日推荐使用的 IANA 时区；默认跟随容器系统时区",
            },
        },
        # Older clients can retain their settings extensions when editing this field.
        "additionalProperties": True,
    }


def canonical_group_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Canonical form of the one *set-valued* common connector setting.

    Provisioning has always treated a missing/empty Authelia group list as
    unmapped, and sorts/deduplicates actual group names. Preserve their exact
    spelling (no trimming or case folding here). Leave unknown settings,
    ordered arrays, and malformed legacy group values untouched. This does
    not grant access or bypass the existing access-policy validation.
    """
    result = dict(settings)
    groups = result.get("authelia_groups")
    if groups is None or (isinstance(groups, list) and not groups):
        result.pop("authelia_groups", None)
    elif isinstance(groups, list) and all(isinstance(group, str) for group in groups):
        result["authelia_groups"] = sorted(set(groups))
    return result


def validate_settings(adapter_id: str, settings: dict[str, Any]) -> dict[str, Any]:
    # Validate first: canonicalizing a duplicate-heavy or malformed input must
    # not evade the original adapter-specific limits/shape checks.
    return canonical_group_settings(_validate_settings(adapter_id, settings))


def _validate_settings(adapter_id: str, settings: dict[str, Any]) -> dict[str, Any]:
    if adapter_id == "rest-http":
        return _validate_rest_settings(settings)
    if adapter_id in {"qbittorrent", "aria2"} and "import_mapping" in settings:
        from .media_import import validate_mapping
        result = dict(settings)
        result["import_mapping"] = validate_mapping(result["import_mapping"])
        return result
    if adapter_id != "es-de":
        return settings
    if _LIBRARY_KEY in settings:
        value = settings[_LIBRARY_KEY]
        error = f"ES-DE library_subdir 必须是 1 至 {_LIBRARY_MAX} 字符的相对目录（无首尾空白）；根目录使用 ."
        if (not isinstance(value, str) or not 1 <= len(value) <= _LIBRARY_MAX
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError(error)

        relative = PurePosixPath(value)
        if (value != value.strip() or relative.is_absolute() or ".." in relative.parts
                or "\\" in value or PureWindowsPath(value).drive):
            raise ValueError(error)
    timezone = settings.get("timezone", "system")
    if (not isinstance(timezone, str) or not 1 <= len(timezone.strip()) <= 64):
        raise ValueError("ES-DE timezone 必须是 system 或有效的 IANA 时区")
    timezone = timezone.strip()
    if timezone.lower() != "system":
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("ES-DE timezone 必须是 system 或有效的 IANA 时区") from None
    # No disk lookup at registration; runtime still resolves paths within ESDE_ROOT.
    return settings


_REST_PATH = re.compile(r"^/[A-Za-z0-9._~/-]{0,255}$")
_REST_EXPR = re.compile(r"^\$\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){0,7}$")


def _rest_error() -> str:
    return "REST 只读配置必须使用 GET、绝对路径和受限 JSON 字段映射"


def _validate_rest_settings(settings: dict[str, Any]) -> dict[str, Any]:
    path = settings.get("path", "/")
    mapping = settings.get("mapping", {})
    if not isinstance(path, str) or not _REST_PATH.fullmatch(path):
        raise ValueError(_rest_error())
    if not isinstance(mapping, dict) or len(mapping) > 16:
        raise ValueError(_rest_error())
    clean: dict[str, Any] = {"path": path, "mapping": {}}
    if "access_mode" in settings:
        mode = settings["access_mode"]
        if not isinstance(mode,str) or mode not in {"public","bearer","basic"}:
            raise ValueError("请选择公开、Bearer 或 Basic 读取模式")
        clean["access_mode"] = mode
    for key, expression in mapping.items():
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}", key)
                or not isinstance(expression, str) or not _REST_EXPR.fullmatch(expression)):
            raise ValueError(_rest_error())
        clean["mapping"][key] = expression
    if "authelia_groups" in settings:
        groups = settings["authelia_groups"]
        if (not isinstance(groups, list) or len(groups) > 32 or any(
                not isinstance(group, str) or not 1 <= len(group) <= 128 or group != group.strip()
                or any(ord(char) < 32 or ord(char) == 127 for char in group) for group in groups)):
            raise ValueError("Authelia groups 必须为有效的用户组名称列表")
        clean["authelia_groups"] = list(dict.fromkeys(groups))
    return clean
