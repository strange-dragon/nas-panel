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


class UpstreamResponseTooLarge(httpx.RequestError):
    """The configured response byte ceiling was exceeded."""


class PinnedTransport(httpx.AsyncBaseTransport):
    def __init__(self, origin: httpx.URL, address: str, *, limit: int,
                 alternate: str | None = None, deadline: float = 12, inner=None):
        self.origin = origin
        self.address = address
        self.alternate = alternate
        self.limit = limit
        self.deadline = deadline
        self.inner = inner or httpx.AsyncHTTPTransport(trust_env=False, retries=0)
        self._selected: str | None = None
        self._selection = asyncio.Lock()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        def authority(url):
            return url.scheme, url.host, url.port or (443 if url.scheme == "https" else 80)
        if authority(request.url) != authority(self.origin):
            raise httpx.RequestError("upstream origin changed", request=request)
        try:
            # One deadline covers selection, pacing, both possible dials and the body.
            async with asyncio.timeout(self.deadline):
                if self.alternate is None:
                    return await self._request_at(request, self.address)
                if self._selected is not None:
                    return await self._request_at(request, self._selected)
                async with self._selection:
                    if self._selected is not None:
                        return await self._request_at(request, self._selected)
                    if "trace" in request.extensions:
                        # Preserve supplied tracing instead of relying on a callback we don't own.
                        self._selected = self.address
                        return await self._request_at(request, self.address)
                    return await self._select(request, self.alternate)
        except Busy:
            raise httpx.RequestError("upstream queue full", request=request) from None
        except TimeoutError:
            raise httpx.RequestError("upstream deadline exceeded", request=request) from None

    async def _select(self, request: httpx.Request, alternate: str) -> httpx.Response:
        for index, address in enumerate((self.address, alternate)):
            phase = "unknown"

            async def trace(event: str, _info: dict) -> None:
                nonlocal phase
                if event == "connection.connect_tcp.started" and phase == "unknown":
                    phase = "dial"
                elif event == "connection.connect_tcp.failed" and phase == "dial":
                    phase = "failed"
                elif event == "connection.connect_tcp.complete" and phase == "dial":
                    # Stay on this peer for the lifetime of this logical client.
                    # In particular, do not fall back on TLS/certificate errors.
                    self._selected = address
                    phase = "connected"
                else:
                    phase = "opaque"

            switching = False
            try:
                return await self._request_at(request, address, trace)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # HTTPX trace names can change. Missing or unexpected evidence is
                # not proof that the request wasn't sent, even for a ConnectError.
                if index == 0 and phase == "failed" and self._selected is None:
                    switching = True
                    continue
                raise
            finally:
                if not switching and phase != "failed" and self._selected is None:
                    self._selected = address
        raise AssertionError("unreachable: both upstream candidates were exhausted")

    async def _request_at(self, request: httpx.Request, address: str, trace=None) -> httpx.Response:
        headers = httpx.Headers(request.headers)
        headers["Host"] = self.origin.netloc.decode("ascii")
        headers["Accept-Encoding"] = "identity"
        extensions = {**request.extensions, "sni_hostname": self.origin.host}
        if trace is not None:
            extensions["trace"] = trace
        pinned = httpx.Request(request.method, request.url.copy_with(host=address),
                               headers=headers, stream=request.stream, extensions=extensions)
        # Each physical dial consumes the existing admission/pacing budget.
        async with coordinator().upstream():
            response = await self.inner.handle_async_request(pinned)
            try:
                if self.alternate is not None and self._selected is None:
                    self._selected = address  # also sticky for a reused connection/unknown trace
                encoding = response.headers.get("content-encoding", "identity").strip().lower()
                if encoding not in ("", "identity"):
                    raise httpx.RequestError("compressed upstream response refused", request=request)
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > self.limit:
                    raise UpstreamResponseTooLarge("upstream response too large", request=request)
                body = bytearray()
                async for chunk in response.aiter_raw():
                    if len(body) + len(chunk) > self.limit:
                        raise UpstreamResponseTooLarge("upstream response too large", request=request)
                    body.extend(chunk)
                return httpx.Response(response.status_code, headers=response.headers,
                                      stream=httpx.ByteStream(bytes(body)), extensions=response.extensions)
            finally:
                await response.aclose()

    async def aclose(self):
        await self.inner.aclose()


def credentials_blocked(base: str) -> bool:
    return urlsplit(base).scheme == "http" and (
        not config.UPSTREAM_ALLOW_HTTP_CREDENTIALS or not config.UPSTREAM_ALLOWED_CIDRS)


async def upstream_client(base: str, *, timeout: httpx.Timeout, limit: int = 2 * 1024 * 1024,
                          credentials: bool = False, request_deadline: float | None = None) -> httpx.AsyncClient:
    # A server-selected per-request ceiling; no caller can disable the deadline.
    if request_deadline is not None and not 0 < request_deadline <= 20:
        raise ValueError("Invalid upstream request deadline")
    normalized = normalize_service_url(base)
    parsed = urlsplit(normalized)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if credentials and credentials_blocked(normalized):
        raise ValueError("明文 HTTP 凭据传输默认禁用；需明确开启 UPSTREAM_ALLOW_HTTP_CREDENTIALS 并配置 UPSTREAM_ALLOWED_CIDRS 受信网段")
    try:
        addresses = await asyncio.wait_for(asyncio.to_thread(_resolve_and_check, parsed.hostname or "", port), 5)
    except TimeoutError:
        raise ValueError("服务 DNS 解析超时") from None
    try:
        networks = [ipaddress.ip_network(item, strict=False) for item in config.UPSTREAM_ALLOWED_CIDRS]
    except ValueError:
        # A malformed deployment allow-list must fail closed at the connector
        # boundary, not escape as an internal 500 from an otherwise valid request.
        raise ValueError("UPSTREAM_ALLOWED_CIDRS 包含无效网段") from None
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
    primary = validated[0]
    alternate = next((item for item in validated if (":" in item) != (":" in primary)), None)
    transport = PinnedTransport(httpx.URL(normalized), primary, alternate=alternate, limit=limit,
                                **({"deadline": request_deadline} if request_deadline is not None else {}))
    return httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False, transport=transport)
