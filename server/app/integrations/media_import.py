"""Read-only, account-scoped evidence of a completed download visible in Jellyfin.

Mappings are administrator-reviewed POSIX paths as seen by each upstream.
No filesystem access, title matching, automatic scan or raw paths in responses.
"""
from __future__ import annotations

import asyncio
import re
import hmac
import json
import secrets
from collections import OrderedDict, Counter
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
        if file.get("priority") == 0 or file.get("size") == 0:
            continue  # excluded or empty; no usable media evidence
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


# Worker-local cursors are disposable. No paths, credentials or prior positive
# observations are retained. Every displayed match uses two fresh read results.
_secret = secrets.token_bytes(32)
_cursors = OrderedDict()
_CAPACITY = 8192


def digest(*values):
    return hmac.digest(_secret, json.dumps(values, sort_keys=True, separators=(",", ":")).encode(), "sha256").hex()


def cursor(key, default):
    if key not in _cursors:
        return default
    _cursors.move_to_end(key)
    return _cursors[key]


def advance(key, before, after):
    if _cursors.get(key, before) == before:
        _cursors[key] = after
        _cursors.move_to_end(key)
        while len(_cursors) > _CAPACITY:
            _cursors.popitem(last=False)


class AccessChanged(Exception):
    def __init__(self, response):
        self.response = response


class ImportScan:
    def __init__(self, scope, page, wanted=None, check=lambda: None):
        self.check = check
        self.scope, self.page, self.wanted = scope, page, wanted
        self.refs, self.batches = {}, {}
        self.chosen = set()

    def select(self, candidates):
        # candidates: (display row, validated upstream identity); ambiguous
        # identities have no selector. IDs never form a caller-controlled URL.
        counts = Counter(value for i, value in candidates)
        self.refs = {i: digest("task", self.scope, value) for i, value in candidates if counts[value] == 1}
        refs = list(self.refs.values())
        if self.wanted:
            self.chosen = {self.wanted} & set(refs)
        elif refs:
            key = digest("page", self.scope, self.page)
            start = cursor(key, 0)
            rotated = refs[start % len(refs):] + refs[:start % len(refs)]
            self.chosen = set(rotated[:MAX_TASKS])
            advance(key, start, (start + len(self.chosen)) % len(refs))

    def batch(self, ref, files, project):
        if not isinstance(files, list) or not files:
            return
        previous = cursor(ref, (0, 0))
        f, lib = previous
        if f >= len(files):
            f, lib = 0, 0
        subset = files[f:f+MAX_FILES]
        next_file = f+len(subset) if f+len(subset)<len(files) else 0
        self.batches[ref] = (previous, f, lib, next_file, project(subset))

    async def correlate(self, items, media, credentials):
        offsets = {lib for _,_,lib,_,paths in self.batches.values() if paths}
        pages = await visible_pages(media, credentials, sorted(offsets), self.check) if offsets else {}
        for i, row in enumerate(items):
            ref = self.refs.get(i)
            if ref:
                row["import_ref"] = ref
            if not ref or ref in self.chosen and ref not in self.batches:
                row["import_state"] = "not_checked"
            elif ref not in self.chosen:
                row["import_state"] = "queued"
            else:
                previous, f, lib, next_file, paths = self.batches[ref]
                if not paths:
                    row["import_state"] = "not_checked"
                    advance(ref, previous, (next_file, 0))
                elif lib not in pages:
                    row["import_state"] = "unavailable"
                else:
                    visible, more = pages[lib]
                    if visible & paths:
                        row["import_state"] = "matched"
                    else:
                        row["import_state"] = "no_match_batch"
                    # Even a positive batch must not starve later files.
                    advance(ref, previous, (f, lib+MAX_ITEMS) if more and lib<2_147_480_000 else (next_file, 0))


async def visible_pages(service, credentials, offsets, check):
    """Use authenticated user context and fixed /Items pagination. No folders
    or search terms provided by the caller; never infer failure from absence."""
    base = service["base_url"].rstrip("/")
    token = credentials.get("token") or credentials.get("api_key")
    pages = {}
    if service.get("credential_mode") != "per-user" or not token or credentials_blocked(base):
        return pages
    headers = media_headers(token)
    try:
        async with asyncio.timeout(4), await upstream_client(base, credentials=True, limit=512*1024,
                                         timeout=httpx.Timeout(3, connect=2)) as client:
            check()
            response = await client.get(base + "/Users/Me", headers=headers)
            if response.status_code != 200:
                return pages
            me = response.json()
            uid = _jellyfin_id(me.get("Id")) if isinstance(me, dict) else ""
            if not uid:
                return pages
            for offset in offsets[:MAX_TASKS]:
                check()
                response = await client.get(base + "/Items", headers=headers, params={
                    "UserId":uid,"StartIndex":offset,"Recursive":"true","Fields":"Path","IncludeItemTypes":"Movie,Episode,Video",
                    "SortBy":"DateCreated,SortName","SortOrder":"Descending","Limit":MAX_ITEMS,
                    "EnableImages":"false","EnableTotalRecordCount":"false"})
                if response.status_code != 200:
                    continue
                body = response.json()
                items = body.get("Items") if isinstance(body, dict) else None
                if not isinstance(items, list) or len(items) > MAX_ITEMS:
                    continue
                pages[offset] = ({"/" + "/".join(parts) for it in items if isinstance(it, dict)
                        and it.get("Type") in {"Movie", "Episode", "Video"}
                        and (parts := path_parts(it.get("Path")))}, len(items)==MAX_ITEMS)
    except (httpx.HTTPError, ValueError, TypeError, TimeoutError):
        pass
    return pages
