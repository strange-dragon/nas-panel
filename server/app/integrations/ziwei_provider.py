"""Explicit user-scoped consent to a registered chart service."""
from __future__ import annotations

import hashlib
from urllib.parse import urlsplit
from .. import config
from . import store
from .detector import normalize_service_url


def registered(service:dict|None,user:dict,revision:int|None=None) -> str|None:
    if (not service or service.get("adapter_id")!="ziwei" or not store.can_access(service,user)
            or (revision is not None and service.get("revision")!=revision)):
        return None
    try:
        base=normalize_service_url(service["base_url"])
    except (KeyError,ValueError):
        return None
    if urlsplit(base).scheme!="https":
        return None
    return base

def choices(user:dict) -> list[dict]:
    result=[]
    for row in store.list_ziwei_provider_records(user):
        if registered(row,user):
            result.append({"id":row["id"],"revision":row["revision"],"name":row["name"]})
    return result[:128]

def deployment_digest() -> str|None:
    from ..collectors.ziwei import _daily_url
    url=_daily_url(config.ZIWEI_API)
    return hashlib.sha256(url.encode()).hexdigest() if url else None

def bind_profile(data:dict,user:dict) -> dict:
    mode=data.get("provider_mode")
    sid=data.get("provider_id");revision=data.get("provider_revision")
    if mode=="registered":
        if not sid or type(revision) is not int or not registered(store.get_service(sid),user,revision):
            raise ValueError("紫微服务已变更、不可访问或不是 HTTPS，请重新选择")
    elif mode=="deployment":
        if sid is not None or revision is not None or not deployment_digest():
            raise ValueError("部署紫微服务未配置，请重新选择")
        data["provider_endpoint_digest"]=deployment_digest()
    elif sid is not None or revision is not None:
        raise ValueError("请选择明确的紫微服务")
    return data
