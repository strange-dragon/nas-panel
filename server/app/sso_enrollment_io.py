"""Panel-side wire boundary. No proxy files, sockets, upstreams or host commands."""
from __future__ import annotations

import json
import os
import re
import stat
import uuid
import unicodedata
from contextlib import contextmanager

PROJECTION = "/run/nas-panel-enrollment"
INBOX = "/run/nas-panel-enrollment-inbox"
ID = re.compile(r"[a-f0-9]{32}\Z")
GROUP = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}\Z")
MAX_REV = 2**31-1
CODES = {"unknown_candidate", "revision_conflict", "invalid_transition", "group_scope",
         "id_conflict", "capacity", "invalid_request"}
FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


def unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate key")
        result[k] = v
    return result


def identifier(v):
    return isinstance(v, str) and bool(ID.fullmatch(v))


def revision(v):
    return type(v) is int and 0 <= v <= MAX_REV


def valid_groups(v):
    return (isinstance(v, list) and len(v) <= 16
            and all(isinstance(g, str) and GROUP.fullmatch(g) for g in v)
            and v == sorted(set(v)))


def checked_node(fd, *, directory, mode, owner, readonly):
    s = os.fstat(fd)
    if (not (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink == 1)
            or stat.S_IMODE(s.st_mode) != mode or s.st_uid != owner
            or bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY) != readonly):
        raise ValueError("untrusted mount")


@contextmanager
def directory(path, *, projection):
    # Fixed deployment paths only. /run is host-created; open each fixed component
    # relative to its verified parent, never follow a user-controlled symlink.
    uid = os.geteuid()
    if uid == 0:
        raise ValueError("nonroot panel required")
    parent, name = os.path.split(path)
    p = os.open(parent, FLAGS | os.O_DIRECTORY)
    try:
        st = os.fstat(p)
        if st.st_uid != 0 or stat.S_IMODE(st.st_mode) & 0o022:
            raise ValueError("untrusted parent")
        fd = os.open(name, FLAGS | os.O_DIRECTORY, dir_fd=p)
    finally:
        os.close(p)
    try:
        checked_node(fd, directory=True, mode=0o755 if projection else 0o700,
                     owner=0 if projection else uid, readonly=projection)
        yield fd
    finally:
        os.close(fd)


def projected_json(fd, name, limit):
    f = os.open(name, FLAGS, dir_fd=fd)
    try:
        checked_node(f, directory=False, mode=0o644, owner=0, readonly=True)
        before = os.fstat(f)
        if not 0 < before.st_size <= limit:
            raise ValueError("invalid projection size")
        with os.fdopen(f, "rb", closefd=False) as stream:
            raw = stream.read(limit + 1)
        after = os.fstat(f)
        if len(raw) != before.st_size or len(raw) != after.st_size or before.st_ctime_ns != after.st_ctime_ns:
            raise ValueError("invalid projection size")
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    finally:
        os.close(f)


def catalog(fd):
    top = projected_json(fd, "catalog.json", 128 * 1024)
    if (not isinstance(top, dict) or set(top) != {"version", "candidates"} or type(top["version"]) is not int
            or top["version"] != 1 or not isinstance(top["candidates"], list) or len(top["candidates"]) > 32):
        raise ValueError("invalid catalog")
    rows = {}
    services = set()
    for r in top["candidates"]:
        ext={"allow_reenroll","retirement_receipt"} if isinstance(r,dict) and "allow_reenroll" in r else set()
        if not isinstance(r, dict) or set(r)-ext != {
            "candidate_id", "service_id", "config_revision", "adapter_id", "label", "allowed_groups", "required_groups", "groups", "revision", "state"
        }:
            raise ValueError("invalid candidate")
        cid, sid, label, state = r["candidate_id"], r["service_id"], r["label"], r["state"]
        if (ext and (r["allow_reenroll"] is not True or not identifier(r.get("retirement_receipt")) or state!="retired")
                or not identifier(cid) or cid in rows or not identifier(sid) or sid in services
                or r["adapter_id"] not in ("webmusic", "qbittorrent") or state not in ("available", "staged", "retired")
                or not isinstance(label, str) or not 1 <= len(label) <= 64 or any(unicodedata.category(ch)[0] == "C" for ch in label)
                or not revision(r["config_revision"]) or not r["config_revision"]
                or not valid_groups(r["allowed_groups"]) or not r["allowed_groups"] or not valid_groups(r["groups"])
                or not valid_groups(r["required_groups"]) or not r["required_groups"]
                or not set(r["required_groups"]) <= set(r["allowed_groups"])
                or (state == "staged" and not set(r["required_groups"]) <= set(r["groups"]))
                or (r["adapter_id"] == "qbittorrent" and state == "staged" and r["groups"] != r["required_groups"])
                or not set(r["groups"]) <= set(r["allowed_groups"]) or not revision(r["revision"])
                or (state == "available") != (r["revision"] == 0) or (state == "staged") != bool(r["groups"])):
            raise ValueError("invalid candidate")
        rows[cid] = r
        services.add(sid)
    return rows


AUTO_STATES = {"ready", "applying", "applied", "retired_closed", "blocked", "disabled"}


def _automatic_row(r,*,legacy=False):
    fields={"candidate_id","revision","state","epoch"}|({"version"} if legacy else set())
    if (not isinstance(r,dict) or set(r)!=fields
            or not identifier(r["candidate_id"]) or not revision(r["revision"])
            or not isinstance(r["state"],str) or r["state"] not in AUTO_STATES
            or (r["state"]=="applied" and not (type(r["epoch"]) is int and 1<=r["epoch"]<=2**53-1))
            or (r["state"]!="applied" and r["epoch"] is not None)):
        raise ValueError("invalid automatic status")
    return r


def automatic(fd):
    """Optional root-owned display only; legacy single row or exact dual set."""
    try:
        r=projected_json(fd,"auto-apply.json",2048)
    except FileNotFoundError:
        return None
    if not isinstance(r,dict) or type(r.get("version")) is not int:
        raise ValueError("invalid automatic status")
    if r["version"]==1:return _automatic_row(r,legacy=True)
    if (r["version"]!=2 or set(r)!={"version","maintenance_scope","items"}
            or r["maintenance_scope"]!="all_managed_routes" or not isinstance(r["items"],list) or len(r["items"])!=2):
        raise ValueError("invalid dual automatic status")
    items=[_automatic_row(v) for v in r["items"]]
    states={v["state"] for v in items};epochs={v["epoch"] for v in items if v["state"]=="applied"}
    if (len({v["candidate_id"] for v in items})!=2 or len(epochs)>1 or
            (states&{"applying","blocked","disabled"} and len(states)!=1)):
        raise ValueError("invalid dual automatic status")
    return r


def receipt(fd, row):
    rid = row["request_id"]
    if not identifier(rid):
        raise ValueError("invalid request reference")
    try:
        rec = projected_json(fd, "receipt-" + rid + ".json", 2048)
    except FileNotFoundError:
        return None
    if (not isinstance(rec, dict) or set(rec) != {"version", "request_id", "candidate_id", "state", "code", "revision"}
            or type(rec["version"]) is not int or rec["version"] != 1 or rec["request_id"] != rid
            or rec["candidate_id"] != row["candidate_id"] or not revision(rec["revision"])
            or not (rec["state"] == "candidate_not_applied" and rec["code"] == "ok"
                    and rec["revision"] == row["expected_revision"] + 1 or
                    rec["state"] == "rejected" and isinstance(rec["code"], str) and rec["code"] in CODES)):
        raise ValueError("invalid receipt")
    return rec


def in_queue(rid):
    if not identifier(rid):
        raise ValueError("invalid request reference")
    with directory(INBOX, projection=False) as d:
        try:
            f = os.open(rid + ".json", FLAGS, dir_fd=d)
        except FileNotFoundError:
            return False
        try:
            checked_node(f, directory=False, mode=0o600, owner=os.geteuid(), readonly=False)
            return True
        finally:
            os.close(f)


def publish(proposal):
    # Names and JSON are server-generated. No caller-chosen paths or replacement.
    raw = json.dumps(proposal, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    rid = proposal["request_id"]
    if not identifier(rid) or len(raw) > 2048:
        raise ValueError("invalid request")
    name = ".tmp-" + uuid.uuid4().hex
    with directory(INBOX, projection=False) as d:
        f = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600, dir_fd=d)
        try:
            with os.fdopen(f, "wb") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
            os.link(name, rid + ".json", src_dir_fd=d, dst_dir_fd=d, follow_symlinks=False)
        finally:
            os.unlink(name, dir_fd=d)
        os.fsync(d)
