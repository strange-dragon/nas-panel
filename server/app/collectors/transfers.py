"""qBittorrent 下载任务采集。"""
from __future__ import annotations

from typing import Any

import httpx

from .. import config

MB = 1024 * 1024
_sid: str | None = None


def _login(client: httpx.Client) -> bool:
    global _sid
    try:
        r = client.post(
            f"{config.QBIT_URL}/api/v2/auth/login",
            data={"username": config.QBIT_USER, "password": config.QBIT_PASSWORD},
            headers={"Referer": config.QBIT_URL},
        )
        cookie = r.headers.get("set-cookie", "")
        marker = "SID="
        if marker in cookie:
            _sid = cookie.split(marker, 1)[1].split(";", 1)[0]
            return True
    except Exception:
        pass
    _sid = None
    return False


def read_transfers() -> dict[str, Any]:
    global _sid
    if not config.QBIT_URL:
        return {"clients": []}
    try:
        with httpx.Client(timeout=2.0) as client:
            if not _sid and not _login(client):
                return {"clients": []}
            headers = {"Cookie": f"SID={_sid}"}
            r = client.get(
                f"{config.QBIT_URL}/api/v2/torrents/info",
                params={"filter": "active"}, headers=headers,
            )
            if r.status_code == 403:
                _sid = None
                if not _login(client):
                    return {"clients": []}
                r = client.get(
                    f"{config.QBIT_URL}/api/v2/torrents/info",
                    params={"filter": "active"}, headers={"Cookie": f"SID={_sid}"},
                )
            r.raise_for_status()
            arr = r.json()
    except Exception:
        _sid = None
        return {"clients": []}

    items = []
    for t in (arr or [])[:8]:
        items.append({
            "id": t.get("hash", ""),
            "name": t.get("name", ""),
            "progress": round((t.get("progress") or 0) * 100),
            "speed": round((t.get("dlspeed") or 0) / MB, 1),
            "size": f"{(t.get('size') or 0) / 1e9:.1f} GB",
        })
    return {"clients": [{"id": "qbit", "name": "qBittorrent", "tone": "info", "items": items}]}
