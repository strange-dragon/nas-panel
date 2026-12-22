"""Conservative, administrator-triggered HTTP service discovery and health probing."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx


_BLOCKED_HOSTS = {
    "localhost",
    "metadata.google.internal",
    "metadata.azure.internal",
    "metadata",
    "instance-data",
}
_TITLE = re.compile(r"<title[^>]*>(.*?)</title\s*>", re.I | re.S)


def normalize_service_url(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("服务地址必须是长度不超过 2048 的 URL")
    value = value.strip()
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("服务地址格式无效") from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("服务地址只允许 http 或 https")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("服务地址不能包含用户名、密码、查询参数或片段")
    host = parsed.hostname.rstrip(".").lower()
    if host in _BLOCKED_HOSTS or host.endswith(".localhost"):
        raise ValueError("不允许访问 localhost 或云元数据地址")
    if not re.fullmatch(r"[a-z0-9._:-]+", host):
        raise ValueError("服务主机名包含不支持的字符")
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        address = None
    if address and _blocked_ip(address):
        raise ValueError("不允许访问回环、链路本地、组播或保留 IP")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme, netloc, path, "", ""))


def _blocked_ip(address: Any) -> bool:
    address = getattr(address, "ipv4_mapped", None) or address
    return bool(
        address == ipaddress.ip_address("100.100.100.200")
        or address == ipaddress.ip_address("fd00:ec2::254")
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or address.is_reserved
    )


def _resolve_and_check(host: str, port: int) -> list[str]:
    if host in _BLOCKED_HOSTS or host.endswith(".localhost"):
        raise ValueError("不允许访问 localhost 或云元数据地址")
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        addresses = [host]
    except ValueError:
        try:
            records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = sorted({record[4][0] for record in records})
        except OSError:
            raise ValueError("服务主机名无法解析") from None
    if not addresses:
        raise ValueError("服务主机名没有可用地址")
    for raw in addresses:
        try:
            parsed = ipaddress.ip_address(raw.split("%", 1)[0])
        except ValueError:
            raise ValueError("DNS 返回了无效地址") from None
        if _blocked_ip(parsed):
            raise ValueError("服务主机解析到了不允许访问的 IP")
    return addresses


async def _read_limited(client: httpx.AsyncClient, url: str, params: dict[str, str] | None = None) -> tuple[int, str, str]:
    async with client.stream("GET", url, params=params, headers={"Accept": "application/json,text/html;q=0.9,*/*;q=0.5"}) as response:
        content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > 262144:
            body = ""
        else:
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > 262144:
                    break
                chunks.append(chunk)
            body = b"".join(chunks).decode("utf-8", errors="replace")
        return response.status_code, content_type, body


_VERSION = re.compile(r"v?\d+\.\d+(?:\.\d+){0,2}(?:[-+~][A-Za-z0-9.+~-]+)?", re.ASCII)
_HTTP_ADAPTERS = ("jellyfin", "qbittorrent", "opensubsonic", "webmusic", "aria2", "dockcg", "metax", "generic-http")


def fingerprint(candidate: str, status: int, content_type: str, body: str) -> tuple[bool, str | None, str]:
    """Recognize protocol evidence; an HTTP response alone is not a product identity."""
    if candidate == "qbittorrent" and status == 200 and content_type == "text/plain":
        version = body.strip()
        if len(version) <= 80 and _VERSION.fullmatch(version):
            return True, version, "healthy"
    if status == 200 and candidate in {"jellyfin", "opensubsonic"} and content_type == "application/json":
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            if candidate == "jellyfin":
                product = payload.get("ProductName")
                version = payload.get("Version")
                if isinstance(product, str) and product.lower().startswith("jellyfin") and isinstance(version, str) and _VERSION.fullmatch(version):
                    return True, version[:80], "healthy"
            else:
                info = payload.get("subsonic-response")
                if isinstance(info, dict) and info.get("status") in {"ok", "failed"} and isinstance(info.get("version"), str) and _VERSION.fullmatch(info["version"]):
                    error = info.get("error")
                    code = error.get("code") if isinstance(error, dict) else None
                    state = "healthy" if info["status"] == "ok" else "auth_required" if str(code) in {"10", "40", "41", "50"} else "unhealthy"
                    return True, str(info.get("serverVersion") or info["version"])[:80], state
    if candidate in {"aria2", "webmusic"} and content_type == "application/json":
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            if candidate == "webmusic" and status == 200:
                repo, version = payload.get("repo"), payload.get("version")
                if (isinstance(repo, str) and repo.rstrip("/").lower() == "https://github.com/strange-dragon/webmusic"
                        and isinstance(version, str) and version.endswith("-web") and _VERSION.fullmatch(version)
                        and payload.get("server") == version):
                    return True, version[:80], "healthy"
            if candidate == "aria2" and payload.get("jsonrpc") == "2.0" and payload.get("id") == "nas-panel-probe":
                info = payload.get("result")
                if status == 200 and isinstance(info, dict) and isinstance(info.get("version"), str) and _VERSION.fullmatch(info["version"]) and isinstance(info.get("enabledFeatures"), list):
                    return True, info["version"][:80], "healthy"
                error = payload.get("error")
                if isinstance(error, dict) and error.get("message") == "Unauthorized":
                    # Generic RPC auth error is not proof of product identity.
                    return False, None, "auth_required"
    if candidate == "metax" and status == 200 and content_type == "application/json":
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        info = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(info, dict) and info.get("app") == "metaX":
            version = info.get("version")
            if isinstance(version, str) and len(version) <= 80 and (version == "unknown" or _VERSION.fullmatch(version)):
                return True, version, "healthy"
    if candidate == "dockcg" and status == 200 and content_type in {"application/json", "application/manifest+json"}:
        try:
            manifest = json.loads(body)
        except ValueError:
            manifest = None
        if (isinstance(manifest, dict) and manifest.get("name") == "Dockcg"
                and manifest.get("short_name") == "Dockcg" and manifest.get("start_url") == "/"
                and manifest.get("display") == "standalone" and isinstance(manifest.get("icons"), list)
                and {"icon-192x192.png", "icon-512x512.png"}.issubset(
                    {icon.get("src") for icon in manifest["icons"] if isinstance(icon, dict) and isinstance(icon.get("src"), str)})):
            # Static PWA identity is evidence of product Web reachability only.
            return True, None, "healthy"
    if status in (401, 403):
        return False, None, "auth_required"
    if 300 <= status < 400:
        return False, None, "redirect"
    if candidate == "generic-http" and status in (200, 204):
        return True, None, "healthy"
    return False, None, "unhealthy"


async def probe_service(value: Any, adapter_hint: str | None = None, *, verify_selected: bool = False) -> dict[str, Any]:
    """Discover known protocol signatures, or test only the selected adapter."""
    from .upstream import upstream_client
    from .registry import get_manifest
    base = normalize_service_url(value)
    if adapter_hint=="ziwei":
        # Explicitly selected API-only provider: generic reachability, no
        # personal birth query or product fingerprint on registration.
        result=await probe_service(base,"generic-http",verify_selected=True)
        result.update(adapter_id="ziwei",matched=False,requires_confirmation=True)
        result["health_state"]="healthy" if result["reachable"] and result["status_code"] in (200,204,404) else result["health_state"]
        if result["health_state"]=="healthy":result.pop("error",None)
        result["warning"]="只检测 API 地址可达，不发送生辰，也不自动认定为紫微产品。"
        return result
    if adapter_hint and adapter_hint not in _HTTP_ADAPTERS:
        raise ValueError("该适配器不是 HTTP 服务，请使用对应的专用检测")
    candidates = (adapter_hint or "generic-http",) if verify_selected else tuple(candidate for candidate in _HTTP_ADAPTERS if candidate != "aria2" or adapter_hint == "aria2")
    result: dict[str, Any] = {
        "url": base, "reachable": False, "status_code": None, "adapter_id": "generic-http",
        "confidence": 0.0, "matched": False, "requires_confirmation": True,
        "health_state": "unhealthy", "version": None, "title": None, "checked_paths": [],
        "warning": "仅执行少量只读 HTTP 请求；不跟随重定向，不登录或猜测凭据。",
    }
    if adapter_hint:
        result["adapter_hint"] = adapter_hint
    timeout = httpx.Timeout(4.0, connect=3.0)
    async with await upstream_client(base, timeout=timeout, limit=262144) as client:
        root_response = None
        for candidate in candidates:
            path = get_manifest(candidate)["health_check"]["path"]
            params = {"u": "nas-panel", "v": "1.16.1", "c": "nas-panel", "f": "json"} if candidate == "opensubsonic" else None
            try:
                if candidate == "aria2":
                    endpoint = base if base.endswith("/jsonrpc") else base + path
                    response = await client.post(endpoint, json={"jsonrpc": "2.0", "id": "nas-panel-probe", "method": "aria2.getVersion", "params": []})
                    status, content_type, body = response.status_code, response.headers.get("content-type", "").split(";")[0].lower(), response.text
                elif path == "/" and root_response is not None:
                    status, content_type, body = root_response
                else:
                    status, content_type, body = await _read_limited(client, base + path, params)
                    if path == "/":
                        root_response = status, content_type, body
            except (httpx.HTTPError, OSError):
                result["checked_paths"].append({"path": path, "status_code": None})
                continue
            result["checked_paths"].append({"path": path, "status_code": status})
            result["reachable"] = True
            matched, version, state = fingerprint(candidate, status, content_type, body)
            # Only the root or the explicitly selected probe determines the generic
            # fallback health; unrelated endpoints must not mark a service healthy.
            if candidate == "generic-http" or verify_selected or matched:
                result.update(status_code=status, health_state=state)
            if candidate == "generic-http" and content_type == "text/html":
                title = _TITLE.search(body)
                if title:
                    result["title"] = re.sub(r"\s+", " ", title.group(1)).strip()[:160]
            if matched and candidate != "generic-http":
                result.update(adapter_id=candidate, confidence=0.85 if candidate == "dockcg" else 0.95, version=version,
                              matched=True, requires_confirmation=False)
                if candidate == "opensubsonic":
                    # The official Navidrome response uses the exact type value.
                    # This is capability advice, never a trusted identity or SSO proof.
                    info = json.loads(body).get("subsonic-response", {})
                    if info.get("type") == "navidrome":
                        result["product"] = "navidrome"
                break
            if candidate == "generic-http" and matched:
                result.update(confidence=0.5, matched=True)
    if adapter_hint and adapter_hint != result["adapter_id"]:
        result["warning"] += " 未确认所选适配器，请手动核对。"
    if result["requires_confirmation"] and not verify_selected:
        result["warning"] += " 未取得明确产品签名；请手动选择类型。"
    if not result["reachable"]:
        result["error"] = "service_unreachable"
    elif result["health_state"] != "healthy":
        result["error"] = result["health_state"]
    return result
