"""Bounded, on-demand download catalogue; upstream originals never leave this module."""
from __future__ import annotations

import asyncio
import math
import re
import httpx

from . import media_import
from .download_sample import progress_percent
from .owned_services import RpcError, _result, _task
from .runtime import _qbit_login_succeeded
from .upstream import credentials_blocked, upstream_client

PAGE = 20
SCAN = 64
FILTERS = {"all", "active", "paused", "complete", "error"}
_Q_FILTER = {"all": "all", "active": "active", "complete": "completed", "error": "errored"}
_ARIA_BANKS = {"all": "aws", "active": "a", "paused": "w", "complete": "s", "error": "s"}
_KEYS = ["gid", "status", "totalLength", "completedLength", "downloadSpeed", "bittorrent", "files"]


def start(adapter, kind, cursor):
    if kind not in FILTERS:
        raise ValueError("invalid filter")
    banks = "q" if adapter == "qbittorrent" else _ARIA_BANKS[kind]
    if not cursor:
        return banks, 0, 0
    match = re.fullmatch(r"([qaws]):(0|[1-9][0-9]{0,9})", cursor)
    if not match or match[1] not in banks or int(match[2]) >= 2_147_480_000:
        raise ValueError("invalid cursor")
    return banks, banks.index(match[1]), int(match[2])


def _number(value, maximum):
    if type(value) not in (int, float) or not 0 <= value <= maximum or not math.isfinite(value):
        raise RpcError("unavailable")
    return value


def _name(text):
    if not isinstance(text, str) or "://" in text:
        return "下载任务"
    # Download metadata, never an upstream path, URI or terminal control text.
    return "".join(c for c in re.split(r"[/\\]", text)[-1].split("?")[0].split("#")[0] if c.isprintable())[:120] or "下载任务"


async def _qpage(client, base, credentials, kind, offset, mapping=None, scan=None):
    headers = {"Referer": base + "/"}
    if scan is not None: scan.check()
    login = await client.post(base + "/api/v2/auth/login", headers=headers,
                              data={key: credentials[key] for key in ("username", "password")})
    if not _qbit_login_succeeded(login.status_code, login.text):
        raise RpcError("invalid_credentials" if login.status_code in {200, 401, 403} else "unavailable")
    if kind == "paused":
        # 5.x renamed paused -> stopped. Older API versions silently ignore
        # unsupported filters, so don't guess a filter when the version is unknown.
        version = await client.get(base + "/api/v2/app/version", headers=headers)
        major = re.match(r"v?(\d{1,2})\.\d+", version.text.strip())
        if version.status_code != 200 or not major or int(major[1]) not in {4, 5}:
            raise RpcError("unavailable")
        selected = "stopped" if major[1] == "5" else "paused"
    else:
        selected = _Q_FILTER[kind]
    if scan is not None: scan.check()
    response = await client.get(base + "/api/v2/torrents/info", headers=headers, params={
        "offset": offset, "limit": PAGE + 1, "sort": "completion_on" if isinstance(scan,media_import.BackgroundImportScan) else "added_on", "reverse": "true", "filter": selected})
    if response.status_code != 200:
        raise RpcError("invalid_credentials" if response.status_code in {401, 403} else "unavailable")
    rows = response.json()
    if not isinstance(rows, list) or len(rows) > PAGE + 1:
        raise RpcError("unavailable")
    items = []
    if scan is not None:
        eligible = [(i,t["hash"].lower()) for i,t in enumerate(rows[:PAGE]) if isinstance(t,dict)
                    and t.get("state") in {"uploading","stalledUP","queuedUP","pausedUP","stoppedUP","forcedUP"}
                    and type(t.get("progress")) in (int,float) and t["progress"] == 1
                    and isinstance(t.get("hash"),str) and re.fullmatch(r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})",t["hash"])]
        scan.select(eligible)
    for t in rows[:PAGE]:
        if not isinstance(t, dict) or not isinstance(t.get("state"), str):
            raise RpcError("unavailable")
        st = t["state"]
        p = _number(t.get("progress"), 1)
        if ((kind == "paused" and st not in {"pausedUP","pausedDL","stoppedUP","stoppedDL"})
                or (kind == "error" and st not in {"error","missingFiles"})):
            # Do not silently display 'all' if a fork ignores the filter.
            raise RpcError("unavailable")
        if scan is not None and (ref := scan.refs.get(len(items))) in scan.chosen:
            try:
                scan.check()
                async with asyncio.timeout(0.8):
                    files = await client.get(base + "/api/v2/torrents/files", headers=headers,
                                             params={"hash": t["hash"]})
                    if files.status_code == 200:
                        scan.batch(ref, files.json(), lambda group: media_import.qb_files(mapping, t.get("save_path"), group))
            except (httpx.HTTPError, ValueError, TypeError, TimeoutError):
                pass
        items.append({"name": _name(t.get("name")), "status": st[:32],
                      "progress": progress_percent(p), "speed": round(_number(t.get("dlspeed"), 2**63) / 1048576, 2),
                      "size": f"{_number(t.get('size'), 2**63) / 1e9:.1f} GB"})
    return {"items": items, "next": f"q:{offset + PAGE}" if len(rows) > PAGE else None}


async def _apage(client, base, token, kind, banks, bank, offset, mapping=None, scan=None):
    endpoint = base if base.endswith("/jsonrpc") else base + "/jsonrpc"
    items = []
    positions = {}
    for i in range(bank, len(banks)):
        letter = banks[i]
        off = offset if i == bank else 0
        method = {"a": "tellActive", "w": "tellWaiting", "s": "tellStopped"}[letter]
        params = [] if letter == "a" else [off if letter == "w" else -off-1, SCAN+1]
        if scan is not None: scan.check()
        response = await client.post(endpoint, json={"jsonrpc":"2.0", "id":method, "method":"aria2."+method,
                                                      "params":["token:"+token, *params, _KEYS]})
        rows = _result(response, method)
        if not isinstance(rows, list) or (letter != "a" and len(rows) > SCAN+1):
            raise RpcError("unavailable")
        # tellActive has no upstream offset. The transport hard-caps the body
        # before parsing; waiting and stopped use native bounded pagination.
        if letter == "a":
            rows = rows[off:off+SCAN+1]
        if scan is not None:
            completed = [t for t in rows[:SCAN] if isinstance(t,dict) and t.get("status")=="complete"][:PAGE]
            scan.select([(j,t["gid"].lower()) for j,t in enumerate(completed)
                         if isinstance(t.get("gid"),str) and re.fullmatch(r"[A-Fa-f0-9]{16}",t["gid"])])
        for j, t in enumerate(rows[:SCAN]):
            if not isinstance(t, dict) or t.get("status") not in {
                    "a": {"active"}, "w": {"waiting", "paused"}, "s": {"complete", "error", "removed"}}[letter]:
                raise RpcError("unavailable")
            if kind != "all" and t.get("status") != kind:
                continue
            gid = t.get("gid")
            gid = gid.lower() if isinstance(gid,str) else None
            if len(items) == PAGE and gid not in positions:
                return {"items": items, "next": f"{letter}:{off+j}"}
            if scan is not None and (ref := scan.refs.get(len(items))) in scan.chosen:
                scan.batch(ref, t.get("files"), lambda group: media_import.aria_files(mapping, {"status":"complete","files":group}))
            row = _task(t)
            safe = {k: (_name(row[k]) if k == "name" else row[k]) for k in ("name", "status", "progress", "speed", "size")}
            if kind == "all" and gid in positions:
                # Later bank read wins for a task transitioning on this page.
                items[positions[gid]] = safe
            else:
                if kind == "all":
                    positions[gid] = len(items)
                items.append(safe)
        if len(rows) > SCAN:
            return {"items": items, "next": f"{letter}:{off+SCAN}"}
    return {"items": items, "next": None}


async def page(service, credentials, kind, position, mapping=None, scan=None):
    adapter, base = service["adapter_id"], service["base_url"].rstrip("/")
    keys = ("token",) if adapter == "aria2" else ("username","password")
    if not all(credentials.get(k) for k in keys):
        return {"state": "credentials_required"}
    if credentials_blocked(base):
        return {"state": "http_credentials_blocked"}
    try:
        async with await upstream_client(base, timeout=httpx.Timeout(5, connect=3), credentials=True,
                                         limit=1024*1024) as client:
            banks, bank, offset = position
            if adapter == "aria2":
                result = await _apage(client, base, credentials["token"], kind, banks, bank, offset, mapping, scan)
            else:
                result = await _qpage(client, base, credentials, kind, offset, mapping, scan)
        return {"state": "ready", **result}
    except RpcError as exc:
        return {"state": exc.state if exc.state == "invalid_credentials" else "unavailable"}
    except (httpx.HTTPError, ValueError, TypeError, OverflowError, TimeoutError):
        return {"state": "unavailable"}
