"""Administrator-only API for safe, non-bootstrap runtime settings."""
from __future__ import annotations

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
        state.observed_samples.pop("weather", None)
        state.observed_retries.pop("weather", None)
    if "UPDATES_ENABLE" in changed:
        state.observed_samples.pop("admin-updates", None)
        state.observed_retries.pop("admin-updates", None)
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


@router.get("/api/runtime-settings")
async def get_runtime_settings(request: Request):
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict) or user.get("role") != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return JSONResponse(runtime_settings.public_settings())


@router.post("/api/runtime-settings/reset")
async def reset_runtime_settings(request: Request):
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict) or user.get("role") != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    try:
        body = await json_object(request, limit=4096, invalid_shape="keys_object_required")
        keys = body.get("keys")
        if keys is None:
            names = list(runtime_settings.editable_names())
        elif isinstance(keys, list) and keys and all(isinstance(item, str) for item in keys):
            names = keys
        else:
            raise runtime_settings.RuntimeSettingsError("keys 必须是非空配置项列表")
        updated = runtime_settings.reset_settings(names, str(user.get("id") or ""))
    except RequestBodyError as error:
        return error.response()
    except runtime_settings.RuntimeSettingsError as error:
        return JSONResponse(
            {"error": "invalid_runtime_settings", "message": str(error)},
            status_code=400,
        )
    _invalidate(set(names))
    result = runtime_settings.public_settings()
    result["settings"] = updated
    return JSONResponse(result)


@router.put("/api/runtime-settings")
async def put_runtime_settings(request: Request):
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict) or user.get("role") != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    try:
        body = await json_object(
            request, limit=8192, invalid_shape="settings_object_required"
        )
        values = body.get("settings")
        if not isinstance(values, dict):
            raise RequestBodyError("settings_object_required")
        updated = runtime_settings.update_settings(values, str(user.get("id") or ""))
    except RequestBodyError as error:
        return error.response()
    except runtime_settings.RuntimeSettingsError as error:
        return JSONResponse(
            {"error": "invalid_runtime_settings", "message": str(error)},
            status_code=400,
        )
    _invalidate(set(values))
    result = runtime_settings.public_settings()
    result["settings"] = updated
    return JSONResponse(result)
