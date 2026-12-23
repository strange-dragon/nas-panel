"""Root-only withdrawal boundary for browser bridge active authorization.

A staged plan, syntactic preflight or observed CLOSED worker is not evidence
of a live authorized application route. This module performs withdrawal only;
positive runtime proof and generation reservations are in enrollment_release.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import time

from . import enrollment_host as h
from .enrollment_files import directory, file_bytes, put, secure_parents, syncdir

_STATE = Path("/var/lib/nas-panel-enrollment")
_ACTIVE = Path("/run/nas-panel-active")
_MAX_GEN = 2**53-1


def _clock():
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    h.match(boot, r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
    wall = time.time_ns()
    elapsed = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    h.integer(wall, 1, 2**63-1); h.integer(elapsed, 1, 2**63-1)
    return boot, wall, elapsed


def _tmpfs(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as f:
            mount_id = int(next(line for line in f if line.startswith("mnt_id:")).split()[1])
        with open("/proc/self/mountinfo", "rb") as f:
            left = 1024*1024
            while left > 0:
                line = f.readline(min(32768, left))
                if not line.endswith(b"\n"):
                    break
                left -= len(line)
                if line.startswith(str(mount_id).encode()+b" "):
                    return (line.split(b" - ",1)[1].split()[0] == b"tmpfs"
                            and not os.fstatvfs(fd).f_flag & os.ST_RDONLY)
        return False
    finally:
        os.close(fd)


def _remove(path):
    path.unlink(missing_ok=True)
    syncdir(path.parent)


def _withdraw_locked(con, policy, active):
    """Internal implementation. Caller owns the single host authority lock.

    Cannot publish any grant, even if the database or old file contains one.
    Removing the old projection MUST precede all subsequent native mutations.
    The durable reservation commits BEFORE the empty projection is published.
    """
    path = active / "active.json"
    old_digest = None
    bad_head = False
    try:
        old_digest = hashlib.sha256(file_bytes(path, os.getuid(), 0o644, 32768)).hexdigest()
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        bad_head = True
    _remove(path)
    h.check(not con.in_transaction, "withdraw_requires_committed_authority")
    h.validate(policy)
    expected = con.execute("SELECT policy,generation FROM authority").fetchall()
    h.check(len(expected) == 1 and expected[0][0] == h.data(policy), "authority_mismatch")
    desired_generation = h.integer(expected[0][1], 0, h.MAXREV)
    deploy = policy["deployment"]

    # Separate lineage from the desired/config generation. This high water is
    # a reserved publication counter, NOT a proof of application.
    con.execute("""CREATE TABLE IF NOT EXISTS active_lease_ledger(
      singleton INTEGER PRIMARY KEY CHECK(singleton=1),
      deployment TEXT NOT NULL, generation INTEGER NOT NULL,
      desired_generation INTEGER NOT NULL, boot_id TEXT NOT NULL,
      wall_ns INTEGER NOT NULL, elapsed_ns INTEGER NOT NULL,
      digest TEXT, state TEXT NOT NULL CHECK(state IN ('withdrawn','uncertain'))
    )""")
    with con:
        con.execute("BEGIN IMMEDIATE")
        previous = con.execute("""SELECT deployment,generation,desired_generation,boot_id,wall_ns,elapsed_ns,digest,state
                                  FROM active_lease_ledger WHERE singleton=1""").fetchone()
        gen = 0
        boot, wall, elapsed = _clock()
        broken = bad_head
        if previous:
            previous_deploy, gen, prior_desired, prior_boot, prior_wall, prior_elapsed, digest, state = previous
            h.check(previous_deploy == deploy, "deployment_mismatch")
            h.integer(gen, 1, _MAX_GEN-1)
            h.integer(prior_desired, 0, h.MAXREV)
            h.integer(prior_wall, 1, 2**63-1); h.integer(prior_elapsed, 1, 2**63-1)
            if digest is not None: h.match(digest,h.HASH)
            broken |= (state != "withdrawn" or desired_generation < prior_desired or wall < prior_wall
                       or old_digest not in (None, digest)
                       or (boot == prior_boot and (elapsed < prior_elapsed
                           or abs((wall-prior_wall)-(elapsed-prior_elapsed)) > 2_000_000_000)))
        else:
            # Never import generation, proof, or grant epoch from a prior head.
            broken |= old_digest is not None
        gen += 1
        now = wall // 1_000_000_000
        empty = {"schema":2,"deployment":deploy,"generation":gen,"issued_at":now,
                 "expires_at":now+45,"services":{}}
        blob = h.data(empty)
        digest = None if broken else hashlib.sha256(blob).hexdigest()
        reservation=(deploy,gen,desired_generation,boot,wall,elapsed,digest,"uncertain" if broken else "withdrawn")
        con.execute("""INSERT OR REPLACE INTO active_lease_ledger
            VALUES(1,?,?,?,?,?,?,?,?)""",reservation)
    # If the process exits after commit and before rename, the file remains
    # absent (denied); the generation remains reserved. Never restore its bytes.
    h.check(not broken, "withdrawn_but_lineage_uncertain")
    try:
        new_boot, new_wall, new_elapsed = _clock()
    except (ValueError, OSError):
        new_boot,new_wall,new_elapsed=None,0,0
    latest = con.execute("SELECT policy,generation FROM authority").fetchall()
    same = con.execute("""SELECT deployment,generation,desired_generation,boot_id,wall_ns,elapsed_ns,digest,state
                               FROM active_lease_ledger WHERE singleton=1""").fetchone() == reservation
    if not (expected == latest and same and new_boot == boot and wall <= new_wall < wall+2_000_000_000
            and elapsed <= new_elapsed < elapsed+2_000_000_000):
        # Never erase a later reservation made by another writer; a changed
        # row is itself a breach of the operator's exclusive-lock contract.
        with con:
            con.execute("UPDATE active_lease_ledger SET state='uncertain',digest=NULL WHERE singleton=1 AND deployment=? AND generation=?",
                        (deploy,gen))
        raise ValueError("withdrawn_but_authority_uncertain")
    try:
        put(path, blob, 0o644)
        h.check(file_bytes(path, os.getuid(), 0o644, 32768)==blob,"withdraw_readback")
    except BaseException:
        _remove(path)
        raise
    return {"deployment":deploy,"generation":gen,"state":"withdrawn","grants":0}


def root_context(con: sqlite3.Connection):
    """Validate fixed root-owned durable ledger and writable tmpfs projection."""
    h.check(os.getresuid() == (0,0,0), "root_required")
    secure_parents(_ACTIVE)
    try:
        _ACTIVE.mkdir(mode=0o755)
    except FileExistsError:
        pass
    else:
        _ACTIVE.chmod(0o755)
        syncdir(_ACTIVE.parent)
    directory(_ACTIVE,0,0o755)
    h.check(_tmpfs(_ACTIVE), "active_not_writable_tmpfs")
    try:
        secure_parents(_STATE/"authority.sqlite")
        directory(_STATE,0,0o700)
        st=(_STATE/"authority.sqlite").lstat()
        h.check(stat.S_ISREG(st.st_mode) and st.st_uid==0 and stat.S_IMODE(st.st_mode)==0o600 and st.st_nlink==1,
                "unsafe_ledger")
        h.check(con.execute("PRAGMA database_list").fetchone()[2]==str(_STATE/"authority.sqlite"),"wrong_authority")
        h.check(con.execute("PRAGMA synchronous").fetchone()[0]>=2,"ledger_not_durable")
    except BaseException:
        _remove(_ACTIVE/"active.json")
        raise


def withdraw_for_policy(con: sqlite3.Connection, policy: dict) -> dict:
    """Deny-only, under the existing Host.db lock. Discard reserved positive
    generations without ever importing authority from the published head."""
    root_context(con)
    try:
        from .enrollment_release import retire_block
        retire_block(con,policy)
        return _withdraw_locked(con,policy,_ACTIVE)
    except BaseException:
        _remove(_ACTIVE/"active.json")
        raise
