"""Bounded, per-user library reads on an already authenticated webMusic MCP session."""
from __future__ import annotations

import hashlib
import hmac
import json
import re

from .. import config
from .owned_services import (RpcError, _result, _tool_result, _resource_body,
                             _track_ref, _lyrics_summary, _lyrics_key,
                             _NOW, _MAX_LYRICS_ROWS)

_PAGE = 100
_MAX_PLAYLISTS = 10000
# Upstream get_playlist accepts at most 200, and offers no offset.
_DETAIL_LIMIT = 200
SHELVES = {"tracks", "albums", "recent", "playlists", "lyrics"}
def valid_source(value):
    return isinstance(value, str) and len(value) <= 120 and value.strip() == value and all(c.isprintable() for c in value)


def valid_ref(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _playlist_ref(scope, source, row):
    # Provider IDs may be private. Never expose them or accept one from a client.
    value = row.get("id") if isinstance(row, dict) else None
    if (not scope or not config.SESSION_SECRET or not isinstance(value, str) or not value
            or len(value) > 256 or value != value.strip() or not value.isprintable()):
        return None
    msg = json.dumps(["playlist-detail-v1", *scope, source, value], separators=(",", ":")).encode()
    return hmac.new(config.SESSION_SECRET.encode(), msg, hashlib.sha256).hexdigest()


def _track(row):
    if not isinstance(row, dict) or not isinstance(row.get("title"), str) or not row["title"].strip():
        return None
    artist = row.get("artist")
    return {"title": row["title"].strip()[:160], "artist": artist[:120] if isinstance(artist, str) else ""}


async def _detail(call, rows, source, ref, scope):
    # Re-resolve the opaque reference against this account's current, bounded list.
    # No persistent mapping, upstream URL, raw identifier or caller-chosen tool.
    matches = [row["id"] for row in rows[:_MAX_PLAYLISTS] if (key := _playlist_ref(scope, source, row))
               and hmac.compare_digest(key, ref)]
    if len(matches) != 1:
        raise RpcError("unavailable")
    args = {"source": source, "id": matches[0], "limit": _DETAIL_LIMIT}
    detail = _tool_result(_result(await call("tools/call", {"name": "get_playlist", "arguments": args}), "tools/call"))
    if (detail.get("source") != source or detail.get("id") != matches[0] or
            not isinstance(detail.get("tracks"), list) or len(detail["tracks"]) > _DETAIL_LIMIT or
            type(detail.get("trackCount")) is not int or detail["trackCount"] < 0):
        raise RpcError("unavailable")
    tracks = detail["tracks"]
    items = [_track(row) for row in tracks]
    if any(item is None for item in items):
        raise RpcError("unavailable")
    return {"source": source, "items": items, "next_offset": None,
            "limited": detail["trackCount"] > len(items)}


async def _lyrics_page(call, offset, key, scope):
    async def current():
        raw = _result(await call("resources/read", {"uri": _NOW}), "resources/read")
        now = _resource_body(raw, _NOW)
        return _track_ref(now.get("track")) if now.get("hasQueue") is True else None

    ref = await current()
    if ref is None:
        raise RpcError("unavailable")
    payload = _result(await call("tools/call", {"name": "get_lyrics",
                      "arguments": {"format": "lines", "source": ref[0], "id": ref[1]}}), "tools/call")
    rows = _lyrics_summary(payload, ref)
    current_key = _lyrics_key(scope, ref, rows)
    if (not current_key or not hmac.compare_digest(key, current_key)
            or offset >= len(rows) or await current() != ref):
        raise RpcError("unavailable")
    page = rows[offset:offset + _MAX_LYRICS_ROWS]
    next_offset = offset + len(page)
    return {"lyrics_ref": current_key, "lyrics_total": len(rows), "offset": offset, "lyrics": page,
            "next_offset": next_offset if next_offset < len(rows) else None}


async def read_page(call, shelf: str, offset: int, source: str, detail_ref: str = "", *, scope=None) -> dict:
    if (shelf not in SHELVES or type(offset) is not int or not 0 <= offset <= (100000 if shelf == "lyrics" else 10000)
            or not valid_source(source)):
        raise ValueError("invalid library query")
    if shelf == "lyrics":
        if source or not valid_ref(detail_ref) or not scope:
            raise ValueError("invalid lyrics query")
        return await _lyrics_page(call, offset, detail_ref, scope)
    if ((offset and (shelf not in {"tracks", "albums", "playlists"} or not source))
            or (detail_ref and (shelf != "playlists" or offset or not source or not valid_ref(detail_ref) or not scope))):
        raise ValueError("invalid library query")
    args = {"source": source} if source else {}
    if shelf == "recent":
        tool, key = "get_recent_played", "tracks"
        args["limit"] = _PAGE
    elif shelf == "playlists":
        tool, key = "list_playlists", "playlists"
    else:
        tool, key = "get_source_library", shelf
        args.update(kind=shelf, offset=offset, limit=_PAGE)
    raw = _tool_result(_result(await call("tools/call", {"name": tool, "arguments": args}), "tools/call"))
    actual = raw.get("source")
    if not actual or not valid_source(actual) or (source and actual != source):
        raise RpcError("unavailable")
    paged = shelf in {"tracks", "albums"}
    if paged and (raw.get("kind") != shelf or type(raw.get("more")) is not bool):
        raise RpcError("unavailable")
    # get_source_library omits the array when empty; recent/playlists explicitly return [].
    rows = raw.get(key, [] if paged else None)
    if not isinstance(rows, list) or (paged and not rows and raw["more"]):
        raise RpcError("unavailable")
    if detail_ref:
        return await _detail(call, rows, actual, detail_ref, scope)
    items = []
    title_key = "title" if key == "tracks" else "name"
    if shelf == "playlists":
        # Upstream returns the whole list without an offset parameter. Slice
        # only the requested bounded window from the live account's response.
        page_rows = rows[offset:min(offset + _PAGE, _MAX_PLAYLISTS)]
    else:
        page_rows = rows[:_PAGE]
    for r in page_rows:
        if not isinstance(r, dict):
            continue
        title, artist = r.get(title_key), r.get("artist")
        if isinstance(title, str) and title.strip():
            item = {"title": title.strip()[:160], "artist": artist[:120] if isinstance(artist, str) else ""}
            if shelf == "playlists" and (ref := _playlist_ref(scope, actual, r)):
                item["detail_ref"] = ref
            items.append(item)
    count = len(page_rows)
    # The bridge caps each projection at limit; a completely full result may have more
    # even if the provider returned more=false for a larger internal page.
    more = paged and count > 0 and (raw["more"] or count == _PAGE)
    if shelf == "playlists":
        next_offset = offset + count
        return {"source": actual, "items": items,
                "next_offset": next_offset if count and next_offset < min(len(rows), _MAX_PLAYLISTS) else None,
                "limited": len(rows) > _MAX_PLAYLISTS}
    return {"source": actual, "items": items,
            "next_offset": offset + count if more and offset + count <= 10000 else None,
            "limited": bool((more and offset + count > 10000) or (not paged and len(rows) >= _PAGE))}
