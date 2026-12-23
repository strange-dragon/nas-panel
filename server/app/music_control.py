"""Explicit per-account webMusic v1 controls. Never invoked by snapshot collection."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import time

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import auth, config
from .integrations import store
from .integrations.upstream import credentials_blocked, upstream_client
from .sampling import coordinator

router = APIRouter(prefix="/api/services/{service_id}/music-control")
ACTIONS = {"play", "pause", "seekTo", "setVolume", "setRepeat", "selectPrevious", "selectNext"}
STATUSES = {"pending", "claimed", "accepted_by_player", "rejected", "expired_before_claim", "unknown"}
INTENT = re.compile(r"[0-9]{13}-[0-9a-f]{32}")
TARGET = re.compile(r"[A-Za-z0-9_-]{32}")
MAX_MS = 604_800_000
TICKET_TTL = 40


def _sig(scope, purpose, value):
    # Domain separation and the service revision bind both tickets and receipts;
    # the service store bumps this revision atomically on every credential write.
    record = json.dumps([purpose, *scope, value], ensure_ascii=True, separators=(",", ":")).encode()
    return hmac.new(config.SESSION_SECRET.encode(), record, hashlib.sha256).hexdigest()


def _id(scope, browser_id):
    return browser_id[:14] + _sig(scope, "music-v1-intent", browser_id)[:32]


def _ticket(scope, target, actions, duration):
    data = json.dumps([int(time.time()) + TICKET_TTL, target, sorted(actions), duration], separators=(",", ":"))
    b = base64.urlsafe_b64encode(data.encode()).rstrip(b"=").decode()
    return b + "." + _sig(scope, "music-v1-target", b)


def _command(scope, req):
    if not isinstance(req, dict) or not isinstance(req.get("action"), str) or req["action"] not in ACTIONS:
        raise ValueError("invalid_command")
    action = req["action"]
    extra={"seekTo":"positionMs","setVolume":"volumePercent","setRepeat":"repeatMode"}.get(action)
    if set(req) != ({"ticket","intentId","action"} | ({extra} if extra else set())):
        raise ValueError("invalid_command")
    i, ticket = req["intentId"], req["ticket"]
    if not isinstance(i, str) or not INTENT.fullmatch(i) or not isinstance(ticket, str) or len(ticket) > 600:
        raise ValueError("invalid_command")
    body, sep, sig = ticket.partition(".")
    if not sep or not re.fullmatch(r"[A-Za-z0-9_-]+", body) or not re.fullmatch(r"[0-9a-f]{64}", sig) or not hmac.compare_digest(sig, _sig(scope, "music-v1-target", body)):
        raise ValueError("target_changed")
    expiry, target, actions, duration = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    if expiry <= time.time() or action not in actions:
        raise ValueError("target_changed")
    args = {"target": target, "intentId": _id(scope, i), "action": action}
    if action == "seekTo":
        p = req["positionMs"]
        if type(p) is not int or not 0 <= p <= duration:
            raise ValueError("invalid_command")
        args["positionMs"] = p
    elif action == "setVolume":
        value=req["volumePercent"]
        if type(value) is not int or not 0<=value<=100:
            raise ValueError("invalid_command")
        args["volumePercent"]=value
    elif action == "setRepeat":
        value=req["repeatMode"]
        if not isinstance(value,str) or value not in {"off","all","one"}:
            raise ValueError("invalid_command")
        args["repeatMode"]=value
    return args


def _target(scope, raw):
    if not isinstance(raw, dict) or type(raw.get("version")) is not int or raw["version"] != 1:
        return {"state": "unsupported"}
    if raw.get("state") == "no_capable_active_player" and raw.get("actions") == []:
        return {"state": "no_player"}
    if raw.get("state") != "ready":
        return {"state": "unavailable"}
    t, a, d, now, player = (raw.get(k) for k in ("target", "actions", "durationMs", "serverTimeMs", "player"))
    if (not isinstance(t, str) or not TARGET.fullmatch(t) or not isinstance(a, list) or not a or len(a) > len(ACTIONS) or
            not all(isinstance(x, str) and x in ACTIONS for x in a) or len(set(a)) != len(a) or
            type(now) is not int or not 10**12 <= now < 10**13 or not isinstance(player, str) or not 0 < len(player) <= 64 or
            not player.isprintable()):
        return {"state": "unavailable"}
    duration = min(d, MAX_MS) if type(d) is int and d > 0 else 0
    if "seekTo" in a and not duration:
        return {"state": "unavailable"}
    return {"state": "ready", "player": player, "actions": a, "durationMs": duration,
            "serverTimeMs": now, "ticket": _ticket(scope, t, a, duration)}


def _response(op, status, raw, scope, i):
    if status == 401:
        return {"state": "invalid_credentials"}
    if status == 403:
        return {"state": "not_authorized"}
    if status == 429:
        return {"state": "busy"}
    if op == "target":
        if status in {404, 405}:
            return {"state": "unsupported"}
        return _target(scope, raw) if status == 200 else {"state": "unavailable"}
    if op == "receipt" and status == 404:
        return {"state": "receipt_missing"}
    if op == "submit" and isinstance(raw, dict) and status in {400, 409}:
        code = raw.get("code")
        if code in ("invalid_control", "target_changed", "intent_expired", "intent_conflict"):
            return {"state": code}
    if (status in {200, 202} and isinstance(raw, dict) and type(raw.get("version")) is int and raw["version"] == 1
            and raw.get("intentId") == _id(scope, i) and isinstance(raw.get("status"), str) and raw["status"] in STATUSES):
        return {"state": "receipt", "intentId": i, "status": raw["status"]}
    return {"state": "unknown"}


async def _run(request: Request, sid, op, i=None, args=None):
    user = request.state.user
    current = store.get_service(sid, user["id"])
    if (not current or current.get("adapter_id") != "webmusic" or current.get("credential_mode") != "per-user"
            or not store.can_access(current, user)):
        return JSONResponse({"error": "service_not_found"}, status_code=404)
    rev = current["revision"]
    if (request.headers.get("X-NAS-User-ID") != user["id"] or
            request.headers.get("X-NAS-Service-Revision") != str(rev)):
        return JSONResponse({"error": "service_changed"}, status_code=409)
    cookie = request.cookies.get(auth.SESSION_COOKIE)
    def authorized():
        if auth.session_user(cookie) != user:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        latest = store.get_service(sid, user["id"])
        if not latest or latest.get("revision") != rev or not store.can_access(latest, user):
            return JSONResponse({"error": "service_changed"}, status_code=409)
        return None
    if denied := authorized():
        return denied
    scope = (user["id"], sid, rev)
    if op == "submit":
        try:
            cmd = _command(scope, args)
        except ValueError as exc:
            return {"state": str(exc) if str(exc) == "target_changed" else "invalid_control"}
        i = args["intentId"]
    elif op == "receipt" and (not isinstance(i, str) or not INTENT.fullmatch(i)):
        return JSONResponse({"error": "invalid_intent"}, status_code=400)
    base = current["base_url"].rstrip("/")
    try:
        token = store.load_credentials(sid, user["id"], expected_revision=rev).get("token")
        if not token:
            return {"state": "credentials_required"}
        if credentials_blocked(base):
            return {"state": "http_credentials_blocked"}
        url = base + "/api/mcp/playback/v1/" + ("target" if op == "target" else "commands")
        if op == "receipt":
            url += "/" + _id(scope, i)
        headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
        async with asyncio.timeout(10), coordinator().adapters:
            async with await upstream_client(base, credentials=True, timeout=httpx.Timeout(4, connect=3), limit=8192) as client:
                if denied := authorized():
                    return denied
                # On ambiguous failures never issue a second POST, even if the peer changed.
                # A trace extension also disables the transport's alternate dial for writes.
                if op == "submit":
                    async def no_alternate(_event, _info):
                        pass
                    res = await client.post(url, json=cmd, headers=headers, extensions={"trace": no_alternate})
                else:
                    res = await client.get(url, headers=headers, params={"controlCapabilities":"volume,repeat","controlAdjacent":"1"} if op=="target" else None)
        try:
            raw = res.json()
        except (ValueError, UnicodeError):
            raw = None
        result = _response(op, res.status_code, raw, scope, i)
    except (ValueError, httpx.HTTPError, TimeoutError, store.CredentialUnreadable, store.ServiceChanged):
        result = {"state": "unknown" if op != "target" else "unavailable"}
    if denied := authorized():
        return denied
    return result


@router.get("/target")
async def target(service_id: str, request: Request):
    return await _run(request, service_id, "target")


@router.get("/commands/{intent_id}")
async def receipt(service_id: str, intent_id: str, request: Request):
    return await _run(request, service_id, "receipt", intent_id)


@router.post("/commands")
async def submit(service_id: str, request: Request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return JSONResponse({"error": "expected_json"}, status_code=415)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 2048:
            return JSONResponse({"error": "body_too_large"}, status_code=413)
        data.extend(chunk)
    try:
        payload = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        return JSONResponse({"error": "invalid_command"}, status_code=400)
    return await _run(request, service_id, "submit", args=payload)
