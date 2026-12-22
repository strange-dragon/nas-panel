"""Bounded, per-user library reads on an already authenticated webMusic MCP session."""
from __future__ import annotations

from .owned_services import RpcError, _result, _tool_result

_PAGE = 100
SHELVES = {"tracks", "albums", "recent", "playlists"}
def valid_source(value):
    return isinstance(value, str) and len(value) <= 120 and value.strip() == value and all(c.isprintable() for c in value)


async def read_page(call, shelf: str, offset: int, source: str) -> dict:
    if (shelf not in SHELVES or type(offset) is not int or not 0 <= offset <= 10000 or
            (offset and (shelf not in {"tracks", "albums"} or not source)) or not valid_source(source)):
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
    items = []
    title_key = "title" if key == "tracks" else "name"
    for r in rows[:_PAGE]:
        if not isinstance(r, dict):
            continue
        title, artist = r.get(title_key), r.get("artist")
        if isinstance(title, str) and title.strip():
            items.append({"title": title.strip()[:160], "artist": artist[:120] if isinstance(artist, str) else ""})
    count = min(len(rows), _PAGE)
    # The bridge caps each projection at limit; a completely full result may have more
    # even if the provider returned more=false for a larger internal page.
    more = paged and count > 0 and (raw["more"] or count == _PAGE)
    return {"source": actual, "items": items,
            "next_offset": offset + count if more and offset + count <= 10000 else None,
            "limited": bool((more and offset + count > 10000) or (not paged and len(rows) >= _PAGE))}
