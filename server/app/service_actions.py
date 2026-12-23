"""Credential changes, read-only previews and opt-in writes to managed proxy files."""
from __future__ import annotations

import hashlib
from collections import OrderedDict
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
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from . import auth, config
from .contracts import RequestBodyError, json_object
from .integrations import managed_routes, provisioning as service_provisioning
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
OidcClientAuthMethod = Literal["client_secret_basic", "client_secret_post"]


class ProvisionPreviewInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    auth_mode: Literal["oidc", "trusted_proxy", "forward_auth", "local", "session_bridge"] = "forward_auth"
    oidc_client_auth_method: OidcClientAuthMethod | None = None


# Version evidence is short-lived and bound to the exact authenticated
# session and committed service revision. Never trust a browser-supplied
# version for selecting the native qBittorrent authentication protocol.
_QBIT_REVIEW: OrderedDict[tuple[str,str,int], tuple[float,str]] = OrderedDict()
_QBIT_REVIEW_LOCK=threading.Lock()


def _remember_qbit_version(token: str, service_id: str, revision: int, version: str) -> None:
    from .integrations.browser_session import qbit_stable_version
    if not qbit_stable_version(version):
        return
    key=(auth._hash(token),service_id,revision)
    with _QBIT_REVIEW_LOCK:
        _QBIT_REVIEW[key]=(time.monotonic()+900,version)
        _QBIT_REVIEW.move_to_end(key)
        while len(_QBIT_REVIEW)>256:
            _QBIT_REVIEW.popitem(last=False)


def _reviewed_qbit_version(token: str, service_id: str, revision: int) -> str | None:
    user = auth.session_user(token)
    svc = service_store.get_service(service_id, user["id"]) if user else None
    if not svc or svc["config_revision"] != revision:
        return None
    key=(auth._hash(token),service_id,svc["revision"])
    with _QBIT_REVIEW_LOCK:
        item=_QBIT_REVIEW.get(key)
        if item and item[0]>time.monotonic():
            return item[1]
        _QBIT_REVIEW.pop(key,None)
        return None


class ProvisionBatchService(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    service_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    auth_mode: ProvisionAuthMode
    oidc_client_auth_method: OidcClientAuthMethod | None = None
    revision: Annotated[int, Field(ge=1, le=9223372036854775807)]


class BatchPreviewService(ProvisionBatchService):
    auth_mode: Literal["oidc","trusted_proxy","forward_auth","local","session_bridge"]


class ProvisionBatchInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    services: Annotated[list[BatchPreviewService], Field(min_length=1, max_length=20)]


class DeploymentService(ProvisionBatchService):
    redirect_uri: Annotated[str, Field(max_length=2048)] = ""
    client_secret_hash: Annotated[str, Field(max_length=512, repr=False)] = ""


class DeploymentInput(ProvisionBatchInput):
    services: Annotated[list[DeploymentService], Field(min_length=1, max_length=20)]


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
    service = service_store.get_service(service_id, user["id"])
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
    if service["adapter_id"] == "jellyfin" and draft.credentials.get("resume_token"):
        return JSONResponse({"error":"resume_requires_verification", "message":"个人续播授权必须先经 HTTPS 验证普通账号。"},status_code=400)
    if service["adapter_id"] == "webmusic" and any(draft.credentials.get(k) for k in ("native_token","native_library_token","native_local_favorite_token","native_plugin_token")):
        return JSONResponse({"error":"native_token_requires_verification",
                             "message":"账号级 Token 必须通过 HTTPS 验证普通账号后才能保存。"},status_code=400)
    try:
        if not service_store.save_credentials(service_id, user["id"], draft.credentials, user["id"],
                                              expected_revision=service["revision"]):
            return JSONResponse({"error": "service_not_found"}, status_code=404)
        integration_runtime.clear_service_cache(service_id, user["id"] if service["credential_mode"]=="per-user" else None)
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
    service = service_store.get_service(service_id, user["id"])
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
    current = service_store.get_service(service_id, user["id"])
    if not current or current["revision"] != service["revision"] or not service_store.can_access(current, user):
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    native = (credentials.get("native_token") or credentials.get("native_library_token") or credentials.get("native_local_favorite_token") or credentials.get("native_plugin_token")) if service["adapter_id"] == "webmusic" else None
    if native and urlsplit(service["base_url"]).scheme != "https":
        return JSONResponse({"ok":False,"verification":"http_credentials_blocked","saved":False})
    evidence: dict = {}
    if service["adapter_id"] == "jellyfin" and "resume_token" in credentials:
        from .jellyfin_resume import Denied, verify_grant
        def grant_live():
            if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
                raise Denied(401)
            latest = service_store.get_service(service_id, user["id"])
            if not latest or latest["revision"] != service["revision"] or not service_store.can_access(latest, user):
                raise Denied(409)
        state = await verify_grant(service, credentials["resume_token"], grant_live)
    elif service["adapter_id"]=="qbittorrent":
        state=await integration_runtime.verify_draft_credentials(service,user,credentials,evidence=evidence)
    else:
        mcp_or_other = {key: value for key, value in credentials.items() if key not in ("native_token","native_library_token","native_local_favorite_token","native_plugin_token")}
        state = await integration_runtime.verify_draft_credentials(service, user, mcp_or_other)
    if state == "verified" and native:
        from .music_native_queue import verify_native_token, guard
        if denied := guard(request, service_id, user, service["revision"]):
            return denied
        state = await verify_native_token(service["base_url"], native,
                                         lambda: guard(request, service_id, user, service["revision"]))
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    current = service_store.get_service(service_id, user["id"])
    if not current or current["revision"] != service["revision"] or not service_store.can_access(current, user):
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    if state != "verified":
        return JSONResponse({"ok": False, "verification": state, "saved": False})
    try:
        committed_revision = service_store.save_credentials(service_id, user["id"], credentials, user["id"],
                                               expected_revision=service["revision"])
        if not committed_revision:
            return JSONResponse({"error": "service_not_found"}, status_code=404)
        integration_runtime.clear_service_cache(service_id, user["id"] if service["credential_mode"]=="per-user" else None)
    except service_store.ServiceChanged:
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    except service_store.CredentialUnreadable:
        return unreadable_credentials()
    except ValueError:
        return JSONResponse({"error": "credential_storage_failed"}, status_code=400)
    saved_service = service_store.get_service_for_user(service_id, user)
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not saved_service or saved_service["revision"] != committed_revision:
        return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新打开向导"}, status_code=409)
    if service["adapter_id"]=="qbittorrent" and is_admin(user) and "observed_version" in evidence:
        _remember_qbit_version(request.cookies[auth.SESSION_COOKIE],service_id,saved_service["revision"],evidence["observed_version"])
    return JSONResponse({"ok": True, "verification": "verified", "saved": True,
                         "service": saved_service,
                         **({"observed_version": evidence["observed_version"]} if "observed_version" in evidence else {})})


@router.delete("/api/services/{service_id}/credentials")
async def remove_service_credentials(service_id: str, request: Request):
    user = request.state.user
    if request.headers.get("X-NAS-User-ID", user["id"]) != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    service = service_store.get_service(service_id, user["id"])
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
    integration_runtime.clear_service_cache(service_id, user["id"] if service["credential_mode"]=="per-user" else None)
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
        draft = ProvisionPreviewInput.model_validate(raw)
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
            current, draft.auth_mode, registered_services=service_store.list_public_routes(),
            oidc_client_auth_method=draft.oidc_client_auth_method,
            **({"reviewed_qbit_version":_reviewed_qbit_version(request.cookies[auth.SESSION_COOKIE], service_id,current["revision"])}
               if draft.auth_mode=="session_bridge" and current["adapter_id"]=="qbittorrent" else {}),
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
                oidc_client_auth_method=item.oidc_client_auth_method,
                **({"reviewed_qbit_version":_reviewed_qbit_version(request.cookies[auth.SESSION_COOKIE],item.service_id,item.revision)}
                   if item.auth_mode=="session_bridge" and selected[item.service_id]["adapter_id"]=="qbittorrent" else {}),
            ))
        except ValueError as exc:
            return JSONResponse({"error": "provisioning_preview_invalid", "message": str(exc),
                                 "service_id": item.service_id}, status_code=400)
    try:
        combined=service_provisioning.combine_bridge_previews(previews)
    except ValueError as exc:
        return JSONResponse({"error":"provisioning_preview_invalid","message":str(exc)},status_code=400)
    return JSONResponse({"applied": False, "requires_manual_merge": True, "previews": previews,
                         **({"combined_bridge":combined} if combined else {})})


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
    "authelia_rules": ("# NAS_PANEL_MANAGED_RULES_BEGIN", "# NAS_PANEL_MANAGED_RULES_END"),
    "authelia_clients": ("# NAS_PANEL_MANAGED_CLIENTS_BEGIN", "# NAS_PANEL_MANAGED_CLIENTS_END"),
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


def _managed_content(content: str, kind: str) -> tuple[str, str, str]:
    """Return literal boundaries and unmodified managed text. Keep external YAML intact."""
    start, end = _SSO_BUNDLE_MARKERS[kind]
    lines = content.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.strip() == start]
    ends = [i for i, line in enumerate(lines) if line.strip() == end]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError(f"{kind} 配置必须恰好包含一对 NAS_PANEL 管理区标记")
    first, last = starts[0], ends[0]
    if any(line.strip() in markers for line in lines[first+1:last]
           for markers in _SSO_BUNDLE_MARKERS.values()):
        raise ValueError("管理区不能互相嵌套")
    return ("".join(lines[:first+1]), "".join(lines[first+1:last]).rstrip("\n"), "".join(lines[last:]))


def _bundle_sections(bundle: dict[str, Any]) -> tuple[dict[str, Path], dict[str, str]]:
    targets = dict(bundle["targets"])
    files = bundle["files"]
    auth_text = files[targets["authelia"]]
    for kind in ("authelia_rules", "authelia_clients"):
        if any(marker in auth_text for marker in _SSO_BUNDLE_MARKERS[kind]):
            targets[kind] = targets["authelia"]
    return targets, {kind: _managed_content(files[path], kind)[1] for kind, path in targets.items()}


def _bundle_candidates(bundle: dict[str, Any], previews: list[dict[str, Any]], *,
                       remove_id: str | None = None) -> tuple[dict[Path, str], list[dict[str, Any]]]:
    candidates = dict(bundle["files"])
    errors: list[dict[str, Any]] = []
    try:
        targets, previous = _bundle_sections(bundle)
        if remove_id is not None:
            bundle["removed_host"] = managed_routes.route_inventory(previous).get(remove_id)
        blocks, retained = managed_routes.render(previous, previews, remove_id=remove_id)
        bundle["retained"] = retained
        for kind, path in targets.items():
            before, _, after = _managed_content(candidates[path], kind)
            body = blocks[kind]
            candidates[path] = before + (body + "\n" if body else "") + after
    except ValueError as exc:
        return {}, [_bundle_error("managed_marker_invalid", str(exc))]
    for key, name in (("identity_providers", "CLIENTS"), ("access_control", "RULES")):
        if key + ":" in blocks["authelia"] and len(re.findall(
                rf"^{key}\s*:", candidates[targets["authelia"]], re.M)) > 1:
            errors.append(_bundle_error("duplicate_authelia_section",
                f"已有 {key}，请在对应列表中添加 NAS_PANEL_MANAGED_{name}_BEGIN/END 标记"))
    for path, candidate in candidates.items():
        if "\x00" in candidate:
            errors.append(_bundle_error("generated_config_invalid", "配置文件包含 NUL 字节"))
        if len(candidate.encode("utf-8")) > _SSO_BUNDLE_MAX_FILE_BYTES:
            errors.append(_bundle_error("generated_config_too_large", "生成配置超过大小限制"))
    needs_lua = "lua.auth-intercept" in blocks["haproxy_frontend"] or any(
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
        if not managed_routes.lua_loaded([candidates[path] for path in set(haproxy_targets)]):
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
        if (not remove_id or retained) and (not blocks["haproxy_backends"].strip() or not blocks["haproxy_frontend"].strip()):
            errors.append(_bundle_error("generated_config_empty", "HAProxy 生成片段为空"))
    return candidates, errors


def _bundle_plan(previews: list[dict[str, Any]], *, remove_id: str | None = None) -> dict[str, Any]:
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
    candidates, errors = _bundle_candidates(bundle, previews, remove_id=remove_id)
    result["errors"].extend(errors)
    if errors:
        return result
    result["ready"] = True
    result["retained_service_ids"] = bundle.get("retained", [])
    if remove_id is not None:
        result["removed_host"] = bundle["removed_host"]
    for path, candidate in candidates.items():
        original = bundle["files"][path]
        result["files"].append({
            "path": str(path.relative_to(bundle["root"])),
            "changed": candidate != original,
            "source_sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
            "sha256": hashlib.sha256(candidate.encode("utf-8")).hexdigest(),
            "bytes": len(candidate.encode("utf-8")),
        })
    result["plan_id"] = hashlib.sha256(json.dumps(
        result["files"], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    result["reload_required"] = any(item["changed"] for item in result["files"])
    result["reload"] = {
        "manual_only": True,
        "validate": "haproxy -c -f <haproxy-config> && authelia config validate --config <authelia-config>",
        "reload": "systemctl restart authelia && systemctl reload haproxy",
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
                  previews: list[dict[str, Any]], *, remove_id: str | None = None) -> dict[str, Any]:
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
    candidates, errors = _bundle_candidates(bundle, previews, remove_id=remove_id)
    if errors:
        plan = dict(plan)
        plan["errors"] = [*_as_errors(plan.get("errors")), *errors]
        plan["ready"] = False
        return plan
    expected = {item["path"]: item["sha256"] for item in plan["files"]}
    if expected != {str(path.relative_to(bundle["root"])): hashlib.sha256(data.encode()).hexdigest()
                    for path, data in candidates.items()}:
        return {**plan, "ready": False, "errors": [_bundle_error("bundle_changed", "目标配置已变化，请重新预检")]}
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
            # Re-read the bounded target before replacing it, not just the earlier
            # in-memory snapshot. Outside writers must still coordinate their own updates.
            checked, failure = _safe_bundle_path(bundle["root"], relative, max_bytes=_SSO_BUNDLE_MAX_FILE_BYTES)
            if failure or checked != path or path.read_bytes() != original:
                raise ValueError("bundle_changed")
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
        actor_id, "provision.route.remove" if remove_id else "provision.bundle.apply", None,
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
        raw = await json_object(request, limit=65536, invalid_shape="provisioning_bundle_invalid")
        if not isinstance(raw, dict):
            return JSONResponse({"error": "provisioning_bundle_invalid",
                                 "message": "请求体必须是 JSON 对象"}, status_code=400)
        confirm = raw.pop("confirm", None)
        reviewed = raw.pop("plan_id", None)
        if not apply_requested and confirm is not None:
            return JSONResponse({"error": "provisioning_bundle_invalid",
                                 "message": "dry-run 不接受 confirm 字段"}, status_code=400)
        if apply_requested and confirm != "APPLY":
            return JSONResponse({"error": "apply_confirmation_required",
                                 "message": "必须显式提供 confirm=APPLY；默认不会写入配置"}, status_code=400)
        draft = DeploymentInput.model_validate(raw)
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
            service = selected[item.service_id]
            preview = service_provisioning.build_preview(service, item.auth_mode, registered_services=registered,
                                                         oidc_client_auth_method=item.oidc_client_auth_method)
            if item.auth_mode == "oidc":
                managed_routes.bind_client(preview, service["public_url"], item.redirect_uri, item.client_secret_hash)
            elif item.redirect_uri or item.client_secret_hash:
                raise ValueError("仅 OIDC 服务允许提供回调地址与哈希")
            previews.append(preview)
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
    if plan["ready"] and reviewed != plan["plan_id"]:
        return JSONResponse({"error": "bundle_changed", "message": "请重新预检并确认当前配置版本"}, status_code=409)
    with _SSO_APPLY_LOCK:
        # A concurrent registry deletion must not be followed by a stale route write.
        final, _ = service_store.provisioning_snapshot(ids)
        if any(not final.get(i.service_id) or final[i.service_id]["revision"] != i.revision for i in items):
            return JSONResponse({"error": "service_changed", "message": "服务已变更，请重新预检"}, status_code=409)
        applied = _apply_bundle(plan, user["id"], ids, previews)
    if applied.get("applied"):
        return JSONResponse(applied)
    return JSONResponse({"error": "sso_apply_preflight_failed", "message": "应用失败，请重新预检",
                         "plan": applied}, status_code=409)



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
            "authelia": "authelia config validate --config <authelia-config>",
        },
        "reload": "systemctl restart authelia && systemctl reload haproxy",
        "message": "NAS Panel 不执行外部命令；先校验两份配置。Authelia 配置变更需按部署方式重启，HAProxy 使用已配置的平滑重载；下述 systemctl 仅适用于对应 systemd 服务。",
    }, status_code=409)


def _route_inventory() -> dict[str, str]:
    bundle = _load_sso_bundle()
    if not bundle.get("configured"):
        return {}
    if not bundle.get("ready"):
        raise ValueError("挂载的 SSO 配置不可用，无法确认路由；请先检查部署配置。")
    _, previous = _bundle_sections(bundle)
    return managed_routes.route_inventory(previous)


def delete_registry_service(service_id: str, actor_id: str):
    """Never rewrite mounted files implicitly from a registry delete."""
    with _SSO_APPLY_LOCK:
        try:
            host = _route_inventory().get(service_id)
        except ValueError as exc:
            return JSONResponse({"error": "managed_routes_unavailable", "message": str(exc)}, status_code=409)
        if host:
            return JSONResponse({"error": "managed_route_present", "message":
                f"请先在「已管理路由」中预检并移除 {host}，校验与重载后再删除服务。"}, status_code=409)
        if not service_store.delete_service(service_id, actor_id):
            return JSONResponse({"error": "service_not_found"}, status_code=404)
    integration_runtime.clear_service_cache(service_id)
    return JSONResponse({"ok": True})


@router.get("/api/services/provision/bundle/routes")
async def list_managed_routes(request: Request):
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    try:
        routes = _route_inventory()
    except ValueError as exc:
        return JSONResponse({"error": "managed_routes_unavailable", "message": str(exc)}, status_code=409)
    # Do not return OIDC hashes or config fragments. Include already orphaned
    # IDs: the registry is not the source of truth about staged files.
    return {"configured": bool(config.SSO_DEPLOYMENT_ROOT), "routes": [
        {"service_id": sid, "host": host} for sid, host in sorted(routes.items())
    ]}


@router.post("/api/services/provision/bundle/routes/{service_id}/preview-removal")
@router.post("/api/services/provision/bundle/routes/{service_id}/remove")
async def remove_managed_route(service_id: str, request: Request):
    user = request.state.user
    if not is_admin(user):
        return JSONResponse({"error": "admin_required"}, status_code=403)
    if request.headers.get("X-NAS-User-ID") != user["id"]:
        return JSONResponse({"error": "service_user_mismatch"}, status_code=409)
    if not re.fullmatch("[a-f0-9]{32}", service_id):
        return JSONResponse({"error": "invalid_service_id"}, status_code=400)
    try:
        raw = await json_object(request, limit=4096, invalid_shape="invalid_route_removal")
    except RequestBodyError as exc:
        return exc.response()
    writing = request.url.path.endswith("/remove")
    if (writing and (set(raw) != {"confirm", "plan_id"} or raw.get("confirm") != "REMOVE_ROUTE"
                     or not isinstance(raw.get("plan_id"), str))) or (not writing and raw):
        return JSONResponse({"error": "invalid_route_removal",
                             "message": "必须先预检，再明确确认移除所选路由"}, status_code=400)
    with _SSO_APPLY_LOCK:
        if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        plan = _bundle_plan([], remove_id=service_id)
        if not plan["ready"]:
            return JSONResponse({"error": "route_removal_unavailable", "message":
                "；".join(e["message"] for e in plan["errors"]) or "路由无法移除"}, status_code=409)
        service = service_store.get_service(service_id)
        revision = service["revision"] if service else None
        plan["removed_service_id"] = service_id
        plan["plan_id"] = hashlib.sha256(json.dumps(
            ["remove-route-v1", service_id, revision, plan["bundle"]["root"], plan["plan_id"]]
        ).encode()).hexdigest()
        if not writing:
            return JSONResponse(plan)
        if raw["plan_id"] != plan["plan_id"]:
            return JSONResponse({"error": "bundle_changed", "message": "服务或配置文件已变化，请重新预检"}, status_code=409)
        applied = _apply_bundle(plan, user["id"], [service_id], [], remove_id=service_id)
        if not applied["applied"]:
            return JSONResponse({"error": "route_removal_failed", "message":
                "；".join(e["message"] for e in applied["errors"]) or "移除失败，请重新预检"}, status_code=409)
        return JSONResponse(applied)
