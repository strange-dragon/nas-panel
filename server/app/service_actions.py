"""Credential changes and review-only proxy template previews."""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from . import auth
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
