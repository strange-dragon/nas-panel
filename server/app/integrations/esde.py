"""Safe, read-only ES-DE library access for service instances.

ESDE_ROOT is the filesystem trust boundary. Services may select a relative
library subdirectory; XML image paths and symlinks cannot escape that root.
Only opaque game IDs and authenticated same-origin image URLs reach browsers.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from threading import Lock
import os
import stat
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .. import config, runtime_settings

_ALLOWED_IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
_COVER_SUFFIXES = (".png", ".jpg", ".webp", ".jpeg", ".gif")
_MAX_XML_BYTES = 8 * 1024 * 1024
_MAX_IMAGE_BYTES = 12 * 1024 * 1024
_MAX_GAMES = 50000


@dataclass
class _Scan:
    incomplete: bool = False


_INDEX: dict[Path, tuple[float, list[dict], dict[str, dict], bool]] = {}
_INDEX_LOCK = Lock()
_INDEX_TTL = 10.0


def _roots(settings: dict[str, Any] | None = None) -> tuple[Path, Path]:
    configured = runtime_settings.get_text("ESDE_ROOT", config.ESDE_ROOT).strip()
    if not configured:
        raise ValueError("ESDE_ROOT 未配置")
    try:
        root = Path(configured).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError("ES-DE 根目录不可用")
        subdir = str((settings or {}).get("library_subdir") or ".").strip()
        relative = Path(subdir)
        if relative.is_absolute() or any(part == ".." for part in relative.parts):
            raise ValueError("library_subdir 必须是 ESDE_ROOT 内的相对目录")
        library = (root / relative).resolve(strict=True)
        if not library.is_dir() or not library.is_relative_to(root):
            raise ValueError("ES-DE 目录必须位于 ESDE_ROOT 内")
        return root, library
    except OSError:
        raise ValueError("ES-DE 根目录或库目录不可用") from None


def _image_path(root: Path, gamelist_dir: Path, raw: str) -> Path | None:
    raw = str(raw or "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    candidates = [candidate] if candidate.is_absolute() else [gamelist_dir / candidate, root / candidate]
    for item in candidates:
        try:
            resolved = item.resolve(strict=True)
            if (resolved.is_relative_to(root) and resolved.is_file()
                    and resolved.suffix.lower() in _ALLOWED_IMAGE_TYPES
                    and resolved.stat().st_size <= _MAX_IMAGE_BYTES):
                return resolved
        except (OSError, RuntimeError):
            continue
    return None


def _default_cover_root(library: Path, system: str) -> Path | None:
    try:
        covers = (library / "downloaded_media" / system / "covers").resolve(strict=True)
        if covers.is_relative_to(library) and covers.is_dir():
            return covers
    except (OSError, RuntimeError):
        pass
    return None


def _default_cover(covers: Path | None, rom: str) -> Path | None:
    """ES-DE matches covers by the ROM's system-relative path, not its title."""
    if covers is None or not rom or "\x00" in rom:
        return None
    relative = Path(rom)
    # An absolute ROM path does not identify the configured system root. Do
    # not guess from its basename or open the ROM itself.
    if relative.is_absolute() or ".." in relative.parts or not relative.name:
        return None
    for suffix in _COVER_SUFFIXES:
        cover = _image_path(covers, covers, str(relative.parent / (relative.stem + suffix)))
        if cover is not None:
            return cover
    return None


def _iter_games(library: Path, scan: _Scan):
    count = 0
    for xml_path in sorted(library.glob("gamelists/*/gamelist.xml")):
        try:
            resolved_xml = xml_path.resolve(strict=True)
            if not resolved_xml.is_relative_to(library) or resolved_xml.stat().st_size > _MAX_XML_BYTES:
                scan.incomplete = True
                continue
            tree = ET.parse(resolved_xml)
            if tree.getroot().tag != "gameList":
                scan.incomplete = True
                continue
        except (OSError, ET.ParseError, ValueError, LookupError):
            scan.incomplete = True
            continue
        system_directory = xml_path.parent.name
        system = system_directory[:80]
        covers = _default_cover_root(library, system_directory)
        for game in tree.getroot().findall("game"):
            count += 1
            if count > _MAX_GAMES:
                scan.incomplete = True
                return
            title = (game.findtext("name") or "").strip()[:200]
            if not title:
                continue
            rom = (game.findtext("path") or "").strip()
            game_id = hashlib.sha256((system + "\0" + (rom or title)).encode("utf-8")).hexdigest()[:32]
            image = _image_path(library, xml_path.parent, game.findtext("image") or "") or _default_cover(covers, rom)
            try:
                playcount = max(0, int(game.findtext("playcount") or 0))
            except (TypeError, ValueError):
                playcount = 0
            yield {
                "id": game_id, "title": title, "system": system,
                "playcount": playcount,
                "rating": (game.findtext("rating") or "")[:20],
                "lastplayed": (game.findtext("lastplayed") or "")[:40],
                "has_image": image is not None, "_image": image,
            }


def _game_index(library: Path) -> tuple[list[dict], dict[str, dict], bool]:
    # One bounded index per configured library; artwork lookups do not reparse XML.
    with _INDEX_LOCK:
        cached = _INDEX.get(library)
        if cached and time.monotonic() - cached[0] < _INDEX_TTL:
            return cached[1], cached[2], cached[3]
        scan = _Scan()
        games = list(_iter_games(library, scan))
        # A stable catalogue order shared by all pages and requests for this index.
        games.sort(key=lambda item: (item["title"].casefold(), item["system"].casefold(), item["id"]))
        by_id = {item["id"]: item for item in games}
        if len(_INDEX) >= 4:
            _INDEX.pop(next(iter(_INDEX)))
        _INDEX[library] = (time.monotonic(), games, by_id, scan.incomplete)
        return games, by_id, scan.incomplete


def _daily_date(settings: dict[str, Any] | None = None) -> str:
    """Return the calendar date for the configured user/library timezone.

    "system" uses the container's local timezone. An optional IANA timezone
    keeps a UTC-based container from changing the daily pick at the wrong hour.
    Invalid values fall back to the system date instead of breaking the scan.
    """
    value = str((settings or {}).get("timezone") or "system").strip()
    try:
        now = datetime.now(ZoneInfo(value)) if value.lower() != "system" else datetime.now().astimezone()
    except (ZoneInfoNotFoundError, ValueError):
        now = datetime.now().astimezone()
    return now.date().isoformat()


def _public_game(game, service_id):
    item = {key: value for key, value in game.items() if not key.startswith("_")}
    item["desc"] = f'{item["system"]} · 已游玩 {item["playcount"]} 次'
    if item["has_image"] and service_id:
        item["image_url"] = f"/api/services/{service_id}/media/{item['id']}"
    return item

_CATALOG_PAGE_SIZE = 24


def catalogue_page(settings: dict[str, Any], service_id: str, page: int, query: str, system: str) -> dict:
    """Search the whole bounded library; neither the dashboard preview nor ROM paths are used."""
    _, library = _roots(settings)
    games, _, incomplete = _game_index(library)
    term, platform = query.strip().casefold(), system.strip().casefold()
    matches = [item for item in games
               if (not platform or platform == item["system"].casefold())
               and (not term or term in item["title"].casefold())]
    pages = max(1, (len(matches) + _CATALOG_PAGE_SIZE - 1) // _CATALOG_PAGE_SIZE)
    page = min(max(page, 1), pages)
    first = (page - 1) * _CATALOG_PAGE_SIZE
    systems = sorted({item["system"] for item in games}, key=lambda x: (x.casefold(), x))
    return {
        "state": ("partial" if games else "unavailable") if incomplete else ("healthy" if games else "empty"),
        "page": page, "pages": pages, "matched": len(matches),
        "systems": systems[:256], "more_systems": len(systems) > 256,
        "games": [_public_game(item, service_id) for item in matches[first:first + _CATALOG_PAGE_SIZE]],
    }


def read_library(settings: dict[str, Any] | None = None, service_id: str = "") -> dict[str, Any]:
    _, library = _roots(settings)
    games, _, incomplete = _game_index(library)
    if not games and incomplete:
        return {"adapter": "es-de", "state": "unavailable", "systems": [], "games": []}
    if not games:
        return {"adapter": "es-de", "state": "empty", "counts": {"games": 0}, "systems": [], "games": []}
    ordered = sorted(games, key=lambda item: (item["playcount"], item["lastplayed"]), reverse=True)
    played = [item for item in games if item["lastplayed"] and item["playcount"] > 0]
    # ES-DE lastplayed has sortable timestamp form. Daily choice deterministic per date/library.
    latest = max(played, key=lambda item: item["lastplayed"], default=None)
    day = _daily_date(settings)
    daily = min(games, key=lambda item: hashlib.sha256((day + item["id"]).encode()).digest())
    return {
        "adapter": "es-de", "state": "partial" if incomplete else "healthy",
        **({} if incomplete else {"counts": {"games": len(games), "played": sum(item["playcount"] for item in games)}}),
        "systems": sorted({item["system"] for item in games}),
        "games": [_public_game(item, service_id) for item in ordered[:100]],
        "last_played": _public_game(latest, service_id) if latest else None,
        "daily_pick": _public_game(daily, service_id),
    }


def find_game_image(game_id: str, settings: dict[str, Any] | None = None) -> Path | None:
    if len(game_id) != 32 or any(char not in "0123456789abcdef" for char in game_id):
        return None
    _, library = _roots(settings)
    _, indexed, _ = _game_index(library)
    game = indexed.get(game_id)
    return game["_image"] if game else None


def read_game_image(path: Path, settings: dict[str, Any]) -> bytes:
    """Read bounded artwork from the instance library, not any other instance."""
    _, library = _roots(settings)
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(library) or resolved.suffix.lower() not in _ALLOWED_IMAGE_TYPES:
        raise ValueError("invalid artwork")
    fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        # Linux NAS: verify the opened file, not a path which could have changed.
        opened = Path(f"/proc/self/fd/{file.fileno()}").resolve(strict=True)
        info = os.fstat(file.fileno())
        if not opened.is_relative_to(library) or not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_IMAGE_BYTES:
            raise ValueError("invalid artwork")
        raw = file.read(_MAX_IMAGE_BYTES + 1)
    signatures = {
        ".jpg": raw.startswith(b"\xff\xd8\xff"), ".jpeg": raw.startswith(b"\xff\xd8\xff"),
        ".png": raw.startswith(b"\x89PNG\r\n\x1a\n"), ".gif": raw[:6] in (b"GIF87a", b"GIF89a"),
        ".webp": raw[:4] == b"RIFF" and raw[8:12] == b"WEBP",
    }
    if len(raw) > _MAX_IMAGE_BYTES or not signatures[resolved.suffix.lower()]:
        raise ValueError("invalid artwork")
    return raw
