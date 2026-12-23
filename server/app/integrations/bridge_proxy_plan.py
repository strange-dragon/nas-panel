"""Review-only HAProxy bridge configuration draft; never applied or advertised.

A native HAProxy 3.2 + approved auth-request Lua integration must validate
the full resulting configuration, including rule order and deployed Authelia
ACL, before a bridge is enabled. No secret values or host edits here.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit
from .browser_session import BrowserSessionError

_NAMES=re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,48}$")
_DNS=re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")
_COOKIE=re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _host(origin: str) -> tuple[str,str]:
    try:
        u=urlsplit(origin)
        if (u.scheme!="https" or not u.hostname or not _DNS.fullmatch(u.hostname) or "." not in u.hostname
                or u.username is not None or u.password is not None or u.path not in ("","/")
                or u.query or u.fragment or u.port not in (None,443)
                or any(not label or label.startswith("-") or label.endswith("-") for label in u.hostname.split("."))):
            raise ValueError
        return u.hostname,"https://"+u.hostname
    except (AttributeError,TypeError,ValueError):
        raise BrowserSessionError("unsupported_gateway_origin") from None


_FIELDS=("X-Nasp-Gateway-Secret","X-Nasp-Gateway-User","X-Nasp-Gateway-Idp-Cookie",
         "X-Nasp-Gateway-Origin","X-Nasp-Upstream-Cookie","Remote-User","Remote-Groups","Remote-Name","Remote-Email")


def _identity_rules(protected: str, authelia_backend: str, idp_cookie_name: str) -> list[str]:
    return [
      *[f"http-request del-header {h} if {protected}" for h in _FIELDS],
      f"http-request set-header X-Forwarded-For %[src] if {protected}",
      f"http-request set-header X-Forwarded-Proto https if {protected}",
      f"http-request set-header X-Forwarded-Host %[req.hdr(Host)] if {protected}",
      f"http-request set-header X-Forwarded-Method %[method] if {protected}",
      f"http-request set-header X-Forwarded-URI %[pathq] if {protected}",
      f"http-request lua.auth-intercept {authelia_backend} /api/authz/forward-auth HEAD cookie,x-forwarded-for,x-forwarded-proto,x-forwarded-host,x-forwarded-method,x-forwarded-uri remote-user - if {protected}",
    ]


def _identity_result(protected: str, cookie: str) -> list[str]:
    return [
      f"http-request deny if {protected} !{{ var(txn.auth_response_successful) -m bool }}",
      f"http-request deny if {protected} !{{ req.hdr_cnt(Remote-User) eq 1 }}",
      f"http-request deny if {protected} !{{ req.cook_cnt({cookie}) eq 1 }}",
      f"http-request set-header X-Nasp-Gateway-User %[req.hdr(Remote-User)] if {protected}",
      f"http-request set-header X-Nasp-Gateway-Idp-Cookie %[req.cook({cookie})] if {protected}",
      f"http-request set-header X-Nasp-Gateway-Secret %[env(NASP_BRIDGE_GATEWAY_SECRET)] if {protected}",
    ]


def build_panel_gateway(panel_origin: str, *, authelia_backend: str, broker_backend: str,
                        idp_cookie_name: str="nas_panel_identity") -> list[str]:
    panel,panel_url=_host(panel_origin)
    if (not all(isinstance(n,str) and _NAMES.fullmatch(n) for n in (authelia_backend,broker_backend))
            or authelia_backend==broker_backend or not isinstance(idp_cookie_name,str)
            or not _COOKIE.fullmatch(idp_cookie_name)):
        raise BrowserSessionError("invalid_gateway_plan")
    p="nasp_gateway_panel"; ctrl="nasp_gateway_control"; status="nasp_gateway_status"; protected="nasp_gateway_protected"
    return [
      f"acl {p} hdr(host) -i {panel} {panel}:443",
      f"acl {ctrl} path -i /api/browser-bridge/bind /api/browser-bridge/start /api/browser-bridge/unbind",
      f"acl {status} path_beg /api/browser-bridge/status/",
      f"acl {protected} var(txn.nasp_gateway_protected) -m bool",
      "http-request deny if { path_beg /internal/browser-bridge/ }",
      f"http-request set-var(txn.nasp_gateway_protected) bool(true) if {p} {ctrl}",
      f"http-request set-var(txn.nasp_gateway_protected) bool(true) if {p} {status}",
      f"http-request deny if {p} {ctrl} !{{ method POST }}",
      f"http-request deny if {p} {status} !{{ method GET }}",
      *_identity_rules(protected,authelia_backend,idp_cookie_name),
      *_identity_result(protected,idp_cookie_name),
      f"http-request set-header X-Nasp-Gateway-Origin {panel_url} if {protected}",
      f"use_backend {broker_backend} if {p} {ctrl}",
      f"use_backend {broker_backend} if {p} {status}",
    ]


def build_preview(service: dict,panel_origin: str,*,authelia_backend: str,broker_backend: str,
                  app_backend: str,idp_cookie_name: str="nas_panel_identity") -> dict:
    # Dedicated sibling domains; no shared app origin or wildcards.
    panel,panel_url=_host(panel_origin)
    host,app_url=_host(service.get("public_url"))
    service_id=service.get("id")
    if not isinstance(service_id,str) or len(service_id)!=32 or any(c not in "0123456789abcdef" for c in service_id):
        raise BrowserSessionError("invalid_gateway_plan")
    launch_url=panel_url+"/bridge-launch/"+service_id
    # The shared Authelia cookie is only supported for explicit sibling
    # hosts. Never infer or expand a cookie domain across unrelated domains.
    if (panel==host or panel.split(".",1)[1]!=host.split(".",1)[1]
            or "." not in panel.split(".",1)[1] or service.get("adapter_id") not in {"webmusic","qbittorrent"}):
        raise BrowserSessionError("unsupported_gateway_origin")
    if (not all(isinstance(n,str) and _NAMES.fullmatch(n) for n in (authelia_backend,broker_backend,app_backend))
            or len({authelia_backend,broker_backend,app_backend})!=3
            or not isinstance(idp_cookie_name,str) or not _COOKIE.fullmatch(idp_cookie_name)):
        raise BrowserSessionError("invalid_gateway_plan")
    # Use a scoped name derived from the validated host for each service to
    # avoid accidental ACL collisions; actual integrator must dedup common
    # Panel gateway rules if more than one service is planned.
    import hashlib
    name="nasp_"+hashlib.sha256(host.encode()).hexdigest()[:10]
    a=f"{name}_app"
    bridge=f"{name}_bridge"; logout=f"{name}_logout"; native_login=f"{name}_login"
    protected=f"{name}_protected"; normal=f"{name}_normal"
    native=(" /api/logout /api/v1/logout" if service["adapter_id"]=="webmusic" else " /api/v2/auth/logout")
    login=(" /api/login /api/v1/login" if service["adapter_id"]=="webmusic" else " /api/v2/auth/login")
    lines=[
      f"acl {a} hdr(host) -i {host} {host}:443",
      f"acl {bridge} path -i /.nas-panel-bridge/redeem /.nas-panel-bridge/logout",
      f"acl {logout} path -i{native}",
      f"acl {native_login} path -i{login}",
      # HAProxy ACL declarations with the same name OR their predicates.
      f"acl {protected} var(txn.{name}_protected) -m bool",
      f"acl {normal} var(txn.{name}_normal) -m bool",
      f"http-request set-var(txn.{name}_protected) bool(true) if {a}",
      f"http-request deny if {a} {native_login}",
      f"http-request deny if {a} {logout} !{{ method POST }}",
      f"http-request deny if {a} {bridge} !{{ method POST }}",
      f"http-request set-var(txn.{name}_normal) bool(true) if {a} !{bridge} !{logout}",
      # Browser SSO injects native application cookies. Enforce a separate
      # same-origin boundary rather than relying on a sibling's cookie policy.
      f"http-request deny if {normal} !{{ method GET HEAD }} !{{ req.hdr_cnt(Origin) eq 1 }}",
      f"http-request deny if {normal} !{{ method GET HEAD }} !{{ req.hdr(Origin) -i {app_url} }}",
      # Only root document navigation may originate outside the app;
      # all other paths (including encoded API paths) need same-origin browser evidence.
      f"http-request deny if {normal} !{{ path -m str / }} !{{ req.hdr(Sec-Fetch-Site) -i same-origin }} !{{ req.hdr(Origin) -i {app_url} }}",
      # Initial supported browser UI contracts use HTTP requests. Do not
      # open upgraded or SSE tunnels whose revoke semantics are unverified.
      f"http-request deny if {normal} {{ req.hdr(Upgrade) -m found }}",
      f"http-request deny if {normal} {{ req.hdr(Accept) -m sub -i text/event-stream }}",
    ]
    lines += _identity_rules(protected,authelia_backend,idp_cookie_name)
    lines += [
      # Top-level entry can return to the existing Panel OIDC flow; no
      # credential, ticket or arbitrary user URL in this redirect.
      f"http-request redirect location {launch_url} code 303 if {normal} {{ method GET }} {{ path -m str / }} !{{ var(txn.auth_response_successful) -m bool }}",
      *_identity_result(protected,idp_cookie_name),
      f"http-request set-var(txn.{name}_idp_refresh) var(req.auth_response_header.set_cookie) if {protected} {{ var(req.auth_response_header.set_cookie) -m found }}",
      f"http-request set-header X-Nasp-Gateway-Origin {app_url} if {a}",
      # The second auth-intercept does not forward a request body. Only the
      # read-only internal authorize endpoint is called here.
      f"http-request lua.auth-intercept {broker_backend} /internal/browser-bridge/authorize HEAD cookie,x-nasp-gateway-secret,x-nasp-gateway-user,x-nasp-gateway-idp-cookie,x-nasp-gateway-origin x-nasp-upstream-cookie - if {normal}",
      f"http-request redirect location {launch_url} code 303 if {normal} {{ method GET }} {{ path -m str / }} !{{ var(txn.auth_response_successful) -m bool }}",
      f"http-request deny if {normal} !{{ var(txn.auth_response_successful) -m bool }}",
      f"http-request deny if {normal} !{{ req.hdr_cnt(X-Nasp-Upstream-Cookie) eq 1 }}",
      f"http-request set-header Cookie %[req.hdr(X-Nasp-Upstream-Cookie)] if {normal}",
      f"http-request del-header Authorization if {normal}",
    ]
    lines += [f"http-request del-header {h} if {normal}" for h in _FIELDS]
    if service["adapter_id"]=="qbittorrent":
        # qBittorrent checks an explicit Host port against its *internal*
        # listener port. Normalize the reviewed default HTTPS authority only
        # after both identity stages accepted. Keep browser Origin/Referer
        # unchanged, so native Host validation and CSRF still protect requests.
        lines += [f"http-request set-header Host {host} if {normal}",
                  f"http-request set-header X-Forwarded-Host {host} if {normal}"]
    lines += [
      f"http-request set-path /.nas-panel-bridge/logout if {a} {logout}",
      f"use_backend {broker_backend} if {a} {bridge}",
      # Evaluate native logout path after set-path: bridge ACL now matches.
      f"use_backend {app_backend} if {a}",
    ]
    # Keep these separate so an integrator cannot accidentally strip the
    # browser bridge Cookie from the broker's redeem response.
    response_rules=[
      "http-response del-header Set-Cookie",
      "http-response del-header X-Nasp-Upstream-Cookie",
      f"http-response add-header Set-Cookie %[var(txn.{name}_idp_refresh)] if {{ var(txn.{name}_idp_refresh) -m found }}",
    ]
    common=build_panel_gateway(panel_url,authelia_backend=authelia_backend,broker_backend=broker_backend,idp_cookie_name=idp_cookie_name)
    return {"implemented":False,"requires_native_validation":True,"app_origin":app_url,
            "panel_gateway_rules":common,"app_frontend_rules":lines,
            "frontend_rules":common+lines,"business_backend_response_rules":response_rules,"constraints":[
                "Not an installable config; order with existing protected routes/default-deny must be checked.",
                "Use exact peer allowlist, private backend and secret injection; never expose authorize header.",
                "Frontend route controllers preserve POST bodies, not Lua subrequests; response rules belong to business backend.",
                "Validate native cookie refresh, logout, direct path, canonicalization, WebSocket and media transfer."
            ]}
