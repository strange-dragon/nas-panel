"""Read-only authorizer for the operator's independently verified active head.

This module never stages, publishes, renews or reloads anything. The publisher
must persist its generation and grant epochs across crashes: a new grant starts
at its publication generation; renewal preserves that grant's epoch.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
import hashlib
import json
import os
import re
import stat
import threading
import time

from .. import config
from .browser_session import BrowserSessionError, qbit_stable_version

_HEX32 = re.compile(r"[a-f0-9]{32}\Z")
_HEX64 = re.compile(r"[a-f0-9]{64}\Z")
_GROUP = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}\Z")
_MAX = 32768
_TTL = 60


def _uint(value):
    return type(value) is int and 0 < value < 2**53


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _mnt(fd):
    # Linux fdinfo's mount ID distinguishes read-only bind mounts sharing st_dev.
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        return int(next(line for line in info if line.startswith("mnt_id:")).split()[1])


def _check_mount(fd):
    mid = _mnt(fd)
    # Mount ID (not device number) and exact target; refuse nested overlay
    # mounts, disk-backed old heads, or a read-only parent filesystem alone.
    with open("/proc/self/mountinfo", "rb") as info:
        left = 1024*1024
        prefix = str(mid).encode() + b" "
        while left > 0:
            line = info.readline(min(32768, left))
            if not line or not line.endswith(b"\n"):
                break
            left -= len(line)
            if line.startswith(prefix):
                fields, fs = line.split(b" - ", 1)
                if (fields.split()[4] == b"/run/nas-panel-active" and
                        fs.split()[0] == b"tmpfs" and os.fstatvfs(fd).f_flag & os.ST_RDONLY):
                    return mid
                break
    raise ValueError


def _read_head():
    if 0 in os.getresuid():
        raise ValueError
    return _read_mounted_head()


class _ReplacedHead(ValueError):
    """An opened inode was displaced while observing the current pathname."""


def _read_mounted_head():
    # Atomic root renewals can unlink the previous inode between open/fstat,
    # read/fstat or final pathname verification. Never authorize its bytes:
    # reopen once from the verified mount root, then check the new head fully.
    # Missing files, malformed metadata/content and repeated races still deny.
    try:
        return _read_mounted_head_once()
    except _ReplacedHead:
        return _read_mounted_head_once()


def _inode(st):
    return st.st_dev,st.st_ino


def _metadata(st):
    return _inode(st),st.st_uid,st.st_gid,st.st_mode,st.st_size,st.st_mtime_ns


def _read_mounted_head_once():
    with ExitStack() as stack:
        def acquire(name, flags, parent=None):
            fd = os.open(name, flags | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
            stack.callback(os.close, fd)
            st = os.fstat(fd)
            if st.st_uid != 0 or st.st_mode & 0o022:
                raise ValueError
            return fd, st

        root, _ = acquire("/", os.O_RDONLY | os.O_DIRECTORY)
        run, _ = acquire("run", os.O_RDONLY | os.O_DIRECTORY, root)
        mount, _ = acquire("nas-panel-active", os.O_RDONLY | os.O_DIRECTORY, run)
        mount_id = _check_mount(mount)
        if _mnt(run) == mount_id:
            raise ValueError
        fd, st = acquire("active.json", os.O_RDONLY | os.O_NONBLOCK, mount)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink not in (0,1) or
                not 0 < st.st_size <= _MAX or _mnt(fd) != mount_id):
            raise ValueError
        if st.st_nlink == 0:
            raise _ReplacedHead
        with os.fdopen(fd, "rb", closefd=False) as stream:
            value = stream.read(_MAX + 1)
        after = os.fstat(fd)
        if len(value) != st.st_size or _metadata(st) != _metadata(after):
            raise ValueError
        if after.st_nlink == 0:
            raise _ReplacedHead
        if after.st_nlink != 1 or st.st_ctime_ns != after.st_ctime_ns:
            raise ValueError
        # A rename just after the final fstat can also displace the inode.
        # A missing path must deny immediately, not fall back to old bytes.
        current = os.stat("active.json", dir_fd=mount, follow_symlinks=False)
        # An observed unsafe successor is a real authority error, not merely
        # a displaced valid inode to hide with another successful open.
        if (not stat.S_ISREG(current.st_mode) or current.st_uid != 0 or
                current.st_mode & 0o022 or current.st_nlink not in (0,1) or
                not 0 < current.st_size <= _MAX):
            raise ValueError
        if _inode(current) != _inode(after) or current.st_nlink == 0:
            raise _ReplacedHead
        if (current.st_nlink != 1 or _metadata(current) != _metadata(after)
                or current.st_ctime_ns != after.st_ctime_ns):
            raise ValueError
        return value


def login_revision(service):
    # Legacy projections (protocol v1/v2) called this config_revision. Current
    # database reads always carry sso_revision; keep the on-wire field stable.
    return service.get("sso_revision", service.get("config_revision", service.get("revision")))


def binding_digest(service, qbit_version):
    # This binds the reviewed native UI identity strategy as well as both ends
    # of the route and its group ACL. Collector credentials aren't UI bindings.
    data = ["nas-panel-bridge-binding-v1", config.PANEL_PUBLIC_ORIGIN, service["id"],
            login_revision(service), service["adapter_id"],
            service["base_url"], service["public_url"], service["visibility"],
            sorted(set(service["allowed_groups"])), service["credential_mode"], qbit_version]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Grant:
    epoch: int
    binding: str
    version: str | None
    continuity: int
    edge_groups: tuple[str,...] | None = field(default=None,repr=False)

    def permits(self,user:dict) -> bool:
        # None occurs only in an explicitly selected historical v1 reader.
        if self.edge_groups is None:
            return True
        groups=user.get("groups")
        return isinstance(groups,list) and any(isinstance(g,str) and g in self.edge_groups for g in groups)


def _edge_groups(value):
    if (not isinstance(value,list) or not 1<=len(value)<=16
            or any(not isinstance(g,str) or not _GROUP.fullmatch(g) for g in value)
            or value!=sorted(set(value))):
        raise ValueError
    return tuple(value)


def _edge_ceiling(service,groups):
    # Independently verify against the current raw registration, never the
    # member-facing redacted row or a host-supplied fake admin scope.
    admins=set(config.OIDC_ADMIN_GROUPS)
    selected=set(groups)
    if not admins or not admins<=selected:
        return False
    visibility=service["visibility"]
    if service["adapter_id"]=="qbittorrent":
        return visibility=="admin" and selected==admins
    if visibility=="groups":
        return selected<=admins|set(service["allowed_groups"])
    if visibility=="admin":
        return selected==admins
    return visibility=="members"


class ActiveLease:
    def __init__(self, deployment, *, schema=2):
        if type(schema) is not int or schema not in (1,2):
            raise ValueError("unsupported active schema")
        if not isinstance(deployment, str) or not _HEX32.fullmatch(deployment):
            raise ValueError("invalid active deployment")
        self.deployment = deployment
        self.schema = schema
        self._lock = threading.Lock()
        self._generation = self._continuity = 0
        self._digest = None
        self._grants = {}
        self._deadline = self._expires_at = 0.
        self._broken = False

    def _current(self):
        # Lock includes the read; an older concurrent reader can't race a revoke.
        raw = _read_head()
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        now, mono = time.time(), time.monotonic()
        if (set(data) != {"schema","deployment","generation","issued_at","expires_at","services"}
                or type(data["schema"]) is not int or data["schema"] != self.schema
                or data["deployment"] != self.deployment):
            raise ValueError
        gen, start, end, services = (data[k] for k in ("generation","issued_at","expires_at","services"))
        if (not all(map(_uint, (gen, start, end))) or not start <= now < end
                or end-start > _TTL or gen < self._generation or not isinstance(services, dict)
                or len(services) > 32):
            raise ValueError
        digest = hashlib.sha256(raw).digest()
        if gen == self._generation:
            if self._broken or digest != self._digest or mono >= self._deadline:
                raise ValueError
            return self._grants
        grants = {}
        for sid, record in services.items():
            expected={"config_revision","grant_epoch","binding_sha256","qbit_version"}
            if self.schema==2:expected.add("edge_groups")
            if not _HEX32.fullmatch(sid) or not isinstance(record,dict) or set(record)!=expected:
                raise ValueError
            rev, epoch, bind, version = (record[k] for k in ("config_revision","grant_epoch","binding_sha256","qbit_version"))
            if (not _uint(rev) or not _uint(epoch) or epoch > gen or not _HEX64.fullmatch(bind)
                    or (version is not None and not qbit_stable_version(version))):
                raise ValueError
            groups=_edge_groups(record["edge_groups"]) if self.schema==2 else None
            entry = (rev, epoch, bind, version, groups)
            if entry != self._grants.get(sid) and epoch <= self._generation:
                raise ValueError
            grants[sid] = entry
        # No request may have observed the preceding head's expiration. If
        # intervals do not demonstrably overlap on both clocks, new authority
        # is valid now, but no pre-gap ticket or session may spring back.
        issued_mono = mono - (now - start)
        if (self._generation and not self._broken and
                (start >= self._expires_at or issued_mono >= self._deadline)):
            self._continuity += 1
        self._expires_at = end
        self._digest, self._generation, self._grants = digest, gen, grants
        self._deadline, self._broken = mono + (end-now), False
        return grants

    def inspect(self, service):
        """A single checked observation; never return another service or stale state."""
        with self._lock:
            try:
                record = self._current().get(service["id"])
            except (OSError, ValueError, TypeError, KeyError, StopIteration, IndexError, RecursionError, AttributeError):
                if not self._broken:
                    self._continuity += 1
                    self._broken = True
                return "unknown", None
            if record is None:
                return "inactive", None
            rev, epoch, bind, version, groups = record
            try:
                correct = (login_revision(service) == rev and
                           service["adapter_id"] == ("webmusic" if version is None else "qbittorrent") and
                           binding_digest(service, version) == bind and
                           (groups is None or _edge_ceiling(service,groups)))
            except (ValueError, TypeError, KeyError):
                correct = False
            if not correct:
                return "inactive", None
            return "active", Grant(epoch, bind, version, self._continuity,groups)

    def confirms_grant_absent(self,sid,*,allow_expired_empty):
        """Management evidence only: read the exact root-owned *empty* head.
        An expired empty head can never grant access. Without an open route
        the issuer intentionally does not renew it. Never use for admission.
        """
        with self._lock:
            try:
                if self.schema!=2 or not _HEX32.fullmatch(sid):return False
                try:return sid not in self._current()
                except (ValueError,OSError,KeyError,TypeError,RecursionError):
                    if not allow_expired_empty:return False
                raw=_read_head();d=json.loads(raw.decode("utf-8"),object_pairs_hook=_unique)
                if (set(d)!={"schema","deployment","generation","issued_at","expires_at","services"}
                        or type(d["schema"]) is not int or d["schema"]!=self.schema or d["deployment"]!=self.deployment
                        or d["services"]!={} or not all(_uint(d[k]) for k in ("generation","issued_at","expires_at"))):
                    return False
                gen,start,end=(d[k] for k in ("generation","issued_at","expires_at"))
                return (end<=time.time() and 0<end-start<=_TTL and gen>=self._generation
                        and (gen!=self._generation or self._digest==hashlib.sha256(raw).digest()))
            except (OSError,ValueError,TypeError,KeyError,IndexError,StopIteration,RecursionError,AttributeError):
                return False

    def require(self, service, user=None):
        # The legacy v1 structural API is retained only for the explicitly
        # selected old reader. A v2 effect must supply the verified user.
        grant=self.inspect(service)[1]
        if grant is None or (self.schema==2 and (user is None or not grant.permits(user))):
            raise BrowserSessionError("bridge_denied")
        if self.schema==2:
            from . import store
            if not store.can_access(service,user) or (service["adapter_id"]=="qbittorrent" and user.get("role")!="admin"):
                raise BrowserSessionError("bridge_denied")
        return grant
