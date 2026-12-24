"""Optional native webMusic account. No MCP row, media URL or client-authored upstream path."""
from __future__ import annotations

import asyncio
import hmac
import re
import time
from typing import NamedTuple
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import auth, music_native_transport as transport
from .contracts import RequestBodyError, json_object
from .integrations import store
from .integrations.upstream import upstream_client
from .music_control import _sig
from .sampling import coordinator

router = APIRouter(prefix="/api/services/{service_id}/music-control/native")
PAGE = 40
MAX_ROWS = 10_000  # matches authority v2; never silently truncate or renumber a queue
MAX_BODY = 4 * 1024 * 1024 + 8192
TOKEN = re.compile(r"ypm_api_[A-Za-z0-9_-]{43}")
DEVICE = re.compile(r"[A-Za-z0-9_-]{1,128}")
TICKET = re.compile(r"([0-9]{1,12}):([0-9]{1,3}):([0-9a-f]{64})")
ID = re.compile(r"[0-9a-f]{32}")
TTL = 40

class State(Exception):
    """A finite, non-sensitive public result; never wrap upstream errors here."""


class QueueState(NamedTuple):
    device: str
    revision: int
    count: int
    current: int
    shuffle: bool
    page: int
    identities: list[list[str]]
    current_id: list[str]


def guard(request, sid, user, revision):
    if auth.session_user(request.cookies.get(auth.SESSION_COOKIE)) != user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    current = store.get_service(sid, user["id"])
    if (not current or current.get("adapter_id") != "webmusic" or current.get("credential_mode") != "per-user"
            or current.get("revision") != revision or not store.can_access(current, user)):
        return JSONResponse({"error": "service_changed"}, status_code=409)
    return None


def _text(value, fallback, maximum=120):
    if (not isinstance(value, str) or not value.strip() or not value.isprintable()
            or "\\" in value or re.search(r"(?:^/|(?:^|\s|[（(])(?:/[^\s]|~/|\.\.?/|[A-Za-z]:/))",value)
            or any(marker in value.lower() for marker in ("://", "data:", "blob:", "file:", "ypm_api_", "bearer "))):
        return fallback
    return value.strip()[:maximum]


def _json(response, *, write=False):
    status = response.status_code
    if status == 401: raise State("invalid_credentials")
    if status == 403: raise State("not_authorized")
    if status == 429: raise State("busy")
    if status in (404, 405): raise State("unsupported")
    try:
        raw = response.json()
    except (UnicodeError, ValueError, RecursionError):
        raw = None
    if status in (400, 409) and write and isinstance(raw, dict):
        code = raw.get("code")
        if code in ("revision_conflict", "account_changed", "no_active_device", "device_not_active", "authority_required"):
            raise State("target_changed")
        if code == "projection_pending": raise State("busy")
        if code == "intent_conflict": raise State("intent_conflict")
    if status != 200 or not isinstance(raw, dict):
        raise State("unknown" if write else "unavailable")
    return raw


async def _identity(client, base, headers):
    client.cookies.clear()
    raw = _json(await client.get(base + "/api/v1/me", headers=headers)).get("user")
    if not isinstance(raw, dict) or type(raw.get("id")) is not int or not 1 <= raw["id"] < 2**53:
        raise State("unsupported")
    if raw.get("isAdmin") is not False:  # never use an admin or unknown-role account token
        raise State("not_authorized")
    return raw["id"], _text(raw.get("name"), "账号 #" + str(raw["id"]), 64)


async def verify_native_token(base, token, check):
    if urlsplit(base).scheme != "https":
        return "http_credentials_blocked"
    try:
        async with asyncio.timeout(8), coordinator().adapters:
            async with await upstream_client(base, credentials=True, timeout=httpx.Timeout(4), limit=8192) as client:
                if check() is not None: return "unavailable"
                await _identity(client, base.rstrip("/"), {"Authorization": "Bearer " + token})
        return "verified" if check() is None else "unavailable"
    except State as exc:
        return {"not_authorized":"partial", "invalid_credentials":"invalid_credentials",
                "unsupported":"unsupported"}.get(str(exc),"unavailable")
    except (httpx.HTTPError, TimeoutError, ValueError):
        return "unavailable"


def _session(raw, page, *, allow_empty=False):
    s = raw.get("session")
    if not isinstance(s, dict): raise State("unsupported")
    if s.get("activeDeviceId") is None: raise State("no_player")
    if type(s.get("authorityVersion")) is not int or s["authorityVersion"] != 2: raise State("unsupported")
    d, rev, lease, snap = (s.get(k) for k in ("activeDeviceId", "revision", "leaseExpiresAt", "snapshot"))
    if (not isinstance(d, str) or not DEVICE.fullmatch(d) or type(rev) is not int or not 0 <= rev < 2**53
            or type(lease) is not int or not isinstance(snap, dict)): raise State("unavailable")
    if lease <= int(time.time() * 1000): raise State("no_player")
    tracks, index, shuffle = (snap.get(k) for k in ("tracks","index","shuffle"))
    if not isinstance(tracks, list) or type(index) is not int or type(shuffle) is not bool: raise State("unavailable")
    if len(tracks) > MAX_ROWS: raise State("too_large")
    if not tracks:
        if allow_empty and index == 0:
            return QueueState(d,rev,0,0,shuffle,0,[],[]), []
        raise State("empty")
    if not 0 <= index < len(tracks): raise State("unavailable")
    if page is None: page = index // PAGE
    begin = page * PAGE
    if begin < 0 or begin >= len(tracks): raise State("target_changed")
    def identity(item):
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str) or not 0 < len(item["id"]) <= 4096
                or not isinstance(item.get("source"), str) or not 0 < len(item["source"]) <= 120):
            raise State("unavailable")
        return [item["source"],item["id"]]  # only for target/receipt validation; never in the JSON view
    rows, ids = [], []
    for n, item in enumerate(tracks[begin:begin+PAGE], begin):
        ids.append(identity(item))
        rows.append({"index":n,"title":_text(item.get("name"),"未命名曲目")})
    return QueueState(d,rev,len(tracks),index,shuffle,page,ids,identity(tracks[index])), rows


def _ticket(scope, account, state, expiry):
    return f"{expiry}:{state.page}:" + _sig(scope,"native-queue-v1",[expiry,account,state])


def _view(scope, uid, name, state, rows, raw, library, plugin=False, control=False):
    session=raw["session"]
    current=session["snapshot"]["tracks"][state.current]
    playing=session.get("observedPlaying")
    return {"state":"ready","account":name,"accountId":uid,"count":state.count,
            "currentTitle":_text(current.get("name"),"未命名曲目"),
            "playing":playing if type(playing) is bool else None, "libraryGranted":library,
            **({"pluginGranted":True} if plugin else {}),
            **({"transport":transport.projection(raw, state)} if control else {}),
            "index":state.current,"shuffle":state.shuffle,"page":state.page,"rows":rows,
            "targetKey":_sig(scope,"native-queue-display-v1",[uid,state]),
            "ticket":_ticket(scope,uid,state,int(time.time())+TTL)}


def _parse_cmd(body):
    action = body.get("action")
    if not isinstance(action, str) or (action not in transport.PARAM and action not in transport.TRANSPORT):
        raise State("invalid_control")
    extra = transport.PARAM.get(action)
    required = {"action","intentId","ticket"} | ({extra} if extra else set())
    if (set(body) != required or not isinstance(body["intentId"], str)
            or not ID.fullmatch(body["intentId"]) or not isinstance(body["ticket"], str)):
        raise State("invalid_control")
    parsed = TICKET.fullmatch(body["ticket"])
    if not parsed or int(parsed[1]) <= time.time() or int(parsed[1]) > time.time()+TTL+2: raise State("target_changed")
    page = int(parsed[2])
    if page >= (MAX_ROWS + PAGE - 1)//PAGE: raise State("invalid_control")
    if extra is None: return page, int(parsed[1]), {}
    value = body[extra]
    if extra == "index" and (type(value) is not int or not page*PAGE <= value < (page+1)*PAGE):
        raise State("invalid_control")
    if extra == "enabled" and type(value) is not bool: raise State("invalid_control")
    if extra == "positionMs" and not transport.uint(value, transport.MAX_MS): raise State("invalid_control")
    if extra == "volumePercent" and not transport.uint(value, 100): raise State("invalid_control")
    return page, int(parsed[1]), {extra:value}


async def _run(sid, request, page, cmd=None):
    user = request.state.user
    current = store.get_service(sid, user["id"])
    if (not current or current.get("adapter_id") != "webmusic" or current.get("credential_mode") != "per-user"
            or not store.can_access(current,user)):
        return JSONResponse({"error":"service_not_found"},status_code=404)
    rev = current["revision"]
    check = lambda: guard(request,sid,user,rev)
    if request.headers.get("X-NAS-User-ID") != user["id"] or request.headers.get("X-NAS-Service-Revision") != str(rev):
        return JSONResponse({"error":"service_changed"},status_code=409)
    if denied := check(): return denied
    scope = (user["id"],sid,rev)
    base = current["base_url"].rstrip("/")
    sent = False
    account_view = {}
    try:
        if cmd is not None: page, expiry, payload = _parse_cmd(cmd)
        token, grants = store.load_music_access(sid,user["id"],expected_revision=rev)
        if not token: raise State("not_configured")
        if not isinstance(token,str) or not TOKEN.fullmatch(token): raise State("invalid_credentials")
        if urlsplit(base).scheme != "https": raise State("http_credentials_blocked")
        headers = {"Authorization":"Bearer "+token,"Accept":"application/json"}
        async with asyncio.timeout(12), coordinator().adapters:
            async with await upstream_client(base, credentials=True, timeout=httpx.Timeout(4), limit=MAX_BODY) as client:
                if denied := check(): return denied
                uid, name = await _identity(client,base,headers)
                library, plugin, control = ("library" in grants, "plugin" in grants, "transport" in grants)
                account_view = {"accountId":uid,"account":name,"libraryGranted":library,**({"pluginGranted":True} if plugin else {})}
                headers["X-YPM-Account"] = str(uid)  # native endpoint itself rejects changed identity
                if denied := check(): return denied
                client.cookies.clear()
                raw_session = _json(await client.get(base+"/api/v1/playback/session",headers=headers))
                state, rows = _session(raw_session,page)
                if denied := check(): return denied
                if cmd is None:
                    result = _view(scope,uid,name,state,rows,raw_session,library,plugin,control)
                else:
                    if expiry <= time.time() or not hmac.compare_digest(cmd["ticket"],_ticket(scope,uid,state,expiry)):
                        raise State("target_changed")
                    if cmd["action"] in transport.TRANSPORT:
                        if not control: raise State("not_granted")
                        if not transport.available(cmd["action"], payload, transport.projection(raw_session,state)):
                            raise State("invalid_control")
                    if "index" in payload and not payload["index"] < state.count: raise State("invalid_control")
                    if cmd["action"] == "setShuffle" and payload["enabled"] == state.shuffle: raise State("unchanged")
                    # Stable ID for this browser gesture, including on a repeated request.
                    # The preflight refuses a stale revision, even for a previous successful write.
                    body = {"expectedRevision":state.revision,"intentId":_sig(scope,"native-intent",[uid,cmd["intentId"]]),
                            "action":cmd["action"],"payload":payload}
                    async def no_alternate(event, info): pass
                    client.cookies.clear()
                    sent = True
                    response = await client.post(base+"/api/v1/playback/authority/intent",headers=headers,
                                                 json=body,extensions={"trace":no_alternate})
                    raw = _json(response,write=True)
                    try: after,new_rows = _session(raw,None)
                    except State: raise State("unknown") from None
                    if (after.device != state.device or after.revision != state.revision+1 or after.count != state.count
                            or ("index" in payload and (after.current != payload["index"]
                                or after.current_id != state.identities[payload["index"] % PAGE]))
                            or ("enabled" in payload and (after.shuffle != payload["enabled"]
                                or after.current_id != state.current_id))):
                        raise State("unknown")
                    if cmd["action"] in transport.TRANSPORT and not transport.confirms(cmd["action"],payload,state,after,raw_session,raw):
                        raise State("unknown")
                    result = {"state":"applied","queue":_view(scope,uid,name,after,new_rows,raw,library,plugin,control)}  # not proof of sound
    except State as exc:
        result = {"state":str(exc)}
        if cmd is None and str(exc) in ("no_player","empty","unsupported","too_large"):
            result.update(account_view)
    except (ValueError, TimeoutError, httpx.HTTPError, store.CredentialUnreadable, store.ServiceChanged, RecursionError):
        result = {"state":"unknown" if sent else "unavailable"}
    if denied := check(): return denied
    return JSONResponse(result,headers={"Cache-Control":"no-store"})


@router.get("/queue")
async def read_queue(service_id: str, request: Request):
    params = request.query_params.multi_items()
    if params and (len(params) != 1 or params[0][0] != "page" or not re.fullmatch(r"[0-9]{1,3}",params[0][1])
                   or int(params[0][1]) >= (MAX_ROWS+PAGE-1)//PAGE):
        return JSONResponse({"error":"invalid_page"},status_code=400)
    return await _run(service_id,request,int(params[0][1]) if params else None)


@router.post("/intent")
async def issue_intent(service_id: str, request: Request):
    if request.query_params or request.headers.get("content-type","").split(";")[0].strip().lower() != "application/json":
        return JSONResponse({"error":"expected_json"},status_code=415)
    try: body = await json_object(request,limit=1024,invalid_shape="invalid_control")
    except RequestBodyError as exc: return exc.response()
    return await _run(service_id,request,None,body)


# The registered playback client is not the physical audio output (speaker,
# Bluetooth sink, sound card). Expose only a verified, currently leased
# client from the same native account; never list the account's devices.
DEVICE_LIMIT = 256
DEVICE_BODY = 128 * 1024
DEVICE_DISPLAY_MS = 15_000


def _active_client(raw):
    session = raw.get("session")
    if not isinstance(session, dict) or type(session.get("authorityVersion")) is not int or session["authorityVersion"] not in (1, 2):
        raise State("unsupported")
    device, revision, lease = (session.get(k) for k in ("activeDeviceId","revision","leaseExpiresAt"))
    if device is None:
        raise State("no_player")
    if (not isinstance(device,str) or not DEVICE.fullmatch(device) or type(revision) is not int or not 0<=revision<2**53
            or type(lease) is not int or not 0<lease<2**53):
        raise State("unavailable")
    if lease <= int(time.time()*1000):
        raise State("no_player")
    return device,revision,lease


def _device_label(raw, device):
    devices=raw.get("devices")
    if not isinstance(devices,list) or len(devices)>DEVICE_LIMIT:
        raise State("unavailable")
    ids=set(); match=None
    for row in devices:
        if (not isinstance(row,dict) or not isinstance(row.get("id"),str) or not DEVICE.fullmatch(row["id"])
                or row["id"] in ids):
            raise State("unavailable")
        ids.add(row["id"])
        if row["id"]==device:
            name,platform=_text(row.get("name"),"",64),_text(row.get("platform"),"",32)
            if not name or not platform:
                raise State("unavailable")
            match={"name":name,"platform":platform}
    if match is None:
        raise State("target_changed")
    return match


@router.get("/device")
async def read_active_device(service_id: str, request: Request):
    """Independent, explicit read. Failure or latency does not block the queue."""
    user=request.state.user
    current=store.get_service(service_id,user["id"])
    if (not current or current.get("adapter_id")!="webmusic" or current.get("credential_mode")!="per-user"
            or not store.can_access(current,user)):
        return JSONResponse({"error":"service_not_found"},status_code=404)
    revision=current["revision"]
    check=lambda:guard(request,service_id,user,revision)
    if request.headers.get("X-NAS-User-ID")!=user["id"] or request.headers.get("X-NAS-Service-Revision")!=str(revision):
        return JSONResponse({"error":"service_changed"},status_code=409)
    if request.query_params:
        return JSONResponse({"error":"invalid_request"},status_code=400)
    if denied:=check():return denied
    try:
        token=store.load_music_native_token(service_id,user["id"],expected_revision=revision)
        if not token:raise State("not_configured")
        if not isinstance(token,str) or not TOKEN.fullmatch(token):raise State("invalid_credentials")
        base=current["base_url"].rstrip("/")
        if urlsplit(base).scheme!="https":raise State("http_credentials_blocked")
        headers={"Authorization":"Bearer "+token,"Accept":"application/json"}
        async with asyncio.timeout(12), coordinator().adapters:
            async with await upstream_client(base,credentials=True,timeout=httpx.Timeout(4),limit=MAX_BODY) as client:
                if denied:=check():return denied
                uid,name=await _identity(client,base,headers)
                if denied:=check():return denied
                headers["X-YPM-Account"]=str(uid)
                async def session():
                    client.cookies.clear()
                    return _active_client(_json(await client.get(base+"/api/v1/playback/session",headers=headers)))
                before=await session()
                if denied:=check():return denied
                client.cookies.clear()
                res=await client.get(base+"/api/v1/playback/devices",headers=headers)
                if denied:=check():return denied
                if len(res.content)>DEVICE_BODY:raise State("unavailable")
                label=_device_label(_json(res),before[0])
                after=await session()
                if denied:=check():return denied
                if before[:2]!=after[:2]:raise State("target_changed")
                remaining=min(before[2],after[2])-int(time.time()*1000)
                # Do not carry an observation across its originally witnessed
                # lease expiry, even if the renderer heartbeated in between.
                if remaining<=500:raise State("no_player")
                result={"state":"ready","account":name,"accountId":uid,"device":label,
                        "validForMs":min(DEVICE_DISPLAY_MS,remaining-500)}
    except State as exc:
        result={"state":str(exc)}
    except (TimeoutError,ValueError,httpx.HTTPError,store.CredentialUnreadable,store.ServiceChanged,RecursionError):
        result={"state":"unavailable"}
    if denied:=check():return denied
    return JSONResponse(result,headers={"Cache-Control":"no-store"})
