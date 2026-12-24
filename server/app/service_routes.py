"""Service registry and discovery routes. Credentials and media remain separate."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from . import auth
from .contracts import RequestBodyError, json_object
from .docker_association import build_docker_association_plan
from .collectors.docker import discover_web_services as dockc_discover_web_services
from .collectors.docker import read_docker_inventory
from .integrations import detector as service_detector
from .integrations import registry as integration_registry
from .integrations import runtime as integration_runtime
from .integrations import store as service_store
from .service_contracts import (
    DockerAssociationInput,
    FavoriteInput,
    ServiceConfigInput,
    ServiceCreateInput,
    ServiceDiscoveryInput,
    ServicePatchInput,
)

router = APIRouter()


async def service_payload(request: Request, model: type[ServiceConfigInput]) -> dict[str, Any]:
    raw = await json_object(request, limit=64 * 1024, invalid_shape="json_object_required")
    if "credentials" in raw:
        raise RequestBodyError("invalid_service", message="服务账号凭据必须通过独立的 credentials API 保存")
    try:
        return model.model_validate(raw).model_dump(exclude_unset=True)
    except ValidationError:
        # Pydantic's standard detail can contain rejected input; don't echo it.
        raise RequestBodyError("invalid_service", message="服务配置的字段类型或长度无效") from None


def is_admin(user: dict) -> bool:
    return user.get("role") == "admin"


@router.get("/api/integrations")
async def list_integrations(request: Request):
    return JSONResponse({"integrations": integration_registry.list_manifests()})


@router.post("/api/services/discover")
async def discover_service(request: Request):
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    session = request.cookies.get(auth.SESSION_COOKIE)
    if auth.session_user(session) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        raw = await json_object(request, limit=4096, invalid_shape="url_required")
    except RequestBodyError as exc:
        return exc.response()
    try:
        data = ServiceDiscoveryInput.model_validate(raw)
    except ValidationError:
        if not isinstance(raw.get("url"), str):
            return JSONResponse({"error": "url_required"}, status_code=400)
        return JSONResponse({"error": "unsafe_or_invalid_service_url", "message": "服务地址或适配器格式无效"}, status_code=400)
    try:
        result = await service_detector.probe_service(data.url, data.adapter_id)
    except ValueError as exc:
        return JSONResponse({"error": "unsafe_or_invalid_service_url", "message": str(exc)}, status_code=400)
    # Discovery can perform a network request; do not return its result after
    # the browser session was revoked while the probe was running.
    if auth.session_user(session) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse(result)


@router.get("/api/services/discover/docker")
async def discover_docker_services(request: Request):
    """Admin-only, read-only Docker discovery. This endpoint never auto-registers services."""
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    session = request.cookies.get(auth.SESSION_COOKIE)
    if auth.session_user(session) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    result = await asyncio.to_thread(dockc_discover_web_services)
    # The Docker read may block on the daemon; re-check before returning the
    # candidate list so a revoked admin cannot receive stale discovery data.
    if auth.session_user(session) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse(result)


@router.post("/api/services/discover/docker/plan")
async def plan_docker_associations(request: Request):
    """Preview selected Docker candidates and deterministic registration drafts."""
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "docker_user_mismatch"}, status_code=409)
    try:
        raw = await json_object(request, limit=16 * 1024, invalid_shape="docker_association_invalid")
        data = DockerAssociationInput.model_validate(raw)
    except RequestBodyError as exc:
        return exc.response()
    except ValidationError:
        return JSONResponse({"error": "docker_association_invalid", "message": "请选择 1 至 20 个不同的 Docker 容器"}, status_code=400)
    if len(data.container_ids) != len(set(data.container_ids)):
        return JSONResponse({"error": "docker_association_invalid", "message": "不能重复选择同一 Docker 容器"}, status_code=400)
    session = request.cookies.get(auth.SESSION_COOKIE)
    if auth.session_user(session) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    result = await asyncio.to_thread(dockc_discover_web_services)
    if auth.session_user(session) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not result.get("available"):
        return JSONResponse({"error": "docker_discovery_unavailable", "message": result.get("message", "Docker 自动发现不可用")}, status_code=503)
    candidates = [item for item in result.get("services", [])
                  if isinstance(item, dict) and item.get("container_id") in data.container_ids]
    missing = sorted(set(data.container_ids) - {item.get("container_id") for item in candidates})
    if missing:
        return JSONResponse({"error": "docker_candidate_missing", "container_ids": missing}, status_code=409)
    plans = build_docker_association_plan(
        candidates, service_store.list_services(user),
        overrides={key: value.model_dump(exclude_none=True) for key, value in data.overrides.items()},
    )
    return JSONResponse({"applied": False, "requires_confirmation": True, "plans": plans})


@router.post("/api/services/discover/docker/register")
async def register_docker_associations(request: Request):
    """Create only reviewed drafts after an explicit confirmation; never saves credentials."""
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "docker_user_mismatch"}, status_code=409)
    try:
        raw = await json_object(request, limit=16 * 1024, invalid_shape="docker_association_invalid")
        data = DockerAssociationInput.model_validate(raw)
    except RequestBodyError as exc:
        return exc.response()
    except ValidationError:
        return JSONResponse({"error": "docker_association_invalid", "message": "请选择 1 至 20 个不同的 Docker 容器"}, status_code=400)
    if data.confirm is not True:
        return JSONResponse({"error": "confirmation_required", "message": "请先查看预览并明确确认注册"}, status_code=400)
    if len(data.container_ids) != len(set(data.container_ids)):
        return JSONResponse({"error": "docker_association_invalid", "message": "不能重复选择同一 Docker 容器"}, status_code=400)
    session = request.cookies.get(auth.SESSION_COOKIE)
    if auth.session_user(session) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    result = await asyncio.to_thread(dockc_discover_web_services)
    if auth.session_user(session) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not result.get("available"):
        return JSONResponse({"error": "docker_discovery_unavailable", "message": result.get("message", "Docker 自动发现不可用")}, status_code=503)
    candidates = [item for item in result.get("services", [])
                  if isinstance(item, dict) and item.get("container_id") in data.container_ids]
    missing = sorted(set(data.container_ids) - {item.get("container_id") for item in candidates})
    if missing:
        return JSONResponse({"error": "docker_candidate_missing", "container_ids": missing}, status_code=409)
    existing = service_store.list_services(user)
    overrides = {key: value.model_dump(exclude_none=True) for key, value in data.overrides.items()}
    plans = build_docker_association_plan(candidates, existing, overrides=overrides)
    by_id = {item["container_id"]: item for item in candidates}
    applied: list[dict[str, Any]] = []
    created: list[dict[str, Any]] = []
    for plan in plans:
        if plan["can_register"] and created:
            # Earlier rows in this batch are now existing services too.
            plan = build_docker_association_plan([by_id[plan["container_id"]]], existing + created, overrides=overrides)[0]
        if plan["matched_service_id"]:
            applied.append({**plan, "result": "already_registered"})
            continue
        if not plan["can_register"]:
            applied.append({**plan, "result": plan["state"]})
            continue
        try:
            service = service_store.create_service(plan["draft"], user["id"])
        except ValueError as exc:
            applied.append({**plan, "result": "error", "message": str(exc)})
            continue
        created.append(service)
        applied.append({**plan, "result": "created", "service_id": service["id"], "service": service})
    return JSONResponse({"applied": True, "requires_confirmation": False, "plans": applied})


@router.get("/api/services/discover/docker/inventory")
async def discover_docker_inventory(request: Request):
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    if request.headers.get("X-NAS-User-ID") != user["id"]:
        return JSONResponse({"error": "inventory_user_mismatch"}, status_code=409)
    session = request.cookies.get(auth.SESSION_COOKIE)
    if auth.session_user(session) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    result = await asyncio.to_thread(read_docker_inventory)
    if auth.session_user(session) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/api/services")
async def list_services(request: Request):
    user=request.state.user
    expected=request.headers.getlist("x-nas-user-id")
    headers={"Cache-Control":"no-store","Vary":"Cookie"}
    if expected and expected != [user["id"]]:
        return JSONResponse({"error":"account_changed"},status_code=409,headers=headers)
    rows=service_store.list_services(user)
    if expected and auth.session_user(request.cookies.get(auth.SESSION_COOKIE),read_only=True) != user:
        return JSONResponse({"error":"unauthorized"},status_code=401,headers=headers)
    return JSONResponse({"services":rows},headers=headers)


@router.post("/api/services")
async def create_service(request: Request):
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    try:
        data = await service_payload(request, ServiceCreateInput)
    except RequestBodyError as exc:
        return exc.response()
    adapter_id = str(data.get("adapter_id") or "generic-http")
    if not integration_registry.get_manifest(adapter_id):
        return JSONResponse({"error": "unknown_adapter"}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    try:
        service = service_store.create_service(data, user["id"])
    except ValueError as exc:
        return JSONResponse({"error": "invalid_service", "message": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "service": service}, status_code=201)


@router.get("/api/services/{service_id}")
async def get_service(service_id: str, request: Request):
    service = service_store.get_service_for_user(service_id, request.state.user)
    if not service:
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    return JSONResponse({"service": service})


@router.put("/api/services/{service_id}/favorite")
async def put_service_favorite(service_id: str, request: Request):
    user = request.state.user
    if request.headers.get("X-NAS-User-ID") != user["id"]:
        return JSONResponse({"error": "favorite_user_mismatch"}, status_code=409)
    try:
        raw = await json_object(request, limit=1024, invalid_shape="favorite_boolean_required")
        data = FavoriteInput.model_validate(raw)
    except RequestBodyError as exc:
        return exc.response()
    except ValidationError:
        return JSONResponse({"error": "favorite_boolean_required"}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not service_store.set_favorite(service_id, user, data.favorite):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    return JSONResponse({"ok": True, "favorite": data.favorite})


@router.patch("/api/services/{service_id}")
async def patch_service(service_id: str, request: Request):
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    try:
        data = await service_payload(request, ServicePatchInput)
    except RequestBodyError as exc:
        return exc.response()
    if "adapter_id" in data and not integration_registry.get_manifest(str(data["adapter_id"])):
        return JSONResponse({"error": "unknown_adapter"}, status_code=400)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        service = service_store.update_service(service_id, data, user["id"])
    except service_store.CredentialResetRequired as exc:
        return JSONResponse({"error": "credential_reset_required", "message": str(exc)}, status_code=409)
    except service_store.ServiceChanged as exc:
        return JSONResponse({"error": "service_changed", "message": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"error": "invalid_service", "message": str(exc)}, status_code=400)
    if not service:
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if service["config_revision"] != data.get("revision"):
        integration_runtime.clear_service_cache(service_id)
    return JSONResponse({"ok": True, "service": service})


@router.delete("/api/services/{service_id}")
async def remove_service(service_id: str, request: Request):
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    # Lazy import: service_actions uses this module's role helper.
    from .service_actions import delete_registry_service
    return delete_registry_service(service_id, user["id"])
