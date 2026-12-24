"""V1 opt-in host reconciliation for a single dedicated enrolled webMusic.

No authority from a Panel message except a typed, scoped desired revision. No
injected production driver/proof. The single Host.db lock covers poll, attempt
reservation, actual closed transition and actual admission. Unknown outcomes
never enter the native mutation path again. Root reconciliation is explicit.
"""
import hashlib
import os
from pathlib import Path
import stat

from . import enrollment_host as h
from . import enrollment_active as deny
from . import enrollment_release as release
from . import enrollment_private as native_gate
from . import enrollment_runtime as runtime
from .enrollment_files import file_bytes, put, secure_parents
from .enrollment_transition import Artifacts, DockerEdge, apply_closed

SCOPE = "auto_apply_scope"
JOB = "auto_apply_job"
BASE = "auto-idp-base.json"
PUBLIC = Path("/run/nas-panel-enrollment")
STATUS = "auto-apply.json"
FILES = ("enrollment_admin.py", "app/enrollment_auto.py",
         "app/enrollment_files.py", "app/enrollment_host.py",
         "app/enrollment_preflight.py", "app/enrollment_runtime.py",
         "app/enrollment_transition.py", "app/enrollment_active.py",
         "app/enrollment_release.py", "app/enrollment_release_runtime.py",
         "app/enrollment_relay_probe.py", "app/enrollment_relay_runtime.py", "app/enrollment_private.py",
         "app/integrations/bridge_proxy_plan.py", "app/integrations/browser_session.py",
         "app/integrations/provisioning.py", "app/integrations/bridge_lease.py")
TERMINAL = {"applied", "retired_closed"}
PHASES = {"intent", "withdrawing", "building", "installing", "activating", "blocked"} | TERMINAL


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _release_pin():
    """Pin root-controlled tool code; no arbitrary release path from the UI."""
    root = Path(__file__).absolute().parents[1]
    hashes = {}
    for name in FILES:
        f = root / name
        secure_parents(f)
        fd = os.open(f, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(fd)
            h.check(stat.S_ISREG(before.st_mode) and before.st_uid == 0 and
                    not before.st_mode & 0o022 and before.st_nlink == 1 and
                    0 < before.st_size <= 1048576, "untrusted_automatic_release")
            raw = stream.read(1048577)
            after = os.fstat(fd)
        h.check(len(raw) == before.st_size == after.st_size and
                before.st_ctime_ns == after.st_ctime_ns, "automatic_release_changed")
        hashes[name] = sha(raw)
    return h.digest(hashes)


def _row(con, table):
    # Table names are fixed application constants, never provided by a caller.
    h.check(table in (SCOPE, JOB))
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        return None
    rows = con.execute(f"SELECT singleton,body FROM {table}").fetchall()
    h.check(len(rows) <= 1 and (not rows or rows[0][0] == 1), "automatic_ledger_invalid")
    return h.decode(rows[0][1]) if rows else None


def configured(con):
    """Even a disarmed/blocked automatic lineage cannot silently become manual."""
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (SCOPE,)).fetchone())


def _write(con, table, body):
    h.check(table in (SCOPE, JOB) and not con.in_transaction, "automatic_uncommitted")
    with con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(f"CREATE TABLE IF NOT EXISTS {table} (singleton INTEGER PRIMARY KEY CHECK(singleton=1),body BLOB NOT NULL)")
        con.execute(f"INSERT OR REPLACE INTO {table} VALUES(1,?)", (h.data(body),))


def _policy(con):
    rows = con.execute("SELECT policy,generation FROM authority").fetchall()
    h.check(len(rows) == 1)
    p = h.validate(h.decode(rows[0][0]))
    return p, h.integer(rows[0][1], 0, h.MAXREV)


def _candidate(p):
    h.check(len(p["candidates"]) == 1 and p["candidates"][0]["adapter_id"] == "webmusic",
            "automatic_single_webmusic_required")
    c = p["candidates"][0]
    h.tls_name(c.get("upstream_tls_name"))
    return c


def _job(con, c):
    j = _row(con, JOB)
    if j is None:
        return None
    h.obj(j, "version candidate_id generation revision plan_sha256 request_id phase epoch runtime_key")
    h.check(j["version"] == 1 and j["candidate_id"] == c["candidate_id"] and j["phase"] in PHASES)
    h.integer(j["generation"], 1, h.MAXREV)
    h.integer(j["revision"], 1, h.MAXREV)
    h.match(j["request_id"], h.HEX)
    h.match(j["plan_sha256"], h.HASH)
    if j["runtime_key"] is not None:h.match(j["runtime_key"],h.HASH)
    if j["phase"] in TERMINAL:h.check(j["runtime_key"] is not None)
    if j["phase"] == "applied":
        h.integer(j["epoch"], 1, deny._MAX_GEN)
    else:
        h.check(j["epoch"] is None)
    return j


def _plan(con, p):
    plan = h.render(con, p)
    row = h.catalog(con, p)["candidates"][0]
    return plan, row


def _checked(con, p, art, uid):
    deny.root_context(con)
    c = _candidate(p)
    s = _row(con, SCOPE)
    h.obj(s, "version enabled policy_sha256 base_sha256 inputs_sha256 release_sha256 uid boot")
    h.check(s["version"] == 1 and s["enabled"] is True and s["uid"] == uid and
            s["policy_sha256"] == h.digest(p) and s["inputs_sha256"] == h.digest(art.inputs()) and
            s["release_sha256"] == _release_pin() and s["boot"] == deny._clock()[0],
            "automatic_scope_changed_or_disabled")
    base = file_bytes(art.root.parent / BASE, 0, 0o600, 1048576)
    h.check(sha(base) == s["base_sha256"], "automatic_base_changed")
    j = _job(con, c)
    plan, row = _plan(con, p)
    h.check(plan["generation"] == (j["generation"] if j else 0) and
            (j is None or (j["revision"] == row["revision"] and j["plan_sha256"] == h.digest(plan))),
            "automatic_desired_unreconciled")
    return j, plan, row, h.decode(base)


def _status(public, c, revision, phase, epoch=None):
    # Root projection reports attempt status, never a new authorization. A
    # positive UI result must additionally match the still-live lease epoch.
    names = {"intent": "applying", "withdrawing": "applying", "building": "applying",
             "installing": "applying", "activating": "applying"}
    put(public / STATUS, h.data({"version": 1, "candidate_id": c["candidate_id"],
           "revision": revision, "state": names.get(phase, phase),
           "epoch": epoch if phase == "applied" else None}), 0o644)


def _record(con, public, c, j, phase, epoch=None):
    body = {**j, "phase": phase, "epoch": epoch}
    _write(con, JOB, body)
    _status(public, c, j["revision"], phase, epoch)
    return body


def _deny(con, p):
    # Only independently deny; do not repeat a potentially in-flight Docker
    # operation, reload or master-map command after an ambiguous outcome.
    deny.withdraw_for_policy(con, p)


def _failed(con, p, public):
    # Preserve an attempt as blocked even if the inner issuer reclosed and
    # rewrote its own journal to closed_installed. Corrupt scope/ledger cannot
    # authorize a retry. Revoke before attempting public reporting.
    try:
        _deny(con, p)
    finally:
        c = _candidate(p)
        row = h.catalog(con, p)["candidates"][0]
        j = _job(con, c)
        if j is not None:
            _write(con, JOB, {**j, "phase": "blocked", "epoch": None})
        else:
            s = _row(con, SCOPE)
            if isinstance(s, dict):
                _write(con, SCOPE, {**s, "enabled": False})
        _status(public, c, row["revision"], "blocked")


def enable(host, uid, base_path):
    """Explicit root opt-in for a pristine, already-seeded closed profile.

    No active prior lineage, no replay of a preexisting staged generation.
    Root must arrange fixed scheduling; this function does not enable units.
    A reboot or any ambiguous transition fails closed; explicit recovery of a
    blocked lineage is outside this V1 (never erase ledger tables to rearm).
    """
    with host.db() as con:
        deny.root_context(con)
        h.check(not configured(con) and _row(con, JOB) is None, "automatic_already_configured")
        h.check(host.panel_uid == uid and host.uid == 0)
        h.integer(uid, 1, h.MAXREV)
        p, gen = _policy(con); c = _candidate(p)
        h.check(gen == 0 and release.block(con) is None, "automatic_requires_pristine_baseline")
        art = Artifacts(host.state / "runtime")
        h.check(not os.path.lexists(art.root / "transition.json"), "automatic_requires_pristine_baseline")
        key, phase = art.current("edge")
        h.check(phase == "hold" and art.current("idp") == (key, "idp"), "automatic_requires_closed_seed")
        m = art.get(key, p); plan, row = _plan(con, p)
        h.check(row["state"] == "available" and not plan["bindings"] and m["desired_generation"] == 0
                and m["plan_sha256"] == h.digest(plan), "automatic_seed_mismatch")
        secure_parents(base_path)
        raw = file_bytes(base_path, 0, 0o600, 1048576)
        inputs = art.inputs()
        # Compare the supplied base with the actual seed, not just its shape.
        rr = runtime.render(plan, p, h.decode(raw), runtime_inputs=inputs)
        h.check(h.digest([rr["source_sha256"], inputs]) == key, "automatic_base_not_seeded")
        engine = DockerEdge(p, art)
        engine.shape(); engine.observe_edge(m, "hold"); engine.run_health()
        engine.native_hash(engine.idp, runtime.IDP_CFG, m["hashes"]["configuration.json"])
        _deny(con, p)
        put(host.state / BASE, raw, 0o600)
        _write(con, SCOPE, {"version": 1, "enabled": True, "policy_sha256": h.digest(p),
                "base_sha256": sha(raw), "inputs_sha256": h.digest(inputs), "release_sha256": _release_pin(),
                "uid": uid, "boot": deny._clock()[0]})
        _status(host.public, c, 0, "ready")
        return {"state": "automatic_ready", "active": False}


def _confirmed_retired(con,p,art,j,row):
    c=_candidate(p)
    if not (c.get("allow_reenroll") and j and j["phase"]=="retired_closed" and row["state"]=="retired"):
        return ()
    key=j["runtime_key"];m=art.get(key,p);log=release._journal(art)
    h.check(release.block(con) is None and art.current("edge")== (key,"target") and art.current("idp")== (key,"idp")
            and log["stage"]=="closed_installed" and log["target"]==key and log["active"] is False
            and m["plan_sha256"]==j["plan_sha256"] and m["desired_generation"]==j["generation"],
            "automatic_retirement_not_installed")
    return ((c["candidate_id"],row["revision"]),)


def reconcile(host, uid):
    """One bounded scheduler invocation. No automatic restart/retry of attempts."""
    with host.db() as con:
        p, _ = _policy(con)
        h.check(configured(con) and host.panel_uid == uid and host.uid == 0, "automatic_not_enabled")
        try:
            s = _row(con, SCOPE)
            if isinstance(s,dict) and s.get("enabled") is False:
                return {"state": "disabled", "processed": 0}
            c = _candidate(p)
            last = _job(con,c)
            if last is not None and last["phase"] == "blocked":
                return {"state": "blocked", "processed": 0}
            art = Artifacts(host.state / "runtime")
            previous, plan, row, base = _checked(con, p, art, uid)
            c = _candidate(p)
            h.check(previous is None or previous["phase"] in TERMINAL, "automatic_attempt_unresolved")
            if previous is not None and previous["phase"] == "applied":
                # An independently stopped/revoked session is not a new opt-in.
                b = release.block(con)
                h.check(b is not None and b["desired_generation"] == plan["generation"] and
                        b["epoch"] == previous["epoch"] and b["runtime_key"] == previous["runtime_key"] and
                        b["plan_sha256"] == previous["plan_sha256"], "automatic_prior_admission_lost")
                release.require_continuous(con,p,b)
            prior_private=None
            if previous is not None and c.get("native_transport") is not None:
                prior_private=native_gate.lineage(con,p)
            closed=_confirmed_retired(con,p,art,previous,row)
            receipts = host.poll_locked(con, p, limit=1, details=True, confirmed_retired=closed)
            next_plan, next_row = _plan(con, p)
            if next_plan["generation"] == plan["generation"]:
                return {"state": "retired_closed" if previous and previous["phase"] == "retired_closed" else "idle", "processed": len(receipts)}
            # A crash between poll commit and this reservation leaves the
            # desired generation unmatched; _checked denies on the next pass.
            h.check(next_plan["generation"] == plan["generation"] + 1 and len(receipts) == 1 and
                    receipts[0]["code"] == "ok" and receipts[0]["candidate_id"] == c["candidate_id"] and
                    receipts[0]["revision"] == next_row["revision"] == row["revision"] + 1,
                    "automatic_proposal_lineage")
            j = {"version": 1, "candidate_id": c["candidate_id"], "generation": next_plan["generation"],
                 "revision": next_row["revision"], "plan_sha256": h.digest(next_plan),
                 "request_id": receipts[0]["request_id"], "phase": "intent", "epoch": None, "runtime_key": None}
            _record(con, host.public, c, j, "intent")
            _record(con, host.public, c, j, "withdrawing")
            if previous is not None:
                result = release.withdraw(con, p, art, uid)
                h.check(result["physical_gate"] == "closed", "automatic_prior_gate_unproved")
            else:
                _deny(con, p)
            if c.get("native_transport") is not None and native_gate.scope(con) is not None:
                native_gate.stop(con,p,art,uid,expected=prior_private)
            _record(con, host.public, c, j, "building")
            m = art.build(next_plan, p, base)
            j={**j,"runtime_key":h.match(m["key"],h.HASH)}
            _record(con, host.public, c, j, "installing")
            closed = apply_closed(con, p, art, m, DockerEdge(p, art), deny.withdraw_for_policy)
            h.check(closed["stage"] == "closed_installed" and closed["target"] == m["key"] and closed["active"] is False,
                    "automatic_closed_install_unproved")
            if next_row["state"] == "retired":
                h.check(not next_plan["bindings"], "automatic_retirement_mismatch")
                if c.get("native_transport") is not None:
                    native_gate.enable(con,p,art,j["generation"],j["plan_sha256"],m["key"],uid)
                _record(con, host.public, c, j, "retired_closed")
                return {"state": "retired_closed", "processed": 1}
            h.check(next_row["state"] == "staged" and set(next_plan["bindings"]) == {c["service_id"]})
            _record(con, host.public, c, j, "activating")
            opened = release.activate(con, p, art, j["generation"], j["plan_sha256"], m["key"], uid)
            h.check(opened["state"] == "active_admission")
            epoch = h.integer(opened["epoch"], 1, deny._MAX_GEN)
            _record(con, host.public, c, j, "applied", epoch)
            return {"state": "applied", "processed": 1}
        except BaseException:
            _failed(con, p, host.public)
            raise


def renew_if_allowed(con, p, art, uid):
    """Existing CLI renew must call this wrapper under Host.db, in all modes."""
    if not configured(con):
        return release.renew(con, p, art, uid)
    try:
        j, plan, row, _ = _checked(con, p, art, uid)
        b = release.block(con)
        if _confirmed_retired(con,p,art,j,row):
            h.check(not h.native_transport(_candidate(p)),"automatic_private_renewal_required")
            return {"state":"retired_closed","active":False}
        h.check(j is not None and j["phase"] == "applied" and row["state"] == "staged" and
                b is not None and b["desired_generation"] == plan["generation"] and
                b["plan_sha256"] == j["plan_sha256"] and b["epoch"] == j["epoch"] and b["runtime_key"] == j["runtime_key"],
                "automatic_admission_not_committed")
        return release.renew(con, p, art, uid)
    except BaseException:
        _failed(con, p, PUBLIC)
        raise


def disarm(con):
    """Persist root stop intent independently of the native artifact tree."""
    if configured(con):
        s=_row(con,SCOPE)
        h.check(isinstance(s,dict),"automatic_scope_invalid")
        _write(con,SCOPE,{**s,"enabled":False})


def withdraw(con, p, art, uid):
    """Explicit root stop after stopping both schedulers. Never auto-rearm."""
    if not configured(con):
        return release.withdraw(con, p, art, uid)
    # Disarm before native work. If the scope/journal cannot be updated, the
    # caller must still revoke the positive head and report the error.
    error = None
    try:
        disarm(con)
    except BaseException as exc:
        error = exc
    result = release.withdraw(con, p, art, uid)
    if error is not None: raise error
    c = _candidate(p)
    _, row = _plan(con, p)
    _status(PUBLIC, c, row["revision"], "disabled")
    return result
