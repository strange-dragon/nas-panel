"""Authorized service health, summary and instance media routes."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from . import auth, config
from .integrations import detector as service_detector
from .integrations import registry as integration_registry
from .integrations import runtime as integration_runtime
from .integrations import store as service_store
from .service_routes import is_admin

router = APIRouter()


def valid_state(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 64


def same_service_revision(current: dict | None, expected: dict) -> bool:
    """Ignore volatile in-memory collection status when checking configuration freshness."""
    return bool(current and current.get("id") == expected.get("id")
                and current.get("revision") == expected.get("revision"))


def image_response(raw: bytes, kind: str) -> Response:
    return Response(raw, media_type=kind,
                    headers={"cache-control": "no-store", "x-content-type-options": "nosniff"})


@router.post("/api/services/{service_id}/test")
async def test_service(service_id: str, request: Request):
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    service = service_store.get_service(service_id)
    if not service:
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    if request.headers.get("X-NAS-Service-Revision", str(service["revision"])) != str(service["revision"]):
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    adapter = service["adapter_id"]
    if adapter == "docker":
        from .collectors.docker import _snapshot_file, ping_docker
        snapshot_path = _snapshot_file()
        if not (snapshot_path or config.DOCKER_SOCK):
            result = {"reachable": False, "health_state": "unknown"}
        else:
            healthy = await asyncio.to_thread(ping_docker)
            result = {"reachable": healthy, "health_state": "healthy" if healthy else "unhealthy",
                      "status_code": 200 if healthy and not snapshot_path else None}
    elif adapter == "es-de":
        from .integrations.esde import read_library
        try:
            data = await asyncio.to_thread(read_library, service.get("settings") or {}, service_id)
            healthy = data["state"] in {"healthy", "empty"}
            result = {"reachable": healthy, "health_state": "healthy" if healthy else "unhealthy",
                      "library_state": data["state"], "counts": data.get("counts")}
        except ValueError:
            result = {"reachable": False, "health_state": "unhealthy", "library_state": "unavailable"}
    else:
        try:
            result = await service_detector.probe_service(service["base_url"], adapter, verify_selected=True)
        except ValueError:
            return JSONResponse({"error": "unsafe_or_invalid_service_url"}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not isinstance(result, dict) or type(result.get("reachable")) is not bool:
        return JSONResponse({"error": "invalid_service_health_response"}, status_code=502)
    state = result.get("health_state")
    if not isinstance(state, str) or state not in service_store.HEALTH_STATES or (state == "healthy" and not result["reachable"]):
        return JSONResponse({"error": "invalid_service_health_response"}, status_code=502)
    health = service_store.record_health(service_id, result, expected_revision=service["revision"])
    if health is None:
        return JSONResponse({"error": "service_changed"}, status_code=409)
    summary = {"reachable": result["reachable"], "health_state": state, "status_code": health["status_code"]}
    if health["error"] is not None:
        summary["error"] = health["error"]
    if adapter == "es-de" and result.get("library_state") in ("healthy", "empty", "unavailable"):
        summary["library_state"] = result["library_state"]
    return JSONResponse({"ok": state == "healthy", "result": summary, "health": health})


@router.get("/api/services/{service_id}/data")
async def service_data(service_id: str, request: Request):
    user = request.state.user
    service = service_store.get_service(service_id)
    if not service or not service_store.can_access(service, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    refresh = request.query_params.get("refresh") == "1"
    try:
        data = await integration_runtime.collect_service_data(service, user, refresh=refresh)
    except service_store.ServiceChanged:
        return JSONResponse({"error": "service_changed"}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"error": "service_configuration_error", "message": str(exc)}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    current = service_store.get_service(service_id)
    if not current or not same_service_revision(current, service) or not service_store.can_access(current, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if not isinstance(data, dict) or not valid_state(data.get("state")):
        return JSONResponse({"error": "invalid_service_data_response"}, status_code=502)
    return JSONResponse({"data": data})


@router.get("/api/services/{service_id}/overview")
async def service_overview(service_id: str, request: Request):
    service = service_store.get_service_for_user(service_id, request.state.user)
    if not service:
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    manifest = integration_registry.get_manifest(service["adapter_id"])
    return JSONResponse({
        "service": service, "integration": manifest,
        "widgets": (manifest or {}).get("default_widgets", []),
        "data_status": "manifest-only" if (manifest or {}).get("implementation") != "ready" else "runtime-available",
        "data_fields": (manifest or {}).get("data_fields", []),
        "planned_widgets": (manifest or {}).get("planned_widgets", []),
    })


@router.get("/api/services/{service_id}/media/{media_id}")
async def service_media(service_id: str, media_id: str, request: Request):
    """Serve service-owned artwork only after checking the caller's service ACL."""
    service = service_store.get_service(service_id)
    if not service or not service_store.can_access(service, request.state.user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    adapter = service.get("adapter_id")
    if adapter in {"jellyfin", "opensubsonic", "webmusic"}:
        user = request.state.user
        token = request.cookies.get(auth.SESSION_COOKIE)
        if adapter in {"opensubsonic", "webmusic"} and auth.session_user(token) != user:
            return Response(status_code=401)
        fetch = {"jellyfin": integration_runtime.jellyfin_artwork, "opensubsonic": integration_runtime.opensubsonic_artwork,
                 "webmusic": integration_runtime.webmusic_artwork}[adapter]
        try:
            image = await fetch(service, user, media_id)
        except (ValueError, service_store.ServiceChanged):
            image = None
        if auth.session_user(token) != user:
            return Response(status_code=401)
        current = service_store.get_service(service_id)
        if not image or not same_service_revision(current, service) or not current or not service_store.can_access(current, user):
            return Response(status_code=404)
        raw, kind = image
        if not isinstance(raw, bytes) or not raw or kind not in {"image/jpeg", "image/png", "image/webp"}:
            return Response(status_code=404)
        return image_response(raw, kind)
    if service.get("adapter_id") != "es-de":
        return JSONResponse({"error": "media_not_found"}, status_code=404)
    from .integrations import esde as esde_integration
    try:
        image_path = await asyncio.to_thread(
            esde_integration.find_game_image, media_id, service.get("settings") or {}
        )
    except ValueError:
        return JSONResponse({"error": "media_not_found"}, status_code=404)
    user = request.state.user
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    current = service_store.get_service(service_id)
    if not current or not same_service_revision(current, service) or not service_store.can_access(current, user):
        return Response(status_code=404)
    if not image_path:
        return Response(status_code=404)
    media_type = {
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".webp": "image/webp", ".gif": "image/gif",
    }.get(image_path.suffix.lower())
    if not media_type:
        return Response(status_code=404)
    try:
        raw = await asyncio.to_thread(esde_integration.read_game_image, image_path, service.get("settings") or {})
    except (ValueError, OSError):
        return Response(status_code=404)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    current = service_store.get_service(service_id)
    if not same_service_revision(current, service) or not service_store.can_access(current, user):
        return Response(status_code=404)
    return image_response(raw, media_type)


@router.get("/api/media/jellyfin/{item_id}")
@router.get("/api/media/music/{item_id}")
async def retired_global_media(item_id: str):
    """Legacy shared-key proxies were not instance-authorized; never use them."""
    return Response(status_code=404)
