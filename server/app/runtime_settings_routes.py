"""Administrator-only API for safe, non-bootstrap runtime settings."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import runtime_settings
from .contracts import RequestBodyError, json_object
from .sampling import coordinator

router = APIRouter()


def _invalidate(changed: set[str]) -> None:
    """Drop affected observations so a saved setting is visible immediately."""
    try:
        state = coordinator()
    except RuntimeError:
        return
    if changed.intersection({"WEATHER_ENABLE", "WEATHER_LAT", "WEATHER_LON", "WEATHER_CITY"}):
        state.invalidate_sample("weather")
    if "UPDATES_ENABLE" in changed:
        state.invalidate_sample("admin-updates")
    from .integrations import runtime
    if changed.intersection({"DOCKER_SNAPSHOT_FILE", "DOCKER_SNAPSHOT_ENABLE"}):
        state.invalidate_sample("local-docker")
        state.invalidate_sample("local-docker-full")
        runtime.clear_adapter_cache("docker")
    if "ESDE_ROOT" in changed:
        state.invalidate_sample("local-es-de")
        runtime.clear_adapter_cache("es-de")
        # A path change must not serve the previous library index for up to its
        # normal TTL. The collector remains read-only and will rebuild lazily.
        try:
            from .integrations import esde
            with esde._INDEX_LOCK:
                esde._INDEX.clear()
        except (ImportError, AttributeError, RuntimeError):
            pass


def _snapshot():
    try:
        return JSONResponse(runtime_settings.public_settings())
    except (OSError, sqlite3.Error):
        return JSONResponse({"error": "settings_unavailable", "message": "无法读取已保存的设置，请稍后重试。"}, status_code=503)


def _admin(request):
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict) or user.get("role") != "admin":
        return None, JSONResponse({"error": "forbidden"}, status_code=403)
    if request.headers.getlist("x-nas-user-id") not in ([], [user["id"]]):
        return None, JSONResponse({"error": "user_changed", "message": "当前账号已变更，请刷新页面。"}, status_code=409)
    return user, None


@router.get("/api/runtime-settings")
async def get_runtime_settings(request: Request):
    _, denied = _admin(request)
    return denied if denied is not None else _snapshot()


@router.post("/api/runtime-settings/reset")
async def reset_runtime_settings(request: Request):
    return await _write(request, reset=True)


@router.put("/api/runtime-settings")
async def put_runtime_settings(request: Request):
    return await _write(request, reset=False)


async def _write(request: Request, *, reset: bool):
    user, denied = _admin(request)
    if denied is not None:
        return denied
    try:
        body = await json_object(request, limit=4096 if reset else 8192, invalid_shape="settings_object_required")
        revision = body.get("expected_revision")
        if type(revision) is not int or not 0 <= revision <= 2**53 - 1:
            return JSONResponse({"error": "revision_required", "message": "请先读取当前设置，再提交更改。"}, status_code=428)
        options = {"expected_revision": revision, "confirm_revoke": body.get("confirm_download_revoke") is True}
        if reset:
            names = body.get("keys", list(runtime_settings.editable_names()))
            if not isinstance(names, list):
                raise runtime_settings.RuntimeSettingsError("keys 必须是非空配置项列表")
            runtime_settings.reset_settings(names, user["id"], **options)
        else:
            values = body.get("settings")
            if not isinstance(values, dict):
                raise RequestBodyError("settings_object_required")
            names = list(values)
            runtime_settings.update_settings(values, user["id"], **options)
    except RequestBodyError as error:
        return error.response()
    except runtime_settings.RuntimeSettingsError as error:
        return JSONResponse({"error": "invalid_runtime_settings", "message": str(error)}, status_code=400)
    except runtime_settings.SettingsConflict as error:
        return JSONResponse({"error": "settings_changed", "message": str(error)}, status_code=409)
    except runtime_settings.RevokeConfirmationRequired as error:
        return JSONResponse({"error": "confirm_download_revoke", "message": str(error)}, status_code=409)
    except (OSError, sqlite3.Error):
        return JSONResponse({"error": "settings_unavailable", "message": "设置暂时不可用，请重新读取。"}, status_code=503)
    _invalidate(set(names))
    return _snapshot()
