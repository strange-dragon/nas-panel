"""On-demand account-scoped movie recommendations. Cache only upstream IDs, not private titles."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import asyncio
import time

import httpx
from .runtime import _jellyfin_id, _jellyfin_item
from .jellyfin_auth import media_headers
from .upstream import credentials_blocked, upstream_client

_MAX = 6
_TTL = 600.0
_CACHE_LIMIT = 128
_clock = time.monotonic


@dataclass(frozen=True)
class Entry:
    until: float
    account: str
    ids: tuple[str, ...]
    state: str
    failures: int = 0


_cache: OrderedDict[tuple, Entry] = OrderedDict()


def _remember(key, entry):
    _cache[key] = entry
    _cache.move_to_end(key)
    if len(_cache) > _CACHE_LIMIT:
        _cache.popitem(last=False)


class ReadFailure(Exception):
    def __init__(self, state="unavailable"):
        self.state = state


def _body(response):
    if response.status_code in {401, 403}:
        raise ReadFailure("auth_required")
    if response.status_code != 200:
        raise ReadFailure()
    return response.json()


def _rows(items, sid):
    rows = {}
    partial = False
    for it in items:
        if not isinstance(it, dict):
            partial = True
            continue
        if it.get("Type") in {"Trailer", "LiveTvProgram", "Program"}:
            continue  # Optional external suggestions are not library movies.
        if it.get("Type") != "Movie" or not isinstance(it.get("Name"), str) or not it["Name"].strip():
            partial = True
            continue
        row = _jellyfin_item(it, sid)
        if not row:
            partial = True
            continue
        row["tag"] = "Jellyfin 推荐"
        rows[_jellyfin_id(it["Id"]).lower().replace("-", "")] = row
    return rows, partial


async def read(service, owner, credentials):
    if service.get("credential_mode") != "per-user":
        return {"state": "personal_account_required"}
    token = credentials.get("token") or credentials.get("api_key")
    if not token:
        return {"state": "credentials_required"}
    base = service["base_url"].rstrip("/")
    if credentials_blocked(base):
        return {"state": "http_credentials_blocked"}
    # Every credential or service edit bumps revision. Never store credentials or
    # treat another Panel user's recommendations as belonging to this account.
    key = (service["id"], service["revision"], owner)
    entry = _cache.get(key)
    now = _clock()
    if entry:
        _cache.move_to_end(key)
    if entry and entry.failures and now < entry.until:
        return {"state": entry.state}
    headers = media_headers(token)
    try:
        # Bound the whole operation, and use the pinned, measured, non-redirecting transport.
        async with asyncio.timeout(9), await upstream_client(base, credentials=True, limit=256*1024,
                                                              timeout=httpx.Timeout(4, connect=2)) as client:
            me_response = await client.get(base + "/Users/Me", headers=headers)
            if me_response.status_code == 400:
                raise ReadFailure("personal_token_required")
            me = _body(me_response)
            uid = _jellyfin_id(me.get("Id")) if isinstance(me, dict) else ""
            if not uid:  # An instance API key with no current user cannot yield personal recommendations.
                raise ReadFailure("personal_token_required")
            if entry and not entry.failures and entry.account == uid and now < entry.until:
                # Rehydrate only the up-to-six cached IDs through the *current* user's
                # visible library, so upstream permission or metadata changes aren't replayed.
                if not entry.ids:
                    return {"state": entry.state, "items": []}
                visible = _body(await client.get(base + "/Users/" + uid + "/Items", headers=headers, params={
                    "Ids": ",".join(entry.ids), "Recursive": "true", "Fields": "Overview", "EnableImages": "true",
                    "ImageTypeLimit": 1, "EnableTotalRecordCount": "false", "IncludeItemTypes": "Movie", "Limit": _MAX}))
                if not isinstance(visible, dict) or not isinstance(visible.get("Items"), list) or len(visible["Items"]) > _MAX:
                    raise ReadFailure()
                rows, partial = _rows(visible["Items"], service["id"])
                if not rows.keys() <= set(entry.ids):
                    raise ReadFailure()  # Upstream did not honor the ID constraint.
                items = [rows[i] for i in entry.ids if i in rows]
                if partial and not items:
                    raise ReadFailure()
                state = ("partial" if partial or entry.state == "partial" else "ready") if items else "empty"
                return {"state": state, "items": items}

            # MoviesController:GetMovieRecommendations validates userId and limits categories/items.
            groups = _body(await client.get(base + "/Movies/Recommendations", headers=headers, params={
                "userId": uid, "categoryLimit": 2, "itemLimit": 3, "fields": "Overview"}))
            if not isinstance(groups, list) or len(groups) > 2:
                raise ReadFailure()
            candidates = []
            for g in groups:
                if not isinstance(g, dict) or not isinstance(g.get("Items"), list) or len(g["Items"]) > 3:
                    raise ReadFailure()
                candidates.extend(g["Items"])
            rows, partial = _rows(candidates, service["id"])
            state = "partial" if partial and rows else "ready" if rows else "empty"
            if partial and not rows:
                raise ReadFailure()
            _remember(key, Entry(_clock() + _TTL, uid, tuple(rows), state))
            return {"state": state, "items": list(rows.values())}
    except (ReadFailure, httpx.HTTPError, TimeoutError, ValueError, TypeError, OverflowError) as exc:
        state = exc.state if isinstance(exc, ReadFailure) else "unavailable"
        failures = min(4, (entry.failures if entry else 0) + 1)
        _remember(key, Entry(_clock() + min(300, 30 * 2**(failures-1)), "", (), state, failures))
        return {"state": state}
