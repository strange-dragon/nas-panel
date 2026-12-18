"""Conservative, administrator-triggered HTTP service discovery and health probing."""
from __future__ import annotations

import asyncio
import ipaddress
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


async def probe_service(value: Any, adapter_hint: str | None = None) -> dict[str, Any]:
    """Probe only the single administrator-supplied service origin; redirects are never followed."""
    base = normalize_service_url(value)
    from .upstream import upstream_client

    probes = [
        ("/System/Info/Public", None, "jellyfin"),
        ("/api/v2/app/version", None, "qbittorrent"),
        ("/rest/ping.view", {"u": "nas-panel", "v": "1.16.1", "c": "nas-panel", "f": "json"}, "opensubsonic"),
        ("/", None, "generic-http"),
    ]
    result: dict[str, Any] = {
        "url": base,
        "reachable": False,
        "status_code": None,
        "adapter_id": "generic-http",
        "confidence": 0.0,
        "version": None,
        "title": None,
        "checked_paths": [],
        "warning": "仅执行少量只读 HTTP 请求；不跟随重定向，不尝试登录或猜测凭据。",
    }
    timeout = httpx.Timeout(4.0, connect=3.0)
    async with await upstream_client(base, timeout=timeout, limit=262144) as client:
        for path, params, candidate in probes:
            target = base + path
            try:
                status, content_type, body = await _read_limited(client, target, params)
            except (httpx.HTTPError, OSError):
                result["checked_paths"].append({"path": path, "status_code": None})
                continue
            result["checked_paths"].append({"path": path, "status_code": status})
            if status >= 500:
                continue
            result["reachable"] = True
            result["status_code"] = status
            if candidate == "jellyfin" and status == 200:
                try:
                    data = __import__("json").loads(body)
                except (ValueError, TypeError):
                    data = {}
                if isinstance(data, dict) and ("ServerName" in data or "Version" in data):
                    result.update(adapter_id="jellyfin", confidence=0.99, version=str(data.get("Version") or "")[:80] or None)
                    break
            elif candidate == "qbittorrent" and status in (200, 401, 403):
                result.update(adapter_id="qbittorrent", confidence=0.92)
                if status == 200 and body.strip() and len(body.strip()) < 80:
                    result["version"] = body.strip()
                break
            elif candidate == "opensubsonic" and status == 200 and "subsonic-response" in body:
                result.update(adapter_id="opensubsonic", confidence=0.95)
                break
            elif candidate == "generic-http":
                if content_type.startswith("text/html"):
                    match = _TITLE.search(body)
                    if match:
                        result["title"] = re.sub(r"\s+", " ", match.group(1)).strip()[:160]
                result.update(adapter_id="generic-http", confidence=0.5)
    if adapter_hint and adapter_hint != result["adapter_id"]:
        result["adapter_hint"] = adapter_hint
        result["warning"] += " 探测结果与选定适配器不同，保存前请核对。"
    if not result["reachable"]:
        result["error"] = "service_unreachable"
    return result
