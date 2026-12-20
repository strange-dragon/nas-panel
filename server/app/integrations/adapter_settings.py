"""Typed write-time checks for settings already used by adapters."""
from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath
from typing import Any
import re

_LIBRARY_KEY = "library_subdir"
_LIBRARY_MAX = 240


def settings_schema(adapter_id: str) -> dict | None:
    if adapter_id == "rest-http":
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "pattern": r"^/[A-Za-z0-9._~/-]{0,255}$", "default": "/"},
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
        },
        # Older clients can retain their settings extensions when editing this field.
        "additionalProperties": True,
    }


def validate_settings(adapter_id: str, settings: dict[str, Any]) -> dict[str, Any]:
    if adapter_id == "rest-http":
        return _validate_rest_settings(settings)
    if adapter_id != "es-de" or _LIBRARY_KEY not in settings:
        return settings
    value = settings[_LIBRARY_KEY]
    error = f"ES-DE library_subdir 必须是 1 至 {_LIBRARY_MAX} 字符的相对目录（无首尾空白）；根目录使用 ."
    if (not isinstance(value, str) or not 1 <= len(value) <= _LIBRARY_MAX
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError(error)

    relative = PurePosixPath(value)
    if (value != value.strip() or relative.is_absolute() or ".." in relative.parts
            or "\\" in value or PureWindowsPath(value).drive):
        raise ValueError(error)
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
    for key, expression in mapping.items():
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}", key)
                or not isinstance(expression, str) or not _REST_EXPR.fullmatch(expression)):
            raise ValueError(_rest_error())
        clean["mapping"][key] = expression
    return clean
