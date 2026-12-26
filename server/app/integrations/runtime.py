"""Per-instance read-only collectors; credentials are scoped to the current NAS user."""
from __future__ import annotations

import asyncio
import base64
import heapq
import json
import hashlib
import hmac
import re
import math
import secrets
import time
from collections import OrderedDict
from datetime import datetime, timezone
from urllib.parse import quote
from typing import Any, Callable

import httpx

from ..sampling import Busy, coordinator
from ..collectors import docker as docker_collector
from . import detector
from . import registry, store, subsonic_covers
from .plugin_registry import RuntimeAdapterRegistry
from .jellyfin_auth import media_headers
from .upstream import UpstreamResponseTooLarge, credentials_blocked, upstream_client
from .download_sample import WindowSample, progress_percent
from .owned_services import aria2_data, webmusic_data

_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
_CACHE: OrderedDict[tuple[str, str], tuple[float, int, dict[str, Any]]] = OrderedDict()
_CACHE_LIMIT = 256
_COLLECTION_LIMIT = 15.0
_CACHE_TTL = 8.0
_FAILURE_BACKOFF_LIMIT = 60.0
_FAILURE_STATES = frozenset({"http_credentials_blocked", "unreachable", "unhealthy", "unavailable", "invalid_credentials", "credentials_required"})
_FAILURES: dict[tuple[str, str, int], int] = {}
# In-flight, sanitized webMusic results only; final results use the ordinary
# cache. This preserves fast playback and queue data if optional lyrics lag.
_PARTIAL_MUSIC: dict[tuple[str, str, int], tuple[int, float, dict[str, Any]]] = {}


def _base(service: dict[str, Any]) -> str:
    return str(service.get("base_url") or "").rstrip("/")


def _cached(service_id: str, user_id: str, revision: int, *, max_age: float | None = None) -> dict[str, Any] | None:
    value = _CACHE.get((service_id, user_id))
    if not value or value[1] != revision:
        return None
    data = value[2]
    ttl = 60 if data.get("adapter") in {"dockcg", "metax"} else 30 if data.get("adapter") == "webmusic" and data.get("now_state") == "unavailable" else _CACHE_TTL
    failure_state = data.get("state") in _FAILURE_STATES or data.get("account_state") in _FAILURE_STATES
    if failure_state:
        attempts = _FAILURES.get((service_id, user_id, value[1]), 1)
        ttl = min(_FAILURE_BACKOFF_LIMIT, _CACHE_TTL * (2 ** max(0, attempts - 1)))
    # Manual refresh may bypass the normal success TTL, but never the failure backoff.
    if max_age is not None and not failure_state:
        ttl = min(ttl, max_age)
    if time.monotonic() - value[0] < ttl:
        _CACHE.move_to_end((service_id, user_id))
        return dict(value[2])
    return None


def _save_cache(service_id: str, user_id: str, revision: int, data: dict[str, Any]) -> dict[str, Any]:
    key = (service_id, user_id)
    snapshot = dict(data)
    failure_state = snapshot.get("state") in _FAILURE_STATES or snapshot.get("account_state") in _FAILURE_STATES
    failure_key = (service_id, user_id, revision)
    if failure_state:
        _FAILURES[failure_key] = _FAILURES.get(failure_key, 0) + 1
    else:
        # A successful collection immediately closes the circuit and restores the normal TTL.
        _FAILURES.pop(failure_key, None)
    _CACHE[key] = (time.monotonic(), revision, snapshot)
    _CACHE.move_to_end(key)
    while len(_CACHE) > _CACHE_LIMIT:
        evicted, _ = _CACHE.popitem(last=False)
        for stale_key in [item for item in _FAILURES if item[:2] == evicted]:
            _FAILURES.pop(stale_key, None)
    return data


def clear_adapter_cache(adapter_id: str) -> None:
    service_ids = {key[0] for key, entry in _CACHE.items() if entry[2].get("adapter") == adapter_id}
    if adapter_id == "qbittorrent":
        service_ids.update(key[0] for key in (*_QBIT_SYNC, *_QBIT_PAGED))
    for service_id in service_ids:
        clear_service_cache(service_id)


def clear_service_cache(service_id: str, user_id: str | None = None) -> None:
    subsonic_covers.clear_service(service_id, user_id)
    for key in tuple(_QBIT_SYNC):
        if key[0] == service_id and (user_id is None or key[1] == user_id):
            _QBIT_SYNC.pop(key, None)
    for key in tuple(_QBIT_PAGED):
        if key[0] == service_id and (user_id is None or key[1] == user_id):
            _QBIT_PAGED.pop(key, None)
    for key in [key for key in _PARTIAL_MUSIC if key[0] == service_id and (user_id is None or key[1] == user_id)]:
        _PARTIAL_MUSIC.pop(key, None)
    for key in [key for key in _CACHE if key[0] == service_id and (user_id is None or key[1] == user_id)]:
        _CACHE.pop(key, None)
    for key in [key for key in _FAILURES if key[0] == service_id and (user_id is None or key[1] == user_id)]:
        _FAILURES.pop(key, None)


def _jellyfin_id(value: Any) -> str:
    # Jellyfin item / user IDs are GUIDs; no arbitrary upstream paths.
    value = str(value or "")
    return value if re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value) else ""


def _jellyfin_item(item: dict, service_id: str, *, progress: bool = False) -> dict | None:
    item_id = _jellyfin_id(item.get("Id"))
    if not item_id or not item.get("Name"):
        return None
    images = item.get("ImageTags")
    row = {"id": service_id + ":" + item_id, "title": str(item["Name"])[:160],
           "tag": "最近入库", "meta": str(item.get("ProductionYear") or "")[:10],
           "desc": str(item.get("Overview") or "")[:500],
           "img": f"/api/services/{service_id}/media/{item_id}" if isinstance(images, dict) and images.get("Primary") else ""}
    rating = item.get("CommunityRating")
    row["rating"] = round(rating, 1) if isinstance(rating, (int, float)) and math.isfinite(rating) else None
    if item.get("Type") == "Episode":
        series = str(item.get("SeriesName") or "")[:120]
        season, episode = item.get("ParentIndexNumber"), item.get("IndexNumber")
        if series:
            numbers = (f"S{season:02d}E{episode:02d}" if type(season) is int and type(episode) is int
                       and 0 <= season <= 9999 and 0 <= episode <= 9999 else "")
            row["title"] = " · ".join(s for s in (series, numbers, row["title"]) if s)[:240]
    if progress:
        try:
            user_data = item.get("UserData")
            percent = float((user_data.get("PlayedPercentage") if isinstance(user_data, dict) else None) or 0)
            row["progress"] = round(max(0, min(100, percent))) if math.isfinite(percent) else 0
        except (TypeError, ValueError):
            row["progress"] = 0
        row["sub"] = "继续观看"
    return row


async def _jellyfin_list(
    client: httpx.AsyncClient, path: str, headers: dict[str, str], params: dict[str, str | int],
    service_id: str, *, resume: bool = False, played: bool = False, activity_sample: bool = False,
) -> tuple[str, list[dict], int | None]:
    """Each account-scoped list has its own result; a failure is never a valid empty list."""
    try:
        response = await client.get(path, params=params, headers=headers)
    except httpx.HTTPError:
        return "unreachable", [], None
    if response.status_code in {401, 403}:
        return "auth_required", [], None
    if response.status_code != 200:
        return "unhealthy", [], None
    try:
        payload = response.json()
    except ValueError:
        return "unavailable", [], None
    if not isinstance(payload, dict) or not isinstance(payload.get("Items"), list):
        return "unavailable", [], None
    items = payload["Items"][:1 if resume or played else 12]
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            if played:
                user_data = item.get("UserData")
                if not isinstance(user_data, dict) or user_data.get("Played") is not True or not user_data.get("LastPlayedDate"):
                    continue  # A manual watched flag alone is not evidence of recent playback.
            row = _jellyfin_item(item, service_id, progress=resume)
        except (OverflowError, TypeError, ValueError):
            continue
        if row:
            if played and activity_sample:
                # Only use a bounded, timezone-qualified playback timestamp as evidence.
                stamp = user_data.get("LastPlayedDate")
                if isinstance(stamp, str) and 0 < len(stamp) <= 48:
                    try:
                        dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                        if dt.tzinfo is not None:
                            dt = dt.astimezone(timezone.utc)
                            if 1970 <= dt.year <= 9999:
                                row["_watched_observation"] = dt.isoformat(timespec="microseconds")
                    except (ValueError, OverflowError):
                        pass
            rows.append(row)
    count = payload.get("TotalRecordCount")
    return ("ready" if len(rows) == len(items) else "partial", rows,
            count if type(count) is int and count >= 0 else None)


async def _jellyfin(service: dict[str, Any], user_id: str, credentials: dict[str, str] | None = None, *, activity_sample: bool = False) -> dict[str, Any]:
    if credentials is None:
        credentials = store.load_credentials(service["id"], user_id, expected_revision=service["revision"])
    if credentials and credentials_blocked(_base(service)):
        return {"adapter": "jellyfin", "state": "http_credentials_blocked"}
    token = credentials.get("api_key") or credentials.get("token") or ""
    headers = media_headers(token) if token else {}
    base = _base(service)
    async with await upstream_client(base, timeout=_TIMEOUT, credentials=bool(credentials)) as client:
        try:
            response = await client.get(base + "/System/Info/Public")
        except httpx.HTTPError:
            return {"adapter": "jellyfin", "state": "unreachable"}
        if response.status_code != 200:
            return {"adapter": "jellyfin", "state": "unhealthy", "status_code": response.status_code}
        try:
            info = response.json() if response.content else {}
        except ValueError:
            info = {}
        if not isinstance(info, dict) or not detector.fingerprint("jellyfin", 200, response.headers.get("content-type", "").split(";")[0].lower(), response.text)[0]:
            return {"adapter": "jellyfin", "state": "unhealthy"}
        result: dict[str, Any] = {
            "adapter": "jellyfin",
            "state": "healthy",
            "server": {
                "name": str(info.get("ServerName") or "")[:100],
                "version": str(info.get("Version") or "")[:40],
                "product": str(info.get("ProductName") or "Jellyfin")[:50],
                "id": _jellyfin_id(info.get("Id")),
            },
        }
        if not token:
            result["account_state"] = "credentials_required"
            return result
        try:
            user_response = await client.get(base + "/Users/Me", headers=headers)
            if user_response.status_code != 200:
                result["account_state"] = "invalid_credentials"
                result["status_code"] = user_response.status_code
                return result
            user = user_response.json()
            user_id_from_service = _jellyfin_id(user.get("Id")) if isinstance(user, dict) else ""
            if not user_id_from_service:
                result["account_state"] = "invalid_credentials"
                return result
            result["account"] = {"name": str(user.get("Name") or "")[:80]}
            path = base + "/Users/" + user_id_from_service + "/Items"
            common = {"Recursive": "true", "Fields": "Overview", "EnableUserData": "true",
                      "EnableImages": "true", "ImageTypeLimit": 1}
            latest, resume, played = await asyncio.gather(
                _jellyfin_list(client, path, headers, {**common, "IncludeItemTypes": "Movie,Series,Episode",
                    "SortBy": "DateCreated", "SortOrder": "Descending", "Limit": 12}, service["id"]),
                _jellyfin_list(client, path, headers, {**common, "Filters": "IsResumable",
                    "IncludeItemTypes": "Movie,Episode", "SortBy": "DatePlayed",
                    "SortOrder": "Descending", "Limit": 1}, service["id"], resume=True),
                _jellyfin_list(client, path, headers, {**common, "Filters": "IsPlayed",
                    "IncludeItemTypes": "Movie,Episode", "SortBy": "DatePlayed",
                    "SortOrder": "Descending", "Limit": 1}, service["id"], played=True, activity_sample=activity_sample),
            )
            recent_state, recent, count = latest
            continue_state, continuing, _ = resume
            played_state, completed, _ = played
            result["played_state"] = played_state
            if played_state in {"ready", "partial"}:
                if completed:
                    evidence = completed[0].pop("_watched_observation", None)
                    if activity_sample and played_state == "ready" and evidence:
                        result["_media_observation"] = (evidence, True)
                result["last_completed"] = completed[0] if completed else None
            result["recent_state"] = recent_state
            result["continue_state"] = continue_state
            result["account_state"] = "ready" if recent_state == continue_state == played_state == "ready" else "partial"
            if recent_state in {"ready", "partial"}:
                result["recent"] = recent
                if count is not None:
                    result["library"] = {"media_items": count}
            if continue_state in {"ready", "partial"}:
                result["continue"] = continuing[0] if continuing else None
        except (httpx.HTTPError, ValueError, TypeError):
            result["account_state"] = "partial"
        return result


def _qbit_login_succeeded(status_code: int, response_text: str) -> bool:
    # qBittorrent >= 5.2 returns 204 on successful login; older releases return "Ok.".
    return status_code == 204 or (status_code == 200 and response_text.strip().lower() == "ok.")


_QBIT_DOWN = frozenset(("downloading", "metaDL", "forcedDL", "stalledDL", "forcedMetaDL"))
_QBIT_SEED = frozenset(("uploading", "forcedUP", "stalledUP"))
_QBIT_ACTIVE = _QBIT_DOWN | _QBIT_SEED


def _qbit_summary(state: dict[str, Any], torrents: list[dict[str, Any]]) -> dict[str, Any]:
    active = [t for t in torrents if t.get("state") in _QBIT_ACTIVE]

    def priority(t):
        state = t.get("state")
        return (state in _QBIT_DOWN, state in _QBIT_ACTIVE, int(t.get("dlspeed") or 0),
                int(t.get("added_on") or 0))

    # sync/maindata is keyed by hash, not by recency or download activity.
    recent = heapq.nlargest(8, torrents, key=priority)
    return {
        "adapter": "qbittorrent",
        "state": "healthy",
        "server": {
            "download_speed": int(state.get("dl_info_speed") or 0),
            "upload_speed": int(state.get("up_info_speed") or 0),
            "free_space": int(state.get("free_space_on_disk") or 0),
        },
        "counts": {
            "visible_torrents": len(torrents),
            "downloading": sum(1 for t in active if t.get("state") in _QBIT_DOWN),
            "seeding": sum(1 for t in active if t.get("state") in _QBIT_SEED),
            "completed": sum(1 for t in torrents if float(t.get("progress") or 0) >= 1),
        },
        # Aggregate only the same visible torrents, not qBittorrent's server-wide throughput.
        "visible_transfer": {"active_count": len(active),
                             "download_speed": sum(max(0, int(t.get("dlspeed") or 0)) for t in active)},
        "recent": [
            {"name": str(t.get("name") or "")[:120], "status": str(t.get("state") or "")[:32],
             "progress": progress_percent(float(t.get("progress") or 0)),
             "speed": round(float(t.get("dlspeed") or 0) / (1024 * 1024), 2),
             "size": f"{float(t.get('size') or 0) / 1e9:.1f} GB",
             "active": t.get("state") in _QBIT_ACTIVE}
            for t in recent
        ],
    }


# Scope by service, credential revision and an in-process digest of credentials.
# A bounded marker avoids repeatedly requesting an oversized sync body; it is
# only a routing hint and every page is still freshly authenticated.
_QBIT_PAGED: OrderedDict[tuple, float] = OrderedDict()
_QBIT_PAGED_TTL = 300
_QBIT_SCOPE_SECRET = secrets.token_bytes(32)
_QBIT_PAGE = 512
_QBIT_PAGE_LIMIT = 32
_QBIT_PAGE_BUDGET = 5.0
# Native sync IDs are session scoped. Store only display-safe fields, never
# provider response bodies; the private SID is scoped to the exact credentials.
_QBIT_SYNC = OrderedDict()
_QBIT_SYNC_MAX_ROWS = 12000
_QBIT_SYNC_MAX_SCOPES = 8
_QBIT_SYNC_TTL = 120
_QBIT_SYNC_LIMIT = 8 * 1024 * 1024
_QBIT_FIELDS = ("name", "state", "progress", "dlspeed", "size", "added_on")
_QBIT_SERVER_FIELDS = ("dl_info_speed", "up_info_speed", "free_space_on_disk")

def _qbit_compact(row):
    result = {}
    for k in _QBIT_FIELDS:
        if k not in row: continue
        v = row[k]
        if k in ("name", "state"):
            if not isinstance(v,str): raise ValueError("invalid torrent string")
            v = v[:120 if k=="name" else 32]
        elif type(v) not in (int,float) or not math.isfinite(v) or v<0:
            raise ValueError("invalid torrent numeric field")
        if k=="progress" and v>1: raise ValueError("invalid torrent progress")
        result[k]=v
    return result

def _qbit_valid_hash(tid):
    return isinstance(tid,str) and re.fullmatch(r"[0-9a-fA-F]{40,64}",tid) is not None

def _qbit_apply_sync(payload, previous):
    if not isinstance(payload,dict): raise ValueError("invalid sync")
    full = payload.get("full_update") is True
    if not full and (previous is None or payload.get("full_update",False) is not False):
        raise ValueError("unanchored sync delta")
    updates=payload.get("torrents",{})
    removed=payload.get("torrents_removed",[])
    raw_state=payload.get("server_state",{})
    if not isinstance(updates,dict) or not isinstance(removed,list) or not isinstance(raw_state,dict):
        raise ValueError("invalid sync shapes")
    rid=payload.get("rid")
    if not full and (type(rid) is not int or not 0<rid<=2147483647 or rid<previous[1] or (rid==previous[1] and (updates or removed or raw_state))):
        raise ValueError("invalid delta rid")
    rows={} if full else dict(previous[2])
    state={} if full else dict(previous[3])
    removed_ids=set()
    for tid in removed:
        if not _qbit_valid_hash(tid): raise ValueError("invalid removed hash")
        tid=tid.lower()
        if tid in removed_ids: raise ValueError("duplicate removed id")
        removed_ids.add(tid)
        if not full and tid not in rows: raise ValueError("unknown removed id")
        rows.pop(tid,None)
    seen=set()
    for tid,row in updates.items():
        if not isinstance(row,dict): raise ValueError("invalid torrent")
        # Older servers/test fixtures may not report hashes; render a fresh
        # full result but never retain such a baseline for delta reuse.
        if not _qbit_valid_hash(tid) and not full: raise ValueError("invalid delta hash")
        tid=tid.lower()
        if tid in removed_ids: raise ValueError("conflicting removal")
        if tid in seen: raise ValueError("duplicate hash")
        seen.add(tid)
        merged={**rows.get(tid,{}),**_qbit_compact(row)}
        if not isinstance(merged.get("state"),str) or (not full and "progress" not in merged): raise ValueError("incomplete torrent row")
        rows[tid]=merged
    for k in _QBIT_SERVER_FIELDS:
        if k in raw_state:
            v=raw_state[k]
            if type(v) not in (int,float) or not math.isfinite(v): raise ValueError("invalid server statistics")
            state[k]=v
    return rid,rows,state

def _qbit_save_sync(key,sid,rid,rows,state,created):
    if (key is None or not isinstance(sid,str) or not re.fullmatch(r"[A-Za-z0-9_=-]{1,256}",sid)
            or type(rid) is not int or not 0<rid<=2147483647 or len(rows)>_QBIT_SYNC_MAX_ROWS
            or any(not _qbit_valid_hash(tid) or "progress" not in row for tid,row in rows.items())):
        return
    _QBIT_SYNC[key]=(sid,rid,rows,state,created)
    while len(_QBIT_SYNC)>_QBIT_SYNC_MAX_SCOPES or sum(len(v[2]) for v in _QBIT_SYNC.values())>_QBIT_SYNC_MAX_ROWS:
        _QBIT_SYNC.popitem(last=False)


def _qbit_paged_key(service, user_id, credentials):
    # Explicit verification may operate on an unsaved draft. It still starts
    # with full sync and may fall back, but cannot share a saved-service hint.
    if not isinstance(service.get("id"), str) or not service["id"] or type(service.get("revision")) is not int:
        return None
    digest = hmac.digest(_QBIT_SCOPE_SECRET, json.dumps(credentials, sort_keys=True).encode(), "sha256")
    return (service["id"], user_id, service["revision"], _base(service), digest)

def _qbit_mark_paged(key):
    if key is None:
        return
    _QBIT_PAGED[key] = time.monotonic()
    _QBIT_PAGED.move_to_end(key)
    while len(_QBIT_PAGED) > 64:
        _QBIT_PAGED.popitem(last=False)

async def _qbit_pages(client, base, headers, read_guard):
    # qB API pages are not a transaction; stable hash order and uniqueness
    # are required. A short final page, not a preview count, ends the pass.
    # Concurrent mutations may still affect a sampled total, as with any
    # multi-request collector. No cached row is counted as live.
    torrents = {}
    offset = 0
    limit = _QBIT_PAGE
    complete = False
    try:
        async with asyncio.timeout(_QBIT_PAGE_BUDGET):
            for _ in range(_QBIT_PAGE_LIMIT):
                if read_guard: read_guard()
                try:
                    response = await client.get(base + "/api/v2/torrents/info", headers=headers, params={
                        "offset":offset, "limit":limit, "sort":"hash", "reverse":"false", "filter":"all"})
                except UpstreamResponseTooLarge:
                    if limit <= 16:
                        break
                    limit //= 2
                    continue
                if response.status_code in (401,403):
                    return None, False, "invalid_credentials"
                if response.status_code != 200:
                    break
                rows = response.json()
                if not isinstance(rows,list) or len(rows)>limit:
                    break
                # Validate the whole page before merging. Duplicate identities
                # or an upstream ignoring offset cannot manufacture a count.
                new = {}
                for row in rows:
                    if not isinstance(row,dict) or not isinstance(row.get("state"),str):
                        break
                    tid = row.get("hash")
                    if not isinstance(tid,str) or not re.fullmatch(r"[a-fA-F0-9]{40,64}",tid):
                        break
                    tid=tid.lower()
                    if tid in torrents or tid in new:
                        break
                    new[tid] = {k: row.get(k) for k in ("name","state","progress","dlspeed","size","added_on")}
                else:
                    torrents.update(new)
                    offset += len(rows)
                    if len(rows)<limit:
                        complete=True
                        break
                    continue
                break
    except (httpx.HTTPError,ValueError,TypeError,TimeoutError):
        pass
    return torrents, complete, None


async def _qbittorrent(service: dict[str, Any], user_id: str, credentials: dict[str, str] | None = None, *, activity_sample: bool = False, probe_version: bool = False, read_guard=None) -> dict[str, Any]:
    if credentials is None:
        credentials = store.load_credentials(service["id"], user_id, expected_revision=service["revision"])
    if credentials and credentials_blocked(_base(service)):
        return {"adapter": "qbittorrent", "state": "http_credentials_blocked"}
    username = credentials.get("username") or ""
    password = credentials.get("password") or ""
    if not username or not password:
        return {"adapter": "qbittorrent", "state": "credentials_required"}
    base = _base(service)
    key = _qbit_paged_key(service,user_id,credentials)
    # Only normal personal collection uses a retained upstream session.
    # Grant-based background observation and draft verification stay fresh.
    sync_key = key if activity_sample and user_id is not None and not probe_version and read_guard is None else None
    now=time.monotonic()
    for stale in tuple(_QBIT_SYNC):
        if now - _QBIT_SYNC[stale][4] >= _QBIT_SYNC_TTL:
            _QBIT_SYNC.pop(stale,None)
    previous=_QBIT_SYNC.pop(sync_key,None)
    created=previous[4] if previous is not None else now
    async with await upstream_client(base, timeout=_TIMEOUT, credentials=bool(credentials),
                                     **({"limit":_QBIT_SYNC_LIMIT} if sync_key is not None else {})) as client:
        try:
            headers = {"Referer": base + "/"}
            async def authenticate():
                if read_guard: read_guard()
                login = await client.post(base + "/api/v2/auth/login",
                    data={"username":username,"password":password},headers=headers)
                return login
            paged = key is not None and time.monotonic() - _QBIT_PAGED.get(key, -1e9) < _QBIT_PAGED_TTL
            complete = True
            if previous is not None and not paged:
                headers["Cookie"]="SID="+previous[0]
            else:
                previous=None
                login=await authenticate()
                if not _qbit_login_succeeded(login.status_code,login.text):
                    return {"adapter":"qbittorrent","state":"invalid_credentials","status_code":login.status_code}
            if not paged:
                for attempt in range(2):
                    if read_guard: read_guard()
                    try:
                        response=await client.get(base+"/api/v2/sync/maindata",headers=headers,
                            **({"params":{"rid":previous[1]}} if previous is not None else {}))
                    except UpstreamResponseTooLarge:
                        _qbit_mark_paged(key)
                        paged=True
                        break
                    if response.status_code != 200:
                        if previous is not None and response.status_code in (401,403):
                            previous=None
                            headers.pop("Cookie",None)
                            created=now
                            login=await authenticate()
                            if not _qbit_login_succeeded(login.status_code,login.text):
                                return {"adapter":"qbittorrent","state":"invalid_credentials","status_code":login.status_code}
                            continue
                        return {"adapter":"qbittorrent","state":"unhealthy","status_code":response.status_code}
                    try:
                        rid,torrents,state=_qbit_apply_sync(response.json(),previous)
                    except (ValueError,TypeError,OverflowError):
                        if previous is None: return {"adapter":"qbittorrent","state":"unhealthy"}
                        # Don't merge more into suspect state: force fresh full
                        # sync on the same authenticated session (rid=0).
                        previous=None
                        continue
                    # Multiple conflicting SID cookies are ambiguous and must not
                    # become retained credentials. Fresh responses remain usable.
                    sid_values={cookie.value for cookie in client.cookies.jar if cookie.name=="SID"}
                    sid=(previous[0] if previous is not None else headers["Cookie"][4:]
                         if "Cookie" in headers else next(iter(sid_values)) if len(sid_values)==1 else None)
                    _qbit_save_sync(sync_key,sid,rid,torrents,state,created)
                    break
                else:
                    return {"adapter":"qbittorrent","state":"unhealthy"}
            if paged:
                torrents, complete, error = await _qbit_pages(client,base,headers,read_guard)
                if error: return {"adapter":"qbittorrent","state":error}
                if not torrents and not complete: return {"adapter":"qbittorrent","state":"unavailable"}
                # The paginated catalogue provides sampled visible transfer
                # metrics, not server-wide free space. Transfer/info is an
                # independent bounded statistic; retain only fields provided.
                state = {}
                try:
                    if read_guard: read_guard()
                    async with asyncio.timeout(1):
                        stats = await client.get(base + "/api/v2/transfer/info", headers=headers)
                    if stats.status_code in (401,403):
                        return {"adapter":"qbittorrent","state":"invalid_credentials"}
                    raw = stats.json() if stats.status_code == 200 else None
                    if isinstance(raw,dict):
                        state = {k:raw[k] for k in ("dl_info_speed","up_info_speed")
                                 if type(raw.get(k)) is int and raw[k]>=0}
                except (httpx.HTTPError,ValueError,TypeError,TimeoutError):
                    pass
            summary = _qbit_summary(state, list(torrents.values()))
            if paged:
                summary["server"] = {name: state[k] for name,k in
                    (("download_speed","dl_info_speed"),("upload_speed","up_info_speed")) if k in state}
                summary["sample_mode"] = "paginated"
            if not complete:
                summary["state"] = "partial"
                summary["statistics_state"] = "partial"
                summary.pop("counts", None)
                summary.pop("visible_transfer", None)
            if probe_version:
                # Explicit credential validation only, not every dashboard poll.
                try:
                    async with asyncio.timeout(1.0):
                        version_response = await client.get(base + "/api/v2/app/version",headers=headers)
                    matched, version, _ = detector.fingerprint("qbittorrent",version_response.status_code,version_response.headers.get("content-type","").split(";")[0].lower(),version_response.text)
                    if matched and version:
                        summary["server"]["version"] = version
                except (httpx.HTTPError,TimeoutError,ValueError):
                    pass
            if activity_sample:
                observed = WindowSample(partial=not complete, forgotten=set())
                for torrent_id, row in torrents.items():
                    if not isinstance(torrent_id, str) or not re.fullmatch(r"[0-9a-fA-F]{40,64}", torrent_id):
                        continue
                    progress = row.get("progress")
                    task_state = row.get("state")
                    if type(progress) not in (int, float) or not 0 <= progress <= 1:
                        continue
                    if progress == 1 and task_state in {"uploading", "stalledUP", "forcedUP", "queuedUP", "pausedUP", "stoppedUP"}:
                        observed[torrent_id.lower()] = True
                    elif progress < 1 and task_state in {"downloading", "stalledDL", "forcedDL", "queuedDL", "pausedDL", "stoppedDL"}:
                        observed[torrent_id.lower()] = False
                    elif task_state in {"moving", "checkingDL", "checkingUP", "checkingResumeData"}:
                        # Moving/checking can also happen to a historical seed. Carry only
                        # an existing same-ID unfinished baseline; never create one here.
                        observed[torrent_id.lower()] = None
                summary["_download_observation"] = observed
            return summary
        except httpx.HTTPError:
            _QBIT_SYNC.pop(sync_key,None)
            return {"adapter": "qbittorrent", "state": "unreachable"}
        except (ValueError, TypeError, OverflowError):
            _QBIT_SYNC.pop(sync_key,None)
            return {"adapter": "qbittorrent", "state": "unhealthy"}


def _subsonic_params(credentials: dict[str, str]) -> dict[str, str]:
    params = {"v": "1.16.1", "c": "nas-panel", "f": "json"}
    api_key = credentials.get("api_key") or credentials.get("token")
    if api_key:
        # OpenSubsonic API-key mode identifies the account and MUST omit "u".
        params["apiKey"] = api_key
        return params
    username = credentials.get("username") or ""
    if not username:
        return {}
    params["u"] = username
    password = credentials.get("password") or ""
    if password:
        salt = secrets.token_hex(8)
        params["s"] = salt
        params["t"] = hashlib.md5((password + salt).encode("utf-8")).hexdigest()
    return params


async def _opensubsonic(service: dict[str, Any], user_id: str, credentials: dict[str, str] | None = None) -> dict[str, Any]:
    use_saved_credentials = credentials is None
    if credentials is None:
        credentials = store.load_credentials(service["id"], user_id, expected_revision=service["revision"])
    if credentials and credentials_blocked(_base(service)):
        return {"adapter": "opensubsonic", "state": "http_credentials_blocked"}
    params = _subsonic_params(credentials)
    if not params:
        if use_saved_credentials:
            subsonic_covers.clear_scope(service, user_id)
        return {"adapter": "opensubsonic", "state": "credentials_required"}
    base = _base(service) + "/rest"
    async with await upstream_client(base, timeout=_TIMEOUT, credentials=bool(credentials)) as client:
        async def call(method: str, extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
            response = await client.post(base + "/" + method + ".view", data={**params, **(extra or {})})
            if response.status_code != 200:
                return None
            payload = response.json()
            body = payload.get("subsonic-response") if isinstance(payload, dict) else None
            return body if isinstance(body, dict) and body.get("status") == "ok" else None
        try:
            ping = await call("ping")
            if ping is None:
                if use_saved_credentials:
                    subsonic_covers.clear_scope(service, user_id)
                return {"adapter": "opensubsonic", "state": "invalid_credentials"}
            album_rows = []
            try:
                albums = await call("getAlbumList2", {"type": "recent", "size": 8})
                document = albums.get("albumList2") if albums is not None else None
                # The envelope is required; inside it the optional album array may be absent.
                rows = document.get("album", []) if isinstance(document, dict) else None
                albums_state = "unavailable"
                if isinstance(rows, list):
                    candidates = rows[:8]
                    album_rows = [
                        {"id": row.get("id"), "name": row["name"].strip(), "coverArt": row.get("coverArt"),
                         "artist": row["artist"] if isinstance(row.get("artist"), str) else ""}
                        for row in candidates if isinstance(row, dict) and isinstance(row.get("name"), str)
                        and row["name"].strip()
                    ]
                    albums_state = "ready" if len(album_rows) == len(candidates) else "partial"
            except httpx.HTTPError:
                albums_state = "unreachable"
            except (ValueError, TypeError):
                albums_state = "unavailable"

            # getNowPlaying can return other users' sessions; a key is not a username.
            username = params.get("u")
            now = None
            if username:
                try:
                    now = await call("getNowPlaying")
                except (httpx.HTTPError, ValueError, TypeError):
                    pass
            playing = now.get("nowPlaying") if now is not None else None
            entries = playing.get("entry", []) if isinstance(playing, dict) else None
            current = ([item for item in entries if isinstance(item, dict) and item.get("username") == username]
                       if isinstance(entries, list) else [])
            issue_covers = use_saved_credentials and ("apiKey" in params or "t" in params)
            if use_saved_credentials and not issue_covers:
                subsonic_covers.clear_scope(service, user_id)
            # Update this account's scope as one collection. Only the primary visible track can add a grant.
            albums_view, playing_image = subsonic_covers.project_media(
                service, user_id, album_rows, issue_covers=issue_covers, now_playing=current[0] if current else None,
            )
            tracks = []
            for index, item in enumerate(current[:5]):
                track = {"title": str(item.get("title") or "")[:120], "artist": str(item.get("artist") or "")[:100]}
                image = (playing_image if index == 0 else None) or subsonic_covers.indexed_album_cover(
                    item.get("albumId"), album_rows, albums_view,
                )
                if image:
                    track["img"] = image
                tracks.append(track)
            return {
                "adapter": "opensubsonic",
                "state": "healthy",
                **({"server": {"product": "navidrome", **({"version": ping["serverVersion"][:80]} if isinstance(ping.get("serverVersion"), str) else {})}}
                   if ping.get("type") == "navidrome" else {}),
                "account_state": "ready" if albums_state == "ready" else "partial",
                "albums_state": albums_state,
                "now_state": "ready" if isinstance(entries, list) else "unavailable",
                "counts": {
                    **({"recent_albums": len(album_rows)} if albums_state == "ready" else {}),
                    **({"now_playing": len(current)} if isinstance(entries, list) else {}),
                },
                "now": tracks,
                "recent_albums": albums_view,
            }
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            if use_saved_credentials:
                subsonic_covers.clear_scope(service, user_id)
            return {"adapter": "opensubsonic", "state": "unreachable"}


async def jellyfin_artwork(service: dict[str, Any], user: dict[str, Any], item_id: str) -> tuple[bytes, str] | None:
    if not _jellyfin_id(item_id) or not store.can_access(service, user):
        return None
    credentials = store.load_credentials(service["id"], user["id"], expected_revision=service["revision"])
    token = credentials.get("api_key") or credentials.get("token")
    if not token:
        return None
    base = _base(service)
    headers = media_headers(token)
    try:
        async with await upstream_client(base, timeout=_TIMEOUT, limit=4 * 1024 * 1024, credentials=True) as client:
            me = await client.get(base + "/Users/Me", headers=headers)
            if me.status_code != 200:
                return None
            account = _jellyfin_id(me.json().get("Id"))
            if not account:
                return None
            item = await client.get(base + "/Users/" + account + "/Items/" + item_id, headers=headers)
            if item.status_code != 200 or _jellyfin_id(item.json().get("Id")) != item_id:
                return None
            response = await client.get(base + "/Items/" + item_id + "/Images/Primary",
                                        params={"maxHeight": 600, "maxWidth": 800}, headers=headers)
            if response.status_code != 200:
                return None
            raw = response.content
            kind = response.headers.get("content-type", "").split(";")[0].lower()
            valid = ((kind == "image/jpeg" and raw.startswith(b"\xff\xd8\xff")) or
                     (kind == "image/png" and raw.startswith(b"\x89PNG\r\n\x1a\n")) or
                     (kind == "image/webp" and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"))
            if valid and len(raw) <= 4 * 1024 * 1024:
                return raw, kind
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        pass
    return None


async def webmusic_artwork(service: dict[str, Any], user: dict[str, Any], media_id: str) -> tuple[bytes, str] | None:
    if not store.can_access(service, user) or service.get("credential_mode") != "per-user" or not re.fullmatch(r"wm-[0-9a-f]{64}", media_id):
        return None
    # Only a cover previously projected to this caller can cause an upstream request.
    # Permit delayed browser image loading without making expired credentials live.
    scope = _CACHE.get((service["id"], user["id"]))
    expected = f"/api/services/{service['id']}/media/{media_id}"
    if (not scope or scope[1] != service["revision"] or time.monotonic() - scope[0] > 120
            or not any(row.get("img") == expected for row in scope[2].get("now", []) if isinstance(row, dict))):
        return None
    credentials = store.load_credentials(service["id"], user["id"], expected_revision=service["revision"])
    try:
        async with asyncio.timeout(10):
            result = await webmusic_data(service, credentials, user_id=user["id"], artwork_id=media_id)
    except (ValueError, httpx.HTTPError, TimeoutError):
        return None
    return result.get("artwork")


async def opensubsonic_artwork(service: dict[str, Any], user: dict[str, Any], media_id: str) -> tuple[bytes, str] | None:
    if not store.can_access(service, user):
        return None
    cover = subsonic_covers.resolve_cover(service, user["id"], media_id)
    if not cover:
        return None
    credentials = store.load_credentials(service["id"], user["id"], expected_revision=service["revision"])
    params = _subsonic_params(credentials)
    if "apiKey" not in params and "t" not in params:
        return None
    base = _base(service) + "/rest"
    byte_limit = 2 * 1024 * 1024
    try:
        async with asyncio.timeout(8):
            async with await upstream_client(base, timeout=_TIMEOUT, limit=byte_limit, credentials=True) as client:
                response = await client.post(base + "/getCoverArt.view", data={**params, "id": cover, "size": 480})
                if response.status_code != 200:
                    return None
                raw = response.content
                kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                valid = ((kind == "image/jpeg" and raw.startswith(b"\xff\xd8\xff")) or
                         (kind == "image/png" and raw.startswith(b"\x89PNG\r\n\x1a\n")) or
                         (kind == "image/webp" and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"))
                if valid and len(raw) <= byte_limit and subsonic_covers.resolve_cover(service, user["id"], media_id) == cover:
                    return raw, kind
    except (httpx.HTTPError, TimeoutError, ValueError):
        pass
    return None


async def verify_draft_credentials(service: dict[str, Any], user: dict[str, Any],
                                   credentials: dict[str, str], *, evidence: dict | None = None) -> str:
    """Read-only upstream validation; never persist, cache or expose draft credentials/data."""
    adapter = service["adapter_id"]
    methods = {"jellyfin": _jellyfin, "qbittorrent": _qbittorrent, "opensubsonic": _opensubsonic, "rest-http": _rest_http}
    if (adapter in {*methods, "aria2", "webmusic"} and store.can_access(service, user)
            and credentials_blocked(_base(service))):
        return "http_credentials_blocked"
    if adapter in {"aria2", "webmusic"}:
        if not store.can_access(service, user):
            return "unavailable"
        try:
            collector = aria2_data if adapter == "aria2" else webmusic_data
            data = await asyncio.wait_for(collector(service, credentials, verify_only=True), 15)
        except (ValueError, TypeError, AttributeError, httpx.HTTPError, TimeoutError):
            return "unavailable"
        state = data.get("account_state") or data.get("state")
        return "verified" if state == "ready" else state if state in {"invalid_credentials", "credentials_required", "unhealthy", "unreachable"} else "unavailable"
    if adapter not in methods:
        return "unsupported"
    if not store.can_access(service, user):
        return "unavailable"
    try:
        if adapter=="qbittorrent" and evidence is not None:
            data=await asyncio.wait_for(_qbittorrent(service,user["id"],credentials,probe_version=True),15)
        else:
            data = await asyncio.wait_for(methods[adapter](service, user["id"], credentials), 15)
    except (ValueError, TypeError, AttributeError, httpx.HTTPError, TimeoutError):
        return "unavailable"
    state = data.get("account_state") or data.get("state")
    if state in {"unsupported","http_credentials_blocked"}:
        return state
    if state == "ready" or (adapter == "qbittorrent" and state == "healthy"):
        if evidence is not None and adapter=="qbittorrent":
            version=(data.get("server") or {}).get("version")
            if isinstance(version,str) and detector._VERSION.fullmatch(version) and len(version)<=80:
                evidence["observed_version"]=version
        return "verified"
    return state if state in {"invalid_credentials", "credentials_required", "partial",
                              "unhealthy", "unreachable", "unavailable"} else "unavailable"


async def collect_service_data(service: dict[str, Any], user: dict[str, Any], refresh: bool = False,
                               *, session_guard: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Fetch a user-scoped summary. Never return tokens, cookies or provider response bodies."""
    service_id = str(service["id"])
    user_id = str(user.get("id") or "")
    revision = service["revision"]
    activity_revision = service.get("activity_revision", revision)
    state = coordinator()
    source = "local-" + service["adapter_id"]
    generation = state.generations.get(source, 0)

    def check_current():
        if session_guard is not None and not session_guard():
            raise store.ServiceChanged("后台观察会话已失效")
        if state.generations.get(source, 0) != generation:
            raise store.ServiceChanged("采集源已变更，请重新采集")
        current = store.get_service(service_id, user["id"])
        if not current or current["revision"] != revision or not store.can_access(current, user):
            raise store.ServiceChanged("服务已变更，请重新采集")
    check_current()
    # Manual refresh may bypass the normal TTL, not the short anti-burst floor.
    cached = _cached(service_id, user_id, revision, max_age=1.0 if refresh else None)
    if cached is not None:
        return cached
    deadline = asyncio.get_running_loop().time() + _COLLECTION_LIMIT

    async def collect_once():
        # Bound queueing separately. A slow blocking local adapter retains its slot
        # until the actual worker returns, even when a caller times out.
        async with asyncio.timeout_at(deadline):
            await state.adapters.acquire()
        try:
            check_current()
            if service["adapter_id"] in {"docker", "es-de"}:
                result = await _collect_uncached(service, user_id, revision)
            else:
                # One budget for queueing and all async network steps, not per request.
                async with asyncio.timeout_at(deadline):
                    result = await _collect_uncached(service, user_id, revision)
            check_current()
            # Private transition evidence is removed before the result enters any API/cache.
            if service["adapter_id"] in {"qbittorrent", "aria2"}:
                sample = result.pop("_download_observation", None)
                from ..shared_downloads import active
                # With explicit service-level observation, personal page views must not
                # also report the same completion. Clear pre-grant personal baselines.
                if service.get("credential_mode") == "shared" and active(service_id, service.get("download_revision",service.get("config_revision",revision))):
                    sample = None
                store.record_download_observation(service_id, activity_revision, user_id, sample if result.get("state") == "healthy" or (service["adapter_id"] in {"aria2","qbittorrent"} and result.get("state")=="partial") else None)
            if service["adapter_id"] in {"jellyfin", "webmusic", "es-de"}:
                sample = result.pop("_media_observation", None)
                if service["adapter_id"] == "es-de" and result.get("state") == "healthy":
                    latest = result.get("last_played")
                    stamp = latest.get("lastplayed") if isinstance(latest, dict) else None
                    if isinstance(stamp, str) and re.fullmatch(r"[0-9]{8}T[0-9]{6}", stamp):
                        sample = (stamp, True)
                store.record_media_observation(service_id, revision, user_id, service["adapter_id"], sample)
            return _save_cache(service_id, user_id, revision, result)
        finally:
            state.adapters.release()

    async def collect():
        try:
            return await collect_once()
        except TimeoutError:
            if service["adapter_id"] not in {"jellyfin", "qbittorrent", "aria2"}:
                raise
            # A soft dashboard timeout detaches all waiters without canceling
            # the flight. A subsequent *hard* network/queue timeout must still
            # publish the real failure under the current account and revision.
            # Otherwise every later dashboard would restart and show pending.
            check_current()
            result = {"adapter": service["adapter_id"], "state": "unavailable"}
            if service["adapter_id"] in {"qbittorrent", "aria2"}:
                store.record_download_observation(service_id, activity_revision, user_id, None)
            else:
                store.record_media_observation(service_id, revision, user_id, service["adapter_id"], None)
            store.record_collection_status(service_id, activity_revision, result, user_id=user_id)
            return _save_cache(service_id, user_id, revision, result)

    try:
        task = state.flight(state.adapter_jobs, (service_id, user_id, revision, generation), collect, 27)
        result = await asyncio.wait_for(asyncio.shield(task), timeout=_COLLECTION_LIMIT)
    except (Busy, TimeoutError):
        result = {"adapter": service["adapter_id"], "state": "unavailable"}
        check_current()
        if service["adapter_id"] in {"qbittorrent", "aria2"}:
            store.record_download_observation(service_id, activity_revision, user_id, None)
        if service["adapter_id"] in {"jellyfin", "webmusic", "es-de"}:
            store.record_media_observation(service_id, revision, user_id, service["adapter_id"], None)
    check_current()
    store.record_collection_status(service_id, activity_revision, result, user_id=user_id)
    return dict(result)


async def _collect_jellyfin(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    return await _jellyfin(service, user_id, activity_sample=True)


async def _collect_qbittorrent(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    return await _qbittorrent(service, user_id, activity_sample=True)


async def _collect_opensubsonic(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    return await _opensubsonic(service, user_id)


def partial_music_snapshot(service: dict[str, Any], user: dict[str, Any]) -> dict[str, Any] | None:
    if service["adapter_id"] != "webmusic" or not user.get("id"):
        return None
    key = (service["id"], user["id"], service["revision"])
    partial = _PARTIAL_MUSIC.get(key)
    current = store.get_service(service["id"], user["id"])
    if (partial is None or not current or current["revision"] != service["revision"]
            or not store.can_access(current, user)
            or partial[0] != coordinator().generations.get("local-webmusic", 0)
            or time.monotonic() - partial[1] >= _COLLECTION_LIMIT):
        return None
    return dict(partial[2])


async def _collect_owned_service(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    credentials = store.load_credentials(service["id"], user_id, expected_revision=revision)
    if service["adapter_id"] == "webmusic":
        key = (service["id"], user_id, revision)
        gen = coordinator().generations.get("local-webmusic", 0)
        def partial(result):
            # Never expose private activity evidence; copy the mutable counts
            # while the same request proceeds to optional resources.
            data = {k: v for k, v in result.items() if not k.startswith("_")}
            data["counts"] = dict(data.get("counts") or {})
            _PARTIAL_MUSIC[key] = (gen, time.monotonic(), data)
        try:
            return await webmusic_data(service, credentials, user_id=user_id, activity_sample=True, on_partial=partial)
        finally:
            _PARTIAL_MUSIC.pop(key, None)
    return await aria2_data(service, credentials, observation_user=user_id)


async def _collect_esde(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    from . import esde
    return await asyncio.to_thread(esde.read_library, service.get("settings") or {}, service["id"])


async def _collect_docker(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    # This source is the local configured snapshot file or explicitly enabled socket;
    # no instance credentials or private fields are projected until ACL rechecks.
    local = await coordinator().sample(
        "local-docker", docker_collector.read_docker_result, 15,
        {"state": "unavailable", "containers": []}, retain_slot=True,
    )
    return {"adapter": "docker", **local}


async def _collect_dockcg(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    try:
        probe = await detector.probe_service(service["base_url"], "dockcg", verify_selected=True)
        return {
            "adapter": "dockcg",
            "state": probe["health_state"] if probe["reachable"] else "unreachable",
            "status_code": probe.get("status_code"),
            "scope": "web_only",
        }
    except (ValueError, httpx.HTTPError, TimeoutError):
        return {"adapter": "dockcg", "state": "unreachable", "scope": "web_only"}


async def _collect_metax(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    result: dict[str, Any] = {
        "adapter": "metax", "state": "unreachable", "scope": "identity_only",
    }
    try:
        probe = await detector.probe_service(service["base_url"], "metax", verify_selected=True)
        result.update(
            state=probe["health_state"] if probe["reachable"] else "unreachable",
            status_code=probe.get("status_code"),
        )
        if probe["matched"] and probe.get("version"):
            result["server"] = {"version": probe["version"]}
    except (ValueError, httpx.HTTPError, TimeoutError):
        pass
    return result


async def _collect_generic_http(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    probe = await detector.probe_service(service["base_url"], "generic-http", verify_selected=True)
    return {
        "adapter": "generic-http",
        "state": probe["health_state"],
        "status_code": probe.get("status_code"),
        "title": probe.get("title"),
    }


async def _collect_ziwei(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    probe=await detector.probe_service(service["base_url"],"ziwei",verify_selected=True)
    return {"adapter":"ziwei","state":probe["health_state"],"status_code":probe.get("status_code"),"scope":"identity_only"}


def _rest_value(payload: Any, expression: str) -> Any:
    if not isinstance(expression, str) or not expression.startswith("$."):
        return None
    current: Any = payload
    for segment in expression[2:].split("."):
        if not isinstance(current, dict) or segment not in current:
            return None
        current = current[segment]
    if type(current) is float and not math.isfinite(current):
        return None
    if isinstance(current, str):
        return current
    if isinstance(current, (int, float, bool)) or current is None:
        return current
    return None


async def _collect_rest_http(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    return await _rest_http(service,user_id)


async def _rest_http(service: dict[str, Any], user_id: str, credentials: dict | None = None) -> dict[str, Any]:
    settings = service.get("settings") if isinstance(service.get("settings"), dict) else {}
    path = settings.get("path", "/")
    mapping = settings.get("mapping", {})
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 256:
        return {"adapter": "rest-http", "state": "invalid_config"}
    if not isinstance(mapping, dict) or len(mapping) > 16:
        return {"adapter": "rest-http", "state": "invalid_config"}
    mode = settings.get("access_mode","public")
    if mode not in ("public","bearer","basic"):
        return {"adapter":"rest-http","state":"invalid_config"}
    verify = credentials is not None
    headers = {"Accept":"application/json"}
    if mode == "public":
        if verify:
            return {"adapter":"rest-http","state":"unsupported"}
    else:
        if credentials_blocked(_base(service)):
            return {"adapter":"rest-http","state":"http_credentials_blocked"}
        if credentials is None:
            credentials = store.load_credentials(service["id"],user_id,expected_revision=service["revision"])
        if mode == "bearer":
            token = credentials.get("token","")
            if set(credentials)!={"token"} or not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,4096}={0,4}",token):
                return {"adapter":"rest-http","state":"credentials_required"}
            headers["Authorization"] = "Bearer "+token
        else:
            username,password = credentials.get("username",""),credentials.get("password","")
            if (set(credentials)!={"username","password"} or not username or not password or ":" in username
                    or any(ord(c)<32 or ord(c)==127 for c in username+password)):
                return {"adapter":"rest-http","state":"credentials_required"}
            headers["Authorization"] = "Basic "+base64.b64encode((username+":"+password).encode("utf-8")).decode("ascii")
    try:
        client = await upstream_client(_base(service), timeout=_TIMEOUT, limit=512 * 1024, credentials=mode!="public")
        async with client:
            if verify and mode != "public":
                anonymous = await client.get(_base(service)+path, headers={"Accept":"application/json"})
                client.cookies.clear()
                if anonymous.status_code not in (401,403):
                    return {"adapter":"rest-http","state":"unsupported" if anonymous.status_code==200 else "unhealthy"}
            response = await client.get(_base(service) + path, headers=headers)
            result: dict[str, Any] = {
                "adapter": "rest-http",
                "status_code": response.status_code,
                "state": "ready" if response.status_code == 200 else ("invalid_credentials" if mode!="public" else "credentials_required") if response.status_code in (401,403) else "unhealthy",
            }
            if response.status_code != 200:
                return result
            try:
                payload = response.json()
            except (ValueError, json.JSONDecodeError):
                return {**result, "state": "invalid_response"}
            mapped = {
                str(key): _rest_value(payload, expression)
                for key, expression in mapping.items()
                if isinstance(key, str) and isinstance(expression, str)
            }
            if mode != "public":
                # Never disclose an echoed token/password or Authorization
                # header, even if the administrator selected that JSON field.
                sensitive = [credentials.get("token"),credentials.get("password"),headers.get("Authorization")]
                if mode == "basic": sensitive.append(headers["Authorization"].split(" ",1)[1])
                mapped = {k:v for k,v in mapped.items() if not isinstance(v,str)
                          or not any(secret and secret in v for secret in sensitive)}
            result["data"] = {k:v[:160] if isinstance(v,str) else v for k,v in mapped.items()}
            if mode == "public" and isinstance(payload, dict) and isinstance(payload.get("title"), str):
                result["title"] = str(payload["title"])[:160]
            return result
    except (ValueError, httpx.HTTPError, TimeoutError):
        return {"adapter": "rest-http", "state": "unreachable"}


_RUNTIME_ADAPTERS = RuntimeAdapterRegistry()


def _register_builtin_runtime_adapters() -> None:
    # This is the trusted application-owned registration point. Never derive
    # handlers from a manifest or user-provided adapter settings.
    _RUNTIME_ADAPTERS.register("jellyfin", _collect_jellyfin)
    _RUNTIME_ADAPTERS.register("qbittorrent", _collect_qbittorrent)
    _RUNTIME_ADAPTERS.register("opensubsonic", _collect_opensubsonic)
    _RUNTIME_ADAPTERS.register("aria2", _collect_owned_service)
    _RUNTIME_ADAPTERS.register("webmusic", _collect_owned_service)
    _RUNTIME_ADAPTERS.register("es-de", _collect_esde)
    _RUNTIME_ADAPTERS.register("docker", _collect_docker)
    _RUNTIME_ADAPTERS.register("dockcg", _collect_dockcg)
    _RUNTIME_ADAPTERS.register("metax", _collect_metax)
    _RUNTIME_ADAPTERS.register("generic-http", _collect_generic_http)
    _RUNTIME_ADAPTERS.register("rest-http", _collect_rest_http)
    _RUNTIME_ADAPTERS.register("ziwei", _collect_ziwei)


_register_builtin_runtime_adapters()
# Compatibility view for diagnostics and existing callers; dispatch uses the
# trusted registry directly.
_COLLECTOR_HANDLERS = _RUNTIME_ADAPTERS.as_mapping()


async def _collect_uncached(service: dict[str, Any], user_id: str, revision: int) -> dict[str, Any]:
    adapter = service["adapter_id"]
    collector = _RUNTIME_ADAPTERS.get(adapter)
    if collector is None:
        # A manifest without a runtime collector remains discoverable and can be
        # added without changing the request router.
        state = "manifest_only" if registry.plugin_registry().get(adapter) else "unknown_adapter"
        return {"adapter": adapter, "state": state}
    return await collector(service, user_id, revision)
