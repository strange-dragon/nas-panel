"""NAS Panel FastAPI backend with OIDC session authentication."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse

from . import auth, config, runtime_settings
from .audit_routes import AUDIT_PATH, audit_unavailable, router as audit_router
from .health import PROBE_PATHS, ReadinessProbe, router as health_router
from .user_routes import router as user_router
from .service_routes import router as service_router
from .service_actions import router as service_actions_router
from .jellyfin_resume import router as jellyfin_resume_router
from .music_control import router as music_control_router
from .music_native_queue import router as music_native_queue_router
from .music_native_library import router as music_native_library_router
from .music_native_plugin import router as music_native_plugin_router
from .service_runtime_routes import router as service_runtime_router
from .runtime_settings_routes import router as runtime_settings_router
from .snapshot import snapshot
from .sampling import Busy, coordinator
from .rate_limit import SlidingWindowLimiter
from .integrations import store as service_store
from .metric_history import MetricHistory, WINDOWS
from .activity_observer import DownloadObserver

app = FastAPI(title="NAS Panel API", version="1.1.0", docs_url=None, redoc_url=None, openapi_url=None)
from .sso_enrollment_routes import router as sso_enrollment_router
app.include_router(sso_enrollment_router)
from .shared_downloads import router as shared_download_router
app.include_router(shared_download_router)
app.include_router(health_router)
app.include_router(audit_router)
app.include_router(user_router)
app.include_router(service_router)
app.include_router(service_actions_router)
app.include_router(service_runtime_router)
app.include_router(jellyfin_resume_router)
app.include_router(music_control_router)
app.include_router(music_native_queue_router)
app.include_router(music_native_library_router)
app.include_router(music_native_plugin_router)
app.include_router(runtime_settings_router)

# Experimental route composition; opt-in is disabled in all default deployments.
from .integrations.bridge_activation import install_router
install_router(app)

_REQUEST_LIMITER = SlidingWindowLimiter()
_RATE_LIMITS = {
    "recommendations": 20,
    "docker_full": 20,
    "transfer_pages": 40,
    "login": 10,
    "discovery": 20,
    "verification": 20,
    "credentials": 30,
    "music_library": 30,
    "jellyfin_resume_read": 20,
    "jellyfin_resume_write": 8,
    "music_plugin_browse": 60,
    "music_control_read": 60,
    "music_control_write": 15,
}


def _rate_limit_bucket(request: Request) -> tuple[str, int] | None:
    path, method = request.url.path, request.method.upper()
    if path.startswith("/api/admin/sso-enrollment") and method in {"GET", "POST"}:
        bucket = "credentials" if method == "POST" else "discovery"
    elif path.startswith("/api/services/") and "/jellyfin-resume/" in path and method in {"GET", "POST"}:
        bucket = "jellyfin_resume_write" if method == "POST" else "jellyfin_resume_read"
    elif path.startswith("/api/services/") and "/music-control/" in path and method in {"GET", "POST"}:
        # Only these fixed, projection-only plugin operations share the browser
        # quota. A POST to play (or any future, unclassified POST) is a write.
        route = path.partition("/music-control/")[2]
        if method == "POST" and route in {"native/plugin/search", "native/plugin/playlists", "native/plugin/playlist"}:
            bucket = "music_plugin_browse"
        else:
            bucket = "music_control_read" if method == "GET" or route == "native/library/search" else "music_control_write"
    elif path.startswith("/api/services/") and path.endswith("/docker-containers") and method == "GET":
        bucket = "docker_full"
    elif path.startswith("/api/services/") and path.endswith("/movie-recommendations") and method == "GET":
        bucket = "recommendations"
    elif path.startswith("/api/services/") and path.endswith("/transfer-jobs") and method == "GET":
        bucket = "transfer_pages"
    elif path == "/api/auth/login" and method == "GET":
        bucket = "login"
    elif path == "/api/services/discover" and method == "POST":
        bucket = "discovery"
    elif path.endswith("/credentials/verify-and-save") and method == "POST":
        bucket = "verification"
    elif path.startswith("/api/services/") and path.endswith("/music-library") and method == "GET":
        bucket = "music_library"
    elif path.endswith("/test") and method == "POST":
        bucket = "verification"
    elif path.startswith("/api/services/") and path.endswith("/shared-download-observation") and method == "PUT":
        bucket = "credentials"
    elif path.endswith("/credentials") and method == "PUT":
        bucket = "credentials"
    else:
        return None
    user = getattr(request.state, "user", None)
    principal = user.get("id") if isinstance(user, dict) else None
    if not principal:
        principal = request.client.host if request.client else "unknown"
    return f"{bucket}:{principal}", _RATE_LIMITS[bucket]


@app.on_event("startup")
async def startup() -> None:
    app.state.readiness = None
    auth.initialize_store()
    service_store.initialize_store()
    runtime_settings.initialize_store()
    app.state.readiness = ReadinessProbe(config.AUTH_DB_PATH)
    observer = DownloadObserver()
    history = app.state.metric_history = MetricHistory(config.AUTH_DB_PATH, maintenance=service_store.flush_collection_events,
                                                       observation=observer.tick)
    # No sampler during bootstrap, and no task per user/tab/HTTP request.
    app.state.metric_task = None
    if auth.is_configured():
        now = int(time.time())
        await service_store.restore_collection_events(now)
        await history.restore(now)
        app.state.metric_task = asyncio.create_task(history.run())


@app.on_event("shutdown")
async def stop_metric_history() -> None:
    task = getattr(app.state, "metric_task", None)
    if task is not None:
        app.state.metric_history.stop.set()
        await task


@app.middleware("http")
async def authentication_and_security(request: Request, call_next):
    path = request.url.path
    if (path == "/api" or path.startswith("/api/")) and path not in PROBE_PATHS:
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
            audit_read_only = path.rstrip("/") == AUDIT_PATH
            if not auth.is_configured():
                if audit_read_only:
                    return audit_unavailable()
                return JSONResponse(
                    {"error": "authentication_not_configured", "message": auth.configuration_error()},
                    status_code=503,
                )
            token = request.cookies.get(auth.SESSION_COOKIE)
            if audit_read_only:
                try:
                    user = await asyncio.to_thread(auth.session_user, token, read_only=True)
                except (OSError, sqlite3.Error):
                    return audit_unavailable()
            else:
                user = auth.session_user(token)
            if not user:
                return JSONResponse({"error": "unauthorized"}, status_code=401,
                                    headers={"cache-control": "no-store"} if audit_read_only else None)
            request.state.user = user

    limited = _rate_limit_bucket(request)
    if limited is not None:
        key, limit = limited
        decision = _REQUEST_LIMITER.allow(key, limit)
        if not decision.allowed:
            return JSONResponse(
                {"error": "rate_limited", "retry_after": decision.retry_after},
                status_code=429,
                headers={"Retry-After": str(decision.retry_after), "Cache-Control": "no-store"},
            )

    response = await call_next(request)
    if path == "/api" or path.startswith("/api/"):
        response.headers["cache-control"] = "no-store"
        response.headers["vary"] = "Cookie"
        response.headers["x-content-type-options"] = "nosniff"
        response.headers["referrer-policy"] = "same-origin"
        response.headers["x-frame-options"] = "DENY"
        response.headers["permissions-policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.scheme == "https":
        response.headers["strict-transport-security"] = "max-age=31536000; includeSubDomains"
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
        user, next_path, id_token, bridge_identity = await auth.finish_login(
            request.query_params.get("code", ""),
            request.query_params.get("state", ""),
            request.cookies.get(auth.FLOW_COOKIE),
        )
        first_login = getattr(request.app.state, "first_login", None)
        if first_login is not None:
            return first_login.begin(user)
        token = auth.create_session(user, id_token, verified_bridge_identity=bridge_identity)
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


@app.get("/api/metrics")
async def get_metrics(request: Request):
    """Return bounded real CPU/network history for the selected window."""
    user = request.state.user
    if user.get("role") != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    window = request.query_params.get("range", "1H").upper()
    if window not in WINDOWS:
        return JSONResponse({"error": "unsupported_metric_range"}, status_code=400)
    history = getattr(request.app.state, "metric_history", None)
    if history is None:
        return JSONResponse({"error": "history_initializing"}, status_code=503)
    data = {**history.query(window), "enabled": runtime_settings.get_bool("METRICS_HISTORY_ENABLE", config.METRICS_HISTORY_ENABLE)}
    return JSONResponse(data)

async def _shared_snapshot(user: dict):
    """Share one in-flight dashboard build among same-user tabs without retaining it."""
    groups = tuple(sorted(str(group) for group in (user.get("groups") or ())))
    key = ("dashboard", str(user.get("id") or ""), str(user.get("role") or ""), groups)
    state = coordinator()
    try:
        task = state.flight(state.dashboard_jobs, key, lambda: snapshot(user=user), 8)
    except Busy:
        # Preserve availability when many distinct users already occupy the bounded flight pool.
        return await snapshot(user=user)
    return await asyncio.shield(task)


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
            snap = await _shared_snapshot(request.state.user)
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
            snap = await _shared_snapshot(user)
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


@app.get("/api/health")
async def health():
    # Keep the unauthenticated health endpoint deliberately minimal.
    return JSONResponse({"ok": True})


_ASSET_SUFFIXES = {".js", ".css", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico",
                   ".woff", ".woff2", ".ttf", ".avif"}

@app.get("/{full_path:path}")
async def spa(full_path: str):
    if full_path == "api" or full_path.startswith(("api/", "internal/browser-bridge/")):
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
