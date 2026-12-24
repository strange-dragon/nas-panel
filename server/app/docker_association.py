"""Safe, explicit Docker service association plans.

Discovery remains read-only. The caller must first review a plan and then send
an explicit confirmation before any service rows are created. No Docker
configuration is modified and credentials are never inferred.
"""
from __future__ import annotations

from typing import Any
import re
from hashlib import sha256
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
    if not (name and project and service):
        return ""
    if any(v and not re.fullmatch(r"[A-Za-z0-9_.-]+", v) for v in (project, service, name)):
        return ""
    return "/".join((project, service, name, _text(candidate.get("adapter_id"), 40)))


def _compose(origin: str) -> tuple[str, str, str] | None:
    # Project/service identifies a deployment, but not its individual replicas.
    if not isinstance(origin, str) or len(origin) > 430:
        return None
    parts = origin.split("/")
    if len(parts) == 4 and all(re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", p) for p in parts):
        return parts[0], parts[1], parts[3]
    return None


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


def _match(candidate: dict, services: list[dict]) -> tuple[str | None, str, bool]:
    """Choose the strongest evidence across all rows, never the first iteration hit."""
    adapter = candidate["adapter_id"]
    services = [s for s in services if isinstance(s.get("id"), str) and s["id"]]
    def decide(rows, reason, *, legacy=False):
        if len(rows) == 1 and (rows[0].get("adapter_id") == adapter or
                              legacy and not rows[0].get("adapter_id")):
            return rows[0]["id"], reason, False
        return None, "候选身份与已有服务冲突。请核对适配器，并用 nas-panel.service-id 指定正确的已有服务后重新扫描。", True

    label = candidate.get("service_id")
    digest = candidate.get("service_id_digest")
    if (candidate.get("service_id_invalid") or (label is not None and
            (not isinstance(label, str) or not re.fullmatch(r"[0-9a-f]{32}", label)))):
        return None, "nas-panel.service-id 标签无效。请填写已有服务 ID 或移除错误标签后重新扫描。", True
    if label or digest:
        rows = [s for s in services if (s["id"] == label if label else
                sha256(s["id"].encode()).hexdigest() == digest)]
        if not rows:
            return None, "标签指定的服务不存在或不可见。请核对 nas-panel.service-id 后重新扫描。", True
        return decide(rows, "Docker 标签明确指定了已有服务")

    def settings(s):
        return s["settings"] if isinstance(s.get("settings"), dict) else {}
    rows = [s for s in services if settings(s).get("docker_container_id") == candidate["container_id"]]
    if rows:
        return decide(rows, "服务设置记录了同一 Docker 容器")
    origin = _origin(candidate)
    if origin:
        compose = _compose(origin)
        rows = [s for s in services if settings(s).get("docker_origin") == origin or
                ("docker_origin" not in settings(s) and _legacy_origin(candidate, settings(s), _url(s.get("base_url"))))]
        if rows:
            return decide(rows, "同一 Docker 服务，请核对原服务地址。未自动更改地址。", legacy=True)
        # A renamed container and a second replica look the same at this level.
        # Neither can inherit another replica's identity or credentials by guess.
        if compose and any(_compose(settings(s).get("docker_origin")) == compose for s in services):
            return None, "同一 Compose 服务下的容器标识不同。请核对副本，并用 nas-panel.service-id 明确选择。", True
    rows = [s for s in services if s.get("adapter_id") == adapter and any(
        candidate[k] and candidate[k] == _url(s.get(k)) for k in ("base_url", "public_url"))]
    if rows:
        return decide(rows, "适配器及完整服务地址与 Docker 候选一致")
    return None, "", False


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
        bad_adapter_label = candidate.get("adapter_id_invalid") or (candidate.get("source") == "docker-label" and not get_manifest(adapter))
        if not get_manifest(adapter):
            adapter = "generic-http"
        manifest = get_manifest(adapter) or get_manifest("generic-http") or {}
        base_url = _url(override.get("base_url") or candidate.get("base_url"))
        public_url = _url(override.get("public_url") or candidate.get("public_url"))
        name = _text(override.get("name") or candidate.get("name") or candidate_id, 100)
        match_target = {**candidate, "adapter_id": adapter, "base_url": base_url, "public_url": public_url}
        service_id, match_reason, conflict = ((None, "Docker 适配器标签无效，请核对后重新扫描。", True)
                                              if bad_adapter_label else _match(match_target, existing))
        category = _text(manifest.get("category"), 40) or "general"
        dashboard_view = _text(manifest.get("dashboard_view"), 40) or "home"
        state = "needs_review" if conflict else "matched" if service_id else ("ready" if base_url else "needs_address")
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
