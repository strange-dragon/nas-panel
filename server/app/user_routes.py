"""Authenticated, per-account layout and profile endpoints."""
from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from . import auth, config, profile
from .contracts import BirthInput, LayoutInput, RequestBodyError, json_object

router = APIRouter()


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


@router.get("/api/layout")
async def get_layout(request: Request):
    try:
        path = _user_data_dir(request.state.user) / "layout.json"
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
        return JSONResponse(LayoutInput.model_validate(data).model_dump(exclude_unset=True))
    except FileNotFoundError:
        return JSONResponse({"groups": None, "services": None})
    except (OSError, ValueError):
        return JSONResponse({"groups": None, "services": None})


@router.put("/api/layout")
async def put_layout(request: Request):
    if request.headers.get("X-NAS-User-ID") != request.state.user["id"]:
        return JSONResponse({"error": "layout_user_mismatch"}, status_code=409)
    try:
        raw = await json_object(request, limit=256 * 1024, invalid_shape="groups/services required")
        data = LayoutInput.model_validate(raw).model_dump(exclude_unset=True)
    except RequestBodyError as exc:
        return exc.response()
    except ValidationError:
        return JSONResponse({"error": "groups/services required"}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != request.state.user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        _atomic_json_write(_user_data_dir(request.state.user) / "layout.json", data)
    except (OSError, ValueError):
        return JSONResponse({"error": "layout_save_failed"}, status_code=500)
    return JSONResponse({"ok": True, "groups": len(data["groups"]), "services": len(data["services"])})


@router.get("/api/profile/birth")
async def get_birth(request: Request):
    user_id = request.state.user["id"]
    return JSONResponse(profile.load(user_id), headers={"X-NAS-User-ID": user_id})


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
        saved = profile.save(data.model_dump(), user["id"])
    except ValueError as exc:
        return JSONResponse({"error": "invalid_birth_profile", "message": str(exc)}, status_code=400)
    except OSError:
        return JSONResponse({"error": "profile_save_failed"}, status_code=500)
    return JSONResponse({"ok": True, **saved})
