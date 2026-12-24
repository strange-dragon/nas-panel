"""Unmounted HTTP contract for a private, authenticated HAProxy bridge.

This factory is deliberately not imported/mounted by app.main; production
activation requires native HAProxy/Authelia validation and explicit deployment
policy. Never expose the internal authorize response to browser traffic.
"""
from __future__ import annotations

import hmac
import ipaddress
import json
from urllib.parse import parse_qs
from fastapi import APIRouter,Request
from fastapi.responses import JSONResponse,RedirectResponse,Response

from .. import auth
from . import browser_binding
from .bridge_gateway import AuthenticatedGateway,BridgeGateway
from .browser_session import BrowserSessionError

COOKIE="__Host-nasp_bridge"
_SECRET="x-nasp-gateway-secret"
_REMOTE="x-nasp-gateway-user"
_IDP="x-nasp-gateway-idp-cookie"
_ORIGIN="x-nasp-gateway-origin"
_INJECT="X-Nasp-Upstream-Cookie"
_NO_STORE={"Cache-Control":"no-store", "Pragma":"no-cache", "Referrer-Policy":"no-referrer",
           "X-Content-Type-Options":"nosniff"}


def _value(request: Request,name: str,max_length: int=4096) -> str:
    values=request.headers.getlist(name)
    if len(values)!=1 or not values[0] or len(values[0])>max_length or any(ord(c)<32 or ord(c)==127 for c in values[0]):
        raise BrowserSessionError("bridge_denied")
    return values[0]


def _ascii_value(request: Request,name: str,max_length: int=4096) -> str:
    value=_value(request,name,max_length)
    if not value.isascii():
        raise BrowserSessionError("bridge_denied")
    return value


def _revision(value: object,*,optional: bool=False) -> int|None:
    # Opaque 63-bit random binding revisions are decimal strings to avoid
    # JavaScript rounding values above Number.MAX_SAFE_INTEGER.
    if value is None and optional:
        return None
    if (not isinstance(value,str) or not 1<=len(value)<=19 or not value.isascii() or not value.isdigit()
            or not 0<int(value)<2**63):
        raise BrowserSessionError("bridge_denied")
    return int(value)


def _cookie(request: Request,name: str) -> str:
    found=[]
    for header in request.headers.getlist("cookie"):
        if len(header)>16384:
            raise BrowserSessionError("bridge_denied")
        for part in header.split(";"):
            k,sep,v=part.strip().partition("=")
            if sep and k==name:
                found.append(v)
    if len(found)!=1 or not found[0] or len(found[0])>256:
        raise BrowserSessionError("bridge_denied")
    return found[0]


async def _body(request: Request,limit: int=8192) -> bytes:
    body=bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>limit:
            raise BrowserSessionError("bridge_denied")
        body.extend(chunk)
    return bytes(body)


async def _json(request: Request,allowed: set[str]) -> dict:
    if request.headers.get("content-type","").split(";",1)[0]!="application/json":
        raise BrowserSessionError("bridge_denied")
    try:
        value=json.loads(await _body(request))
        if not isinstance(value,dict) or set(value)-allowed:
            raise ValueError
        return value
    except (ValueError,TypeError,UnicodeError,RecursionError):
        raise BrowserSessionError("bridge_denied") from None


def _account_hint(name: str, password: str) -> str | None:
    # A recognition hint, not an identifier. Never echo the complete login,
    # upstream subject, password, or any arbitrary Unicode control characters.
    if name == password or len(name) < 3 or not name[0].isalnum() or not name[-1].isalnum():
        return None
    hint = name[0] + "…" + name[-1]
    return None if hint in (name, password) else hint


def _error(exc: BrowserSessionError) -> JSONResponse:
    code=str(exc)
    allowed={"binding_required","binding_changed","binding_conflict","reauthentication_required","bridge_busy",
             "login_rejected","rate_limited","upstream_unavailable","invalid_cookie","session_unverified","upstream_auth_bypassed"}
    public=code if code in allowed else "bridge_denied"
    status=409 if public in {"binding_required","binding_changed","binding_conflict"} else 401 if public=="reauthentication_required" else 403
    if public in {"bridge_busy","rate_limited"}:
        status=429
    return JSONResponse({"error":public},status_code=status,headers=_NO_STORE)


def create_private_bridge_router(*,secret: str,trusted_networks: list[str],
                                 enabled_services: dict[str,int] | None,gateway: BridgeGateway|None=None) -> APIRouter:
    """Private test/deployment contract; fail closed unless explicitly constructed."""
    if not isinstance(secret,str) or len(secret)<32 or not secret.isascii() or any(ord(c)<33 for c in secret):
        raise ValueError("invalid gateway secret")
    networks=tuple(ipaddress.ip_network(value,strict=True) for value in trusted_networks)
    if not networks or any(net.prefixlen==0 for net in networks):
        raise ValueError("explicit gateway peer allowlist required")
    dynamic = gateway is not None and gateway.coordinator.lease is not None
    if dynamic and enabled_services is not None:
        raise ValueError("dynamic and static service grants cannot be combined")
    if not dynamic and (not isinstance(enabled_services,dict) or not 1<=len(enabled_services)<=128
            or any(not isinstance(key,str) or len(key)!=32 or any(c not in "0123456789abcdef" for c in key)
                   or type(rev) is not int or rev<=0 for key,rev in enabled_services.items())):
        raise ValueError("explicit reviewed service revisions required")
    enabled=dict(enabled_services or {})
    core=gateway if gateway is not None else BridgeGateway()
    router=APIRouter()

    def approved(service_id:str,revision:int):
        if dynamic:
            from . import store
            service=store.get_service(service_id)
            if service is None or service["sso_revision"] != revision:
                raise BrowserSessionError("bridge_denied")
            if core.coordinator.lease.inspect(service)[1] is None:
                raise BrowserSessionError("bridge_denied")
        elif enabled.get(service_id)!=revision:
            raise BrowserSessionError("bridge_denied")

    def approved_capability(token:str,*,launch:bool):
        scope=core.coordinator.state.scope_for(token,launch=launch)
        approved(scope.service_id,scope.service_revision)


    def trusted(request: Request) -> AuthenticatedGateway:
        try:
            peer=ipaddress.ip_address(request.client.host if request.client else "")
        except ValueError:
            raise BrowserSessionError("bridge_denied") from None
        # Must be the transport peer, not a forwarded IP. Deploy Uvicorn with
        # proxy header rewriting disabled for this listener/endpoint.
        if not any(peer in net for net in networks) or not hmac.compare_digest(_ascii_value(request,_SECRET),secret):
            raise BrowserSessionError("bridge_denied")
        return AuthenticatedGateway(_ascii_value(request,_IDP),_value(request,_REMOTE,160),_ascii_value(request,_ORIGIN,2048))

    def require_panel(request: Request,ctx: AuthenticatedGateway,*,mutating: bool=True) -> str:
        if not auth.origin_allowed(ctx.public_origin) or (mutating and
                not auth.origin_allowed(_ascii_value(request,"origin",2048))):
            raise BrowserSessionError("bridge_denied")
        token=_cookie(request,auth.SESSION_COOKIE)
        user=auth.session_user(token)
        if not user or _ascii_value(request,"x-nas-user-id",64)!=user.get("id"):
            raise BrowserSessionError("bridge_denied")
        return token

    def exact_app_origin(request: Request,ctx: AuthenticatedGateway):
        if _ascii_value(request,"origin",2048)!=ctx.public_origin:
            raise BrowserSessionError("bridge_denied")

    @router.get("/api/browser-bridge/status/{service_id}")
    async def status(service_id: str,request: Request):
        try:
            ctx=trusted(request); token=require_panel(request,ctx,mutating=False)
            principal=core._panel_principal(token,ctx)
            user,service=core.coordinator._current(auth._hash(token),principal,service_id)
            approved(service_id,service["sso_revision"])
            extra = {}
            # Normal launch/status observes revisions without decrypting a password.
            # The management view opts in after an explicit click, on the same
            # private gateway route with the same user, service and ACL checks.
            management = request.headers.getlist("x-nas-binding-view") == ["manage"]
            if management:
                try:
                    binding=browser_binding.read_binding(service_id,user,expected_service_revision=service["sso_revision"])
                    revision=binding.revision if binding else None
                    extra["account_hint"]=_account_hint(binding.username,binding.password) if binding else None
                except BrowserSessionError as exc:
                    if str(exc) != "binding_unavailable":
                        raise
                    # An unreadable credential must still be revocable by its owner.
                    revision=browser_binding.binding_revision(service_id,user,expected_service_revision=service["sso_revision"])
                    extra["account_hint"]=None
            else:
                revision=browser_binding.binding_revision(service_id,user,expected_service_revision=service["sso_revision"])
            core.coordinator.check_grant(service,service.get("_bridge_grant"),user)
            return JSONResponse({**extra,"supported":True,"bound":revision is not None,
                                 "binding_revision":str(revision) if revision is not None else None,
                                 "service_revision":service["sso_revision"],
                                 "shared_instance":service["adapter_id"]=="qbittorrent"},headers=_NO_STORE)
        except BrowserSessionError as exc:
            return _error(exc)

    @router.post("/api/browser-bridge/bind")
    async def bind(request: Request):
        try:
            ctx=trusted(request); token=require_panel(request,ctx)
            data=await _json(request,{"service_id","service_revision","binding_revision","username","password","shared_instance_confirmed"})
            if (not isinstance(data.get("service_id"),str) or type(data.get("service_revision")) is not int
                    or not isinstance(data.get("username"),str) or not isinstance(data.get("password"),str)
                    or type(data.get("shared_instance_confirmed",False)) is not bool):
                raise BrowserSessionError("bridge_denied")
            approved(data["service_id"],data["service_revision"])
            rev,cleaned=await core.verify_and_bind(token,ctx,data["service_id"],service_revision=data["service_revision"],
                              binding_revision=_revision(data.get("binding_revision"),optional=True),username=data["username"],password=data["password"],
                              shared_instance_confirmed=data.get("shared_instance_confirmed",False))
            return JSONResponse({"bound":True,"binding_revision":str(rev),"verification_logout_confirmed":cleaned},headers=_NO_STORE)
        except BrowserSessionError as exc:
            return _error(exc)

    @router.post("/api/browser-bridge/start")
    async def start(request: Request):
        try:
            ctx=trusted(request); token=require_panel(request,ctx)
            data=await _json(request,{"service_id","service_revision"})
            if not isinstance(data.get("service_id"),str) or type(data.get("service_revision")) is not int:
                raise BrowserSessionError("bridge_denied")
            approved(data["service_id"],data["service_revision"])
            ticket,origin=core.start_from_panel(token,data["service_id"],ctx,
                                               expected_service_revision=data["service_revision"])
            return JSONResponse({"ticket":ticket,"action":origin+"/.nas-panel-bridge/redeem"},headers=_NO_STORE)
        except BrowserSessionError as exc:
            return _error(exc)

    @router.post("/.nas-panel-bridge/redeem")
    async def redeem(request: Request):
        try:
            ctx=trusted(request)
            if not auth.origin_allowed(_ascii_value(request,"origin",2048)):
                raise BrowserSessionError("bridge_denied")
            if request.headers.get("content-type","").split(";",1)[0]!="application/x-www-form-urlencoded":
                raise BrowserSessionError("bridge_denied")
            try:
                form=parse_qs((await _body(request,1024)).decode("ascii"),strict_parsing=True,max_num_fields=1)
            except (ValueError,UnicodeError):
                raise BrowserSessionError("bridge_denied") from None
            if set(form)!={"ticket"} or len(form["ticket"])!=1:
                raise BrowserSessionError("bridge_denied")
            approved_capability(form["ticket"][0],launch=True)
            cookie=await core.redeem(form["ticket"][0],ctx)
            response=RedirectResponse("/",status_code=303,headers=_NO_STORE)
            response.set_cookie(COOKIE,cookie,max_age=43200,path="/",secure=True,httponly=True,samesite="lax")
            return response
        except BrowserSessionError as exc:
            return _error(exc)

    @router.get("/internal/browser-bridge/authorize")
    @router.head("/internal/browser-bridge/authorize")
    async def authorize(request: Request):
        try:
            ctx=trusted(request)
            cookie=_cookie(request,COOKIE)
            approved_capability(cookie,launch=False)
            upstream=core.authorize(cookie,ctx)
            # Internal auth-response header only. A reviewed proxy must use it
            # solely as the request's upstream Cookie and strip it on response.
            return Response(status_code=204,headers={**_NO_STORE,_INJECT:f"{upstream.cookie_name}={upstream.cookie_value}"})
        except BrowserSessionError as exc:
            return _error(exc)

    @router.post("/.nas-panel-bridge/logout")
    async def logout(request: Request):
        try:
            ctx=trusted(request);exact_app_origin(request,ctx)
            cookie=_cookie(request,COOKIE)
            approved_capability(cookie,launch=False)
            cleaned=await core.logout(cookie,ctx)
            response=JSONResponse({"ok":True,"upstream_logout_confirmed":cleaned},headers=_NO_STORE)
            response.delete_cookie(COOKIE,path="/",secure=True,httponly=True,samesite="lax")
            return response
        except BrowserSessionError as exc:
            # Only clear the cookie on an authenticated service-origin request,
            # never use a forged cross-origin logout as a side effect.
            return _error(exc)

    @router.post("/api/browser-bridge/unbind")
    async def unbind(request: Request):
        try:
            ctx=trusted(request);token=require_panel(request,ctx)
            data=await _json(request,{"service_id","service_revision","binding_revision"})
            if not isinstance(data.get("service_id"),str) or type(data.get("service_revision")) is not int:
                raise BrowserSessionError("bridge_denied")
            principal=core._panel_principal(token,ctx)
            user=auth.session_user(token)
            if not user or user["id"]!=principal.uid():
                raise BrowserSessionError("bridge_denied")
            browser_binding.revoke_binding(data["service_id"],user,
                expected_service_revision=data["service_revision"],expected_binding_revision=_revision(data.get("binding_revision")))
            core.coordinator.state.revoke(user_id=user["id"],service_id=data["service_id"])
            return JSONResponse({"bound":False},headers=_NO_STORE)
        except BrowserSessionError as exc:
            return _error(exc)
    return router
