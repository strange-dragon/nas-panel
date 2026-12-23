"""Authenticated, per-account layout and profile endpoints."""
from __future__ import annotations

from pathlib import Path
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from . import auth, config, layout_storage, profile
from .integrations import store as service_store, ziwei_provider
from .contracts import BirthInput, LayoutInput, RequestBodyError, json_object

from .local_binding_routes import router as local_binding_router

router = APIRouter()
router.include_router(local_binding_router)


def _user_data_dir(user: dict) -> Path:
    user_id = str(user.get("id") or "")
    if len(user_id) != 64 or any(char not in "0123456789abcdef" for char in user_id):
        raise ValueError("Invalid authenticated user scope")
    directory = config.DATA_DIR / "users" / user_id
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _layout_reply(body: dict, user_id: str, *, etag: str | None = None,
                  status: int = 200) -> JSONResponse:
    headers = {"Cache-Control": "no-store", "X-NAS-User-ID": user_id}
    if etag is not None:
        headers["ETag"] = etag
    return JSONResponse(body, status_code=status, headers=headers)


@router.get("/api/layout")
async def get_layout(request: Request):
    user = request.state.user
    expected_user = request.headers.get("X-NAS-User-ID")
    if expected_user is not None and expected_user != user["id"]:
        return _layout_reply({"error": "layout_user_mismatch"}, user["id"], status=409)
    token = request.cookies.get(auth.SESSION_COOKIE)

    def read():
        try:
            data, etag = layout_storage.read_layout(_user_data_dir(user) / "layout.json")
        except (OSError, ValueError):
            return _layout_reply({"error": "layout_read_failed"}, user["id"], status=500)
        if auth.session_user(token) != user:
            return _layout_reply({"error": "unauthorized"}, user["id"], status=401)
        return _layout_reply(data, user["id"], etag=etag)

    return await run_in_threadpool(read)


def _valid_members(group: dict) -> bool:
    if "serviceIds" not in group:
        return True
    ids = group["serviceIds"]
    return (group.get("kind") == "services" and isinstance(ids, list) and len(ids) <= 64
            and all(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", s) for s in ids)
            and len(set(ids)) == len(ids))


def _bindings(data: dict) -> set[tuple[str, str, str, str]]:
    # Stored layouts can contain historical extension fields. Compare only well-formed
    # pins, not arbitrary nested values. A revoked, unchanged pin may remain inert.
    return {
        (str(g.get("id", "")), str(g.get("widget", "")), str(g.get("dataKey", "")), pin)
        for g in (data.get("groups") or []) if isinstance(g, dict)
        and isinstance(pin := g.get("serviceInstanceId"), str) and pin
    } | {
        (str(g.get("id", "")), "@service-group", "", sid)
        for g in (data.get("groups") or []) if isinstance(g, dict) and _valid_members(g)
        for sid in g.get("serviceIds", [])
    }


@router.put("/api/layout")
async def put_layout(request: Request):
    user = request.state.user
    if request.headers.get("X-NAS-User-ID") != user["id"]:
        return _layout_reply({"error": "layout_user_mismatch"}, user["id"], status=409)
    try:
        raw = await json_object(request, limit=256 * 1024, invalid_shape="groups/services required")
        data = LayoutInput.model_validate(raw).model_dump(exclude_unset=True)
    except RequestBodyError as exc:
        return exc.response()
    except ValidationError:
        return JSONResponse({"error": "groups/services required"}, status_code=400)
    if not all(_valid_members(group) for group in data["groups"]):
        return _layout_reply({"error": "invalid_service_group"}, user["id"], status=400)
    expected = request.headers.get("If-Match")
    if expected is None:
        return _layout_reply({"error": "layout_revision_required"}, user["id"], status=428)
    token = request.cookies.get(auth.SESSION_COOKIE)

    def save():
        try:
            path = _user_data_dir(user) / "layout.json"
            with layout_storage.lock_layout(path):
                # A queued or slow request must not save after session revocation.
                if auth.session_user(token) != user:
                    return _layout_reply({"error": "unauthorized"}, user["id"], status=401)
                previous, current = layout_storage.read_layout(path)
                if expected != current:
                    return _layout_reply({"error": "layout_revision_conflict"}, user["id"],
                                         etag=current, status=412)
                new_pins = {binding[-1] for binding in _bindings(data) - _bindings(previous)}
                if new_pins:
                    visible = {s["id"] for s in service_store.list_services(user)}
                    if not new_pins.issubset(visible):
                        return _layout_reply({"error": "layout_binding_unavailable"}, user["id"], status=403)
                    if auth.session_user(token) != user:
                        return _layout_reply({"error": "unauthorized"}, user["id"], status=401)
                etag = layout_storage.replace_layout(path, data)
        except (OSError, ValueError):
            return _layout_reply({"error": "layout_save_failed"}, user["id"], status=500)
        return _layout_reply({"ok": True, "groups": len(data["groups"]), "services": len(data["services"])},
                             user["id"], etag=etag)

    return await run_in_threadpool(save)


@router.get("/api/profile/birth")
async def get_birth(request: Request):
    user_id = request.state.user["id"]
    loaded=profile.load(user_id)
    loaded.pop("provider_endpoint_digest",None)
    return JSONResponse(loaded, headers={"X-NAS-User-ID": user_id,"Cache-Control":"no-store"})

@router.get("/api/profile/ziwei-providers")
async def ziwei_providers(request: Request):
    user=request.state.user
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE))!=user:
        return JSONResponse({"error":"unauthorized"},status_code=401)
    return JSONResponse({"providers":ziwei_provider.choices(user),"deployment_available":bool(ziwei_provider.deployment_digest())},
                        headers={"Cache-Control":"no-store","X-NAS-User-ID":user["id"]})


@router.put("/api/profile/birth")
async def put_birth(request: Request):
    user = request.state.user
    if request.headers.get("X-NAS-User-ID") != user["id"]:
        return JSONResponse({"error": "profile_user_mismatch"}, status_code=409)
    try:
        raw = await json_object(request, limit=4096, invalid_shape="invalid_birth_profile")
        data = BirthInput.model_validate(raw)
    except RequestBodyError as exc:
        return exc.response()
    except ValidationError:
        return JSONResponse({"error": "invalid_birth_profile", "message": "请检查生日、时辰及四化配置"}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        saved = profile.save(ziwei_provider.bind_profile(data.model_dump(),user), user["id"])
        saved.pop("provider_endpoint_digest",None)
    except ValueError as exc:
        return JSONResponse({"error": "invalid_birth_profile", "message": str(exc)}, status_code=400)
    except OSError:
        return JSONResponse({"error": "profile_save_failed"}, status_code=500)
    return JSONResponse({"ok": True, **saved})
