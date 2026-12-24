"""Optional same-account resume on an explicitly chosen, idle Jellyfin 12 device.

No shared/admin credential, generic command, raw session ID from the browser, or retry.
Version floor: GHSA-4vx8-xhc9-qg6x. Vulnerable 12.0-rc5 and stable 12.0 both
report 12.0.0 via ApplicationVersion.ToString(3); keep all 12.0 builds out.
Treat canonical numeric patches in the reviewed 12.1–12.4 lines as candidates,
not authorization: require the personal identity, resume and device contracts
on both reads and pin the reported build in the one-use choice.
"""
import asyncio
from collections import Counter, OrderedDict
from dataclasses import dataclass
from hashlib import sha256
import re
import secrets
import time
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import auth
from .contracts import RequestBodyError, json_object
from .integrations import store
from .integrations.jellyfin_auth import media_headers
from .integrations.upstream import upstream_client
from .sampling import coordinator

router = APIRouter(prefix="/api/services/{service_id}/jellyfin-resume")
CAPACITY, TTL = 1024, 45
# Jellyfin v12.4 SessionController.GetSessions/Play and the 12.0 security
# advisory GHSA-4vx8-xhc9-qg6x. Do not infer compatibility of later lines.
_VERSION = re.compile(r"12\.[1-4]\.(0|[1-9][0-9]{0,4})")
_GUID = re.compile(r"(?:[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})")
_TICKET = re.compile(r"[A-Za-z0-9_-]{32}")
_LABEL = re.compile(r"[\w ()·（）+.:：-]{1,64}")
_LIMIT = 512 * 1024


@dataclass(frozen=True)
class Choice:
    scope: tuple
    server: str
    version: str
    account: str
    item: str
    ticks: int
    runtime: int
    session: str
    device: str
    label: str


# Worker-local and non-persistent by design. Restart or worker mismatch fails closed.
_tickets: OrderedDict[str, tuple[float, Choice]] = OrderedDict()


class State(Exception):
    pass


class Denied(Exception):
    def __init__(self, status):
        self.status = status


def guid(value):
    if isinstance(value, str) and _GUID.fullmatch(value):
        parsed = UUID(value)
        return parsed.hex if parsed.int else None
    return None


def issue(choice):
    now = time.monotonic()
    while _tickets and (len(_tickets) >= CAPACITY or next(iter(_tickets.values()))[0] <= now):
        _tickets.popitem(last=False)
    ref = secrets.token_urlsafe(24)
    _tickets[ref] = (now + TTL, choice)
    return ref


def consume(ref, scope):
    record = _tickets.get(ref)
    if not record or record[1].scope != scope:
        raise State("changed")
    del _tickets[ref]  # Atomic before any await, including all ambiguous outcomes.
    if record[0] <= time.monotonic():
        raise State("changed")
    return record


async def read(client, path, check, headers=None, params=None):
    check()
    response = await client.get(path, headers=headers, params=params)
    check()
    if response.status_code in {400, 401, 403}:
        raise State("not_authorized")
    if response.status_code != 200:
        raise State("unavailable")
    return response.json()


async def identity(client, base, token, check):
    info = await read(client, base + "/System/Info/Public", check)
    if (not isinstance(info, dict) or info.get("ProductName") not in ("Jellyfin", "Jellyfin Server")
            or not isinstance(version := info.get("Version"), str)
            or not (match := _VERSION.fullmatch(version)) or int(match[1]) > 65534
            or not (server := guid(info.get("Id")))):
        raise State("unsupported")
    headers = media_headers(token)
    me = await read(client, base + "/Users/Me", check, headers)
    if not isinstance(me, dict) or guid(me.get("ServerId")) != server or not (owner := guid(me.get("Id"))):
        raise State("not_authorized")
    policy = me.get("Policy")
    if (not isinstance(policy, dict) or policy.get("IsAdministrator") is not False
            or policy.get("IsDisabled") is not False or policy.get("EnableMediaPlayback") is not True):
        raise State("not_authorized")
    return server, version, owner, headers


async def verify_grant(service, token, check):
    base = service["base_url"].rstrip("/")
    if service["credential_mode"] != "per-user":
        return "unsupported"
    if urlsplit(base).scheme != "https":
        return "http_credentials_blocked"
    try:
        async with asyncio.timeout(9), coordinator().adapters:
            async with await upstream_client(base, credentials=True, timeout=httpx.Timeout(3), limit=_LIMIT) as client:
                await identity(client, base, token, check)
                return "verified"
    except Denied:
        return "unavailable"
    except State as e:
        return {"not_authorized":"invalid_credentials","unsupported":"unsupported"}.get(str(e), "unavailable")
    except (ValueError, httpx.HTTPError, TimeoutError, RecursionError):
        return "unavailable"


def position(doc, iid):
    if not isinstance(doc, dict) or not isinstance(doc.get("Items"), list) or len(doc["Items"]) > 32:
        raise State("unavailable")
    rows = [r for r in doc["Items"] if isinstance(r, dict) and guid(r.get("Id")) == iid]
    if len(rows) != 1:
        raise State("changed")
    row = rows[0]
    data = row.get("UserData")
    if row.get("Type") not in ("Movie", "Episode") or not isinstance(data, dict) or data.get("Played") is not False:
        raise State("changed")
    ticks, length = data.get("PlaybackPositionTicks"), row.get("RunTimeTicks")
    if type(ticks) is not int or type(length) is not int or not 0 < ticks < length <= 2**63-1:
        raise State("changed")
    return ticks, length


def devices(doc, scope, server, version, owner, iid, pos, token):
    if not isinstance(doc, list) or len(doc) > 128:
        raise State("unavailable")
    candidates = []
    for row in doc:
        if (not isinstance(row, dict) or guid(row.get("ServerId")) != server or guid(row.get("UserId")) != owner
                or row.get("AdditionalUsers") != [] or row.get("IsActive") is not True
                or row.get("SupportsRemoteControl") is not True or row.get("SupportsMediaControl") is not True
                or row.get("NowPlayingItem") is not None or not isinstance(row.get("PlayableMediaTypes"), list)
                or "Video" not in row["PlayableMediaTypes"]):
            continue
        session, device, label = guid(row.get("Id")), row.get("DeviceId"), row.get("DeviceName")
        if (not session or not isinstance(device, str) or not 0 < len(device) <= 256 or not device.isprintable()
                or not isinstance(label, str) or not _LABEL.fullmatch(label) or not label.strip()
                or token in label or label == device):
            continue
        candidates.append(Choice(scope, server, version, owner, iid, *pos, session, device, label.strip()))
    ids, labels = Counter(c.session for c in candidates), Counter(c.label.casefold() for c in candidates)
    # Identically named devices cannot be distinguished by the person clicking.
    return [c for c in candidates if ids[c.session] == labels[c.label.casefold()] == 1][:12]


async def run(request, sid, *, item=None, server=None, ref=None):
    user = request.state.user
    initial = store.get_service(sid, user["id"])
    if (not initial or initial.get("adapter_id") != "jellyfin" or initial.get("credential_mode") != "per-user"
            or not store.can_access(initial, user)):
        return JSONResponse({"error":"service_not_found"}, status_code=404)
    rev = initial["revision"]
    if request.headers.get("X-NAS-User-ID") != user["id"] or request.headers.get("X-NAS-Service-Revision") != str(rev):
        return JSONResponse({"error":"service_changed"}, status_code=409)
    cookie = request.cookies.get(auth.SESSION_COOKIE)
    scope = (user["id"], sid, rev, sha256((cookie or "").encode()).hexdigest())

    def check():
        if auth.session_user(cookie) != user:
            raise Denied(401)
        latest = store.get_service(sid, user["id"])
        if not latest or latest["revision"] != rev or not store.can_access(latest, user):
            raise Denied(409)

    sending = False
    try:
        check()
        expected = None
        if ref is not None:
            expires, expected = consume(ref, scope)
            server, item = expected.server, expected.item
        token = store.load_jellyfin_resume_token(sid, user["id"], expected_revision=rev)
        if not token:
            raise State("not_configured")
        base = initial["base_url"].rstrip("/")
        if urlsplit(base).scheme != "https":
            raise State("http_credentials_blocked")
        async with asyncio.timeout(12), coordinator().adapters:
            async with await upstream_client(base, credentials=True, timeout=httpx.Timeout(4, connect=2), limit=_LIMIT) as client:
                remote, version, owner, headers = await identity(client, base, token, check)
                if remote != server or (expected and (owner != expected.account or version != expected.version)):
                    raise State("changed")
                rows = await read(client, base+"/UserItems/Resume", check, headers,
                                  {"userId":owner, "limit":32,"includeItemTypes":"Movie,Episode","mediaTypes":"Video",
                                   "enableImages":"false","enableUserData":"true","enableTotalRecordCount":"false"})
                pos = position(rows, item)
                sessions = await read(client, base+"/Sessions", check, headers, {"controllableByUserId":owner,"activeWithinSeconds":180})
                available = devices(sessions, scope, remote, version, owner, item, pos, token)
                check()
                if expected is None:
                    return {"state":"ready","devices":[{"name":c.label,"ticket":issue(c)} for c in available]} if available else {"state":"no_device"}
                if expected not in available or expires <= time.monotonic():
                    raise State("changed")
                # A trace disables alternate dial for a write and rechecks the local
                # guard after waiting for transport admission, before sending headers.
                async def trace(event, _info):
                    if event.endswith("send_request_headers.started"):
                        check()
                        if expires <= time.monotonic():
                            raise State("changed")
                check()
                sending = True
                response = await client.post(base+"/Sessions/"+expected.session+"/Playing", headers=headers,
                    params={"playCommand":"PlayNow","itemIds":item,"startPositionTicks":pos[0]}, extensions={"trace":trace})
                check()
                return {"state":"sent" if response.status_code == 204 else "unknown"}
    except State as e:
        return {"state":str(e)}
    except Denied as e:
        return JSONResponse({"error":"unauthorized" if e.status==401 else "service_changed"},status_code=e.status)
    except (ValueError, httpx.HTTPError, TimeoutError, RecursionError, store.CredentialUnreadable, store.ServiceChanged):
        return {"state":"unknown" if sending else "unavailable"}


@router.get("/{server_id}/{item_id}/targets")
async def targets(service_id: str, server_id: str, item_id: str, request: Request):
    if not guid(server_id) or not guid(item_id):
        return JSONResponse({"error":"invalid_item"},status_code=400)
    return await run(request, service_id, item=guid(item_id), server=guid(server_id))


@router.post("/submit")
async def submit(service_id: str, request: Request):
    if request.headers.get("content-type","").split(";")[0].lower().strip() != "application/json":
        return JSONResponse({"error":"expected_json"},status_code=415)
    try:
        body = await json_object(request,limit=240,invalid_shape="invalid_ticket")
    except RequestBodyError as e:
        return e.response()
    if set(body) != {"ticket"} or not isinstance(body["ticket"],str) or not _TICKET.fullmatch(body["ticket"]):
        return JSONResponse({"error":"invalid_ticket"},status_code=400)
    return await run(request, service_id, ref=body["ticket"])
