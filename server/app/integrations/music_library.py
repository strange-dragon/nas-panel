"""Bounded, per-user library reads on an already authenticated webMusic MCP session."""
from __future__ import annotations

import hashlib
import hmac
import json
import re

from .. import config
from .owned_services import RpcError, _result, _tool_result

_PAGE = 100
# Upstream get_playlist accepts at most 200, and offers no offset.
_DETAIL_LIMIT = 200
SHELVES = {"tracks", "albums", "recent", "playlists"}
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
    matches = [row["id"] for row in rows[:_PAGE] if (key := _playlist_ref(scope, source, row))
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


async def read_page(call, shelf: str, offset: int, source: str, detail_ref: str = "", *, scope=None) -> dict:
    if (shelf not in SHELVES or type(offset) is not int or not 0 <= offset <= 10000 or
            (offset and (shelf not in {"tracks", "albums"} or not source)) or not valid_source(source) or
            (detail_ref and (shelf != "playlists" or not source or not valid_ref(detail_ref) or not scope))):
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
    for r in rows[:_PAGE]:
        if not isinstance(r, dict):
            continue
        title, artist = r.get(title_key), r.get("artist")
        if isinstance(title, str) and title.strip():
            item = {"title": title.strip()[:160], "artist": artist[:120] if isinstance(artist, str) else ""}
            if shelf == "playlists" and (ref := _playlist_ref(scope, actual, r)):
                item["detail_ref"] = ref
            items.append(item)
    count = min(len(rows), _PAGE)
    # The bridge caps each projection at limit; a completely full result may have more
    # even if the provider returned more=false for a larger internal page.
    more = paged and count > 0 and (raw["more"] or count == _PAGE)
    return {"source": actual, "items": items,
            "next_offset": offset + count if more and offset + count <= 10000 else None,
            "limited": bool((more and offset + count > 10000) or (not paged and len(rows) >= _PAGE))}
