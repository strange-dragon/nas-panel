"""Single-origin bounded HTTP transport for service collectors and detection.

Pin a validated DNS result to the transport, while retaining the original HTTP
Host and TLS server name.  No proxy environment or cross-origin redirects.
"""
from __future__ import annotations
import asyncio
import ipaddress
from urllib.parse import urlsplit

import httpx

from .. import config
from ..sampling import Busy, coordinator
from .detector import normalize_service_url, _resolve_and_check, _blocked_ip


class PinnedTransport(httpx.AsyncBaseTransport):
    def __init__(self, origin: httpx.URL, address: str, *, limit: int,
                 deadline: float = 12, inner=None):
        self.origin = origin
        self.address = address
        self.limit = limit
        self.deadline = deadline
        self.inner = inner or httpx.AsyncHTTPTransport(trust_env=False, retries=0)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        def authority(url):
            return url.scheme, url.host, url.port or (443 if url.scheme == "https" else 80)
        if authority(request.url) != authority(self.origin):
            raise httpx.RequestError("upstream origin changed", request=request)
        headers = httpx.Headers(request.headers)
        headers["Host"] = self.origin.netloc.decode("ascii")
        headers["Accept-Encoding"] = "identity"
        pinned = httpx.Request(request.method, request.url.copy_with(host=self.address),
                               headers=headers, stream=request.stream,
                               extensions={**request.extensions, "sni_hostname": self.origin.host})
        try:
            async with asyncio.timeout(self.deadline), coordinator().upstream():
                response = await self.inner.handle_async_request(pinned)
                try:
                    encoding = response.headers.get("content-encoding", "identity").strip().lower()
                    if encoding not in ("", "identity"):
                        raise httpx.RequestError("compressed upstream response refused", request=request)
                    declared = response.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > self.limit:
                        raise httpx.RequestError("upstream response too large", request=request)
                    body = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(body) + len(chunk) > self.limit:
                            raise httpx.RequestError("upstream response too large", request=request)
                        body.extend(chunk)
                    return httpx.Response(response.status_code, headers=response.headers,
                                          stream=httpx.ByteStream(bytes(body)), extensions=response.extensions)
                finally:
                    await response.aclose()
        except Busy:
            raise httpx.RequestError("upstream queue full", request=request) from None
        except TimeoutError:
            raise httpx.RequestError("upstream deadline exceeded", request=request) from None

    async def aclose(self):
        await self.inner.aclose()


async def upstream_client(base: str, *, timeout: httpx.Timeout, limit: int = 2 * 1024 * 1024,
                          credentials: bool = False) -> httpx.AsyncClient:
    normalized = normalize_service_url(base)
    parsed = urlsplit(normalized)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if credentials and parsed.scheme != "https" and (not config.UPSTREAM_ALLOW_HTTP_CREDENTIALS or not config.UPSTREAM_ALLOWED_CIDRS):
        raise ValueError("明文 HTTP 凭据传输默认禁用；需明确开启 UPSTREAM_ALLOW_HTTP_CREDENTIALS 并配置 UPSTREAM_ALLOWED_CIDRS 受信网段")
    try:
        addresses = await asyncio.wait_for(asyncio.to_thread(_resolve_and_check, parsed.hostname or "", port), 5)
    except TimeoutError:
        raise ValueError("服务 DNS 解析超时") from None
    networks = [ipaddress.ip_network(item, strict=False) for item in config.UPSTREAM_ALLOWED_CIDRS]
    validated = []
    for raw in addresses:
        address = ipaddress.ip_address(raw)
        effective = getattr(address, "ipv4_mapped", None) or address
        if _blocked_ip(address) or (networks and not any(effective in net for net in networks)):
            raise ValueError("服务地址不在允许的上游网络范围")
        validated.append(str(effective))
    if not validated:
        raise ValueError("服务没有可用的上游地址")
    # Prefer IPv4 where both families exist, keep IPv6-only service support.
    validated.sort(key=lambda item: (":" in item, item))
    transport = PinnedTransport(httpx.URL(normalized), validated[0], limit=limit)
    return httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False, transport=transport)
