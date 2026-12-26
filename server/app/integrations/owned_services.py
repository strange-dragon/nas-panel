"""Read-only Aria2 JSON-RPC and webMusic MCP integration.

Only fixed methods/resources are sent; no upstream path, credentials or raw payload
is exposed. Aria2 is a shared RPC instance, while webMusic uses per-user tokens.
"""
from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict
from hashlib import sha256
import hmac
import json
import math
import re
import time
from typing import Any, Callable

import httpx

from .. import config
from .download_sample import WindowSample, progress_percent
from .upstream import credentials_blocked, upstream_client

_TIMEOUT = httpx.Timeout(5.0, connect=3.0)


class RpcError(Exception):
    def __init__(self, state: str):
        self.state = state


def _result(response: httpx.Response, request_id: str) -> Any:
    if response.status_code in (401, 403):
        raise RpcError("invalid_credentials")
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0" or payload.get("id") != request_id:
        raise RpcError("unhealthy")
    if "error" in payload:
        error = payload["error"]
        if isinstance(error, dict) and error.get("message") == "Unauthorized":
            raise RpcError("invalid_credentials")
        raise RpcError("unhealthy")
    if response.status_code != 200 or "result" not in payload:
        raise RpcError("unhealthy")
    return payload["result"]


def _int(value: Any) -> int:
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]{1,20}", str(value)):
        raise RpcError("unhealthy")
    return int(value)


def _text(value: Any, length: int) -> str:
    return value[:length] if isinstance(value, str) else ""


def _task(row: dict) -> dict:
    gid = row.get("gid")
    if not isinstance(gid, str) or not re.fullmatch(r"[a-fA-F0-9]{16}", gid):
        raise RpcError("unhealthy")
    total, done = _int(row.get("totalLength")), _int(row.get("completedLength"))
    status = row.get("status")
    if status not in {"active", "waiting", "paused", "error", "complete", "removed"}:
        raise RpcError("unhealthy")
    torrent = row.get("bittorrent")
    info = torrent.get("info") if isinstance(torrent, dict) else None
    name = _text(info.get("name"), 512) if isinstance(info, dict) else ""
    files = row.get("files")
    if not name and isinstance(files, list) and files and isinstance(files[0], dict):
        name = _text(files[0].get("path"), 4096)
    # Never reveal directories or download URLs (including URI authentication).
    name = re.split(r"[/\\]", name)[-1][:120] if name else "下载任务"
    return {"id": gid, "name": name or "下载任务", "status": status,
            "progress": progress_percent(done / total) if total else 0,
            "speed": round(_int(row.get("downloadSpeed")) / (1024 * 1024), 2),
            "size": f"{total / 1e9:.1f} GB", "active": status == "active"}


_ARIA_ACTIVITY_CURSORS: OrderedDict[tuple[str, str], tuple[int, int, int]] = OrderedDict()


def _aria_page_offsets(service, user_id, counts):
    """Rotate two capped supplemental banks per authorized account/revision."""
    key = (service["id"], user_id)
    revision = service.get("activity_revision",service["revision"])
    last = _ARIA_ACTIVITY_CURSORS.pop(key, None)
    offsets, following = [], []
    for i, bank in enumerate(("waiting", "stopped"), 1):
        offset = last[i] if last and last[0] == revision and last[i] < counts[bank] else 8
        offsets.append(offset)
        following.append(offset + 120 if offset + 120 < counts[bank] else 8)
    _ARIA_ACTIVITY_CURSORS[key] = (revision, *following)
    if len(_ARIA_ACTIVITY_CURSORS) > 256:
        _ARIA_ACTIVITY_CURSORS.popitem(last=False)
    return offsets


async def _aria_activity(call, active, waiting, stopped, counts, offsets, *, ordered=False):
    """Collect private ID/status evidence independently of the eight visible rows."""
    # tellActive has no native paging; transport already caps its response bytes.
    # For an actual backlog, read one extra compact page per bank, never file paths.
    async def extra(method, offset, needed):
        if not needed:
            return []
        try:
            async with asyncio.timeout(1):
                page = await call(method, [offset, 120, ["gid", "status"]])
                return page if isinstance(page, list) and len(page) <= 120 else []
        except (RpcError, httpx.HTTPError, ValueError, TypeError, TimeoutError):
            # Missing optional evidence cannot certify a transition. Keep the
            # independently valid preview and other bank available.
            return []
    w, s = await asyncio.gather(extra("tellWaiting", offsets[0], len(waiting) == 8 and counts["waiting"] > 8),
                                extra("tellStopped", -1 - offsets[1], len(stopped) == 8 and counts["stopped"] > 8))
    partial = (counts["waiting"] > len(waiting)+len(w) or counts["stopped"] > len(stopped)+len(s)
               or bool(w) and offsets[0] != len(waiting) or bool(s) and offsets[1] != len(stopped))
    forgotten = set()
    observations = WindowSample(partial=partial, forgotten=forgotten)
    # A task can move between banks while separate RPC reads are in flight.
    # A single valid terminal result corroborates a previous unfinished sample.
    # Never infer completion from an error, removal, duplicate within a bank,
    # unknown state, mere absence, or from an unseen already-complete task.
    for rows, allowed in ((active, {"active"}), (waiting + w, {"waiting", "paused"}),
                          (stopped + s, {"complete", "error", "removed"})):
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            gid, state = row.get("gid"), row.get("status")
            if not isinstance(gid, str) or not re.fullmatch(r"[a-fA-F0-9]{16}", gid):
                continue
            gid = gid.lower()
            if gid in seen or not isinstance(state,str) or state not in allowed or state in {"error", "removed"}:
                forgotten.add(gid)
                observations.pop(gid,None)
            elif gid not in forgotten:
                observations[gid] = state == "complete"
            seen.add(gid)
    if ordered:
        # Only these earlier banks finished *before* the stopped request began.
        # Supplementary waiting pages are concurrent and give no such proof.
        for rows, allowed in ((active,{"active"}),(waiting,{"waiting","paused"})):
            for row in rows:
                if isinstance(row,dict) and isinstance(row.get("status"),str) and row["status"] in allowed:
                    gid=row.get("gid")
                    if isinstance(gid,str) and observations.get(gid.lower()) is True:
                        observations.crossed.add(gid.lower())
    return observations


def _global_sample(stat, version):
    if not isinstance(stat,dict):
        raise RpcError("unhealthy")
    return ({"version":version,"download_speed":_int(stat.get("downloadSpeed")),
             "upload_speed":_int(stat.get("uploadSpeed"))},
            {"downloading":_int(stat.get("numActive")),"waiting":_int(stat.get("numWaiting")),
             "stopped":_int(stat.get("numStopped"))})


def _coherent_counts(counts,server,active,waiting,stopped,observation):
    # tellActive is an unpaginated, byte-capped response, unlike the eight
    # displayed rows or either truncated bank. Never equate preview length
    # with a global count. Reconcile only IDs actually observed crossing.
    def ids(rows,allowed):
        result=set()
        for row in rows:
            if (not isinstance(row,dict) or not isinstance(row.get("status"),str)
                    or row["status"] not in allowed or not isinstance(row.get("gid"),str)
                    or not re.fullmatch(r"[a-fA-F0-9]{16}",row["gid"])):
                raise RpcError("unhealthy")
            gid=row["gid"].lower()
            if gid in result:
                raise RpcError("unhealthy")
            result.add(gid)
        return result
    a=ids(active,{"active"})
    w=ids(waiting,{"waiting","paused"})
    s=ids(stopped,{"complete","error","removed"})
    # A compact supplemental observation can corroborate a terminal entry
    # outside the small displayed stopped page. Ambiguous/forgotten IDs cannot
    # authorize guessing the exact aggregate.
    terminal=s|{gid for gid,done in (observation or {}).items() if done is True}
    if observation is not None and set(observation.forgotten) & ((a|w)-terminal):
        return False
    if (a & w) - terminal:
        # Concurrent waiting and active reads have no trustworthy order.
        return False
    a-=terminal;w-=terminal
    if len(a)!=counts["downloading"] or len(w)>counts["waiting"] or len(s)>counts["stopped"]:
        return False
    return bool(counts["downloading"] or not (server["download_speed"] or server["upload_speed"]))


async def aria2_data(service: dict, credentials: dict, *, verify_only: bool = False,
                     observation_user: str | tuple | None = None, read_guard=None, observation_only=False) -> dict:
    result = {"adapter": "aria2", "state": "credentials_required"}
    token = credentials.get("token")
    if not token:
        return result
    base = service["base_url"].rstrip("/")
    if credentials_blocked(base):
        return {**result, "state": "http_credentials_blocked"}
    endpoint = base if base.endswith("/jsonrpc") else base + "/jsonrpc"
    try:
        async with await upstream_client(base, timeout=_TIMEOUT, credentials=True) as client:
            async def call(method, params=()):
                if read_guard: read_guard()
                response = await client.post(endpoint, json={
                    "jsonrpc": "2.0", "id": method, "method": "aria2." + method,
                    "params": ["token:" + token, *params]})
                return _result(response, method)

            version = await call("getVersion")
            if not isinstance(version, dict) or not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", _text(version.get("version"), 80)) or not isinstance(version.get("enabledFeatures"), list):
                raise RpcError("unhealthy")
            server, counts = _global_sample(await call("getGlobalStat"), version["version"])
            if verify_only:
                return {**result, "state": "healthy", "account_state": "ready"}
            keys = ["gid", "status"] if observation_only else ["gid", "status", "totalLength", "completedLength", "downloadSpeed", "files", "bittorrent"]
            # Read the terminal bank last for both the preview and observation:
            # a single task can move while the non-atomic RPC calls are in flight.
            active, waiting = await asyncio.gather(call("tellActive",[keys]),call("tellWaiting",[0,8,keys]))
            stopped = await call("tellStopped",[-1,8,keys])
            if not all(isinstance(rows, list) for rows in (active, waiting, stopped)):
                raise RpcError("unhealthy")
            if observation_only:
                offsets = _aria_page_offsets(service, observation_user, counts)
                obs = await _aria_activity(call, active, waiting, stopped, counts, offsets, ordered=True)
                return {"state": "healthy", "_download_observation": obs}
            # Preserve its original position but project the authoritative terminal
            # record in full (name, bytes and speed); do not combine partial rows.
            preview = {}
            for group, allowed in ((active,{"active"}),(waiting,{"waiting","paused"}),(stopped,{"complete","error","removed"})):
                for item in group[:8]:
                    if not isinstance(item, dict) or not isinstance(item.get("status"),str) or item["status"] not in allowed:
                        raise RpcError("unhealthy")
                    row = _task(item)
                    preview[row["id"].lower()] = row
            obs = None
            if observation_user:
                offsets = _aria_page_offsets(service, observation_user, counts)
                obs = await _aria_activity(call, active, waiting, stopped, counts, offsets, ordered=True)
                result["_download_observation"] = obs
                # A compact terminal entry outside the preview has no verified byte
                # counts. Drop the obsolete active row instead of fabricating them.
                preview = {gid:row for gid,row in preview.items() if row["status"] in {"complete","error","removed"}
                           or not (obs.get(gid) is True or gid in obs.forgotten)}
            rows = list(preview.values())
            # The first counters were only traversal bounds. They cannot be
            # published with a terminal task observed *after* that read.
            try:
                async with asyncio.timeout(1.5):
                    latest_server, latest_counts = _global_sample(await call("getGlobalStat"),version["version"])
                coherent = _coherent_counts(latest_counts,latest_server,active,waiting,stopped,obs)
            except RpcError as exc:
                if exc.state == "invalid_credentials":
                    return {"adapter":"aria2","state":exc.state}
                coherent = False
            except (httpx.HTTPError,ValueError,TypeError,TimeoutError):
                coherent = False
            if not coherent:
                # Keep separately proven completion evidence; leave summary
                # absent so neither cards nor totals guess zero or stale speed.
                return {**result,"state":"partial","recent":rows,"scope":"shared_instance",
                        "statistics_state":"partial"}
            return {**result, "state": "healthy", "server": latest_server, "counts": latest_counts,
                    "recent": rows, "scope": "shared_instance"}

    except RpcError as exc:
        return {**result, "state": exc.state}
    except (httpx.HTTPError, TimeoutError):
        return {**result, "state": "unreachable"}
    except (ValueError, TypeError, AttributeError):
        return {**result, "state": "unhealthy"}


_MCP_VERSION = "2025-03-26"
_NOW = "ypm://now-playing"
_QUEUE = "ypm://queue"
_MAX_QUEUE_ROWS = 50
_MAX_LYRICS_ROWS = 300  # Preview / explicit continuation page, not document limit.


def _resource_body(resource: Any, uri: str) -> dict:
    contents = resource.get("contents") if isinstance(resource, dict) else None
    if not isinstance(contents, list) or len(contents) != 1:
        raise RpcError("unhealthy")
    entry = contents[0]
    if not isinstance(entry, dict) or entry.get("uri") != uri or entry.get("mimeType") != "application/json":
        raise RpcError("unhealthy")
    text = entry.get("text")
    if not isinstance(text, str) or len(text) > 512 * 1024:
        raise RpcError("unhealthy")
    body = json.loads(text)
    if not isinstance(body, dict):
        raise RpcError("unhealthy")
    return body


def _bounded_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(float(value)) or value < 0 or value > 86_400_000:
        return None
    if isinstance(value, int) or value.is_integer():
        return int(value)
    return round(float(value), 3)


_ART_LIMIT = 512 * 1024


def _track_ref(track: Any) -> tuple[str, str] | None:
    if not isinstance(track, dict):
        return None
    source, tid = track.get("source"), track.get("id")
    if not isinstance(source, str) or not 0 < len(source.strip()) <= 120:
        return None
    if type(tid) not in (str, int) or not 0 < len(str(tid).strip()) <= 256:
        return None
    return source.strip(), str(tid).strip()


def _art_id(track: Any, service: dict, user_id: str) -> str | None:
    """Bind an opaque local cover ID to this instance, user, revision and source track."""
    if not isinstance(track, dict) or track.get("hasArtwork") is not True or not user_id:
        return None
    source, tid = track.get("source"), track.get("id")
    if not isinstance(source, str) or not 0 < len(source) <= 120:
        return None
    if type(tid) not in (str, int) or not 0 < len(str(tid)) <= 256:
        return None
    key = json.dumps([service["id"], service["revision"], user_id, source, tid], separators=(",", ":"))
    return "wm-" + sha256(key.encode()).hexdigest()


def _art_attachment(payload: Any, service: dict, user_id: str, media_id: str) -> tuple[bytes, str] | None:
    if not isinstance(payload, dict) or payload.get("isError") is True:
        return None
    items = payload.get("content")
    if not isinstance(items, list) or len(items) != 2 or not all(isinstance(x, dict) for x in items):
        return None
    info, image = items
    if info.get("type") != "text" or not isinstance(info.get("text"), str) or len(info["text"]) > 64 * 1024:
        return None
    now = json.loads(info["text"])
    if not isinstance(now, dict) or now.get("hasQueue") is not True or _art_id(now.get("track"), service, user_id) != media_id:
        return None  # A track change while the browser fetches a cover must not show the wrong one.
    kind, data = image.get("mimeType"), image.get("data")
    if image.get("type") != "image" or kind not in ("image/png", "image/jpeg") or not isinstance(data, str):
        return None
    if not 0 < len(data) <= 4 * ((_ART_LIMIT + 2) // 3):
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        return None
    signature = b"\x89PNG\r\n\x1a\n" if kind == "image/png" else b"\xff\xd8\xff"
    return (raw, kind) if len(raw) <= _ART_LIMIT and raw.startswith(signature) else None


def _now_summary(resource: Any, service: dict, user_id: str) -> tuple[list[dict], int]:
    body = _resource_body(resource, _NOW)
    if not isinstance(body.get("hasQueue"), bool) or not isinstance(body.get("playing"), bool):
        raise RpcError("unhealthy")
    count = _int(body.get("queueLength"))
    if not body["hasQueue"]:
        return [], count
    track = body.get("track")
    if not isinstance(track, dict) or not _text(track.get("title"), 120):
        raise RpcError("unhealthy")
    rows = [{"title": _text(track["title"], 120), "artist": _text(track.get("artist"), 100),
             "album": _text(track.get("album"), 120), "playing": body["playing"]}]
    position, duration = body.get("position"), body.get("duration")
    if (type(position) in (int, float) and type(duration) in (int, float)
            and 0 <= position <= duration <= 604800 and duration > 0):
        # MCP position/duration are seconds, not track-model milliseconds. Preserve the
        # observation time through cache hits so the browser never restarts a stale clock.
        rows[0]["timing"] = {"position": position, "duration": duration, "sample_ms": time.time_ns() // 1_000_000}
    media_id = _art_id(track, service, user_id)
    if media_id:
        rows[0]["img"] = f"/api/services/{service['id']}/media/{media_id}"
    return rows, count


def _queue_summary(resource: Any, current_track: Any = None) -> tuple[list[dict], int]:
    body = _resource_body(resource, _QUEUE)
    count = _int(body.get("total"))
    tracks = body.get("tracks")
    if not isinstance(tracks, list):
        raise RpcError("unhealthy")
    # Validate the marked track even outside the bounded preview, then
    # center the preview on the current entry rather than always index zero.
    current_indices = [i for i, item in enumerate(tracks)
                       if isinstance(item, dict) and item.get("current") is True]
    if len(current_indices) > 1:
        raise RpcError("unhealthy")
    start = 0
    if current_indices and current_indices[0] >= _MAX_QUEUE_ROWS:
        start = min(current_indices[0] - _MAX_QUEUE_ROWS // 2, max(0, len(tracks) - _MAX_QUEUE_ROWS))
    rows = []
    for track in tracks[start:start + _MAX_QUEUE_ROWS]:
        if not isinstance(track, dict):
            continue
        title = _text(track.get("title"), 120).strip()
        if not title:
            continue
        if track.get("current") is True and current_track is not None:
            ref = _track_ref(track)
            if (ref and ref != _track_ref(current_track)) or title != _text(current_track.get("title"), 120).strip():
                raise RpcError("unavailable")
        row = {"title": title, "artist": _text(track.get("artist"), 100).strip(),
               "album": _text(track.get("album"), 120).strip()}
        if isinstance(track.get("current"), bool):
            row["current"] = track["current"]
        duration = _bounded_number(track.get("duration"))
        if duration is not None:
            row["duration"] = duration
        rows.append(row)
    return rows, count


def _tool_result(payload: Any) -> dict:
    if not isinstance(payload, dict) or payload.get("isError") is True:
        raise RpcError("unhealthy")
    content = payload.get("content")
    if not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict):
        raise RpcError("unhealthy")
    entry = content[0]
    if entry.get("type") != "text" or not isinstance(entry.get("text"), str) or len(entry["text"]) > 512 * 1024:
        raise RpcError("unhealthy")
    body = json.loads(entry["text"])
    if not isinstance(body, dict):
        raise RpcError("unhealthy")
    return body


def _lyrics_summary(payload: Any, expected: tuple[str, str]) -> list[dict]:
    body = _tool_result(payload)
    if _track_ref(body) != expected:
        raise RpcError("unavailable")
    lines = body.get("lines")
    if not isinstance(lines, list):
        raise RpcError("unhealthy")
    rows = []
    # The pinned MCP transport already bounds the entire document to 512 KiB.
    # Project all valid rows once; the snapshot still contains only a small
    # preview and an opaque continuation key, never the entire long document.
    for line in lines:
        if not isinstance(line, dict):
            continue
        text = _text(line.get("text"), 1_000).strip()
        if not text:
            continue
        row = {"text": text}
        translation = _text(line.get("translation"), 1_000).strip()
        if translation:
            row["translation"] = translation
        start = line.get("startMs")
        if isinstance(start, int) and not isinstance(start, bool) and 0 <= start <= 86_400_000:
            row["startMs"] = start
        rows.append(row)
    return rows


def _lyrics_key(scope, ref, rows):
    if not scope or not config.SESSION_SECRET:
        return None
    # Bind every requested page to the same current song, exact sanitized
    # document, per-user credentials/service revision. No raw track IDs leave
    # the server and an old page selector cannot request another song.
    document = sha256(json.dumps(rows, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()
    msg = json.dumps(["mcp-current-lyrics-v1", *scope, ref, document], separators=(",", ":")).encode()
    return hmac.new(config.SESSION_SECRET.encode(), msg, sha256).hexdigest()


async def webmusic_data(service: dict, credentials: dict, *, verify_only: bool = False,
                        user_id: str = "", artwork_id: str | None = None,
                        library: tuple[str, int, str] | tuple[str, int, str, str] | None = None, activity_sample: bool = False,
                        on_partial: Callable[[dict], None] | None = None) -> dict:
    result = {"adapter": "webmusic", "state": "credentials_required", "now_state": "unavailable",
              "queue_state": "unavailable", "lyrics_state": "unavailable"}
    token = credentials.get("token")
    if not token:
        return result
    # No shared MCP-token mode: bridge runs against the authenticated upstream user.
    if service.get("credential_mode") != "per-user":
        return {**result, "state": "unhealthy"}
    base = service["base_url"].rstrip("/")
    if credentials_blocked(base):
        return {**result, "state": "http_credentials_blocked"}
    endpoint = base + "/mcp"
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"}
    authenticated = False
    try:
        async with await upstream_client(base, timeout=_TIMEOUT, limit=768 * 1024 if artwork_id else 512 * 1024, credentials=True) as client:
            async def call(method, parameters):
                return await client.post(endpoint, headers=headers, json={
                    "jsonrpc": "2.0", "id": method, "method": method, "params": parameters})
            try:
                response = await call("initialize", {"protocolVersion": _MCP_VERSION,
                    "capabilities": {}, "clientInfo": {"name": "nas-panel", "version": "1.0"}})
                initialized = _result(response, "initialize")
                session = response.headers.get("mcp-session-id", "")
                if not isinstance(initialized, dict) or not re.fullmatch(r"[A-Za-z0-9._~-]{1,256}", session):
                    raise RpcError("unhealthy")
                version = initialized.get("protocolVersion")
                if version not in (_MCP_VERSION, "2024-11-05"):
                    raise RpcError("unhealthy")
                # Close even if the server identity or subsequent handshake is invalid.
                headers.update({"Mcp-Session-Id": session, "MCP-Protocol-Version": version})
                info = initialized.get("serverInfo")
                if not isinstance(info, dict):
                    raise RpcError("unhealthy")
                # Accept the current webMusic identity and the upstream legacy
                # YesPlayMusic name; do not couple health to one branding string.
                service_name = _text(info.get("name"), 80).strip().lower().replace("-", "").replace("_", "")
                if service_name not in {"webmusic", "yesplaymusic"} or not _text(info.get("version"), 80).endswith("-web"):
                    raise RpcError("unhealthy")
                initialized_response = await client.post(endpoint, headers=headers, json={
                    "jsonrpc": "2.0", "method": "notifications/initialized"})
                if initialized_response.status_code != 202:
                    raise RpcError("unhealthy")
                authenticated = True
                result.update(state="healthy", account_state="ready")
                if library is not None:
                    from .music_library import read_page
                    async with asyncio.timeout(6):
                        scope = (user_id, service.get("id"), service.get("revision")) if user_id else None
                        page = await read_page(call, *library, scope=scope)
                    return {"state": "ready", "page": page}
                if artwork_id:
                    # One fixed, read-only MCP call; never accept provider URLs, filesystem paths,
                    # or user-specified arguments. The normal snapshot never includes image bytes.
                    async with asyncio.timeout(5):
                        payload = _result(await call("tools/call", {"name": "get_now_playing",
                            "arguments": {"includeArtwork": True}}), "tools/call")
                        return {"artwork": _art_attachment(payload, service, user_id, artwork_id)}
                if not verify_only:
                    # Browser may be offline; bound the wait and close the MCP session.
                    # Queue and lyrics are read-only MCP capabilities. Each optional
                    # resource is isolated so a provider-specific failure never hides
                    # the authenticated account or the current-track summary.
                    async with asyncio.timeout(5):
                        payload = _result(await call("resources/read", {"uri": _NOW}), "resources/read")
                        rows, count = _now_summary(payload, service, user_id)
                        track = _resource_body(payload, _NOW).get("track") if rows else None
                        ref = _track_ref(track)
                        result.update(now=rows, now_state="ready", counts={"queue_length": count})
                        if activity_sample and ref and rows:
                            # Opaque, in-memory-only evidence; strip before cache or API.
                            marker = sha256(json.dumps(ref, separators=(",", ":")).encode()).hexdigest()
                            result["_media_observation"] = (marker, rows[0]["playing"] is True)
                        if on_partial:
                            on_partial(result)
                        try:
                            queue_payload = _result(await call("resources/read", {"uri": _QUEUE}), "resources/read")
                            queue, queue_count = _queue_summary(queue_payload, track)
                            result.update(queue=queue, queue_state="ready")
                            result["counts"]["queue_length"] = queue_count
                        except (RpcError, ValueError, TypeError, AttributeError, KeyError, httpx.HTTPError):
                            result["queue_state"] = "unavailable"
                        if on_partial:
                            on_partial(result)
                        try:
                            if ref is None:
                                return result
                            lyrics_payload = _result(await call("tools/call", {
                                "name": "get_lyrics", "arguments": {
                                    "format": "lines", "source": ref[0], "id": ref[1]}}), "tools/call")
                            lyrics = _lyrics_summary(lyrics_payload, ref)
                            result.update(lyrics=lyrics[:_MAX_LYRICS_ROWS], lyrics_total=len(lyrics), lyrics_state="ready")
                            if len(lyrics) > _MAX_LYRICS_ROWS and user_id:
                                scope = (user_id, service.get("id"), service.get("revision"))
                                key = _lyrics_key(scope, ref, lyrics)
                                if key:
                                    result["lyrics_ref"] = key
                        except (RpcError, ValueError, TypeError, AttributeError, KeyError, httpx.HTTPError):
                            result["lyrics_state"] = "unavailable"
                return result
            finally:
                if "Mcp-Session-Id" in headers:
                    try:
                        async with asyncio.timeout(2):
                            await client.delete(endpoint, headers=headers)
                    except (httpx.HTTPError, TimeoutError):
                        pass
    except (RpcError, httpx.HTTPError, TimeoutError, ValueError, TypeError, AttributeError, KeyError) as exc:
        if authenticated:
            # Authentication succeeded independently of the browser bridge.
            return result
        state = exc.state if isinstance(exc, RpcError) else "unreachable" if isinstance(exc, (httpx.HTTPError, TimeoutError)) else "unhealthy"
        return {**result, "state": state}
