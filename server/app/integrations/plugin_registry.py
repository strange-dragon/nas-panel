"""Versioned integration plugin contract and registry.

The registry owns metadata only. Runtime collectors register separately so a new
integration can expose a manifest without changing the request routing path.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Iterable, Mapping


_REQUIRED_MANIFEST_KEYS = frozenset({
    "id", "name", "version", "category", "capabilities", "default_widgets",
})


@dataclass(frozen=True)
class IntegrationPlugin:
    """Metadata contract for one service integration."""

    adapter_id: str
    manifest: Mapping[str, Any]

    def __post_init__(self) -> None:
        adapter_id = self.adapter_id.strip()
        if not adapter_id or adapter_id != self.manifest.get("id"):
            raise ValueError("plugin adapter_id must match manifest id")
        missing = _REQUIRED_MANIFEST_KEYS.difference(self.manifest)
        if missing:
            raise ValueError(
                "plugin manifest missing required fields: " + ", ".join(sorted(missing))
            )
        object.__setattr__(self, "adapter_id", adapter_id)
        object.__setattr__(self, "manifest", deepcopy(dict(self.manifest)))

    def public_manifest(self) -> dict[str, Any]:
        return deepcopy(dict(self.manifest))


class PluginRegistry:
    """Deterministic, duplicate-safe registry for integration metadata."""

    def __init__(self, plugins: Iterable[IntegrationPlugin] = ()) -> None:
        self._plugins: dict[str, IntegrationPlugin] = {}
        for plugin in plugins:
            self.register(plugin)

    def register(self, plugin: IntegrationPlugin) -> IntegrationPlugin:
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
