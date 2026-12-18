"""Safe, read-only ES-DE library access for service instances.

The configured ESDE_ROOT is the only filesystem trust boundary. A service may
select a relative subdirectory, but neither XML image paths nor symlinks may
escape that root. Browser clients receive opaque IDs, never host file paths.
"""
from __future__ import annotations

import hashlib
import mimetypes
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .. import config

_ALLOWED_IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
_MAX_XML_BYTES = 8 * 1024 * 1024
_MAX_IMAGE_BYTES = 12 * 1024 * 1024
_MAX_GAMES = 50000


def _root_for(settings: dict[str, Any] | None = None) -> Path:
    configured = str(config.ESDE_ROOT or "").strip()
    if not configured:
        raise ValueError("ESDE_ROOT 未配置")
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
    return library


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


def _iter_games(root: Path, library: Path):
    count = 0
    for xml_path in sorted(library.glob("gamelists/*/gamelist.xml")):
        try:
            if xml_path.stat().st_size > _MAX_XML_BYTES:
                continue
            tree = ET.parse(xml_path)
        except (OSError, ET.ParseError, ValueError):
            continue
        system = xml_path.parent.name[:80]
        for game in tree.getroot().findall("game"):
            count += 1
            if count > _MAX_GAMES:
                return
            title = (game.findtext("name") or "").strip()[:200]
            if not title:
                continue
            game_id = hashlib.sha256((system + "\0" + title).encode("utf-8")).hexdigest()[:32]
            image = _image_path(root, xml_path.parent, game.findtext("image") or "")
            try:
                playcount = max(0, int(game.findtext("playcount") or 0))
            except (TypeError, ValueError):
                playcount = 0
            yield {
                "id": game_id,
                "title": title,
                "system": system,
                "playcount": playcount,
                "rating": (game.findtext("rating") or "")[:20],
                "lastplayed": (game.findtext("lastplayed") or "")[:40],
                "has_image": image is not None,
                "_image": image,
            }


def read_library(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    root = _root_for(settings)
    games = list(_iter_games(root, root))
    if not games:
        return {"adapter": "es-de", "state": "empty", "counts": {"games": 0}, "systems": [], "games": []}
    games.sort(key=lambda item: (item["playcount"], item["lastplayed"]), reverse=True)
    public_games = [{key: value for key, value in game.items() if not key.startswith("_")} for game in games[:100]]
    return {
        "adapter": "es-de",
        "state": "healthy",
        "counts": {"games": len(games), "played": sum(item["playcount"] for item in games)},
        "systems": sorted({item["system"] for item in games}),
        "games": public_games,
    }


def find_game_image(game_id: str, settings: dict[str, Any] | None = None) -> Path | None:
    if len(game_id) != 32 or any(char not in "0123456789abcdef" for char in game_id):
        return None
    root = _root_for(settings)
    for game in _iter_games(root, root):
        if game["id"] == game_id:
            return game["_image"]
    return None
