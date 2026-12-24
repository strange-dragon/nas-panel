"""Create, verify, or stage a private NAS Panel backup without restoring live data."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing, contextmanager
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


def _open_regular(path: Path | str, *, dir_fd: int | None = None):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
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


# Match the service store's startup marker without importing app config.
SUPPORTED_SERVICE_SCHEMA_VERSIONS = (1, 2, 3, 4, 5)


def _verify_sqlite(path: Path, *, check_restore_compatibility: bool = False) -> None:
    # The backup is a checked, standalone file with no WAL or other sidecars.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not REQUIRED_TABLES.issubset(tables):
            raise ValueError("SQLite file is not an initialized NAS Panel database")
        if not check_restore_compatibility:
            return  # generic archive verification is not a restore-compatibility assertion
        version = None
        if "nas_service_schema" in tables:
            # No marker table means the legacy additive startup migration applies.
            rows = db.execute("SELECT id, version FROM nas_service_schema LIMIT 2").fetchall()
            if len(rows)!=1 or rows[0][0]!=1 or type(rows[0][1]) is not int or rows[0][1] not in SUPPORTED_SERVICE_SCHEMA_VERSIONS:
                raise ValueError("SQLite service schema is incompatible with this Panel release")
            version = rows[0][1]
        if version in (2,3,4,5) or "service_credential_epochs" in tables:
            # Support both `python tools/panel_backup.py` and `python -m tools.panel_backup`.
            if __package__ in (None, "") and str(Path(__file__).resolve().parents[1]) not in sys.path:
                sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from app.credential_epoch_schema import validate_credential_epochs
            try:
                validate_credential_epochs(db, required=version in (2,3,4,5))
            except ValueError as exc:
                raise ValueError(f"SQLite service schema is incompatible: {exc}") from exc

        if version in (3,4,5) or {"panel_shared_download_grants","panel_shared_download_events"} & tables:
            if __package__ in (None, "") and str(Path(__file__).resolve().parents[1]) not in sys.path:
                sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
            from app.shared_download_schema import schema
            schema(db,required=version in (3,4,5))

        if version in (4,5) or any(r[1]=="sso_revision" for r in db.execute("PRAGMA table_info(services)")):
            if __package__ in (None, "") and str(Path(__file__).resolve().parents[1]) not in sys.path:
                sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
            from app.sso_revision_schema import validate_sso_revision
            validate_sso_revision(db)
        if version == 5 or any(r[1]=="download_revision" for r in db.execute("PRAGMA table_info(services)")):
            from app.shared_download_schema import validate_download_revision
            validate_download_revision(db)

        # Optional v1 local journal: old schema 1–3 backups without it remain valid.
        # Check objects (including an invalid view), not only table names.
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='sso_enrollment_requests'").fetchone():
            if __package__ in (None, "") and str(Path(__file__).resolve().parents[1]) not in sys.path:
                sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
            from app.sso_enrollment_schema import validate
            validate(db, check_rows=True)


def _read_manifest(file) -> dict:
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
        if (not isinstance(record, dict) or set(record) != {"bytes", "sha256"}
                or type(record["bytes"]) is not int or record["bytes"] < 0
                or not isinstance(record["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", record["sha256"])):
            raise ValueError("Backup manifest contains an invalid file record")
    return files


def verify_backup(directory: Path) -> int:
    _directory(directory)
    directory = directory.resolve()
    with _open_regular(directory / MANIFEST) as file:
        files = _read_manifest(file)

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


@contextmanager
def _directory_at(parent_fd: int, parts: tuple[str, ...], *, create: bool = False):
    # Anchor every component: no symlink may redirect a source or destination path.
    with ExitStack() as stack:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=parent_fd)
                except FileExistsError:
                    pass
            parent_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
            stack.callback(os.close, parent_fd)
        yield parent_fd


@contextmanager
def _absolute_directory(path: Path):
    root, *parts = path.parts
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    with ExitStack() as stack:
        stack.callback(os.close, fd)
        with _directory_at(fd, tuple(parts)) as target:
            yield target


def _stage_path(path: Path) -> Path:
    if ".." in path.parts:
        raise ValueError("Use real directory paths without '..' or symbolic links")
    return Path("/", *path.absolute().parts[1:])


def _overlaps(left: Path, right: Path) -> bool:
    return left.is_relative_to(right) or right.is_relative_to(left)


def _check_source_inventory(root_fd: int, names: set[str]) -> None:
    remaining = names | {MANIFEST}
    directories = {parent.as_posix() for name in names for parent in Path(name).parents if parent.parts}

    def check(fd: int, prefix: str = "") -> None:
        with os.scandir(fd) as entries:
            for entry in entries:
                name = prefix + entry.name
                if name in directories and entry.is_dir(follow_symlinks=False):
                    with _directory_at(fd, (entry.name,)) as child:
                        check(child, name + "/")
                elif name in remaining and entry.is_file(follow_symlinks=False):
                    remaining.remove(name)
                else:
                    raise ValueError("Backup contains unlisted paths or non-regular entries")

    check(root_fd)
    if remaining:
        raise ValueError("Backup files do not match the manifest")


def _check_bytes(source, destination, expected: dict) -> None:
    size, digest = 0, hashlib.sha256()
    while block := source.read(BLOCK_SIZE):
        size += len(block)
        if size > expected["bytes"]:
            raise ValueError("Backup checksum or file size does not match the manifest")
        digest.update(block)
        if destination is not None:
            destination.write(block)
    if size != expected["bytes"] or digest.hexdigest() != expected["sha256"]:
        raise ValueError("Backup checksum or file size does not match the manifest")


def _stage_member(bundle_fd: int, output_fd: int | None, name: str, expected: dict) -> None:
    *dirs, file = Path(name).parts
    with _directory_at(bundle_fd, tuple(dirs)) as source_fd, _open_regular(file, dir_fd=source_fd) as source:
        if output_fd is None:
            _check_bytes(source, None, expected)
            return
        with _directory_at(output_fd, tuple(dirs), create=True) as target:
            fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=target)
            with os.fdopen(fd, "wb") as destination:
                _check_bytes(source, destination, expected)


def stage_backup(*, directory: Path, output: Path, live_data_dir: Path, include_env: bool = False) -> int:
    """Verify a backup and stage a separate, disposable copy; never activate it."""
    directory, output = _stage_path(directory), _stage_path(output)
    # The supplied live path is a guard only; none of its files are opened.
    live_paths = {live_data_dir.resolve(),
                  (Path(__file__).resolve().parents[1] / "data").resolve()}
    if any(_overlaps(candidate, live) for candidate in (directory, output) for live in live_paths):
        raise ValueError("Backup and staging directories must be outside Panel's live data directory")
    if _overlaps(directory, output):
        raise ValueError("Staging cannot use or contain the backup directory")
    with _absolute_directory(output.parent) as parent_fd, _absolute_directory(directory) as bundle_fd:
        parent = os.fstat(parent_fd)
        if parent.st_uid != os.geteuid() or parent.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ValueError("Staging parent must be owned by the current user and not writable by others")
        with _open_regular(MANIFEST, dir_fd=bundle_fd) as file:
            files = _read_manifest(file)
        _check_source_inventory(bundle_fd, set(files))

        os.mkdir(output.name, mode=0o700, dir_fd=parent_fd)  # Atomic; even an empty or linked target is rejected.
        try:
            with _directory_at(parent_fd, (output.name,)) as stage:
                with _directory_at(stage, ("data",), create=True) as data:
                    for name, expected in files.items():
                        destination = (stage if include_env else None) if name == ENV else data
                        _stage_member(bundle_fd, destination, name, expected)
                _verify_sqlite(output / "data" / DB, check_restore_compatibility=True)
            return len(files) - (0 if include_env else 1)
        except BaseException:
            shutil.rmtree(output.name, dir_fd=parent_fd)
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
    stage = commands.add_parser("stage", help="Verify a backup and write a private, offline recovery copy")
    stage.add_argument("directory", type=Path, help="Existing backup directory")
    stage.add_argument("--output", type=Path, required=True, help="New directory under a trusted existing parent")
    stage.add_argument("--live-data-dir", type=Path, required=True, help="Actual live data directory to exclude")
    stage.add_argument("--include-env", action="store_true", help="Also copy the sensitive panel.env; never load it")
    args = parser.parse_args()
    try:
        if args.command == "create":
            count = create_backup(db=args.db, data_dir=args.data_dir, env_file=args.env_file, output=args.output)
        elif args.command == "stage":
            count = stage_backup(directory=args.directory, output=args.output, live_data_dir=args.live_data_dir,
                                 include_env=args.include_env)
            print(f"Recovery copy staged: {count} files; SQLite integrity OK. No live data changed.")
            return 0
        else:
            count = verify_backup(args.directory)
    except (OSError, ValueError, sqlite3.Error) as error:
        if args.command == "stage":
            if isinstance(error, FileExistsError):
                detail = "output directory already exists"
            elif isinstance(error, OSError):
                detail = "could not access the directories or files without following symbolic links"
            elif isinstance(error, sqlite3.Error):
                detail = "could not verify the staged SQLite database"
            else:
                detail = str(error)
            print(f"Recovery staging failed: {detail}", file=sys.stderr)
            return 1
        print(f"Backup failed: {error}", file=sys.stderr)
        return 1
    print(f"Backup verified: {count} files; SQLite integrity OK.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
