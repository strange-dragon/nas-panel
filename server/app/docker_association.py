"""Safe, explicit Docker service association plans.

Discovery remains read-only. The caller must first review a plan and then send
an explicit confirmation before any service rows are created. No Docker
configuration is modified and credentials are never inferred.
"""
from __future__ import annotations

from typing import Any
import re
from urllib.parse import urlsplit

from .collectors.docker_hints import confirmation_id
from .integrations.detector import normalize_service_url
from .integrations.registry import get_manifest

_MAX = 20
_CONTAINER_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _text(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _url(value: Any) -> str:
    if not value:
        return ""
    try:
        return normalize_service_url(value)
    except (TypeError, ValueError):
        return ""


def _override(candidate_id: str, overrides: dict[str, Any] | None) -> dict[str, str]:
    raw = (overrides or {}).get(candidate_id)
    if not isinstance(raw, dict):
        return {}
    result: dict[str, str] = {}
    for key, limit in (("name", 100), ("adapter_id", 40), ("base_url", 2048), ("public_url", 2048)):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            result[key] = value.strip()[:limit]
    return result


def _origin(candidate: dict[str, Any]) -> str:
    # The confirmation ID changes when a published port changes. Keep a
    # separate, stable identity for previously registered suggestions.
    if candidate.get("source") not in {"docker-image", "docker-label"}:
        return ""
    name = _text(candidate.get("name"), 128)
    project = _text(candidate.get("compose_project"), 128)
    service = _text(candidate.get("compose_service"), 128)
    if not name or (candidate["source"] == "docker-label" and not (project and service)):
        return ""
    return "/".join((project, service, name, _text(candidate.get("adapter_id"), 40)))


def _legacy_origin(candidate: dict, settings: dict, old_base: str) -> bool:
    # Existing installations stored only the review key. Recompute it for
    # the old mapped port. Never match a name or image alone.
    old_key = str(settings.get("docker_container_id") or "")
    if candidate.get("source") != "docker-image" or not old_key.startswith("hint-") or not old_base:
        return False
    parsed = urlsplit(old_base)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    for ipv4, ipv6 in ((port, None), (None, port), (port, port)):
        hint = {"adapter": candidate["adapter_id"], "ipv4": ipv4, "ipv6": ipv6, "hostname": port}
        if old_key == confirmation_id(candidate.get("compose_project"), candidate.get("compose_service"),
                                      candidate.get("name"), old_base, hint):
            return True
    return False


def _match(candidate: dict[str, Any], service: dict[str, Any]) -> tuple[bool, str]:
    candidate_id = str(candidate.get("container_id") or "")
    labeled_service = str(candidate.get("service_id") or "")
    if labeled_service and labeled_service == str(service.get("id") or ""):
        return True, "Docker 标签明确指定了已有服务"
    settings = service.get("settings")
    if isinstance(settings, dict) and settings.get("docker_container_id") == candidate_id:
        return True, "服务设置记录了同一 Docker 容器"
    base = _url(candidate.get("base_url"))
    service_base = _url(service.get("base_url"))
    if base and service_base and base == service_base:
        return True, "服务地址与 Docker 候选一致"
    public = _url(candidate.get("public_url"))
    service_public = _url(service.get("public_url"))
    if public and service_public and public == service_public:
        return True, "浏览器地址与 Docker 候选一致"
    origin = _origin(candidate)
    if origin and isinstance(settings, dict) and (
            settings.get("docker_origin") == origin or
            ("docker_origin" not in settings and _legacy_origin(candidate, settings, service_base))):
        return True, "同一 Docker 服务的地址已变化，请编辑原服务并重新验证凭据。未自动更改地址。"
    return False, ""


def build_docker_association_plan(
    candidates: list[dict[str, Any]],
    services: list[dict[str, Any]],
    *,
    overrides: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build deterministic, credential-free drafts from selected candidates."""
    if len(candidates) > _MAX:
        raise ValueError("一次最多处理 20 个 Docker 候选")
    existing = [item for item in services if isinstance(item, dict)]
    plans: list[dict[str, Any]] = []
    for candidate in sorted(candidates, key=lambda item: str(item.get("container_id") or "")):
        candidate_id = _text(candidate.get("container_id"), 128)
        if not _CONTAINER_ID.fullmatch(candidate_id):
            continue
        override = _override(candidate_id, overrides)
        adapter = _text(override.get("adapter_id") or candidate.get("adapter_id"), 40)
        if not get_manifest(adapter):
            adapter = "generic-http"
        manifest = get_manifest(adapter) or get_manifest("generic-http") or {}
        base_url = _url(override.get("base_url") or candidate.get("base_url"))
        public_url = _url(override.get("public_url") or candidate.get("public_url"))
        name = _text(override.get("name") or candidate.get("name") or candidate_id, 100)
        service_id = None
        match_reason = ""
        match_target = {**candidate, "base_url": base_url, "public_url": public_url}
        for service in existing:
            matched, reason = _match(match_target, service)
            if matched:
                service_id = str(service.get("id") or "") or None
                match_reason = reason
                break
        category = _text(manifest.get("category"), 40) or "general"
        dashboard_view = _text(manifest.get("dashboard_view"), 40) or "home"
        state = "matched" if service_id else ("ready" if base_url else "needs_address")
        origin = _origin(candidate)
        draft = {
            "name": name,
            "icon": "box",
            "adapter_id": adapter,
            "base_url": base_url,
            "public_url": public_url or None,
            "visibility": "admin",
            "allowed_groups": [],
            "credential_mode": _text(manifest.get("default_credential_mode"), 20) or "per-user",
            # This is an identity marker, not a secret. It makes repeated
            # explicit confirmation idempotent.
            "settings": {"docker_container_id": candidate_id,
                         **({"docker_origin": origin} if origin else {})},
        }
        plans.append({
            "container_id": candidate_id,
            "container_name": name,
            "compose_project": _text(candidate.get("compose_project"), 128) or None,
            "compose_service": _text(candidate.get("compose_service"), 128) or None,
            "image": _text(candidate.get("image"), 160) or None,
            "adapter_id": adapter,
            "base_url": base_url,
            "public_url": public_url or None,
            "matched_service_id": service_id,
            "match_reason": match_reason or None,
            "state": state,
            "can_register": state == "ready",
            "draft": draft,
            "layout": {
                "category": category,
                "view": dashboard_view,
                "recommendation": "按集成类型放入对应首页分组；仍需在页面确认布局",
            },
        })
    return plans
