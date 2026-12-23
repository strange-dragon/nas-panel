"""Server-only session adapters for existing WebUIs.

No public routes, credential storage, proxy configuration, or browser session
handoff are enabled by this module. Call only with an explicitly authorized,
per-user browser credential bound to the registered service and current revision.
The production transport is the existing pinned, bounded connector.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from http.cookies import SimpleCookie, CookieError
import re
import base64
from urllib.parse import urlsplit

import httpx

from .detector import normalize_service_url
from .upstream import upstream_client

_TIMEOUT = httpx.Timeout(8, connect=3)
# Human webMusic password verification on low-power hosts can take >12 s.
# DNS + admission + login + /me share 22 s, leaving 4 s for known-cookie
# cleanup and headroom under the broker's 30 s pending / proxy's 35 s limits.
_WEBMUSIC_AUTH_BUDGET = 22.0
_WEBMUSIC_CLEANUP_BUDGET = 4.0
_WEBMUSIC_AUTH_TIMEOUT = httpx.Timeout(8, connect=3, read=18)
_QBIT_COOKIE = re.compile(r"^(?:SID|QBT_SID_[0-9]{1,5})$")
_TOKEN = re.compile(r"^[A-Za-z0-9._~%+/=-]{16,512}$")
_VERSION = re.compile(r"^v?\d+\.\d+(?:\.\d+){0,2}(?:[-+][A-Za-z0-9_.-]+)?$")


class BrowserSessionError(Exception):
    """Fixed error categories only: never contain a cookie, credential or URL."""


@dataclass(frozen=True, slots=True)
class BrowserSession:
    adapter_id: str
    cookie_name: str
    cookie_value: str = field(repr=False)
    account_id: str = field(repr=False)
    # qBittorrent has no per-user identity/role introspection.
    account_scope: str


def _origin(base: str) -> str:
    parts = urlsplit(base)
    return f"{parts.scheme}://{parts.netloc}"


def _extract_cookie(response: httpx.Response, adapter: str) -> tuple[str, str]:
    found = []
    for raw in response.headers.get_list("set-cookie"):
        if len(raw) > 2048:
            raise BrowserSessionError("invalid_cookie")
        parsed = SimpleCookie()
        try:
            parsed.load(raw)
        except CookieError:
            raise BrowserSessionError("invalid_cookie") from None
        for key, cookie in parsed.items():
            relevant = key == "ypm_session" if adapter == "webmusic" else bool(_QBIT_COOKIE.fullmatch(key))
            if not relevant:
                continue
            # Never accept a broader Domain, unexpected path, deletion, or a
            # credential that can inject further Cookie or HTTP header values.
            max_age = cookie["max-age"]
            if (cookie["domain"] or cookie["path"] not in ("", "/")
                    or (max_age and (not max_age.isascii() or not max_age.isdigit()
                                     or len(max_age) > 12 or int(max_age) <= 0))
                    or not _TOKEN.fullmatch(cookie.value)):
                raise BrowserSessionError("invalid_cookie")
            found.append((key, cookie.value))
    if len(found) != 1:
        raise BrowserSessionError("invalid_cookie")
    return found[0]


def _validate_binding(adapter: str, base_url: str, username: str, password: str) -> str:
    if adapter not in {"webmusic", "qbittorrent"}:
        raise BrowserSessionError("unsupported_adapter")
    if (not isinstance(username, str) or not username.strip() or len(username) > 256
            or not isinstance(password, str) or not password or len(password) > 4096):
        raise BrowserSessionError("credentials_required")
    try:
        base = normalize_service_url(base_url).rstrip("/")
        # First supported bridge contracts are root-origin WebUIs only. Do
        # not guess subpath login locations or cookie routing semantics.
        if urlsplit(base).path not in ("", "/"):
            raise BrowserSessionError("unsupported_base_path")
        return base
    except ValueError:
        raise BrowserSessionError("invalid_target") from None


async def establish_browser_session(adapter: str, base_url: str, username: str,
                                    password: str, *, expected_qbit_version: str | None = None) -> BrowserSession:
    base = _validate_binding(adapter, base_url, username, password)
    try:
        if adapter == "webmusic":
            async with asyncio.timeout(_WEBMUSIC_AUTH_BUDGET):
                async with await upstream_client(base, timeout=_WEBMUSIC_AUTH_TIMEOUT, limit=128 * 1024,
                                                 credentials=True, request_deadline=20) as client:
                    return await _login(client, adapter, base, username, password)
        async with await upstream_client(base, timeout=_TIMEOUT, limit=128 * 1024,
                                         credentials=True) as client:
            return await _login(client, adapter, base, username, password, expected_qbit_version=expected_qbit_version)
    except BrowserSessionError:
        raise
    except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError):
        raise BrowserSessionError("upstream_unavailable") from None


def qbit_stable_version(version: object) -> tuple[int,int,int] | None:
    if not isinstance(version, str) or len(version) > 40:
        return None
    match = re.fullmatch(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})", version.strip())
    return tuple(map(int,match.groups())) if match else None


def qbit_native_basic_supported(version: object) -> bool:
    """Stable version evidence, not proof authentication is enabled."""
    parsed=qbit_stable_version(version)
    return parsed is not None and parsed >= (5,2,0)


async def establish_qbit_native_basic(base_url: str, username: str, password: str,
                                     *, verified_version: str) -> BrowserSession:
    """Native Basic Auth negotiation for an independently reviewed stable version.

    Only the first authenticated request contains Basic credentials. An issued
    native cookie is validated and used for subsequent requests; never authenticate
    every proxied request or rely on a network auth bypass. This is a local,
    unactivated adapter contract, not an installed proxy configuration.
    """
    if not qbit_native_basic_supported(verified_version):
        raise BrowserSessionError("unsupported_adapter")
    if ":" in username or any(ord(c) < 32 or ord(c) == 127 for c in username + password):
        raise BrowserSessionError("credentials_required")
    base = _validate_binding("qbittorrent", base_url, username, password)
    try:
        async with await upstream_client(base, timeout=_TIMEOUT, limit=128 * 1024, credentials=True) as client:
            headers = {"Referer": base + "/", "Origin": _origin(base)}
            path = base + "/api/v2/app/version"
            anonymous = await client.get(path, headers=headers)
            if anonymous.status_code not in (401, 403):
                if anonymous.status_code == 200:
                    try:
                        name, token = _extract_cookie(anonymous, "qbittorrent")
                    except BrowserSessionError:
                        pass
                    else:
                        await _retire_failed_login(client, base, "qbittorrent", name, token)
                    raise BrowserSessionError("upstream_auth_bypassed")
                raise BrowserSessionError("session_unverified")
            client.cookies.clear()
            basic = "Basic " + base64.b64encode((username + ":" + password).encode("utf-8")).decode("ascii")
            login = await client.get(path, headers={**headers,"Authorization":basic})
            if login.status_code in (401,403):
                raise BrowserSessionError("login_rejected")
            if login.status_code != 200:
                raise BrowserSessionError("session_unverified")
            name, token = _extract_cookie(login, "qbittorrent")
            verified = False
            try:
                if not qbit_native_basic_supported(login.text):
                    raise BrowserSessionError("session_unverified")
                # Do not silently accept an upstream upgrade, downgrade or
                # another instance's response without re-reviewing capability.
                if login.text.strip().lstrip("v") != verified_version.strip().lstrip("v"):
                    raise BrowserSessionError("session_unverified")
                client.cookies.clear()
                check = await client.get(path,headers={**headers,"Cookie":f"{name}={token}"})
                if check.status_code != 200 or check.text.strip() != login.text.strip():
                    raise BrowserSessionError("session_unverified")
                verified = True
                return BrowserSession("qbittorrent",name,token,"","shared-instance")
            finally:
                if not verified:
                    await _retire_failed_login(client,base,"qbittorrent",name,token)
    except BrowserSessionError:
        raise
    except (httpx.HTTPError,ValueError,TypeError,KeyError):
        raise BrowserSessionError("upstream_unavailable") from None


async def _login(client: httpx.AsyncClient, adapter: str, base: str, username: str,
                 password: str, *, expected_qbit_version: str | None = None) -> BrowserSession:
    # All paths are literal adapter contracts; no arbitrary login URL, form
    # template, credential destination or redirect controlled by a caller.
    if adapter == "webmusic":
        login = await client.post(base + "/api/login", json={"name": username, "password": password})
        if login.status_code == 429:
            raise BrowserSessionError("rate_limited")
        if login.status_code != 200:
            raise BrowserSessionError("login_rejected")
        cookie_name, cookie_value = _extract_cookie(login, adapter)
        verified = False
        try:
            # Drop other cookies automatically collected by HTTPX; only the single
            # validated session cookie is allowed to be used by this adapter.
            client.cookies.clear()
            check = await client.get(base + "/api/me", headers={"Cookie": f"{cookie_name}={cookie_value}"})
            if check.status_code != 200:
                raise BrowserSessionError("session_unverified")
            check_payload, login_payload = check.json(), login.json()
            if not isinstance(check_payload, dict) or not isinstance(login_payload, dict):
                raise BrowserSessionError("session_unverified")
            user = check_payload.get("user")
            login_user = login_payload.get("user")
            if (not isinstance(user, dict) or not isinstance(login_user, dict)
                    or user.get("name") != username.strip() or login_user.get("name") != user.get("name")
                    or type(user.get("id")) is not int or user["id"] <= 0
                    or type(login_user.get("id")) is not int or user["id"] != login_user["id"]):
                raise BrowserSessionError("session_unverified")
            verified = True
            return BrowserSession(adapter, cookie_name, cookie_value, str(user["id"]), "per-user")
        finally:
            if not verified:
                # Even when login was cancelled during /me, we know exactly
                # which newly issued cookie (and only that cookie) to retire.
                try:
                    async with asyncio.timeout(_WEBMUSIC_CLEANUP_BUDGET):
                        await _retire_failed_login(client, base, adapter, cookie_name, cookie_value)
                except TimeoutError:
                    pass

    headers = {"Referer": base + "/", "Origin": _origin(base)}
    # Native qBittorrent can bypass auth for a local or allowlisted subnet.
    # In that mode a login may succeed without checking the supplied password.
    # Refuse browser credential binding before sending any password.
    anonymous = await client.get(base + "/api/v2/app/version", headers=headers)
    if anonymous.status_code not in (401, 403):
        if anonymous.status_code == 200:
            # Auth bypass can create its own session on the anonymous GET.
            # Retire only a single validated cookie, if provided.
            try:
                bypass_name, bypass_value = _extract_cookie(anonymous, adapter)
            except BrowserSessionError:
                pass
            else:
                await _retire_failed_login(client, base, adapter, bypass_name, bypass_value)
            raise BrowserSessionError("upstream_auth_bypassed")
        raise BrowserSessionError("session_unverified")
    client.cookies.clear()
    login = await client.post(base + "/api/v2/auth/login",
                              data={"username": username, "password": password}, headers=headers)
    if login.status_code == 403:
        raise BrowserSessionError("rate_limited")
    if not (login.status_code == 204 or (login.status_code == 200 and login.text.strip().lower() == "ok.")):
        raise BrowserSessionError("login_rejected")
    cookie_name, cookie_value = _extract_cookie(login, adapter)
    verified = False
    try:
        client.cookies.clear()
        check = await client.get(base + "/api/v2/app/version",
                                 headers={**headers, "Cookie": f"{cookie_name}={cookie_value}"})
        if (check.status_code != 200 or not _VERSION.fullmatch(check.text.strip())
                or (expected_qbit_version is not None and
                    (qbit_stable_version(check.text) != qbit_stable_version(expected_qbit_version)
                     or qbit_native_basic_supported(check.text)))):
            raise BrowserSessionError("session_unverified")
        # Valid WebUI credential/session, not proof of distinct user libraries.
        verified = True
        return BrowserSession(adapter, cookie_name, cookie_value, "", "shared-instance")
    finally:
        if not verified:
            await _retire_failed_login(client, base, adapter, cookie_name, cookie_value)


async def _retire_failed_login(client: httpx.AsyncClient, base: str, adapter: str,
                               cookie_name: str, cookie_value: str) -> None:
    """Retire a newly issued, validated cookie that failed identity verification.

    The original client remains pinned to this target. Never follow redirects,
    use another account, trust extra cookies, or mask the verification failure.
    """
    path = "/api/logout" if adapter == "webmusic" else "/api/v2/auth/logout"
    client.cookies.clear()
    try:
        await client.post(base + path, headers={"Cookie": f"{cookie_name}={cookie_value}",
                          "Referer": base + "/", "Origin": _origin(base)})
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        pass



async def retire_login_session(base_url: str, session: BrowserSession) -> bool:
    """Bound webMusic cleanup during bind/redeem, not logout or maintenance."""
    if session.adapter_id == "webmusic":
        try:
            async with asyncio.timeout(_WEBMUSIC_CLEANUP_BUDGET):
                return await revoke_browser_session(base_url, session)
        except TimeoutError:
            return False
    return await revoke_browser_session(base_url, session)


async def revoke_browser_session(base_url: str, session: BrowserSession) -> bool:
    """Best-effort native logout on the original verified fixed target only."""
    try:
        base = normalize_service_url(base_url).rstrip("/")
        if urlsplit(base).path not in ("", "/"):
            return False
        if session.adapter_id == "webmusic":
            if session.cookie_name != "ypm_session":
                return False
            path="/api/logout"
        elif session.adapter_id == "qbittorrent":
            if not _QBIT_COOKIE.fullmatch(session.cookie_name):
                return False
            path="/api/v2/auth/logout"
        else:
            return False
        if not _TOKEN.fullmatch(session.cookie_value):
            return False
        async with await upstream_client(base,timeout=_TIMEOUT,limit=128*1024,credentials=True) as client:
            headers={"Cookie":f"{session.cookie_name}={session.cookie_value}","Referer":base+"/","Origin":_origin(base)}
            response=await client.post(base+path,headers=headers)
            if response.status_code not in (200,204):
                return False
            if session.adapter_id=="qbittorrent":
                # An accepted logout message may not prove the original SID is
                # invalid. Check the exact previous cookie (not the jar's
                # deletion/new cookies); never send a password or Basic again.
                client.cookies.clear()
                denied=await client.get(base+"/api/v2/app/version",headers=headers)
                return denied.status_code in (401,403)
            return True
    except (httpx.HTTPError,ValueError,TypeError,KeyError):
        return False
