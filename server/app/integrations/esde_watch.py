"""Demand-driven Linux directory notifications for ES-DE metadata.

No watcher thread, recursive file walk, ROM reads or timer. Only known
directories inside the approved library are watched. On unsupported mounts,
watch limits or queue overflow, the caller can reconcile bounded metadata.
"""
from __future__ import annotations

import ctypes
import os
import struct
from pathlib import Path

_HEADER = struct.Struct("iIII")
_CHANGE = 0x4 | 0x8 | 0x40 | 0x80 | 0x100 | 0x200  # attributes, close-write, rename, create/delete
_INVALID = 0x400 | 0x800 | 0x2000 | 0x4000 | 0x8000  # moved/deleted watch, unmount, overflow, ignored
_MASK = _CHANGE | 0x400 | 0x800
_MAX_WATCHES = 1026  # two per bounded system plus library + gamelists


class MetadataWatch:
    def __init__(self, library: Path):
        self.library = library
        self.fd = -1
        self.rules: dict[int, set[tuple[bytes | None, Path | None]]] = {}
        self.rule_count = 0
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            init, self._add = libc.inotify_init1, libc.inotify_add_watch
            init.argtypes, init.restype = [ctypes.c_int], ctypes.c_int
            self._add.argtypes, self._add.restype = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32], ctypes.c_int
            self.fd = init(os.O_NONBLOCK | os.O_CLOEXEC)
        except (AttributeError, OSError):
            pass

    @property
    def available(self) -> bool:
        return self.fd >= 0

    def close(self):
        if self.fd >= 0:
            fd, self.fd = self.fd, -1
            try:
                os.close(fd)
            except OSError:
                pass
        self.rules.clear()
        self.rule_count = 0

    def __del__(self):
        self.close()

    def add(self, directory: Path, name: str | None, dirty: Path | None):
        if not self.available:
            return
        # Resolve and verify the opened directory, not an untrusted symlink.
        fd = -1
        try:
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            opened = Path(f"/proc/self/fd/{fd}")
            if not opened.resolve(strict=True).is_relative_to(self.library):
                raise ValueError("invalid metadata watch")
            wd = self._add(self.fd, os.fsencode(opened), _MASK | 0x1000000)  # IN_ONLYDIR
            if wd < 0 or (wd not in self.rules and len(self.rules) >= _MAX_WATCHES):
                raise OSError("metadata watch unavailable")
            rule = (os.fsencode(name) if name is not None else None, dirty)
            rules = self.rules.setdefault(wd, set())
            if rule not in rules:
                if self.rule_count >= _MAX_WATCHES:
                    raise OSError("metadata watch rule limit")
                rules.add(rule)
                self.rule_count += 1
        except (OSError, ValueError, RuntimeError):
            self.close()
        finally:
            if fd >= 0:
                os.close(fd)

    def changed(self) -> tuple[bool, set[Path]]:
        if not self.available:
            return False, set()
        dirty: set[Path] = set()
        try:
            # Nonblocking with a bounded event budget. A huge burst cannot
            # hide a change behind endless events: request one reconciliation.
            for _ in range(4):
                try:
                    data = os.read(self.fd, 65536)
                except BlockingIOError:
                    return False, dirty
                if not data:
                    break
                offset = 0
                while offset + _HEADER.size <= len(data):
                    wd, mask, _, n = _HEADER.unpack_from(data, offset)
                    offset += _HEADER.size
                    if mask & _INVALID or n > len(data) - offset or wd not in self.rules:
                        return True, set()
                    name = data[offset:offset + n].split(b"\0", 1)[0]
                    offset += n
                    for pattern, path in self.rules[wd]:
                        if pattern is None or pattern == name:
                            if path is None:
                                return True, set()  # root or system topology
                            dirty.add(path)
            return True, set()
        except OSError:
            self.close()
            return True, set()
