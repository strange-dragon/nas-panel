"""Request contracts for service registration, discovery, and favorites."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ShortName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
IconName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
AdapterId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Endpoint = Annotated[str, StringConstraints(max_length=2048)]
GroupName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class ServiceDiscoveryInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    url: Endpoint
    adapter_id: AdapterId | None = None


class FavoriteInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    favorite: bool


class ServiceConfigInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    name: ShortName | None = None
    icon: IconName | None = None
    adapter_id: AdapterId | None = None
    base_url: Endpoint | None = None
    public_url: Endpoint | None = None
    visibility: Literal["admin", "members", "groups"] | None = None
    credential_mode: Literal["per-user", "shared"] | None = None
    allowed_groups: Annotated[list[GroupName], Field(max_length=64)] | None = None
    settings: Annotated[dict[str, Any], Field(max_length=80)] | None = None

    @model_validator(mode="after")
    def reject_explicit_null(self):
        # Optional fields may be omitted (a PATCH then leaves them unchanged).
        # Only the existing clearable fields understand null.
        if any(getattr(self, field) is None for field in self.model_fields_set - {"public_url", "settings"}):
            raise ValueError("null is not allowed for this field")
        return self


class ServiceCreateInput(ServiceConfigInput):
    name: ShortName
    base_url: Endpoint = ""

    @model_validator(mode="after")
    def require_endpoint(self):
        if self.adapter_id != "es-de" and not self.base_url:
            raise ValueError("服务端地址不能为空")
        return self


class ServicePatchInput(ServiceConfigInput):
    revision: Annotated[int, Field(ge=1, le=9223372036854775807)] | None = None
    confirm_credentials_reset: bool | None = None


ContainerId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class DockerAssociationOverride(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: ShortName | None = None
    adapter_id: AdapterId | None = None
    base_url: Endpoint | None = None
    public_url: Endpoint | None = None


class DockerAssociationInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    container_ids: Annotated[list[ContainerId], Field(min_length=1, max_length=20)]
    overrides: Annotated[dict[ContainerId, DockerAssociationOverride], Field(max_length=20)] = {}
    confirm: bool = False
