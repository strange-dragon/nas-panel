"""Jellyfin 媒体库采集：推荐轮播、继续观看、最近海报。"""
from __future__ import annotations

from typing import Any

import httpx

from .. import config


def _image_url(item_id: str, size: int) -> str:
    if not config.JELLYFIN_URL or not config.JELLYFIN_KEY:
        return ""
    return (
        f"{config.JELLYFIN_URL}/Items/{item_id}/Images/Primary"
        f"?fillHeight={size}&quality=80&api_key={config.JELLYFIN_KEY}"
    )


def read_media() -> dict[str, Any] | None:
    if not config.JELLYFIN_URL or not config.JELLYFIN_KEY:
        return None
    headers = {"X-Emby-Token": config.JELLYFIN_KEY}
    try:
        with httpx.Client(timeout=2.5, headers=headers) as client:
            latest = client.get(
                f"{config.JELLYFIN_URL}/Items",
                params={
                    "SortBy": "DateCreated", "SortOrder": "Descending",
                    "IncludeItemTypes": "Movie,Series", "Recursive": "true",
                    "Limit": 6, "Fields": "PrimaryImageAspectRatio",
                },
            ).json()
            current = client.get(
                f"{config.JELLYFIN_URL}/Items",
                params={
                    "Filters": "IsResumable", "Recursive": "true",
                    "Limit": 1, "Fields": "UserData",
                },
            ).json()
    except Exception:
        return None

    latest_items = (latest or {}).get("Items") or []

    def featured(it: dict) -> dict[str, Any]:
        return {
            "id": it.get("Id"),
            "title": it.get("Name", ""),
            "tag": "来自媒体库",
            "rating": f"{(it.get('CommunityRating') or 0):.1f}",
            "meta": f"{it.get('ProductionYear') or ''}",
            "desc": it.get("Overview") or "",
            "img": _image_url(it.get("Id", ""), 800),
        }

    featured_list = [featured(it) for it in latest_items[:3]]

    cur_items = (current or {}).get("Items") or []
    continue_obj = None
    if cur_items:
        c = cur_items[0]
        user_data = c.get("UserData") or {}
        continue_obj = {
            "title": c.get("Name", ""),
            "sub": "继续观看",
            "progress": round(user_data.get("PlayedPercentage") or 0),
            "img": _image_url(c.get("Id", ""), 600),
        }

    recent = [_image_url(it.get("Id", ""), 450) for it in latest_items]
    recent = [u for u in recent if u]

    return {"featured": featured_list, "continue": continue_obj, "recent": recent}
