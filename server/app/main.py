"""NAS Panel FastAPI backend with OIDC session authentication."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse

from . import auth, config, profile
from .collectors.docker import discover_web_services as dockc_discover_web_services
from .snapshot import snapshot
from .integrations import detector as service_detector
from .integrations import registry as integration_registry
from .integrations import store as service_store
from .integrations import runtime as integration_runtime
from .integrations import provisioning as service_provisioning

app = FastAPI(title="NAS Panel API", version="1.1.0", docs_url=None, redoc_url=None, openapi_url=None)


@app.on_event("startup")
async def startup() -> None:
    auth.initialize_store()
    service_store.initialize_store()


@app.middleware("http")
async def authentication_and_security(request: Request, call_next):
    path = request.url.path
    if (path == "/api" or path.startswith("/api/")) and path != "/api/health":
        public_paths = {
            "/api/auth/me",
            "/api/auth/login",
            "/api/auth/callback",
            "/api/auth/logout",
        }
        if request.method not in ("GET", "HEAD", "OPTIONS", "TRACE"):
            if not auth.origin_allowed(request.headers.get("origin")):
                return JSONResponse({"error": "csrf_origin_rejected"}, status_code=403)
        if path not in public_paths:
            if not auth.is_configured():
                return JSONResponse(
                    {"error": "authentication_not_configured", "message": auth.configuration_error()},
                    status_code=503,
                )
            user = auth.session_user(request.cookies.get(auth.SESSION_COOKIE))
            if not user:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            request.state.user = user

    response = await call_next(request)
    if path == "/api" or path.startswith("/api/"):
        response.headers["cache-control"] = "no-store"
        response.headers["vary"] = "Cookie"
        response.headers["x-content-type-options"] = "nosniff"
        response.headers["referrer-policy"] = "same-origin"
    return response


@app.get("/api/auth/me")
async def auth_me(request: Request):
    configured = auth.is_configured()
    user = auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) if configured else None
    return JSONResponse({
        "configured": configured,
        "authenticated": bool(user),
        "user": user,
        "configuration_error": None if configured else auth.configuration_error(),
        "provider": "oidc",
    })


@app.get("/api/auth/login")
async def auth_login(request: Request):
    try:
        url, state = await auth.begin_login(request.query_params.get("next", "/"))
    except auth.AuthError:
        response = RedirectResponse("/?auth_error=login_failed", status_code=303)
        response.headers["cache-control"] = "no-store"
        return response
    response = RedirectResponse(url, status_code=302)
    auth.set_flow_cookie(response, state)
    response.headers["cache-control"] = "no-store"
    return response


@app.get("/api/auth/callback")
async def auth_callback(request: Request):
    if request.query_params.get("error"):
        response = RedirectResponse("/?auth_error=login_rejected", status_code=303)
        auth.clear_cookies(response)
        response.headers["cache-control"] = "no-store"
        return response
    try:
        user, next_path, id_token = await auth.finish_login(
            request.query_params.get("code", ""),
            request.query_params.get("state", ""),
            request.cookies.get(auth.FLOW_COOKIE),
        )
        token = auth.create_session(user, id_token)
    except auth.AuthError:
        response = RedirectResponse("/?auth_error=login_failed", status_code=303)
        auth.clear_cookies(response)
        response.headers["cache-control"] = "no-store"
        return response
    response = RedirectResponse(next_path, status_code=303)
    auth.set_session_cookie(response, token)
    response.delete_cookie(auth.FLOW_COOKIE, path="/", secure=config.SESSION_COOKIE_SECURE, httponly=True, samesite="lax")
    response.headers["cache-control"] = "no-store"
    return response


@app.post("/api/auth/logout")
async def auth_logout(request: Request):
    token = request.cookies.get(auth.SESSION_COOKIE)
    try:
        logout_url = await auth.end_session_url(token)
    except auth.AuthError:
        # Local session revocation must still succeed when the IdP logout endpoint is unavailable.
        logout_url = None
    auth.revoke_session(token)
    response = JSONResponse({"ok": True, "logout_url": logout_url})
    auth.clear_cookies(response)
    return response


@app.get("/api/panel")
async def get_panel(request: Request):
    fresh = request.query_params.get("fresh") is not None
    data = await snapshot(fresh, user=request.state.user)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != request.state.user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse(data)


@app.get("/api/stream")
async def stream(request: Request):
    async def gen():
        while True:
            if (await request.is_disconnected() or
                    auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != request.state.user):
                break
            snap = await snapshot(user=request.state.user)
            if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != request.state.user:
                break
            for key, value in snap.items():
                yield f"event: {key}\ndata: {json.dumps(value, ensure_ascii=False)}\n\n"
            await asyncio.sleep(config.SNAPSHOT_INTERVAL)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "connection": "keep-alive", "x-accel-buffering": "no"},
    )


@app.websocket("/api/ws")
async def websocket_panel(ws: WebSocket):
    if not auth.is_configured():
        await ws.close(code=1013, reason="Authentication is not configured")
        return
    if not auth.origin_allowed(ws.headers.get("origin")):
        await ws.close(code=4403, reason="Origin rejected")
        return
    user = auth.session_user(ws.cookies.get(auth.SESSION_COOKIE))
    if not user:
        await ws.close(code=4401, reason="Authentication required")
        return

    await ws.accept()
    last: dict[str, str] = {}
    try:
        while True:
            if auth.session_user(ws.cookies.get(auth.SESSION_COOKIE)) != user:
                await ws.close(code=4401, reason="Session revoked or expired")
                return
            snap = await snapshot(user=user)
            if auth.session_user(ws.cookies.get(auth.SESSION_COOKIE)) != user:
                await ws.close(code=4401, reason="Session revoked or expired")
                return
            if not last:
                for key, value in snap.items():
                    if key == "generatedAt":
                        continue
                    await ws.send_json({"key": key, "data": value, "patch": False})
                    last[key] = json.dumps(value, ensure_ascii=False, sort_keys=True)
            else:
                for key, value in snap.items():
                    if key == "generatedAt":
                        continue
                    signature = json.dumps(value, ensure_ascii=False, sort_keys=True)
                    if last.get(key) != signature:
                        last[key] = signature
                        await ws.send_json({"key": key, "data": value, "patch": False})
            await asyncio.sleep(config.SNAPSHOT_INTERVAL)
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass


def _user_data_dir(user: dict) -> Path:
    user_id = str(user.get("id") or "")
    if len(user_id) != 64 or any(char not in "0123456789abcdef" for char in user_id):
        raise ValueError("Invalid authenticated user scope")
    directory = config.DATA_DIR / "users" / user_id
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _atomic_json_write(path: Path, data: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, path)


@app.get("/api/layout")
async def get_layout(request: Request):
    path = _user_data_dir(request.state.user) / "layout.json"
    try:
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
        if not isinstance(data, dict) or not isinstance(data.get("groups"), list) or not isinstance(data.get("services"), list):
            raise ValueError("Invalid layout")
        return JSONResponse(data)
    except FileNotFoundError:
        return JSONResponse({"groups": None, "services": None})
    except (OSError, ValueError, json.JSONDecodeError):
        return JSONResponse({"groups": None, "services": None})


@app.put("/api/layout")
async def put_layout(request: Request):
    if request.headers.get("X-NAS-User-ID") != request.state.user["id"]:
        return JSONResponse({"error": "layout_user_mismatch"}, status_code=409)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list) or not isinstance(data.get("services"), list):
        return JSONResponse({"error": "groups/services required"}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != request.state.user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        _atomic_json_write(_user_data_dir(request.state.user) / "layout.json", data)
    except (OSError, ValueError):
        return JSONResponse({"error": "layout_save_failed"}, status_code=500)
    return JSONResponse({"ok": True, "groups": len(data["groups"]), "services": len(data["services"])})


@app.get("/api/profile/birth")
async def get_birth(request: Request):
    return JSONResponse(profile.load(request.state.user["id"]))


@app.put("/api/profile/birth")
async def put_birth(request: Request):
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    try:
        saved = profile.save(data, request.state.user["id"])
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, **saved})


def _is_admin(user: dict) -> bool:
    return user.get("role") == "admin"


@app.get("/api/integrations")
async def list_integrations(request: Request):
    return JSONResponse({"integrations": integration_registry.list_manifests()})


@app.post("/api/services/discover")
async def discover_service(request: Request):
    if not _is_admin(request.state.user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if not isinstance(data, dict) or not isinstance(data.get("url"), str):
        return JSONResponse({"error": "url_required"}, status_code=400)
    try:
        result = await service_detector.probe_service(data["url"], data.get("adapter_id"))
    except ValueError as exc:
        return JSONResponse({"error": "unsafe_or_invalid_service_url", "message": str(exc)}, status_code=400)
    return JSONResponse(result)


@app.get("/api/services/discover/docker")
async def discover_docker_services(request: Request):
    """Admin-only, opt-in Docker label discovery. This endpoint never auto-registers services."""
    if not _is_admin(request.state.user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    result = await asyncio.to_thread(dockc_discover_web_services)
    return JSONResponse(result)


@app.get("/api/services")
async def list_services(request: Request):
    return JSONResponse({"services": service_store.list_services(request.state.user)})


@app.post("/api/services")
async def create_service(request: Request):
    user = request.state.user
    if not _is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"error": "json_object_required"}, status_code=400)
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


@app.get("/api/services/{service_id}")
async def get_service(service_id: str, request: Request):
    service = service_store.get_service_for_user(service_id, request.state.user)
    if not service:
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    return JSONResponse({"service": service})


@app.put("/api/services/{service_id}/favorite")
async def put_service_favorite(service_id: str, request: Request):
    user = request.state.user
    if request.headers.get("X-NAS-User-ID") != user["id"]:
        return JSONResponse({"error": "favorite_user_mismatch"}, status_code=409)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if not isinstance(data, dict) or type(data.get("favorite")) is not bool:
        return JSONResponse({"error": "favorite_boolean_required"}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not service_store.set_favorite(service_id, user, data["favorite"]):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    return JSONResponse({"ok": True, "favorite": data["favorite"]})


@app.put("/api/services/{service_id}/credentials")
async def put_service_credentials(service_id: str, request: Request):
    user = request.state.user
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    service = service_store.get_service(service_id)
    if not service or not service_store.can_access(service, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if service["credential_mode"] == "shared" and user.get("role") != "admin":
        return JSONResponse({"error": "admin_required_for_shared_credentials"}, status_code=403)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if not isinstance(data, dict) or not isinstance(data.get("credentials"), dict):
        return JSONResponse({"error": "credentials_object_required"}, status_code=400)
    if type(data.get("revision")) is not int or data["revision"] != service["revision"]:
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请刷新后重新填写凭据"}, status_code=409)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        if not service_store.save_credentials(service_id, user["id"], data["credentials"], user["id"],
                                              expected_revision=service["revision"]):
            return JSONResponse({"error": "service_not_found"}, status_code=404)
        integration_runtime.clear_service_cache(service_id)
    except service_store.ServiceChanged as exc:
        return JSONResponse({"error": "service_changed", "message": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"error": "invalid_credentials", "message": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "credentials_configured": bool(data["credentials"])})


@app.post("/api/services/{service_id}/credentials/verify-and-save")
async def verify_and_save_credentials(service_id: str, request: Request):
    user = request.state.user
    if request.headers.get("X-NAS-User-ID") != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    service = service_store.get_service(service_id)
    if not service or not service_store.can_access(service, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if service["credential_mode"] == "shared" and not _is_admin(user):
        return JSONResponse({"error": "admin_required_for_shared_credentials"}, status_code=403)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if not isinstance(data, dict) or type(data.get("revision")) is not int or data["revision"] != service["revision"]:
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    try:
        credentials = service_store.validate_draft_credentials(service["adapter_id"], data.get("credentials"))
    except ValueError as exc:
        return JSONResponse({"error": "invalid_credentials", "message": str(exc)}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    # Recheck before contacting any upstream, then again prior to committing.
    current = service_store.get_service(service_id)
    if not current or current["revision"] != service["revision"] or not service_store.can_access(current, user):
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    state = await integration_runtime.verify_draft_credentials(service, user, credentials)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    current = service_store.get_service(service_id)
    if not current or current["revision"] != service["revision"] or not service_store.can_access(current, user):
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    if state != "verified":
        return JSONResponse({"ok": False, "verification": state, "saved": False})
    try:
        if not service_store.save_credentials(service_id, user["id"], credentials, user["id"],
                                               expected_revision=service["revision"]):
            return JSONResponse({"error": "service_not_found"}, status_code=404)
        integration_runtime.clear_service_cache(service_id)
    except service_store.ServiceChanged:
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    except ValueError:
        return JSONResponse({"error": "credential_storage_failed"}, status_code=400)
    return JSONResponse({"ok": True, "verification": "verified", "saved": True,
                         "service": service_store.get_service_for_user(service_id, user)})


@app.delete("/api/services/{service_id}/credentials")
async def remove_service_credentials(service_id: str, request: Request):
    user = request.state.user
    service = service_store.get_service(service_id)
    if not service or not service_store.can_access(service, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if service["credential_mode"] == "shared" and user.get("role") != "admin":
        return JSONResponse({"error": "admin_required_for_shared_credentials"}, status_code=403)
    if request.query_params.get("revision") != str(service["revision"]):
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请刷新后重试"}, status_code=409)
    try:
        if not service_store.delete_credentials(service_id, user["id"], user["id"], expected_revision=service["revision"]):
            return JSONResponse({"error": "service_not_found"}, status_code=404)
    except service_store.ServiceChanged as exc:
        return JSONResponse({"error": "service_changed", "message": str(exc)}, status_code=409)
    integration_runtime.clear_service_cache(service_id)
    return JSONResponse({"ok": True})


@app.patch("/api/services/{service_id}")
async def patch_service(service_id: str, request: Request):
    user = request.state.user
    if not _is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid_json"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"error": "json_object_required"}, status_code=400)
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
    integration_runtime.clear_service_cache(service_id)
    return JSONResponse({"ok": True, "service": service})


@app.delete("/api/services/{service_id}")
async def remove_service(service_id: str, request: Request):
    user = request.state.user
    if not _is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    if not service_store.delete_service(service_id, user["id"]):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    integration_runtime.clear_service_cache(service_id)
    return JSONResponse({"ok": True})


@app.post("/api/services/{service_id}/test")
async def test_service(service_id: str, request: Request):
    user = request.state.user
    if not _is_admin(user):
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
        from .collectors.docker import ping_docker
        healthy = await asyncio.to_thread(ping_docker)
        result = {"reachable": healthy, "health_state": "healthy" if healthy else "unhealthy",
                  "status_code": 200 if healthy else None}
    elif adapter == "es-de":
        from .integrations.esde import read_library
        try:
            data = await asyncio.to_thread(read_library, service.get("settings") or {}, service_id)
            healthy = data["state"] in {"healthy", "empty"}
            result = {"reachable": healthy, "health_state": "healthy" if healthy else "unhealthy",
                      "library_state": data["state"], "counts": data.get("counts")}
        except ValueError as exc:
            result = {"reachable": False, "health_state": "unhealthy", "error": str(exc)}
    else:
        try:
            result = await service_detector.probe_service(service["base_url"], adapter, verify_selected=True)
        except ValueError as exc:
            return JSONResponse({"error": "unsafe_or_invalid_service_url", "message": str(exc)}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not service_store.record_health(service_id, result, expected_revision=service["revision"]):
        return JSONResponse({"error": "service_changed"}, status_code=409)
    return JSONResponse({"ok": result.get("health_state") == "healthy", "result": result})


@app.get("/api/services/{service_id}/data")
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
    if not current or current != service or not service_store.can_access(current, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    return JSONResponse({"data": data})


@app.get("/api/services/{service_id}/overview")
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


@app.post("/api/services/{service_id}/provision/preview")
async def preview_service_provisioning(service_id: str, request: Request):
    """Return review-only HAProxy / Authelia fragments; never writes external config."""
    user = request.state.user
    if not _is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    service = service_store.get_service(service_id)
    if not service:
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    try:
        data = await request.json()
    except Exception:
        data = {}
    auth_mode = data.get("auth_mode", "forward_auth") if isinstance(data, dict) else "forward_auth"
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    current = service_store.get_service(service_id)
    if not current or current["revision"] != service["revision"] or request.headers.get("X-NAS-Service-Revision", str(service["revision"])) != str(service["revision"]):
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    try:
        result = service_provisioning.build_preview(service, str(auth_mode))
    except ValueError as exc:
        return JSONResponse({"error": "provisioning_preview_invalid", "message": str(exc)}, status_code=400)
    return JSONResponse({"preview": result})


@app.get("/api/services/{service_id}/media/{media_id}")
async def service_media(service_id: str, media_id: str, request: Request):
    """Serve service-owned artwork only after checking the caller's service ACL."""
    service = service_store.get_service(service_id)
    if not service or not service_store.can_access(service, request.state.user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if service.get("adapter_id") == "jellyfin":
        user = request.state.user
        try:
            image = await integration_runtime.jellyfin_artwork(service, user, media_id)
        except (ValueError, service_store.ServiceChanged):
            image = None
        if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
            return Response(status_code=401)
        current = service_store.get_service(service_id)
        if not image or current != service or not current or not service_store.can_access(current, user):
            return Response(status_code=404)
        raw, kind = image
        return Response(raw, media_type=kind, headers={"cache-control": "no-store", "x-content-type-options": "nosniff"})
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
    if not current or current != service or not service_store.can_access(current, user):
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
    if current != service or not service_store.can_access(current, user):
        return Response(status_code=404)
    return Response(raw, media_type=media_type, headers={"cache-control": "no-store", "x-content-type-options": "nosniff"})


@app.get("/api/media/jellyfin/{item_id}")
@app.get("/api/media/music/{item_id}")
async def retired_global_media(item_id: str):
    """Legacy shared-key proxies were not instance-authorized; never use them."""
    return Response(status_code=404)


@app.get("/api/health")
async def health():
    # Keep the unauthenticated health endpoint deliberately minimal.
    return JSONResponse({"ok": True})


_ASSET_SUFFIXES = {".js", ".css", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico",
                   ".woff", ".woff2", ".ttf", ".avif"}

@app.get("/{full_path:path}")
async def spa(full_path: str):
    if full_path == "api" or full_path.startswith("api/"):
        return JSONResponse({"error": "not_found"}, status_code=404)
    if "\\" in full_path or any(part.startswith(".") for part in full_path.split("/") if part):
        return Response(status_code=404)
    try:
        root = config.WEB_DIST.resolve(strict=True)
        if full_path.startswith("assets/"):
            candidate = (root / full_path).resolve(strict=True)
            if not candidate.is_relative_to(root / "assets") or candidate.suffix.lower() not in _ASSET_SUFFIXES:
                return Response(status_code=404)
        elif full_path in ("", "index.html") or (full_path and "." not in full_path):
            candidate = (root / "index.html").resolve(strict=True)
            if not candidate.is_relative_to(root):
                return Response(status_code=404)
        else:
            return Response(status_code=404)
        if not candidate.is_file():
            return Response(status_code=404)
    except (OSError, RuntimeError, ValueError):
        return Response(status_code=404)
    return FileResponse(str(candidate), headers={"x-content-type-options": "nosniff"})
