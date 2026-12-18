"""Typed write-time checks for settings already used by adapters."""
from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

_LIBRARY_KEY = "library_subdir"
_LIBRARY_MAX = 240


def settings_schema(adapter_id: str) -> dict | None:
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
