"""Read-only, account-scoped evidence of a completed download visible in Jellyfin.

Mappings are administrator-reviewed POSIX paths as seen by each upstream.
No filesystem access, title matching, automatic scan or raw paths in responses.
"""
from __future__ import annotations

import re
import httpx

from .runtime import _jellyfin_id
from .jellyfin_auth import media_headers
from .upstream import credentials_blocked, upstream_client

MAX_TASKS = 4
MAX_FILES = 32
MAX_ITEMS = 100
_MEDIA = re.compile(r"\.(?:mkv|mp4|m4v|avi|mov|webm|ts|m2ts|mpg|mpeg|wmv|flv)$", re.I)


def path_parts(value, *, absolute=True):
    if (not isinstance(value, str) or not 1 <= len(value) <= 2048 or value != value.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or "\\" in value or ":" in value or value.startswith("/") != absolute):
        return None
    parts = tuple(value[1:].split("/") if absolute else value.split("/"))
    if not parts or any(p in {"", ".", ".."} for p in parts):
        return None
    return parts


def validate_mapping(value):
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) != {"jellyfin_id", "download_root", "library_root"}
            or not isinstance(value["jellyfin_id"], str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value["jellyfin_id"])
            or any(not path_parts(value[k]) or len(value[k]) > 512 for k in ("download_root", "library_root"))):
        raise ValueError("媒体入库关联需要 Jellyfin 实例及两个非根目录的绝对 POSIX 路径")
    return dict(value)


def mapped_file(mapping, value):
    path = path_parts(value)
    source = path_parts(mapping["download_root"])
    dest = path_parts(mapping["library_root"])
    if not path or not source or not dest or path[:len(source)] != source or len(path) <= len(source):
        return None
    if not _MEDIA.search(path[-1]):
        return None
    return "/" + "/".join(dest + path[len(source):])


def qb_files(mapping, save, records):
    # qBittorrent commonly returns a trailing separator on its save directory.
    root = path_parts(save.removesuffix("/") if isinstance(save, str) else save)
    if not root or not isinstance(records, list) or not 0 < len(records) <= MAX_FILES:
        return set()
    result = set()
    for file in records:
        if not isinstance(file, dict) or type(file.get("progress")) not in (float, int) or file["progress"] != 1:
            continue
        relative = path_parts(file.get("name"), absolute=False)
        if relative:
            value = mapped_file(mapping, "/" + "/".join(root + relative))
            if value:
                result.add(value)
    return result


def aria_files(mapping, task):
    files = task.get("files")
    if (task.get("status") != "complete" or not isinstance(files, list)
            or not 0 < len(files) <= MAX_FILES):
        return set()
    result = set()
    for file in files:
        if not isinstance(file, dict):
            continue
        size, done = file.get("length"), file.get("completedLength")
        if (not isinstance(size, str) or not size.isascii() or not size.isdecimal() or len(size) > 20
                or not isinstance(done, str) or done != size or int(size) == 0 or file.get("selected") != "true"):
            continue
        value = mapped_file(mapping, file.get("path"))
        if value:
            result.add(value)
    return result


async def visible_paths(service, credentials):
    """Only the current user's library, bounded to the latest items; no claim from absence."""
    base = service["base_url"].rstrip("/")
    token = credentials.get("token") or credentials.get("api_key")
    if service.get("credential_mode") != "per-user" or not token or credentials_blocked(base):
        return None
    headers = media_headers(token)
    try:
        async with await upstream_client(base, credentials=True, limit=512*1024,
                                         timeout=httpx.Timeout(3, connect=2)) as client:
            response = await client.get(base + "/Users/Me", headers=headers)
            if response.status_code != 200:
                return None
            me = response.json()
            uid = _jellyfin_id(me.get("Id")) if isinstance(me, dict) else ""
            if not uid:
                return None
            response = await client.get(base + "/Users/" + uid + "/Items", headers=headers, params={
                "Recursive": "true", "Fields": "Path", "IncludeItemTypes": "Movie,Episode,Video",
                "SortBy": "DateCreated", "SortOrder": "Descending", "Limit": MAX_ITEMS,
                "EnableImages": "false", "EnableTotalRecordCount": "false"})
            if response.status_code != 200:
                return None
            body = response.json()
            items = body.get("Items") if isinstance(body, dict) else None
            if not isinstance(items, list) or len(items) > MAX_ITEMS:
                return None
            return {"/" + "/".join(parts) for it in items if isinstance(it, dict)
                    and it.get("Type") in {"Movie", "Episode", "Video"}
                    and (parts := path_parts(it.get("Path")))}
    except (httpx.HTTPError, ValueError, TypeError, TimeoutError):
        return None
