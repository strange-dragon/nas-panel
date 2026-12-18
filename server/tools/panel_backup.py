"""Create or verify a private NAS Panel backup directory; does not restore live data."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import time

DB = "auth.sqlite3"
ENV = "panel.env"
MANIFEST = "manifest.json"
VERSION = 1
BLOCK_SIZE = 1024 * 1024
MAX_MANIFEST_BYTES = 8 * BLOCK_SIZE
ACCOUNT = re.compile(r"[0-9a-f]{64}")
ACCOUNT_FILE = re.compile(r"(?:users/[0-9a-f]{64}/layout\.json|profiles/[0-9a-f]{64}\.json)")
REQUIRED_TABLES = {"auth_sessions", "oidc_flows", "services", "service_user_credentials"}


def _check_file(path: Path) -> None:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Expected a regular file (symbolic links are not allowed)")


def _directory(path: Path) -> None:
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise ValueError("Expected a directory (symbolic links are not allowed)")


def _copy_private(source: Path, output: Path, name: str) -> None:
    _check_file(source)
    parent = output
    parts = Path(name).parts
    for component in parts[:-1]:
        parent = parent / component
        parent.mkdir(mode=0o700, exist_ok=True)
    destination = parent / parts[-1]
    with _open_regular(source) as src:
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as dst:
            shutil.copyfileobj(src, dst, BLOCK_SIZE)


def _open_regular(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Expected a regular file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _fingerprint(path: Path) -> dict:
    with _open_regular(path) as file:
        size = os.fstat(file.fileno()).st_size
        return {"bytes": size, "sha256": hashlib.file_digest(file, "sha256").hexdigest()}


def _source_files(data_dir: Path):
    content = data_dir / "content.json"
    if content.exists() or content.is_symlink():
        yield "content.json", content

    users = data_dir / "users"
    if users.exists() or users.is_symlink():
        _directory(users)
        for user in sorted(users.iterdir()):
            if ACCOUNT.fullmatch(user.name):
                _directory(user)
                layout = user / "layout.json"
                if layout.exists() or layout.is_symlink():
                    yield f"users/{user.name}/layout.json", layout

    profiles = data_dir / "profiles"
    if profiles.exists() or profiles.is_symlink():
        _directory(profiles)
        for profile in sorted(profiles.iterdir()):
            if profile.suffix == ".json" and ACCOUNT.fullmatch(profile.stem):
                yield f"profiles/{profile.name}", profile


def _sqlite_snapshot(source: Path, destination: Path) -> None:
    _check_file(source)
    os.close(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    deadline = time.monotonic() + 60

    def progress(_status: int, _remaining: int, _total: int) -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError("SQLite backup timed out; pause Panel writes and try again")

    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as src:
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst, pages=128, progress=progress, sleep=0.05)
            if dst.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise ValueError("Could not make a standalone SQLite snapshot")


def _verify_sqlite(path: Path) -> None:
    # The backup is a checked, standalone file with no WAL or other sidecars.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not REQUIRED_TABLES.issubset(tables):
            raise ValueError("SQLite file is not an initialized NAS Panel database")


def verify_backup(directory: Path) -> int:
    _directory(directory)
    directory = directory.resolve()
    manifest = directory / MANIFEST
    with _open_regular(manifest) as file:
        content = file.read(MAX_MANIFEST_BYTES + 1)
    if len(content) > MAX_MANIFEST_BYTES:
        raise ValueError("Backup manifest exceeds its size limit")
    doc = json.loads(content)
    if not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != VERSION:
        raise ValueError("Unsupported backup manifest")
    files = doc.get("files")
    if not isinstance(files, dict) or not {DB, ENV}.issubset(files):
        raise ValueError("Backup manifest is missing required files")
    for name, record in files.items():
        if name not in (DB, ENV, "content.json") and not ACCOUNT_FILE.fullmatch(name):
            raise ValueError("Backup manifest contains an unexpected path")
        if not isinstance(record, dict) or set(record) != {"bytes", "sha256"} or type(record["bytes"]) is not int:
            raise ValueError("Backup manifest contains an invalid file record")

    actual = set()
    # No following symlinked directories or verifying files not inventoried by the manifest.
    for root, subdirs, filenames in os.walk(directory, onerror=_raise):
        for subdir in subdirs:
            _directory(Path(root) / subdir)
        for filename in filenames:
            path = Path(root) / filename
            _check_file(path)
            actual.add(path.relative_to(directory).as_posix())
    if actual != set(files) | {MANIFEST}:
        raise ValueError("Backup files do not match the manifest")

    for name, expected in files.items():
        if _fingerprint(directory / name) != expected:
            raise ValueError("Backup checksum or file size does not match the manifest")
    _verify_sqlite(directory / DB)
    return len(files)


def _raise(error: OSError) -> None:
    raise error


def create_backup(*, db: Path, data_dir: Path, env_file: Path, output: Path) -> int:
    _directory(data_dir)
    _check_file(db)
    _check_file(env_file)
    output = output.parent.resolve(strict=True) / output.name
    if output.is_relative_to(data_dir.resolve()):
        raise ValueError("The backup directory must be outside Panel's live data directory")

    # Never reuse or overwrite an existing directory, even if it looks like a backup.
    output.mkdir(mode=0o700)
    try:
        _sqlite_snapshot(db, output / DB)
        _copy_private(env_file, output, ENV)
        names = [DB, ENV]
        for name, source in _source_files(data_dir):
            _copy_private(source, output, name)
            names.append(name)
        doc = {
            "version": VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "files": {name: _fingerprint(output / name) for name in sorted(names)},
        }
        fd = os.open(output / MANIFEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(doc, file, indent=2)
            file.write("\n")
        return verify_backup(output)
    except BaseException:
        shutil.rmtree(output)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="Create and verify a new private backup directory")
    create.add_argument("--db", type=Path, required=True, help="Effective NAS Panel SQLite database")
    create.add_argument("--data-dir", type=Path, required=True, help="Effective NAS Panel data directory")
    create.add_argument("--env-file", type=Path, required=True, help="Effective Panel environment file; may contain secrets")
    create.add_argument("--output", type=Path, required=True, help="New directory under a trusted existing parent")
    verify = commands.add_parser("verify", help="Check the file list, SHA-256 hashes, and SQLite integrity")
    verify.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "create":
            count = create_backup(db=args.db, data_dir=args.data_dir, env_file=args.env_file, output=args.output)
        else:
            count = verify_backup(args.directory)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Backup failed: {error}", file=sys.stderr)
        return 1
    print(f"Backup verified: {count} files; SQLite integrity OK.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
