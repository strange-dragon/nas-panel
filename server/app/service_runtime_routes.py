"""Authorized service health, summary and instance media routes."""
from __future__ import annotations

import asyncio
import re
import sqlite3
from typing import Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from . import auth, config
from .integrations import detector as service_detector
from .integrations import registry as integration_registry
from .integrations import runtime as integration_runtime
from .integrations import store as service_store
from .sampling import Busy, coordinator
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
    service = service_store.get_service(service_id, user["id"])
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
    health = service_store.record_health(service_id, result, expected_revision=service["config_revision"])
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
    service = service_store.get_service(service_id, user["id"])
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
    current = service_store.get_service(service_id, user["id"])
    if not current or not same_service_revision(current, service) or not service_store.can_access(current, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if not isinstance(data, dict) or not valid_state(data.get("state")):
        return JSONResponse({"error": "invalid_service_data_response"}, status_code=502)
    return JSONResponse({"data": data})


async def _game_request(service_id, request, key, read, *, favorite=None):
    from .integrations import esde
    user = request.state.user
    service = service_store.get_service(service_id, user["id"])
    if not service or service["adapter_id"] != "es-de" or not service_store.can_access(service, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if request.headers.get("X-NAS-User-ID", user["id"] if favorite is None else "") != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    state = coordinator()
    generation = state.generations.get("local-es-de", 0)
    key = ("game-read", service_id, service["revision"], user["id"], generation, *key)

    def collect():
        settings = service.get("settings") or {}
        scope = esde.library_scope(settings)
        return scope, read(service, scope, user)

    async def scan():
        # The worker retains its permit through disconnects/timeouts, like the dashboard adapter.
        async with asyncio.timeout(5):
            await state.adapters.acquire()
        try:
            return await asyncio.to_thread(collect)
        finally:
            state.adapters.release()

    try:
        job = state.flight(state.adapter_jobs, key, scan, 27)
        result = await asyncio.wait_for(asyncio.shield(job), timeout=15)
    except (Busy, TimeoutError, ValueError, OSError, RuntimeError, sqlite3.Error):
        result = None
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    current = service_store.get_service(service_id, user["id"])
    if not same_service_revision(current, service) or not service_store.can_access(current, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if state.generations.get("local-es-de", 0) != generation:
        return JSONResponse({"error": "service_changed"}, status_code=409)
    if result is None:
        return JSONResponse({"error": "game_library_unavailable"}, status_code=503)
    scope, data = result
    if data is None:
        return JSONResponse({"error": "game_not_found"}, status_code=404)
    stamp = esde.source_stamp(service, scope)
    if (favorite is not None or "X-Game-Source" in request.headers) and request.headers.get("X-Game-Source") != stamp:
        return JSONResponse({"error": "service_changed"}, status_code=409)
    if favorite is not None:
        try:
            outcome = service_store.set_game_favorite(service, user, request.cookies.get(auth.SESSION_COOKIE),
                                                       scope, data["id"], favorite)
        except (OSError, sqlite3.Error):
            return JSONResponse({"error": "game_preferences_unavailable"}, status_code=503)
        if outcome != "ok":
            return JSONResponse({"error": outcome}, status_code=401 if outcome == "unauthorized" else 409)
        data = {"id": data["id"], "favorite": favorite}
    return JSONResponse({**data, "source": stamp}, headers={"Cache-Control": "private, no-store"})


@router.get("/api/services/{service_id}/games")
async def game_catalogue(service_id: str, request: Request,
                         page: int = Query(1, ge=1, le=50000),
                         q: str = Query("", max_length=200), system: str = Query("", max_length=80),
                         view: Literal["all", "favorites", "recent"] = "all"):
    from .integrations import esde
    def read(service, scope, user):
        ids = service_store.game_favorites(service_id, user["id"], scope)
        return esde.catalogue_page(service.get("settings") or {}, service_id, page, q, system, view, ids)
    return await _game_request(service_id, request, ("page", page, q, system, view), read)


@router.get("/api/services/{service_id}/games/{game_id}")
async def esde_detail(service_id: str, game_id: str, request: Request):
    from .integrations import esde
    if not re.fullmatch("[0-9a-f]{32}", game_id):
        return JSONResponse({"error": "game_not_found"}, status_code=404)
    def read(service, scope, user):
        game = esde.game_detail(service.get("settings") or {}, service_id, game_id)
        return {**game, "favorite": game_id in service_store.game_favorites(service_id, user["id"], scope)} if game else None
    return await _game_request(service_id, request, ("detail", game_id), read)


@router.put("/api/services/{service_id}/games/{game_id}/favorite")
@router.delete("/api/services/{service_id}/games/{game_id}/favorite")
async def esde_favorite(service_id: str, game_id: str, request: Request):
    from .integrations import esde
    if not re.fullmatch("[0-9a-f]{32}", game_id):
        return JSONResponse({"error": "game_not_found"}, status_code=404)
    def read(service, scope, user):
        return esde.game_detail(service.get("settings") or {}, service_id, game_id, metadata=False)
    return await _game_request(service_id, request, ("check", game_id), read, favorite=request.method == "PUT")


@router.get("/api/services/{service_id}/music-library")
async def service_music_library(service_id: str, request: Request):
    from .integrations import music_library, owned_services
    from .sampling import coordinator
    user = request.state.user
    service = service_store.get_service(service_id, user["id"])
    session_token = request.cookies.get(auth.SESSION_COOKIE)
    if (not service or service.get("adapter_id") != "webmusic" or service.get("credential_mode") != "per-user"
            or not service_store.can_access(service, user)):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    query = request.query_params
    shelf, off, src = query.get("shelf", "tracks"), query.get("offset", "0"), query.get("source", "")
    ref = query.get("detail_ref", "")
    if (set(query) - {"shelf", "offset", "source", "detail_ref"} or shelf not in music_library.SHELVES or not off.isascii()
            or not off.isdecimal() or len(off) > 6 or int(off) > (100000 if shelf == "lyrics" else 10000)
            or not music_library.valid_source(src)):
        return JSONResponse({"error": "invalid_library_query"}, status_code=400)
    if shelf == "lyrics":
        if src or not music_library.valid_ref(ref):
            return JSONResponse({"error": "invalid_library_query"}, status_code=400)
    elif ((int(off) and (not src or shelf not in {"tracks", "albums", "playlists"}))
            or ("detail_ref" in query and (shelf != "playlists" or int(off) or not src or not music_library.valid_ref(ref)))):
        return JSONResponse({"error": "invalid_library_query"}, status_code=400)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    revision = request.headers.get("X-NAS-Service-Revision")
    if (revision is not None or ref) and revision != str(service["revision"]):
        return JSONResponse({"error": "service_changed"}, status_code=409)
    def credentials():
        return service_store.load_credentials(service_id, user["id"], expected_revision=service["revision"])
    try:
        creds = credentials()
        async with asyncio.timeout(12), coordinator().adapters:
            if auth.session_user(session_token) != user:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            current = service_store.get_service(service_id, user["id"])
            if not same_service_revision(current, service) or not service_store.can_access(current, user) or credentials() != creds:
                return JSONResponse({"error": "service_changed"}, status_code=409)
            result = await owned_services.webmusic_data(service, creds, user_id=user["id"], library=(shelf, int(off), src, ref))
        if auth.session_user(session_token) != user:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        current = service_store.get_service(service_id, user["id"])
        if not same_service_revision(current, service) or not service_store.can_access(current, user) or credentials() != creds:
            return JSONResponse({"error": "service_changed"}, status_code=409)
    except (ValueError, TimeoutError, service_store.ServiceChanged, service_store.CredentialUnreadable):
        return JSONResponse({"error": "music_library_unavailable"}, status_code=503)
    if result.get("page") is None:
        return JSONResponse({"state": result.get("state") if result.get("state") in {
            "credentials_required", "invalid_credentials", "http_credentials_blocked"} else "unavailable"})
    return JSONResponse({"state": "ready", **result["page"]}, headers={"cache-control": "no-store"})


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
    user = request.state.user
    service = service_store.get_service(service_id, user["id"])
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
        current = service_store.get_service(service_id, user["id"])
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
    current = service_store.get_service(service_id, user["id"])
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
    current = service_store.get_service(service_id, user["id"])
    if not same_service_revision(current, service) or not service_store.can_access(current, user):
        return Response(status_code=404)
    return image_response(raw, media_type)


@router.get("/api/media/jellyfin/{item_id}")
@router.get("/api/media/music/{item_id}")
async def retired_global_media(item_id: str):
    """Legacy shared-key proxies were not instance-authorized; never use them."""
    return Response(status_code=404)


@router.get("/api/services/{service_id}/transfer-jobs")
async def transfer_jobs(service_id: str, request: Request):
    from .integrations import transfer_browser, media_import
    from .sampling import coordinator
    user = request.state.user
    service = service_store.get_service(service_id, user["id"])
    if (not service or service.get("adapter_id") not in {"qbittorrent", "aria2"}
            or not service_store.can_access(service, user)):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if request.headers.get("X-NAS-User-ID") != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    params = request.query_params
    kind = params.get("filter", "all")
    wanted = params.get("check")
    try:
        if wanted is not None and (kind != "complete" or not re.fullmatch(r"[a-f0-9]{64}",wanted)):
            raise ValueError()
        if set(params) - {"filter", "cursor", "check"} or len(params.multi_items()) != len(params):
            raise ValueError()
        position = transfer_browser.start(service["adapter_id"], kind, params.get("cursor", ""))
    except ValueError:
        return JSONResponse({"error": "invalid_transfer_query"}, status_code=400)

    def credentials():
        return service_store.load_credentials(service_id, user["id"], expected_revision=service["revision"])

    def guard(expected):
        if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        current = service_store.get_service(service_id, user["id"])
        if not same_service_revision(current, service) or not service_store.can_access(current, user):
            return JSONResponse({"error": "service_not_found"}, status_code=404)
        if credentials() != expected:
            return JSONResponse({"error": "service_changed"}, status_code=409)

    # Media evidence is opt-in on completed-only pages. Only use an explicitly
    # mapped instance and this user's own Jellyfin credential, never a shared key.
    mapping = None
    media = None
    try:
        if kind == "complete":
            mapping = media_import.validate_mapping((service.get("settings") or {}).get("import_mapping"))
        if mapping:
            candidate = service_store.get_service(mapping["jellyfin_id"], user["id"])
            if (candidate and candidate.get("adapter_id") == "jellyfin"
                    and candidate.get("credential_mode") == "per-user"
                    and service_store.can_access(candidate, user)):
                media = candidate
    except ValueError:
        mapping = None

    def media_credentials():
        return service_store.load_credentials(media["id"], user["id"], expected_revision=media["revision"])

    def media_current(expected):
        current = service_store.get_service(media["id"], user["id"])
        return (same_service_revision(current, media) and service_store.can_access(current, user)
                and media_credentials() == expected)

    try:
        creds = credentials()
        scan = None
        async with asyncio.timeout(18 if media else 12), coordinator().adapters:
            denied = guard(creds)
            if denied is not None:
                return denied
            if media:
                mcreds = media_credentials()
                if media_current(mcreds):
                    scope, hint_scope = media_import.scopes(auth._hash(request.cookies.get(auth.SESSION_COOKIE)),
                        user,service,creds,media,mcreds,mapping)
                    def check_live():
                        denied = guard(creds)
                        if denied is not None:
                            raise media_import.AccessChanged(denied)
                        if not media_current(mcreds):
                            raise media_import.AccessChanged(JSONResponse({"error":"service_changed"},status_code=409))
                    if mcreds.get("token") or mcreds.get("api_key"):
                        # Unlike short-lived selectors, the durable lookup key must
                        # survive worker restarts. Still bound to this exact login
                        # session, both accounts/services, revisions and mapping.
                        scan = media_import.ImportScan(scope, position, wanted, check_live,hint_scope)
                    elif wanted:
                        return JSONResponse({"error":"check_changed"},status_code=409)
                    result = await transfer_browser.page(service, creds, kind, position, mapping, scan)
                else:
                    return JSONResponse({"error": "service_changed"}, status_code=409)
            else:
                if wanted:
                    return JSONResponse({"error":"check_changed"},status_code=409)
                result = await transfer_browser.page(service, creds, kind, position)
            denied = guard(creds)
            if denied is not None:
                return denied
            if media and result.get("state") == "ready":
                if not media_current(mcreds):
                    return JSONResponse({"error": "service_changed"}, status_code=409)
                if wanted and (not scan or wanted not in scan.chosen):
                    return JSONResponse({"error":"check_changed"},status_code=409)
                if scan:
                    await scan.correlate(result["items"], media, mcreds)
                else:
                    for row in result["items"]:
                        row["import_state"] = "media_credentials_required"
        denied = guard(creds)
        if denied is not None:
            return denied
        if media and not media_current(mcreds):
            return JSONResponse({"error": "service_changed"}, status_code=409)
    except media_import.AccessChanged as exc:
        return exc.response
    except service_store.ServiceChanged:
        return JSONResponse({"error": "service_changed"}, status_code=409)
    except (ValueError, TimeoutError):
        return JSONResponse({"error": "transfer_jobs_unavailable"}, status_code=503)
    return JSONResponse(result, headers={"cache-control": "private, no-store"})


@router.get("/api/services/{service_id}/movie-recommendations")
async def movie_recommendations(service_id: str, request: Request):
    from .integrations import jellyfin_recommendations as recs
    user = request.state.user
    service = service_store.get_service(service_id, user["id"])
    if not service or service["adapter_id"] != "jellyfin" or not service_store.can_access(service, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if request.headers.get("X-NAS-User-ID") != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    if request.headers.get("X-NAS-Service-Revision") != str(service["revision"]):
        return JSONResponse({"error": "service_changed"}, status_code=409)
    if request.query_params:
        return JSONResponse({"error": "no_query_parameters_supported"}, status_code=400)
    if service["credential_mode"] != "per-user":
        return JSONResponse({"state": "personal_account_required"})

    def guard():
        if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        current = service_store.get_service(service_id, user["id"])
        if not same_service_revision(current, service) or not service_store.can_access(current, user):
            return JSONResponse({"error": "service_not_found"}, status_code=404)

    coord = coordinator()
    async def collect():
        async with asyncio.timeout(12), coord.adapters:
            denied = guard()
            if denied is not None:
                return None
            creds = service_store.load_credentials(service_id, user["id"], expected_revision=service["revision"])
            return await recs.read(service, user["id"], creds)

    try:
        # Identical concurrent card loads share work only within the same user and revision.
        job = coord.flight(coord.adapter_jobs, ("recommendations", service_id, user["id"], service["revision"]), collect, 27)
        result = await asyncio.shield(job)
    except (Busy, TimeoutError, ValueError, service_store.ServiceChanged):
        result = None
    denied = guard()
    if denied is not None:
        return denied
    return JSONResponse(result or {"state": "unavailable"}, headers={"cache-control": "private, no-store"})


@router.get("/api/services/{service_id}/docker-containers")
async def docker_containers(service_id: str, request: Request):
    """Read a bounded full inventory on explicit admin action, never add WS traffic."""
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    if request.headers.get("X-NAS-User-ID") != user.get("id"):
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    service = service_store.get_service(service_id, user["id"])
    if not service or service["adapter_id"] != "docker" or not service_store.can_access(service,user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    from .collectors import docker
    state = coordinator()
    generation = state.generations.get("local-docker-full",0)
    result = await state.sample("local-docker-full", lambda: docker.read_docker_result(full=True), 15,
                               {"state":"unavailable", "containers":[]})
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error":"unauthorized"},status_code=401)
    current = service_store.get_service(service_id, user["id"])
    if not same_service_revision(current, service) or not service_store.can_access(current,user):
        return JSONResponse({"error":"service_not_found"},status_code=404)
    if state.generations.get("local-docker-full",0) != generation:
        return JSONResponse({"error":"service_changed"},status_code=409)
    rows = result.get("containers") if isinstance(result,dict) else None
    status = result.get("state") if isinstance(result,dict) else "unavailable"
    if status not in {"healthy","partial","empty"} or not isinstance(rows,list):
        return JSONResponse({"state":status if status in {"disabled","stale","unreachable","unavailable"} else "unavailable","containers":[]},headers={"Cache-Control":"private, no-store"})
    safe=[]
    for row in rows[:200]:
        if not isinstance(row,dict) or not isinstance(row.get("name"),str) or not row["name"] or len(row["name"])>128 or row.get("state") not in {"running","stopped"}:
            status="partial";continue
        rid=row.get("id")
        if not isinstance(rid,str) or not rid or len(rid)>128:
            status="partial";continue
        safe.append({"id": service_id+":"+rid,"name":row["name"],"state":row["state"],
                     "cpu":row.get("cpu") if type(row.get("cpu")) in (int,float) and 0<=row["cpu"]<=102400 else None,
                     "mem":row.get("mem") if type(row.get("mem")) is int and 0<=row["mem"]<=2**33 else None,
                     "port":row.get("port") if type(row.get("port")) is int and 1<=row["port"]<=65535 else None})
    if len(rows)>200:status="partial"
    return JSONResponse({"state":status,"containers":safe},headers={"Cache-Control":"private, no-store"})
