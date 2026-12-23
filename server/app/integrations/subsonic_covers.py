"""Bounded, process-local cover IDs issued by an authorized music collection."""
from __future__ import annotations

from collections import OrderedDict
from hashlib import sha256
import re
from time import monotonic

_ALBUM_LIMIT = 8
_SCOPE_LIMIT = 256
_TTL = 30
_RESOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_BROWSE_ID = re.compile(r"os-[a-f0-9]{64}")
_SCOPES: OrderedDict[tuple[str, str], tuple[int, float, dict[str, str]]] = OrderedDict()


def _key(service: dict, user_id: str) -> tuple[str, str]:
    return service["id"], user_id


def clear_scope(service: dict, user_id: str) -> None:
    key = _key(service, user_id)
    existing = _SCOPES.get(key)
    if existing is not None and existing[0] <= service["revision"]:
        _SCOPES.pop(key, None)


def clear_service(service_id: str, user_id: str | None = None) -> None:
    for key in [key for key in _SCOPES if key[0] == service_id and (user_id is None or key[1] == user_id)]:
        _SCOPES.pop(key, None)


def project_media(service: dict, user_id: str, rows: list, *, issue_covers: bool,
                  now_playing: dict | None = None) -> tuple[list[dict[str, str]], str | None]:
    """Issue at most eight album covers and one cover from the caller's current track.

    now_playing must come from the already account-filtered getNowPlaying result.
    Media IDs are lookup keys, not authorization. No image, secret or URL is stored.
    """
    projected = []
    allowed = {}
    revision = service["revision"]
    key = _key(service, user_id)
    if issue_covers:
        existing = _SCOPES.get(key)
        if existing is not None and existing[0] > revision:
            issue_covers = False  # A delayed collection must not replace a newer revision's list.

    def cover_path(cover: object) -> str | None:
        if not (issue_covers and isinstance(cover, str) and _RESOURCE_ID.fullmatch(cover)):
            return None
        digest = sha256(f"{service['id']}\x00{user_id}\x00{revision}\x00{cover}".encode()).hexdigest()
        media_id = "os-" + digest
        allowed[media_id] = cover
        return f"/api/services/{service['id']}/media/{media_id}"

    for album in rows[:_ALBUM_LIMIT]:
        if not isinstance(album, dict):
            continue
        row = {"title": str(album.get("name") or "")[:120], "artist": str(album.get("artist") or "")[:100]}
        image = cover_path(album.get("coverArt"))
        if image:
            row["img"] = image
        projected.append(row)

    playing_image = None
    if now_playing:
        track_id, title = now_playing.get("id"), now_playing.get("title")
        if (isinstance(track_id, str) and _RESOURCE_ID.fullmatch(track_id)
                and isinstance(title, str) and title.strip()
                and now_playing.get("type") in (None, "music")
                and all(now_playing.get(flag) is None or now_playing[flag] is False for flag in ("isDir", "isVideo"))):
            # Existing fixed getCoverArt proxy consumes only IDs; no raw URL/path is accepted.
            playing_image = cover_path(now_playing.get("coverArt"))

    if issue_covers:
        clear_scope(service, user_id)
        if allowed:
            _SCOPES[key] = (revision, monotonic() + _TTL, allowed)
            while len(_SCOPES) > _SCOPE_LIMIT:
                _SCOPES.popitem(last=False)
    return projected, playing_image


def indexed_album_cover(album_id: object, albums: list, projected: list) -> str | None:
    """Reuse an issued cover only for one unambiguous album in this collection."""
    if not isinstance(album_id, str) or not _RESOURCE_ID.fullmatch(album_id):
        return None
    matches = [view for album, view in zip(albums, projected, strict=True) if album.get("id") == album_id]
    return matches[0].get("img") if len(matches) == 1 else None


def resolve_cover(service: dict, user_id: str, media_id: str) -> str | None:
    if not _BROWSE_ID.fullmatch(media_id):
        return None
    key = _key(service, user_id)
    scope = _SCOPES.get(key)
    if scope is None or scope[0] != service["revision"]:
        return None
    if monotonic() >= scope[1]:
        _SCOPES.pop(key, None)
        return None
    return scope[2].get(media_id)
