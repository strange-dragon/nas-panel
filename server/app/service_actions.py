"""Credential changes and review-only proxy template previews."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from . import auth, config
from .contracts import RequestBodyError, json_object
from .integrations import provisioning as service_provisioning
from .integrations import runtime as integration_runtime
from .integrations import store as service_store
from .service_routes import is_admin

router = APIRouter()
_CREDENTIAL_BODY_LIMIT = 128 * 1024
CredentialKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,80}$")]
CredentialValue = Annotated[str, StringConstraints(max_length=8192)]


class CredentialInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    revision: Annotated[int, Field(ge=1, le=9223372036854775807)]
    credentials: Annotated[dict[CredentialKey, CredentialValue], Field(max_length=40, repr=False)]


ProvisionAuthMode = Literal["oidc", "trusted_proxy", "forward_auth", "local"]


class ProvisionPreviewInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    auth_mode: ProvisionAuthMode = "forward_auth"


class ProvisionBatchService(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    service_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    auth_mode: ProvisionAuthMode
    revision: Annotated[int, Field(ge=1, le=9223372036854775807)]


class ProvisionBatchInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    services: Annotated[list[ProvisionBatchService], Field(min_length=1, max_length=20)]


def invalid_credentials() -> JSONResponse:
    # Pydantic diagnostics can include the raw draft, which must not be echoed.
    return JSONResponse({"error": "invalid_credentials", "message": "凭据字段名、数量或值不符合格式"}, status_code=400)


def unreadable_credentials() -> JSONResponse:
    return JSONResponse({"error": "credential_storage_failed",
                         "message": "已有服务凭据无法解密；请核对 SERVICE_ENCRYPTION_KEY。未更改原凭据。"}, status_code=400)


@router.put("/api/services/{service_id}/credentials")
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
        data = await json_object(request, limit=_CREDENTIAL_BODY_LIMIT, invalid_shape="credentials_object_required")
    except RequestBodyError as exc:
        return exc.response()
    if not isinstance(data.get("credentials"), dict):
        return JSONResponse({"error": "credentials_object_required"}, status_code=400)
    if type(data.get("revision")) is not int or data["revision"] != service["revision"]:
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请刷新后重新填写凭据"}, status_code=409)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        draft = CredentialInput.model_validate(data)
    except ValidationError:
        return invalid_credentials()
    try:
        if not service_store.save_credentials(service_id, user["id"], draft.credentials, user["id"],
                                              expected_revision=service["revision"]):
            return JSONResponse({"error": "service_not_found"}, status_code=404)
        integration_runtime.clear_service_cache(service_id)
    except service_store.ServiceChanged as exc:
        return JSONResponse({"error": "service_changed", "message": str(exc)}, status_code=409)
    except service_store.CredentialUnreadable:
        return unreadable_credentials()
    except ValueError as exc:
        return JSONResponse({"error": "invalid_credentials", "message": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "credentials_configured": any(draft.credentials.values())})


@router.post("/api/services/{service_id}/credentials/verify-and-save")
async def verify_and_save_credentials(service_id: str, request: Request):
    user = request.state.user
    if request.headers.get("X-NAS-User-ID") != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    service = service_store.get_service(service_id)
    if not service or not service_store.can_access(service, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if service["credential_mode"] == "shared" and not is_admin(user):
        return JSONResponse({"error": "admin_required_for_shared_credentials"}, status_code=403)
    try:
        data = await json_object(request, limit=_CREDENTIAL_BODY_LIMIT, invalid_shape="credentials_object_required")
    except RequestBodyError as exc:
        return exc.response()
    if type(data.get("revision")) is not int or data["revision"] != service["revision"]:
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    try:
        draft = CredentialInput.model_validate(data)
    except ValidationError:
        return invalid_credentials()
    try:
        credentials = service_store.validate_draft_credentials(service["adapter_id"], draft.credentials)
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
    except service_store.CredentialUnreadable:
        return unreadable_credentials()
    except ValueError:
        return JSONResponse({"error": "credential_storage_failed"}, status_code=400)
    return JSONResponse({"ok": True, "verification": "verified", "saved": True,
                         "service": service_store.get_service_for_user(service_id, user)})


@router.delete("/api/services/{service_id}/credentials")
async def remove_service_credentials(service_id: str, request: Request):
    user = request.state.user
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    service = service_store.get_service(service_id)
    if not service or not service_store.can_access(service, user):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if service["credential_mode"] == "shared" and user.get("role") != "admin":
        return JSONResponse({"error": "admin_required_for_shared_credentials"}, status_code=403)
    if request.query_params.get("revision") != str(service["revision"]):
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请刷新后重试"}, status_code=409)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        if not service_store.delete_credentials(service_id, user["id"], user["id"], expected_revision=service["revision"]):
            return JSONResponse({"error": "service_not_found"}, status_code=404)
    except service_store.ServiceChanged as exc:
        return JSONResponse({"error": "service_changed", "message": str(exc)}, status_code=409)
    except service_store.CredentialUnreadable:
        return unreadable_credentials()
    integration_runtime.clear_service_cache(service_id)
    return JSONResponse({"ok": True})


@router.post("/api/services/{service_id}/provision/preview")
async def preview_service_provisioning(service_id: str, request: Request):
    """Return review-only HAProxy / Authelia fragments; never writes external config."""
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    service = service_store.get_service(service_id)
    if not service:
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    try:
        raw = await json_object(request, limit=4096, invalid_shape="provisioning_preview_invalid", allow_empty=True)
        mode = ProvisionPreviewInput.model_validate(raw).auth_mode
    except RequestBodyError as exc:
        return exc.response()
    except ValidationError:
        return JSONResponse({"error": "provisioning_preview_invalid", "message": "请选择有效的认证模式"}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    current = service_store.get_service(service_id)
    if not current or current["revision"] != service["revision"] or request.headers.get("X-NAS-Service-Revision", str(service["revision"])) != str(service["revision"]):
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    try:
        result = service_provisioning.build_preview(
            current, mode, registered_services=service_store.list_public_routes(),
        )
    except ValueError as exc:
        return JSONResponse({"error": "provisioning_preview_invalid", "message": str(exc)}, status_code=400)
    return JSONResponse({"preview": result})

@router.post("/api/services/provision/batch-preview")
async def preview_batch_provisioning(request: Request):
    """Return independent fragments, not a combined deployable configuration."""
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    try:
        raw = await json_object(request, limit=8192, invalid_shape="provisioning_preview_invalid")
        draft = ProvisionBatchInput.model_validate(raw)
    except RequestBodyError as exc:
        return exc.response()
    except ValidationError:
        return JSONResponse({"error": "provisioning_preview_invalid",
                             "message": "请为 1 至 20 个服务分别选择认证模式和配置版本"}, status_code=400)
    items = sorted(draft.services, key=lambda item: item.service_id)
    ids = [item.service_id for item in items]
    if len(ids) != len(set(ids)):
        return JSONResponse({"error": "provisioning_preview_invalid",
                             "message": "不能重复选择同一服务"}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    selected, registered = service_store.provisioning_snapshot(ids)
    for item in items:
        current = selected.get(item.service_id)
        if not current or current["revision"] != item.revision:
            return JSONResponse({"error": "service_changed", "message": "服务已变更，请刷新后重试",
                                 "service_id": item.service_id}, status_code=409)
    previews = []
    for item in items:
        try:
            previews.append(service_provisioning.build_preview(
                selected[item.service_id], item.auth_mode, registered_services=registered,
            ))
        except ValueError as exc:
            return JSONResponse({"error": "provisioning_preview_invalid", "message": str(exc),
                                 "service_id": item.service_id}, status_code=400)
    return JSONResponse({"applied": False, "requires_manual_merge": True, "previews": previews})


# Explicit mounted-bundle SSO deployment.  This is deliberately separate from
# the review-only preview above: an administrator must opt in twice (the
# endpoint and the APPLY confirmation), and the deployment root must contain
# the operator-created bundle marker and manifest.  No Docker socket, IdP
# account, reload command, or network side effect is used here.
_SSO_BUNDLE_MARKER = ".nas-panel-deployment-bundle"
_SSO_BUNDLE_MANIFEST = "bundle.json"
_SSO_BUNDLE_KINDS = ("haproxy_frontend", "haproxy_backends", "authelia")
_SSO_BUNDLE_MARKERS = {
    "haproxy_frontend": (
        "# NAS_PANEL_MANAGED_HAPROXY_FRONTEND_BEGIN",
        "# NAS_PANEL_MANAGED_HAPROXY_FRONTEND_END",
    ),
    "haproxy_backends": (
        "# NAS_PANEL_MANAGED_HAPROXY_BACKENDS_BEGIN",
        "# NAS_PANEL_MANAGED_HAPROXY_BACKENDS_END",
    ),
    "authelia": (
        "# NAS_PANEL_MANAGED_AUTHELIA_BEGIN",
        "# NAS_PANEL_MANAGED_AUTHELIA_END",
    ),
}
_SSO_BUNDLE_MAX_FILE_BYTES = 2 * 1024 * 1024
_SSO_BUNDLE_MAX_MANIFEST_BYTES = 64 * 1024
_SSO_RUNTIME_FILE_MAX_BYTES = 256 * 1024
_SSO_RUNTIME_FILES = ("haproxy-lua/http.lua", "haproxy-lua/auth-request.lua")
_SSO_APPLY_LOCK = threading.Lock()


def _bundle_error(code: str, message: str) -> dict[str, Any]:
    return {"code": code, "message": message}


def _safe_bundle_path(root: Path, relative: Any, *, max_bytes: int) -> tuple[Path | None, dict[str, Any] | None]:
    if not isinstance(relative, str) or not relative or len(relative) > 512:
        return None, _bundle_error("invalid_relative_path", "部署 bundle 路径必须是短的相对路径")
    candidate = Path(relative)
    if candidate.is_absolute() or "\\" in relative or ".." in candidate.parts:
        return None, _bundle_error("path_outside_bundle", "部署 bundle 路径不能是绝对路径或包含 ..")
    try:
        raw_path = root / candidate
        if raw_path.is_symlink():
            return None, _bundle_error("symlink_not_allowed", "部署 bundle 目标不能是符号链接")
        resolved = raw_path.resolve(strict=True)
        if not resolved.is_relative_to(root):
            return None, _bundle_error("path_outside_bundle", "部署 bundle 路径超出挂载根目录")
        if resolved.is_symlink() or not resolved.is_file():
            return None, _bundle_error("not_regular_file", "部署 bundle 目标必须是普通文件")
        info = resolved.stat()
    except (OSError, RuntimeError, ValueError):
        return None, _bundle_error("file_unavailable", "部署 bundle 目标不存在或不可读取")
    if info.st_size > max_bytes:
        return None, _bundle_error("file_too_large", "部署 bundle 文件超过大小限制")
    if stat.S_IMODE(info.st_mode) & 0o002:
        return None, _bundle_error("world_writable", "部署 bundle 文件不能对所有用户可写")
    return resolved, None


def _load_sso_bundle() -> dict[str, Any]:
    raw_root = str(config.SSO_DEPLOYMENT_ROOT or "").strip()
    if not raw_root:
        return {
            "configured": False, "ready": False, "root": None,
            "errors": [_bundle_error("deployment_bundle_not_configured",
                                     "未配置 SSO_DEPLOYMENT_ROOT，默认仅支持 dry-run 预览")],
            "targets": {}, "manifest": None,
        }
    root_input = Path(raw_root).expanduser()
    if not root_input.is_absolute():
        return {
            "configured": True, "ready": False, "root": None,
            "errors": [_bundle_error("deployment_bundle_must_be_absolute",
                                     "SSO_DEPLOYMENT_ROOT 必须是绝对路径")],
            "targets": {}, "manifest": None,
        }
    try:
        if root_input.is_symlink():
            raise OSError
        root = root_input.resolve(strict=True)
        if not root.is_dir():
            raise OSError
    except (OSError, RuntimeError, ValueError):
        return {
            "configured": True, "ready": False, "root": None,
            "errors": [_bundle_error("deployment_bundle_unavailable",
                                     "SSO_DEPLOYMENT_ROOT 必须是已挂载的目录")],
            "targets": {}, "manifest": None,
        }
    marker_path = root / _SSO_BUNDLE_MARKER
    try:
        marker_info = marker_path.lstat()
        if marker_path.is_symlink() or not marker_path.is_file() or marker_info.st_size > 128 or stat.S_IMODE(marker_info.st_mode) & 0o002:
            raise OSError
        marker = marker_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        marker = ""
    errors: list[dict[str, Any]] = []
    if marker != "NAS_PANEL_SSO_BUNDLE_V1":
        errors.append(_bundle_error("deployment_bundle_marker_missing",
                                    "部署根目录必须包含 NAS_PANEL 创建之外、由管理员显式挂载的 bundle marker"))
    manifest_path = root / _SSO_BUNDLE_MANIFEST
    manifest: Any = None
    try:
        manifest_info = manifest_path.lstat()
        if manifest_path.is_symlink() or not manifest_path.is_file() or stat.S_IMODE(manifest_info.st_mode) & 0o002:
            raise OSError
        if manifest_info.st_size > _SSO_BUNDLE_MAX_MANIFEST_BYTES:
            raise ValueError
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        errors.append(_bundle_error("deployment_bundle_manifest_invalid",
                                    "bundle.json 不存在、不可读或不是有效 JSON"))
    targets: dict[str, Path] = {}
    if isinstance(manifest, dict) and manifest.get("version") == 1 and isinstance(manifest.get("targets"), list):
        seen: set[tuple[str, str]] = set()
        for item in manifest["targets"]:
            if not isinstance(item, dict):
                errors.append(_bundle_error("deployment_bundle_target_invalid", "bundle.json targets 项必须是对象"))
                continue
            kind = item.get("kind")
            path = item.get("path")
            if kind not in _SSO_BUNDLE_KINDS:
                errors.append(_bundle_error("deployment_bundle_target_invalid", "bundle.json 含不支持的目标类型"))
                continue
            key = (str(kind), str(path))
            if key in seen:
                errors.append(_bundle_error("deployment_bundle_target_duplicate", "bundle.json 不能重复声明同一目标"))
                continue
            seen.add(key)
            resolved, failure = _safe_bundle_path(root, path, max_bytes=_SSO_BUNDLE_MAX_FILE_BYTES)
            if failure:
                errors.append(failure)
                continue
            assert resolved is not None
            # The same file may carry different managed blocks, but each kind
            # must have one deterministic target.
            if kind in targets:
                errors.append(_bundle_error("deployment_bundle_target_duplicate", "每种目标类型只能声明一个文件"))
                continue
            targets[str(kind)] = resolved
    else:
        errors.append(_bundle_error("deployment_bundle_manifest_invalid",
                                    "bundle.json 必须声明 version=1 和 targets 数组"))
    missing = [kind for kind in _SSO_BUNDLE_KINDS if kind not in targets]
    if missing:
        errors.append(_bundle_error("deployment_bundle_target_missing",
                                    "bundle.json 缺少目标：" + ", ".join(missing)))
    files: dict[Path, str] = {}
    for path in targets.values():
        if path in files:
            continue
        try:
            files[path] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            errors.append(_bundle_error("deployment_bundle_unreadable", "部署配置文件不可读取"))
    return {
        "configured": True, "ready": not errors, "root": root,
        "errors": errors, "targets": targets, "files": files, "manifest": manifest,
    }


def _replace_bundle_block(content: str, kind: str, block: str) -> tuple[str | None, dict[str, Any] | None]:
    start, end = _SSO_BUNDLE_MARKERS[kind]
    lines = content.splitlines()
    starts = [index for index, line in enumerate(lines) if line.strip() == start]
    ends = [index for index, line in enumerate(lines) if line.strip() == end]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        return None, _bundle_error("managed_marker_invalid",
                                    f"{kind} 配置必须恰好包含一对 NAS_PANEL 管理区标记")
    first, last = starts[0], ends[0]
    indent = lines[first][:len(lines[first]) - len(lines[first].lstrip())]
    generated = []
    for line in block.rstrip().splitlines():
        if line and not line[0].isspace():
            generated.append(indent + line)
        else:
            generated.append(line)
    return "\n".join(lines[:first + 1] + generated + lines[last:]) + ("\n" if content.endswith("\n") else ""), None


def _haproxy_frontend_block(previews: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    common = next((str(item.get("haproxy_common") or "").rstrip() for item in previews
                   if str(item.get("haproxy_common") or "").strip()), "")
    if common:
        parts.append(common)
    parts.extend(str(item.get("haproxy_frontend") or "").rstrip() for item in previews
                 if str(item.get("haproxy_frontend") or "").strip())
    return "\n".join(part for part in parts if part).strip("\n")


def _haproxy_backends_block(previews: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    common = next((str(item.get("haproxy_authelia_backend") or "").rstrip() for item in previews
                   if str(item.get("haproxy_authelia_backend") or "").strip()), "")
    if common:
        parts.append(common)
    parts.extend(str(item.get("haproxy_backend") or "").rstrip() for item in previews
                 if str(item.get("haproxy_backend") or "").strip())
    return "\n".join(part for part in parts if part).strip("\n")


def _authelia_block(previews: list[dict[str, Any]]) -> str:
    rules: list[str] = []
    clients: list[str] = []
    for preview in previews:
        access = str(preview.get("authelia_access_control") or "")
        lines = access.splitlines()
        try:
            index = next(i for i, line in enumerate(lines) if line.strip() == "rules:")
        except StopIteration:
            index = None
        if index is not None:
            rules.extend(line for line in lines[index + 1:] if line.strip())
        oidc = str(preview.get("authelia_oidc_client") or "")
        lines = oidc.splitlines()
        try:
            index = next(i for i, line in enumerate(lines) if line.strip() == "clients:")
        except StopIteration:
            index = None
        if index is not None:
            clients.extend(line for line in lines[index + 1:] if line.strip())
    result: list[str] = []
    if rules:
        result.extend(["access_control:", "  default_policy: deny", "  rules:", *rules])
    if clients:
        result.extend(["identity_providers:", "  oidc:", "    clients:", *clients])
    return "\n".join(result) or "# No Authelia fragments were generated for this bundle."


def _bundle_candidates(bundle: dict[str, Any], previews: list[dict[str, Any]]) -> tuple[dict[Path, str], list[dict[str, Any]]]:
    blocks = {
        "haproxy_frontend": _haproxy_frontend_block(previews),
        "haproxy_backends": _haproxy_backends_block(previews),
        "authelia": _authelia_block(previews),
    }
    candidates = dict(bundle.get("files") or {})
    errors: list[dict[str, Any]] = []
    for kind in _SSO_BUNDLE_KINDS:
        path = bundle["targets"].get(kind)
        if path is None:
            continue
        updated, failure = _replace_bundle_block(candidates[path], kind, blocks[kind])
        if failure:
            errors.append(failure)
        elif updated is not None:
            candidates[path] = updated
    for path, candidate in candidates.items():
        if "\x00" in candidate:
            errors.append(_bundle_error("generated_config_invalid", "配置文件包含 NUL 字节"))
        if len(candidate.encode("utf-8")) > _SSO_BUNDLE_MAX_FILE_BYTES:
            errors.append(_bundle_error("generated_config_too_large", "生成配置超过大小限制"))
    needs_lua = any(
        isinstance(item.get("required_runtime"), dict)
        and bool(item["required_runtime"].get("required_files"))
        for item in previews
    )
    if needs_lua:
        # ForwardAuth/trusted-proxy/local templates call the external Lua
        # helper.  Never report an apply-ready plan when the operator-mounted
        # runtime is absent or when HAProxy does not load it.
        for relative in _SSO_RUNTIME_FILES:
            runtime_path, failure = _safe_bundle_path(
                bundle["root"], relative, max_bytes=_SSO_RUNTIME_FILE_MAX_BYTES,
            )
            if failure:
                errors.append(_bundle_error(
                    "deployment_runtime_file_missing",
                    f"缺少 HAProxy 运行时文件：{relative}",
                ))
            elif runtime_path is not None:
                try:
                    empty = runtime_path.stat().st_size == 0
                except OSError:
                    errors.append(_bundle_error(
                        "deployment_runtime_file_missing",
                        f"缺少 HAProxy 运行时文件：{relative}",
                    ))
                    empty = False
                if empty:
                    errors.append(_bundle_error(
                        "deployment_runtime_file_empty",
                        f"HAProxy 运行时文件不能为空：{relative}",
                    ))
        haproxy_targets = [
            path for kind, path in bundle["targets"].items()
            if kind in {"haproxy_frontend", "haproxy_backends"}
        ]
        haproxy_text = "\n".join(candidates.get(path, "") for path in haproxy_targets)
        if ("lua-prepend-path" not in haproxy_text
                or "lua-load" not in haproxy_text
                or "auth-request.lua" not in haproxy_text):
            errors.append(_bundle_error(
                "haproxy_lua_not_loaded",
                "HAProxy 配置必须显式加载 haproxy-lua/http.lua 和 auth-request.lua",
            ))
    if not errors:
        # Structural checks are intentionally conservative. External binaries
        # are never executed from the web request; the operator can run the
        # fixed validation commands returned in the response.
        for kind, block in blocks.items():
            if "REPLACE_WITH_" in block or "{{" in block or "}}" in block:
                errors.append(_bundle_error("generated_config_placeholder",
                                            f"{kind} 仍包含未替换占位符"))
            if "\t" in block:
                errors.append(_bundle_error("generated_config_tabs",
                                            f"{kind} 不能包含制表符缩进"))
        if not blocks["haproxy_backends"].strip() or not blocks["haproxy_frontend"].strip():
            errors.append(_bundle_error("generated_config_empty", "HAProxy 生成片段为空"))
    return candidates, errors


def _bundle_plan(previews: list[dict[str, Any]]) -> dict[str, Any]:
    bundle = _load_sso_bundle()
    result: dict[str, Any] = {
        "dry_run": True, "applied": False, "ready": False,
        "reload_required": False, "can_apply": bool(config.SSO_APPLY_ENABLED),
        "bundle": {
            "configured": bool(bundle.get("configured")),
            "root": str(bundle["root"]) if bundle.get("root") else None,
            "targets": sorted(str(kind) for kind in bundle.get("targets", {})),
        },
        "files": [], "errors": list(bundle.get("errors") or []), "warnings": [
            "只生成并检查挂载 bundle 的候选文件，不会执行 HAProxy/Authelia 命令或写入 Docker Socket。",
        ],
        "validation": {
            "haproxy": "structural_only",
            "authelia": "structural_only",
            "external_commands": "skipped",
        },
    }
    if not bundle.get("ready"):
        return result
    candidates, errors = _bundle_candidates(bundle, previews)
    result["errors"].extend(errors)
    if errors:
        return result
    result["ready"] = True
    for path, candidate in candidates.items():
        original = bundle["files"][path]
        result["files"].append({
            "path": str(path.relative_to(bundle["root"])),
            "changed": candidate != original,
            "source_sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
            "sha256": hashlib.sha256(candidate.encode("utf-8")).hexdigest(),
            "bytes": len(candidate.encode("utf-8")),
        })
    result["reload_required"] = any(item["changed"] for item in result["files"])
    result["reload"] = {
        "manual_only": True,
        "validate": "haproxy -c -f <haproxy-config> && authelia validate-config --config <authelia-config>",
        "reload": "systemctl reload haproxy && systemctl reload authelia",
        "note": "NAS Panel 不执行外部命令；apply 成功后请由部署系统按审计结果执行固定命令。",
    }
    return result


def _atomic_bundle_write(path: Path, content: bytes, mode: int) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".nas-panel-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _apply_bundle(plan: dict[str, Any], actor_id: str, service_ids: list[str],
                  previews: list[dict[str, Any]]) -> dict[str, Any]:
    if not plan.get("ready"):
        return plan
    if not config.SSO_APPLY_ENABLED:
        plan = dict(plan)
        plan["errors"] = [*_as_errors(plan.get("errors")), _bundle_error(
            "sso_apply_disabled", "SSO_APPLY_ENABLED 未开启；默认只允许 dry-run")]
        plan["ready"] = False
        return plan
    bundle = _load_sso_bundle()
    if not bundle.get("ready"):
        plan = dict(plan)
        plan["errors"] = [*_as_errors(plan.get("errors")), *_as_errors(bundle.get("errors"))]
        plan["ready"] = False
        return plan
    candidates, errors = _bundle_candidates(bundle, previews)
    if errors:
        plan = dict(plan)
        plan["errors"] = [*_as_errors(plan.get("errors")), *errors]
        plan["ready"] = False
        return plan
    backup_root = bundle["root"] / ".nas-panel-backups"
    backup_dir = backup_root / (time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + uuid.uuid4().hex[:12])
    written: list[Path] = []
    backups: dict[Path, tuple[bytes, int]] = {}
    try:
        backup_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
        expected_sources = {
            str(item.get("path")): str(item.get("source_sha256"))
            for item in plan.get("files", []) if isinstance(item, dict)
        }
        for path, candidate in candidates.items():
            original_text = bundle["files"][path]
            relative = str(path.relative_to(bundle["root"]))
            if expected_sources.get(relative) != hashlib.sha256(original_text.encode("utf-8")).hexdigest():
                raise ValueError("bundle_changed")
            original = original_text.encode("utf-8")
            mode = stat.S_IMODE(path.stat().st_mode)
            backups[path] = (original, mode)
            backup_path = backup_dir / path.relative_to(bundle["root"])
            backup_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _atomic_bundle_write(backup_path, original, 0o600)
            _atomic_bundle_write(path, candidate.encode("utf-8"), mode)
            written.append(path)
    except (OSError, UnicodeError, ValueError) as exc:
        for path in reversed(written):
            try:
                original, mode = backups[path]
                _atomic_bundle_write(path, original, mode)
            except OSError:
                pass
        plan = dict(plan)
        plan["ready"] = False
        plan["errors"] = [*_as_errors(plan.get("errors")),
                          _bundle_error("sso_apply_rolled_back", f"写入失败，已尝试回滚：{type(exc).__name__}")]
        return plan
    service_store.record_audit_event(
        actor_id, "provision.bundle.apply", None,
        {"service_ids": sorted(service_ids), "backup": str(backup_dir.relative_to(bundle["root"]))},
    )
    plan = dict(plan)
    plan["dry_run"] = False
    plan["applied"] = True
    plan["backup"] = str(backup_dir.relative_to(bundle["root"]))
    plan["reload_required"] = any(item.get("changed") for item in plan.get("files", []))
    return plan


def _as_errors(value: Any) -> list[dict[str, Any]]:
    return value if isinstance(value, list) else []


async def _provision_bundle(request: Request, *, apply_requested: bool) -> JSONResponse:
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    try:
        raw = await json_object(request, limit=16384, invalid_shape="provisioning_bundle_invalid")
        if not isinstance(raw, dict):
            return JSONResponse({"error": "provisioning_bundle_invalid",
                                 "message": "请求体必须是 JSON 对象"}, status_code=400)
        confirm = raw.pop("confirm", None)
        if not apply_requested and confirm is not None:
            return JSONResponse({"error": "provisioning_bundle_invalid",
                                 "message": "dry-run 不接受 confirm 字段"}, status_code=400)
        if apply_requested and confirm != "APPLY":
            return JSONResponse({"error": "apply_confirmation_required",
                                 "message": "必须显式提供 confirm=APPLY；默认不会写入配置"}, status_code=400)
        draft = ProvisionBatchInput.model_validate(raw)
    except RequestBodyError as exc:
        return exc.response()
    except (ValidationError, TypeError):
        return JSONResponse({"error": "provisioning_bundle_invalid",
                             "message": "请提供 1 至 20 个服务及其 revision/auth_mode"}, status_code=400)
    items = sorted(draft.services, key=lambda item: item.service_id)
    ids = [item.service_id for item in items]
    if len(ids) != len(set(ids)):
        return JSONResponse({"error": "provisioning_bundle_invalid", "message": "不能重复选择同一服务"}, status_code=400)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    selected, registered = service_store.provisioning_snapshot(ids)
    for item in items:
        current = selected.get(item.service_id)
        if not current or current["revision"] != item.revision:
            return JSONResponse({"error": "service_changed", "message": "服务已变更，请刷新后重试",
                                 "service_id": item.service_id}, status_code=409)
    previews: list[dict[str, Any]] = []
    for item in items:
        try:
            previews.append(service_provisioning.build_preview(
                selected[item.service_id], item.auth_mode, registered_services=registered,
            ))
        except ValueError as exc:
            return JSONResponse({"error": "provisioning_bundle_invalid", "message": str(exc),
                                 "service_id": item.service_id}, status_code=400)
    plan = _bundle_plan(previews)
    plan["service_ids"] = ids
    plan["audit"] = {"actor_id": user["id"], "action": "provision.bundle.preflight"}
    service_store.record_audit_event(user["id"], "provision.bundle.preflight", None,
                                     {"service_ids": ids, "dry_run": not apply_requested})
    if not apply_requested:
        return JSONResponse(plan)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    with _SSO_APPLY_LOCK:
        applied = _apply_bundle(plan, user["id"], ids, previews)
    if applied.get("applied"):
        return JSONResponse(applied)
    return JSONResponse({"error": "sso_apply_preflight_failed", "plan": applied}, status_code=409)



@router.post("/api/services/provision/bundle/preflight")
async def preflight_provision_bundle(request: Request):
    """Admin-only dry-run; it never writes a deployment file or executes commands."""
    return await _provision_bundle(request, apply_requested=False)


@router.post("/api/services/provision/bundle/apply")
async def apply_provision_bundle(request: Request):
    """Explicit opt-in apply to an operator-mounted, marker-protected bundle."""
    return await _provision_bundle(request, apply_requested=True)


@router.post("/api/services/provision/bundle/validate")
async def validate_provision_bundle(request: Request):
    """Named validation alias; it is the same read-only dry-run as preflight."""
    return await _provision_bundle(request, apply_requested=False)


@router.post("/api/services/provision/bundle/reload")
async def reload_provision_bundle(request: Request):
    """Return the fixed manual reload plan without executing a process or shell."""
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    bundle = _load_sso_bundle()
    if not bundle.get("ready"):
        return JSONResponse({"error": "deployment_bundle_invalid",
                             "plan": {"ready": False, "errors": bundle.get("errors") or []}},
                            status_code=409)
    return JSONResponse({
        "reloaded": False,
        "manual_only": True,
        "validation": {
            "haproxy": "haproxy -c -f <haproxy-config>",
            "authelia": "authelia validate-config --config <authelia-config>",
        },
        "reload": "systemctl reload haproxy && systemctl reload authelia",
        "message": "NAS Panel 不执行外部命令；请在部署系统中人工校验并重载。",
    }, status_code=409)
