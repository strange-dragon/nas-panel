"""Versioned integration plugin contract and registry.

The metadata registry is separate from the trusted runtime collector registry. Runtime
collectors are registered explicitly by application code; manifests never execute code.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re
from typing import Any, Callable, Iterable, Mapping


_REQUIRED_MANIFEST_KEYS = frozenset({
    "id", "name", "version", "category", "capabilities", "default_widgets",
})
_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ALLOWED_CREDENTIAL_MODES = frozenset({"per-user", "shared"})


def _string_list(value: Any, field: str, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or (not allow_empty and not value):
        raise ValueError(f"plugin manifest {field} must be a non-empty list")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"plugin manifest {field} must contain non-empty strings")
    return [item.strip() for item in value]


def _validate_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(manifest, Mapping):
        raise ValueError("plugin manifest must be a mapping")
    missing = _REQUIRED_MANIFEST_KEYS.difference(manifest)
    if missing:
        raise ValueError(
            "plugin manifest missing required fields: " + ", ".join(sorted(missing))
        )
    result = deepcopy(dict(manifest))
    for field in ("id", "name", "version", "category"):
        value = result.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"plugin manifest {field} must be a non-empty string")
        result[field] = value.strip()
    if not _ID_PATTERN.fullmatch(result["id"]):
        raise ValueError("plugin manifest id must use lowercase letters, digits, '.', '_' or '-'")
    _string_list(result["capabilities"], "capabilities")
    _string_list(result["default_widgets"], "default_widgets")
    credential_modes = _string_list(
        result.get("credential_modes", ["per-user"]), "credential_modes"
    )
    unknown_modes = set(credential_modes) - _ALLOWED_CREDENTIAL_MODES
    if unknown_modes:
        raise ValueError("plugin manifest credential_modes contains unsupported values")
    default_mode = result.get("default_credential_mode", credential_modes[0])
    if default_mode not in credential_modes:
        raise ValueError("plugin manifest default_credential_mode must be declared")
    result["credential_modes"] = credential_modes
    result["default_credential_mode"] = default_mode
    default_access = result.get("default_access_policy", {})
    if not isinstance(default_access, Mapping):
        raise ValueError("plugin manifest default_access_policy must be an object")
    visibility = default_access.get("visibility", "admin")
    if visibility not in {"admin", "members", "groups"}:
        raise ValueError("plugin manifest default_access_policy.visibility is invalid")
    allowed_groups = default_access.get("allowed_groups", [])
    if not isinstance(allowed_groups, list) or any(
        not isinstance(group, str) or not group.strip() for group in allowed_groups
    ):
        raise ValueError("plugin manifest default_access_policy.allowed_groups is invalid")
    return result


@dataclass(frozen=True)
class IntegrationPlugin:
    """Metadata contract for one service integration."""

    adapter_id: str
    manifest: Mapping[str, Any]

    def __post_init__(self) -> None:
        adapter_id = self.adapter_id.strip() if isinstance(self.adapter_id, str) else ""
        normalized = _validate_manifest(self.manifest)
        if not adapter_id or adapter_id != normalized["id"]:
            raise ValueError("plugin adapter_id must match manifest id")
        object.__setattr__(self, "adapter_id", adapter_id)
        object.__setattr__(self, "manifest", normalized)

    def public_manifest(self) -> dict[str, Any]:
        return deepcopy(dict(self.manifest))


RuntimeCollector = Callable[[dict[str, Any], str, int], Any]


class RuntimeAdapterRegistry:
    """Explicit registry for trusted in-process runtime collectors.

    This registry is intentionally independent from plugin manifests. A manifest can
    describe an integration, but it can never supply or execute a collector. Only
    application code that imports this class can register a callable handler.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, RuntimeCollector] = {}

    def register(self, adapter_id: str, handler: RuntimeCollector) -> RuntimeCollector:
        adapter_id = adapter_id.strip() if isinstance(adapter_id, str) else ""
        if not _ID_PATTERN.fullmatch(adapter_id):
            raise ValueError("runtime adapter id must use lowercase letters, digits, '.', '_' or '-'")
        if not callable(handler):
            raise TypeError("runtime adapter handler must be callable")
        if adapter_id in self._handlers:
            raise ValueError(f"duplicate runtime adapter: {adapter_id}")
        self._handlers[adapter_id] = handler
        return handler

    def get(self, adapter_id: str) -> RuntimeCollector | None:
        return self._handlers.get(str(adapter_id or "").strip())

    def ids(self) -> set[str]:
        return set(self._handlers)

    def as_mapping(self) -> dict[str, RuntimeCollector]:
        """Return a copy for compatibility with existing diagnostics/tests."""
        return dict(self._handlers)


class PluginRegistry:
    """Deterministic, duplicate-safe registry for integration metadata."""

    def __init__(self, plugins: Iterable[IntegrationPlugin] = ()) -> None:
        self._plugins: dict[str, IntegrationPlugin] = {}
        for plugin in plugins:
            self.register(plugin)

    def register(self, plugin: IntegrationPlugin) -> IntegrationPlugin:
        if not isinstance(plugin, IntegrationPlugin):
            raise TypeError("plugin registry accepts IntegrationPlugin instances only")
        if plugin.adapter_id in self._plugins:
            raise ValueError(f"duplicate integration plugin: {plugin.adapter_id}")
        self._plugins[plugin.adapter_id] = plugin
        return plugin

    def get(self, adapter_id: str) -> IntegrationPlugin | None:
        return self._plugins.get(str(adapter_id or "").strip())

    def ids(self) -> set[str]:
        return set(self._plugins)

    def plugins(self) -> tuple[IntegrationPlugin, ...]:
        return tuple(self._plugins.values())

    def manifests(self) -> list[dict[str, Any]]:
        return [plugin.public_manifest() for plugin in self._plugins.values()]
