"""Safe, read-only ES-DE library access for service instances.

ESDE_ROOT is the filesystem trust boundary. Services may select a relative
library subdirectory; XML image paths and symlinks cannot escape that root.
Only opaque game IDs and authenticated same-origin image URLs reach browsers.
"""
from __future__ import annotations

import hashlib
import hmac
from heapq import nlargest
from collections import OrderedDict
import math
import re
import time
from dataclasses import dataclass
from itertools import islice
from typing import Iterator
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from threading import Lock
import os
import stat
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .. import config, runtime_settings
from .esde_watch import MetadataWatch

_ALLOWED_IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
_COVER_SUFFIXES = (".png", ".jpg", ".webp", ".jpeg", ".gif")
# Per-system and whole-library limits also bound work on a corrupt mount.
_MAX_XML_BYTES = 64 * 1024 * 1024
_MAX_LIBRARY_XML_BYTES = 128 * 1024 * 1024
_MAX_SYSTEMS = 512
_MAX_IMAGE_BYTES = 12 * 1024 * 1024
_MAX_GAMES = 50000


@dataclass
class _Scan:
    incomplete: bool = False


@dataclass
class _SystemRows:
    signature: tuple[int, ...]
    rows: list[dict]
    seen: int


@dataclass
class _Index:
    checked: float
    systems: dict[Path, _SystemRows]
    games: list[dict]
    by_id: dict[str, dict]
    incomplete: bool
    paths: list[Path]
    watch: MetadataWatch
    fallback_checked: float
    fallback_cursor: int
    art: _ArtworkIndex
    views: _IndexViews


class _IndexViews:
    """Derived metadata for one immutable game ordering, not user responses.

    Keep only a limited number of date keys per library; timezone settings
    map to effective dates, so different accounts on the same day share work.
    Artwork and service-specific URL generation remain live on every request.
    """
    def __init__(self, games):
        self.games = games
        self.lock = Lock()
        self.systems = tuple(sorted({g["system"] for g in games}))
        self.catalogue_systems = tuple(sorted(self.systems, key=lambda x: (x.casefold(), x)))
        self._summary = None
        self._recent = None
        self._daily = OrderedDict()

    def summary(self, day):
        with self.lock:
            if self._summary is None:
                top = nlargest(100, self.games, key=lambda g: (g["playcount"], g["lastplayed"]))
                latest = max((g for g in self.games if g["lastplayed"]),
                             key=lambda g: g["lastplayed"], default=None)
                total = sum(g["playcount"] for g in self.games)
                self._summary = (top, latest, total)
            if day in self._daily:
                self._daily.move_to_end(day)
            else:
                self._daily[day] = min(self.games, key=lambda g: hashlib.sha256((day + g["id"]).encode()).digest())
                if len(self._daily) > 4:
                    self._daily.popitem(last=False)
            return (*self._summary, self._daily[day])

    def recent(self):
        with self.lock:
            if self._recent is None:
                self._recent = sorted((g for g in self.games if g["lastplayed"]),
                                      key=lambda g: g["lastplayed"], reverse=True)
            return self._recent


_INDEX: dict[Path, _Index] = {}
_INDEX_LOCK = Lock()
_SCAN_LOCKS = tuple(Lock() for _ in range(16))
_INDEX_TTL = 900.0
_FALLBACK_INTERVAL = 20.0
_FALLBACK_BATCH = 16
_ART_TTL = 1800.0
_ART_FALLBACK = 300.0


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
    if len(raw) > 4096 or "\x00" in raw or raw.startswith("~"):
        return None
    candidate = Path(raw)
    candidates = [candidate] if candidate.is_absolute() else [gamelist_dir / candidate, root / candidate]
    for item in candidates:
        try:
            if not Path(os.path.normpath(item)).is_relative_to(root):
                continue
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


# Keep only the direct text fields used by this application. In particular a
# long per-game description is never accumulated while indexing the catalogue.
_INDEX_FIELDS = {"name": 300, "path": 4096, "image": 4096, "playcount": 16,
                 "rating": 20, "lastplayed": 16}
_DETAIL_FIELDS = {**_INDEX_FIELDS, "desc": 1700, "developer": 200, "publisher": 200,
                  "genre": 200, "players": 200, "releasedate": 16, "playtime": 16}


class _GameParser:
    """Incremental XMLParser target: no DOM or retention of finished games."""
    def __init__(self, detail: bool):
        self.fields = _DETAIL_FIELDS if detail else _INDEX_FIELDS
        self.depth = 0
        self.row: dict[str, str] | None = None
        self.field: str | None = None
        self.batch: list[dict[str, str]] = []

    def doctype(self, *args):
        raise ValueError("unsupported gamelist declaration")

    def start(self, tag, _attributes):
        self.depth += 1
        if self.depth > 32 or (self.depth == 1 and tag != "gameList"):
            raise ValueError("invalid gamelist")
        if self.depth == 2 and tag == "game":
            self.row = {}
        elif self.depth == 3 and self.row is not None and tag in self.fields and tag not in self.row:
            self.field = tag
            self.row[tag] = ""

    def data(self, value):
        key = self.field
        if self.depth == 3 and key is not None:
            remaining = self.fields[key] + 1 - len(self.row[key])
            if remaining > 0:
                self.row[key] += value[:remaining]

    def end(self, tag):
        if self.depth == 3:
            self.field = None
        elif self.depth == 2 and tag == "game":
            self.batch.append(self.row)
            self.row = None
        self.depth -= 1

    def close(self):
        return None


def _signature(info):
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_XML_BYTES:
        raise ValueError("invalid gamelist")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _gamelist(library: Path, path: Path, *, detail=False, signature=None) -> Iterator[dict]:
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(library):
        raise ValueError("invalid gamelist")
    fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        opened = Path(f"/proc/self/fd/{fd}").resolve(strict=True)
        initial = _signature(os.fstat(fd))
        if not opened.is_relative_to(library) or (signature is not None and signature != initial):
            raise ValueError("gamelist changed")
        target = _GameParser(detail)
        parser = ET.XMLParser(target=target)
        count = 0
        while chunk := stream.read(64 * 1024):
            count += len(chunk)
            if count > initial[2] or count > _MAX_XML_BYTES:
                raise ValueError("gamelist changed")
            parser.feed(chunk)
            yield from target.batch
            target.batch.clear()
        parser.close()
        if count != initial[2] or _signature(os.fstat(fd)) != initial:
            raise ValueError("gamelist changed")


def _id(system, rom, title):
    return hashlib.sha256((system + "\0" + (rom or title)).encode("utf-8")).hexdigest()[:32]


def _stamp(raw, *, date_only=False):
    raw = (raw or "").strip()
    if date_only and re.fullmatch(r"[0-9]{8}", raw):
        raw += "T000000"
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}", raw) or raw == "19700101T000000":
        return ""
    try:
        datetime.fromisoformat(raw)
    except ValueError:
        return ""
    return raw


def _number(raw):
    raw = (raw or "").strip()
    return int(raw) if re.fullmatch(r"[0-9]{1,10}", raw) else None


def _text(game, field, limit):
    text = " ".join((game.get(field) or "")[:limit+100].split())
    # Metadata is text, never a URL, command, ROM, or reference to host files.
    if re.search(r"(?:^|[\s=\x22\x27(])(?:[A-Za-z]:[\\/]|[.~]{0,2}/[^/\s]|file:|\\\\)|://", text, re.I):
        return None
    return text[:limit] or None


def library_scope(settings):
    # Stable even after session-secret rotation; this namespace stays on the server.
    _, library = _roots(settings)
    return hashlib.sha256(b"es-de-library\0" + os.fsencode(library)).hexdigest()


def source_stamp(service, scope):
    message = f'game-source:{service["id"]}:{service["revision"]}:{scope}'
    return hmac.digest(config.SESSION_SECRET.encode(), message.encode(), "sha256").hex()


def _iter_games(library: Path, xml_path: Path, signature, scan: _Scan, remaining: int):
    rows = []
    seen = 0
    platform = xml_path.parent.name[:80]
    for game in _gamelist(library, xml_path, signature=signature):
        if seen >= remaining:
            scan.incomplete = True
            return rows, seen, False
        seen += 1
        title = _text(game, "name", 200)
        rom = (game.get("path") or "").strip()
        if not title or len(rom) > 4096:
            continue
        playcount = _number(game.get("playcount"))
        rows.append({"id": _id(platform, rom, title), "title": title, "system": platform,
                     "playcount": playcount or 0, "_play_count": playcount, "_list": xml_path,
                     "rating": (game.get("rating") or "")[:20], "lastplayed": _stamp(game.get("lastplayed")),
                     "_library": library, "_rom": rom, "_image_raw": game.get("image") or ""})
    return rows, seen, True


class _ArtworkIndex:
    """Only known visible cover directories, demand-driven notifications.

    Separate watch budget/lock from gamelists: artwork changes never rescan
    ROMs or reparse all XML. Missing paths monitor the nearest safe parent.
    """
    def __init__(self, library):
        self.library=library
        self.watch=MetadataWatch(library)
        self.token=object()
        self.generation=0
        self.lock=Lock()
        self.rules=set()
        self.parents=set()

    def reconcile(self):
        full,dirty=self.watch.changed()
        if full or dirty:
            self.generation+=1
            self.parents.clear()
        if full:
            self.watch.close()
            self.watch=MetadataWatch(self.library)
            self.rules.clear()

    def _rule(self,directory,name):
        rule=(directory,name)
        if rule not in self.rules and self.watch.available:
            self.watch.add(directory,name,self.library)
            if self.watch.available:self.rules.add(rule)

    def parent(self,path):
        # Watch only directory components inside the approved mounted
        # library. No recursive walk, no opening files to subscribe.
        if not self.watch.available:return
        path=Path(os.path.normpath(path))
        if not path.is_relative_to(self.library) or path in self.parents:return
        if len(self.parents)>=1026:
            self.watch.close()
            self.parents.clear()
            return
        self.parents.add(path)
        parts=path.relative_to(self.library).parts
        if len(parts)>32:return
        parent=self.library
        for part in parts:
            self._rule(parent,part)
            try:
                resolved=(parent/part).resolve(strict=True)
            except (OSError,RuntimeError):
                return
            if not resolved.is_relative_to(self.library) or not resolved.is_dir():return
            parent=resolved
        self._rule(parent,None)

    def track(self,game):
        library=game["_library"];gamdir=game["_list"].parent
        raw=str(game["_image_raw"] or "").strip()
        if raw and len(raw)<=4096 and "\x00" not in raw and not raw.startswith("~"):
            candidate=Path(raw)
            for path in ([candidate] if candidate.is_absolute() else [gamdir/candidate,library/candidate]):
                self.parent(path.parent)
        rom=Path(game["_rom"])
        if game["_rom"] and "\x00" not in game["_rom"] and not rom.is_absolute() and ".." not in rom.parts:
            self.parent(library/"downloaded_media"/gamdir.name/"covers"/rom.parent)

    def read(self,game,*,force=False):
        with self.lock:
            self.reconcile()
            now=time.monotonic()
            old=game.get("_art_cache")
            ttl=_ART_TTL if self.watch.available else _ART_FALLBACK
            if not force and old and old[0] is self.token and old[1]==self.generation and now-old[2]<ttl:
                return old[3],old[4]
            self.track(game)
            library,system=game["_library"],game["_list"].parent
            image=_image_path(library,system,game["_image_raw"])
            if image is None:
                image=_default_cover(_default_cover_root(library,system.name),game["_rom"])
            version=None
            if image is not None:
                # A contained symlink can resolve outside its own parent.
                # Subscribe to the actual cover destination as well.
                self.parent(image.parent)
                try:
                    info=image.stat()
                    if not stat.S_ISREG(info.st_mode) or info.st_size>_MAX_IMAGE_BYTES:
                        image=None
                    else:
                        # Only opaque changing metadata, not a path or raw inode.
                        version=hashlib.sha256(repr((game["id"],info.st_dev,info.st_ino,info.st_size,
                                                     info.st_mtime_ns,info.st_ctime_ns)).encode()).hexdigest()[:20]
                except OSError:
                    image=None
            game["_art_cache"]=(self.token,self.generation,now,image,version)
            return image,version


def _artwork(game,*,force=False):
    library=game["_library"]
    with _INDEX_LOCK:
        index=_INDEX.get(library)
        watcher=index.art if index is not None else _ArtworkIndex(library)
    return watcher.read(game,force=force)


def _visible_artwork(game):
    return _artwork(game)[0]



def _lists(library, scan, watch):
    # Bound directory enumeration too. A configured gamelists directory may be
    # absent (valid empty library), but never follow it to a different library.
    path = library / "gamelists"
    try:
        directory = path.resolve(strict=True)
    except FileNotFoundError:
        return []
    if not directory.is_relative_to(library):
        raise ValueError("invalid gamelists directory")
    watch.add(directory, None, None)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not Path(f"/proc/self/fd/{fd}").resolve(strict=True).is_relative_to(library):
            raise ValueError("invalid gamelists directory")
        with os.scandir(fd) as entries:
            children = list(islice(entries, _MAX_SYSTEMS + 1))
            if len(children) > _MAX_SYSTEMS:
                scan.incomplete = True
            names = []
            for entry in children[:_MAX_SYSTEMS]:
                if entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                    names.append(entry.name)
    finally:
        os.close(fd)
    return [path / system / "gamelist.xml" for system in sorted(names)]


_METADATA_ERROR = object()


def _metadata_signature(library: Path, path: Path, watch: MetadataWatch):
    system_root = path.parent.resolve(strict=True)
    if not system_root.is_relative_to(library):
        raise ValueError("invalid system directory")
    watch.add(system_root, "gamelist.xml", path)
    try:
        target = path.resolve(strict=True)
    except FileNotFoundError:
        return None
    if not target.is_relative_to(library):
        raise ValueError("invalid gamelist")
    # Also monitor the actual destination of a contained gamelist link.
    if target.parent != system_root or target.name != "gamelist.xml":
        watch.add(target.parent, target.name, path)
    return _signature(target.stat())


def _game_index(library: Path, *, verify: str | None = None) -> _Index:
    with _SCAN_LOCKS[hash(library) % len(_SCAN_LOCKS)]:
        with _INDEX_LOCK:
            previous = _INDEX.get(library)
        now = time.monotonic()
        full = not previous or now - previous.checked >= _INDEX_TTL
        dirty: set[Path] = set()
        checked = {}
        fallback_checked, fallback_cursor = now, 0
        if previous and not full:
            full, dirty = previous.watch.changed()
            fallback_checked, fallback_cursor = previous.fallback_checked, previous.fallback_cursor
            if not full and not previous.watch.available and now - fallback_checked >= _FALLBACK_INTERVAL:
                # Unsupported notification sources: touch only a small rotating
                # batch, not the whole tree on each request.
                paths = previous.paths
                for j in range(min(len(paths), _FALLBACK_BATCH)):
                    dirty.add(paths[(fallback_cursor + j) % len(paths)])
                fallback_cursor = (fallback_cursor + _FALLBACK_BATCH) % max(len(paths), 1)
                fallback_checked = now
            if verify and verify in previous.by_id:
                # A detail/favorite request already touches this chosen gamelist.
                # Reconcile its index even if the filesystem missed a notification.
                dirty.add(previous.by_id[verify]["_list"])
            if not full:
                for path in sorted(dirty):
                    try:
                        sig = _metadata_signature(library, path, previous.watch)
                    except (OSError, RuntimeError, ValueError, LookupError):
                        sig = _METADATA_ERROR
                    old = previous.systems.get(path)
                    if not ((old and sig == old.signature) or (not old and sig is None)):
                        checked[path] = sig
                if not checked:
                    previous.fallback_checked, previous.fallback_cursor = fallback_checked, fallback_cursor
                    return previous

        scan = _Scan()
        systems = {}
        games = []
        seen = byte_count = 0
        if full or previous.incomplete:
            # Topology changes, expired safety reconciliation, or an incomplete
            # old scan need a new sorted path list; unchanged XML still reused.
            full = True
            watch = MetadataWatch(library)
            watch.add(library, "gamelists", None)
            try:
                paths = _lists(library, scan, watch)
            except (OSError, ValueError, RuntimeError):
                paths, scan.incomplete = [], True
            fallback_checked, fallback_cursor = now, 0
        else:
            paths, watch = previous.paths, previous.watch

        for path in paths:
            try:
                old = previous.systems.get(path) if previous else None
                if full:
                    sig = _metadata_signature(library, path, watch)
                elif path in checked:
                    sig = checked[path]
                elif old:
                    sig = old.signature  # unchanged platform: no disk access
                else:
                    continue
                if sig is None:
                    continue
                if sig is _METADATA_ERROR:
                    raise ValueError("invalid gamelist")
                byte_count += sig[2]
                if byte_count > _MAX_LIBRARY_XML_BYTES:
                    scan.incomplete = True
                    break
                if old and old.signature == sig and seen + old.seen <= _MAX_GAMES:
                    systems[path] = old
                    games.extend(old.rows)
                    seen += old.seen
                    continue
                rows, count, complete = _iter_games(library, path, sig, scan, _MAX_GAMES - seen)
                games.extend(rows)
                seen += count
                if not complete:
                    break
                systems[path] = _SystemRows(sig, rows, count)
            except (OSError, RuntimeError, ET.ParseError, ValueError, LookupError):
                scan.incomplete = True
        if (previous and not scan.incomplete and not previous.incomplete and len(systems) == len(previous.systems)
                and all(row is previous.systems.get(path) for path, row in systems.items())):
            by_id, games = previous.by_id, previous.games
        else:
            games.sort(key=lambda item: (item["title"].casefold(), item["system"].casefold(), item["id"]))
            by_id = {item["id"]: item for item in games}
        index = _Index(time.monotonic() if full else previous.checked,
                       systems, games, by_id, scan.incomplete, paths, watch,
                       fallback_checked, fallback_cursor, previous.art if previous else _ArtworkIndex(library),
                       previous.views if previous and games is previous.games else _IndexViews(games))
        with _INDEX_LOCK:
            if library not in _INDEX and len(_INDEX) >= 4:
                _INDEX.pop(next(iter(_INDEX)))
            _INDEX[library] = index
        return index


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
    item = {key: game[key] for key in ("id", "title", "system", "playcount", "rating", "lastplayed")}
    item["desc"] = f'{item["system"]} · 已游玩 {item["playcount"]} 次'
    image,version=_artwork(game)
    item["has_image"] = image is not None
    if item["has_image"] and service_id:
        item["image_revision"]=version
        item["image_url"] = f"/api/services/{service_id}/media/{item['id']}?v={version}"
    return item

_CATALOG_PAGE_SIZE = 24


def catalogue_page(settings: dict[str, Any], service_id: str, page: int, query: str, system: str,
                   view: str = "all", favorites: frozenset = frozenset()) -> dict:
    """Search the whole bounded library; neither the dashboard preview nor ROM paths are used."""
    _, library = _roots(settings)
    index = _game_index(library)
    games, incomplete = index.games, index.incomplete
    term, platform = query.strip().casefold(), system.strip().casefold()
    source = index.views.recent() if view == "recent" else games
    matches = source if view != "favorites" and not platform and not term else [
        item for item in source
        if (view != "favorites" or item["id"] in favorites)
        and (not platform or platform == item["system"].casefold())
        and (not term or term in item["title"].casefold())]
    pages = max(1, (len(matches) + _CATALOG_PAGE_SIZE - 1) // _CATALOG_PAGE_SIZE)
    page = min(max(page, 1), pages)
    first = (page - 1) * _CATALOG_PAGE_SIZE
    systems = index.views.catalogue_systems
    return {
        "state": ("partial" if games else "unavailable") if incomplete else ("healthy" if games else "empty"),
        "page": page, "pages": pages, "matched": len(matches),
        "systems": list(systems[:256]), "more_systems": len(systems) > 256,
        "games": [{**_public_game(item, service_id), "favorite": item["id"] in favorites, "play_count": item["_play_count"]}
                  for item in matches[first:first + _CATALOG_PAGE_SIZE]],
    }


def game_detail(settings, service_id, game_id, *, metadata=True):
    """Keep large descriptions out of the index/dashboard. Parse only one capped gamelist on detail."""
    _, library = _roots(settings)
    indexed = _game_index(library, verify=game_id).by_id
    row = indexed.get(game_id)
    if row is None:
        return None
    if not metadata:
        return {"id": game_id}
    for game in _gamelist(library, row["_list"], detail=True):
        title = _text(game, "name", 200)
        if not title or _id(row["system"], (game.get("path") or "").strip(), title) != game_id:
            continue
        try:
            rating = float(game.get("rating") or "")
        except ValueError:
            rating = None
        if rating is not None and (not math.isfinite(rating) or not 0 <= rating <= 1):
            rating = None
        return {"id": game_id, "title": title, "system": row["system"],
                "description": _text(game, "desc", 1600),
                **{field: _text(game, field, 100) for field in ("developer", "publisher", "genre", "players")},
                "releasedate": _stamp(game.get("releasedate"), date_only=True)[:8] or None,
                "rating": rating, "play_count": _number(game.get("playcount")),
                "playtime_seconds": _number(game.get("playtime")),
                "lastplayed": _stamp(game.get("lastplayed")) or None}
    return None


def read_library(settings: dict[str, Any] | None = None, service_id: str = "") -> dict[str, Any]:
    _, library = _roots(settings)
    index = _game_index(library)
    games, incomplete = index.games, index.incomplete
    if not games and incomplete:
        return {"adapter": "es-de", "state": "unavailable", "systems": [], "games": []}
    if not games:
        return {"adapter": "es-de", "state": "empty", "counts": {"games": 0}, "systems": [], "games": []}
    # Stable top 100, play totals, last-played and deterministic daily pick
    # are derived once for this index/day, not once per snapshot request.
    ordered, latest, total, daily = index.views.summary(_daily_date(settings))
    return {
        "adapter": "es-de", "state": "partial" if incomplete else "healthy",
        **({} if incomplete else {"counts": {"games": len(games), "played": total}}),
        "systems": list(index.views.systems),
        "games": [_public_game(item, service_id) for item in ordered],
        "last_played": _public_game(latest, service_id) if latest else None,
        "daily_pick": _public_game(daily, service_id),
    }


def find_game_image(game_id: str, settings: dict[str, Any] | None = None) -> Path | None:
    if len(game_id) != 32 or any(char not in "0123456789abcdef" for char in game_id):
        return None
    _, library = _roots(settings)
    indexed = _game_index(library).by_id
    game = indexed.get(game_id)
    return _artwork(game,force=True)[0] if game else None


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
