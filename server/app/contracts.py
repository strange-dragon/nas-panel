"""Bounded JSON request parsing for authenticated user-data routes."""
from __future__ import annotations

import json
import math
from typing import Annotated, Any, Literal

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import ClientDisconnect


class RequestBodyError(ValueError):
    def __init__(self, code: str, status: int = 400, *, message: str | None = None):
        super().__init__(code)
        self.status = status
        self.message = message

    def response(self) -> JSONResponse:
        body = {"error": str(self)}
        if self.message:
            body["message"] = self.message
        return JSONResponse(body, status_code=self.status)


async def json_object(request: Request, *, limit: int, invalid_shape: str,
                      allow_empty: bool = False) -> dict[str, Any]:
    # This runs after authorization; bound streamed bytes even without Content-Length.
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError:
            raise RequestBodyError("invalid_json") from None
        if length < 0:
            raise RequestBodyError("invalid_json")
        if length > limit:
            raise RequestBodyError("request_body_too_large", 413)

    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise RequestBodyError("request_body_too_large", 413)
            body.extend(chunk)
        if allow_empty and not body:
            return {}
        data = json.loads(body.decode("utf-8"))
        # Do not accept non-finite numbers, lone surrogates or deeply nested values;
        # none can safely be stored and returned as the application's JSON.
        pending = [(data, 0)]
        while pending:
            value, depth = pending.pop()
            if depth > 16:
                raise ValueError
            if isinstance(value, dict):
                for key in value:
                    key.encode("utf-8")
                pending.extend((item, depth + 1) for item in value.values())
            elif isinstance(value, list):
                pending.extend((item, depth + 1) for item in value)
            elif isinstance(value, str):
                value.encode("utf-8")
            elif isinstance(value, float) and not math.isfinite(value):
                raise ValueError
    except RequestBodyError:
        raise
    except (ValueError, RecursionError, ClientDisconnect):
        raise RequestBodyError("invalid_json") from None
    if not isinstance(data, dict):
        raise RequestBodyError(invalid_shape)
    return data


class LayoutInput(BaseModel):
    # Retain existing export/card extension fields, but require object entries.
    model_config = ConfigDict(strict=True, extra="allow")
    groups: Annotated[list[dict[str, Any]], Field(max_length=256)]
    services: Annotated[list[dict[str, Any]], Field(max_length=512)]
    rev: Annotated[int, Field(ge=0)] = 0


class BirthInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    date: Annotated[str, Field(min_length=8, max_length=10)]
    hour: Annotated[int, Field(ge=0, le=12)]
    gender: Literal["男", "女"]
    sihua: Literal["feixing", "quanshu", "zhongzhou"]
    provider_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")] | None = None
    provider_revision: Annotated[int, Field(ge=1, le=9007199254740991)] | None = None
    provider_mode: Literal["registered","deployment"] | None = None
