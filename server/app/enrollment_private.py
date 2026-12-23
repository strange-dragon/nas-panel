"""Independent short-lived admission for approved private TLS -> native HTTP.

A public SSO grant neither creates nor renews this worker-local credential
transport gate. Only this root controller, under Host.db's lock, can write it.
Disk configurations start empty; a lost/expired cursor never resumes.
"""
import os
from pathlib import Path
import re

from . import enrollment_active as neg, enrollment_host as h
from . import enrollment_runtime as rt
from .enrollment_files import directory, file_bytes, put, secure_parents
from .enrollment_release_runtime import RuntimeProof
from .enrollment_transition import Artifacts

PRIVATE=Path("/run/nas-panel-native-admission")
CURRENT=PRIVATE/"current.json"
TABLE="native_admission_scope"


def directory_check():
    secure_parents(PRIVATE)
    try:PRIVATE.mkdir(0o700)
    except FileExistsError:pass
    directory(PRIVATE,0,0o700)
    h.check(neg._tmpfs(PRIVATE),"private_state_not_tmpfs")


def has_cursor():
    return os.path.lexists(CURRENT)


def scope(con):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name=?",(TABLE,)).fetchone():return None
    row=con.execute("SELECT body FROM native_admission_scope WHERE singleton=1").fetchone()
    return h.decode(row[0]) if row else None


def _save(con,s):
    h.check(not con.in_transaction,"uncommitted_authority")
    with con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("CREATE TABLE IF NOT EXISTS native_admission_scope (singleton INTEGER PRIMARY KEY CHECK(singleton=1), body BLOB NOT NULL)")
        con.execute("INSERT OR REPLACE INTO native_admission_scope VALUES(1,?)",(h.data(s),))


def parse_table(raw):
    """Strict bounded actual HAProxy 3.2 table output, never a receipt."""
    h.check(isinstance(raw,str) and len(raw)<=4096,"private_table_readback")
    rows=raw.strip().splitlines()
    h.check(rows and len(rows)<=2,"private_table_readback")
    header=re.fullmatch(r"# table: "+re.escape(rt.RELAY_TABLE)+r", type: string, size:1, used:([01])",rows[0])
    h.check(header is not None,"private_table_readback")
    if len(rows)==1:
        h.check(header[1]=="0","private_table_readback")
        return None
    h.check(header[1]=="1","private_table_readback")
    fields=rows[1].split()
    h.check(len(fields) in (6,7) and re.fullmatch(r"0x[0-9a-fA-F]+:",fields[0]) and
            fields[1]=="key="+rt.RELAY_KEY,"private_table_readback")
    result={}
    for field in fields[2:]:
        kv=re.fullmatch(r"(use|exp|shard|gpc0|gpt0)=([0-9]{1,10})",field)
        h.check(kv is not None and kv[1] not in result,"private_table_readback")
        result[kv[1]]=int(kv[2])
    h.check(set(result) in ({"use","exp","gpc0","gpt0"},{"use","exp","shard","gpc0","gpt0"}) and
            result["exp"]<=rt.RELAY_TTL*1000 and result["gpc0"] in (0,1) and result["gpt0"]<2**32,
            "private_table_readback")
    return result


def entry(proof,w):
    return parse_table(proof.master(f"@!{w} show table {rt.RELAY_TABLE}"))


def _live(proof,w,state,*,minimum=0):
    from . import enrollment_release as release
    try:release._continuous(state,neg._clock())
    except ValueError:raise ValueError("private_expired") from None
    value=entry(proof,w)
    h.check(value is not None and value["exp"]>minimum and
            value["gpc0"]==1 and value["gpt0"]==state["expires_at"],"private_expired")
    return value


def _clear(proof,w):
    if entry(proof,w) is not None:
        proof.private_mutation_uncertain=True
        proof.master(f"@!{w} clear table {rt.RELAY_TABLE} key {rt.RELAY_KEY}")
        proof.private_mutation_uncertain=False
    value=entry(proof,w)
    h.check(value is None or value["exp"]==0 or value["gpc0"]==0,"private_clear_unproved")


def _validated(con,p,proof):
    from . import enrollment_release as release
    h.check(type(proof) is RuntimeProof and os.getresuid()==(0,0,0) and
            type(proof.a) is Artifacts and proof.a.root==neg._STATE/"runtime" and proof.a.uid==0 and
            proof.p==p and proof.relay is not None,"root_runtime_required")
    proof.remaining()
    s=scope(con)
    h.check(isinstance(s,dict),"private_scope_changed")
    h.obj(s,"phase policy_sha256 deployment boot desired_generation plan_sha256 runtime_key manifest_sha256 runtime_pin")
    h.check(s["phase"]=="ready" and s["policy_sha256"]==h.digest(p) and s["deployment"]==p["deployment"] and
            s["boot"]==neg._clock()[0] and release._authority(con,p)==s["desired_generation"] and
            s["runtime_key"]==proof.m["key"] and s["manifest_sha256"]==h.digest(proof.m) and
            s["runtime_pin"]==proof.private_pin,"private_scope_changed")
    return s


def _cursor(s):
    state=h.decode(file_bytes(CURRENT,0,0o600,32768))
    h.obj(state,"phase scope_sha256 boot wall_ns elapsed_ns expires_at")
    h.check(state["phase"]=="ready" and state["scope_sha256"]==h.digest(s) and
            state["boot"]==s["boot"],"private_scope_changed")
    return state


def lineage(con,p):
    """Read-only continuation prerequisite for a pending auto transition."""
    from . import enrollment_release as release
    s=scope(con)
    h.check(isinstance(s,dict) and s["phase"]=="ready" and s["policy_sha256"]==h.digest(p) and
            s["deployment"]==p["deployment"] and s["desired_generation"]==release._authority(con,p),
            "private_scope_changed")
    state=_cursor(s)
    try:release._continuous(state,neg._clock())
    except ValueError:raise ValueError("private_expired") from None
    return s,state


def require_live(con,p,proof,w,*,minimum=0):
    s=_validated(con,p,proof);state=_cursor(s)
    _live(proof,w,state,minimum=minimum)
    return s,state


def invalidate(con,proof=None,*,disabled=False):
    """Disarm first. Clear only a worker whose actual identity we can prove.

    If a command may still be in flight, no blind second mutation; the
    independent worker TTL denies naturally even without the root process.
    """
    if os.path.lexists(PRIVATE):
        directory_check()
        neg._remove(CURRENT)
    s=scope(con)
    if s is not None:
        changed={**s,"phase":"disabled" if disabled else "uncertain"}
        if s!=changed:_save(con,changed)
    if proof is None or proof.private_mutation_uncertain or not proof.pids:
        return False
    try:
        try:w,_=proof.worker("closed")
        except ValueError:w,_=proof.worker("open")
        _clear(proof,w)
        return True
    except (OSError,ValueError,RuntimeError):return False


def _write_gate(con,s,proof,w,prior=None):
    # Pending is persisted before the only positive external write; no
    # automatic continuation after an interrupted issue/renew operation.
    boot,wall,elapsed=neg._clock()
    deadline=wall//1_000_000_000+rt.RELAY_TTL
    h.check(boot==s["boot"] and deadline<2**32,"private_deadline")
    body={"phase":"pending","scope_sha256":h.digest(s),"boot":boot,"wall_ns":wall,
          "elapsed_ns":elapsed,"expires_at":deadline}
    if prior is not None:_live(proof,w,prior,minimum=3500)
    put(CURRENT,h.data(body),0o600)
    proof.remaining()
    proof.private_mutation_uncertain=True
    proof.master(f"@!{w} set table {rt.RELAY_TABLE} key {rt.RELAY_KEY} data.gpc0 1 data.gpt0 {deadline}")
    proof.private_mutation_uncertain=False
    _live(proof,w,body)
    if prior is not None:
        from . import enrollment_release as release
        release._continuous(prior,neg._clock())
    return body


def _finish(con,p,proof,w,s,body):
    h.check(_validated(con,p,proof)==s,"private_scope_changed")
    _live(proof,w,body)
    put(CURRENT,h.data(body|{"phase":"ready"}),0o600)
    return {"state":"private_active","expires_at":body["expires_at"]}


def open_with_proof(con,p,plan,m,proof,w,raw,*,public_pin=None):
    from . import enrollment_release as release
    h.check(type(proof) is RuntimeProof and proof.p==p and proof.m==m and proof.relay is not None and
            os.getresuid()==(0,0,0),"root_runtime_required")
    h.check(release.block(con) is None and release._authority(con,p)==plan["generation"] and
            release._journal(proof.a)["stage"]=="closed_installed","closed_target_required")
    directory_check()
    # Fresh proof, never revive a previously expired entry. Gate is empty
    # during bootstrap, which is restricted to root anonymous GET version/me.
    neg._remove(CURRENT)
    _clear(proof,w)
    pin=proof.private_pin
    s={"phase":"ready","policy_sha256":h.digest(p),"deployment":p["deployment"],
       "boot":neg._clock()[0],"desired_generation":plan["generation"],"plan_sha256":h.digest(plan),
       "runtime_key":m["key"],"manifest_sha256":h.digest(m),"runtime_pin":pin}
    _save(con,s|{"phase":"intent"})
    try:
        proof.check_panel(plan,raw,transport_check=False)
        proof.private_negative(w,initial=True)
        def stable():
            if public_pin is None:
                return proof.private_snapshot("closed")== (pin,w)
            return proof.snapshot("closed")== (public_pin,w) and proof.private_pin==pin
        h.check(stable(),"runtime_changed")
        body=_write_gate(con,s,proof,w)
        proof.check_panel(plan,raw)
        h.check(stable(),"runtime_changed")
        _save(con,s)
        return _finish(con,p,proof,w,s,body)
    except BaseException:
        invalidate(con,proof)
        raise


def refresh_with_proof(con,p,proof,w):
    # Caller just performed the current real native probes and same-generation
    # snapshot. Table refresh/readback reuses that proof, not a cached receipt.
    s,prior=require_live(con,p,proof,w,minimum=3500)
    body=_write_gate(con,s,proof,w,prior)
    return s,body


def finish_refresh(con,p,proof,w,s,body):
    return _finish(con,p,proof,w,s,body)


def enable(con,p,a,generation,plan_sha,key,uid):
    from . import enrollment_release as release
    neg.root_context(con);directory_check()
    h.check(type(a) is Artifacts and a.root==neg._STATE/"runtime" and a.uid==0 and release.block(con) is None,
            "closed_target_required")
    plan=release._plan(con,p);m=a.get(h.match(key,h.HASH),p);j=release._journal(a)
    h.check(plan["generation"]==generation==m["desired_generation"] and h.digest(plan)==h.match(plan_sha,h.HASH)==m["plan_sha256"] and
            j["stage"]=="closed_installed" and j["target"]==key,"closed_target_required")
    proof=RuntimeProof(p,a,m,uid,60)
    h.check(proof.relay is not None,"private_transport_required")
    try:
        proof.initial_shape()
        _,w=proof.private_snapshot("closed")
        h.check(j["worker"]==w and j["idp_pid"]==proof.pids["authelia"][0],"installed_process_changed")
        proof.closed()
        return open_with_proof(con,p,plan,m,proof,w,release._read(release.HEAD,0o644))
    except BaseException as exc:
        closed=invalidate(con,proof)
        raise release.ReleaseFailure("private_enable",exc,"closed" if closed else "gate_uncertain") from None


def renew(con,p,a,uid):
    from . import enrollment_release as release
    neg.root_context(con);directory_check();proof=None
    h.check(release.block(con) is None,"closed_target_required")
    phase="private_lineage"
    try:
        h.check(type(a) is Artifacts and a.root==neg._STATE/"runtime" and a.uid==0 and release.block(con) is None,
                "closed_target_required")
        s=scope(con)
        h.check(isinstance(s,dict) and s["phase"]=="ready","private_scope_changed")
        plan=release._plan(con,p,s)
        m=h.decode(a.read(a.root/("manifest-"+h.match(s["runtime_key"],h.HASH)+".json")))
        j=release._journal(a)
        h.check(j["stage"]=="closed_installed" and j["target"]==m["key"],"activation_uncertain")
        proof=RuntimeProof(p,a,m,uid,18)
        pin,w=proof.private_snapshot("closed")
        require_live(con,p,proof,w)
        phase="private_proof"
        raw=release._read(release.HEAD,0o644)
        h.check(not h.decode(raw)["services"],"private_scope_changed")
        proof.closed()
        proof.check_panel(plan,raw)
        proof.private_negative(w,initial=False)
        h.check(proof.private_snapshot("closed")== (pin,w),"runtime_changed")
        phase="private_publish";s,body=refresh_with_proof(con,p,proof,w)
        h.check(proof.private_snapshot("closed")== (pin,w),"runtime_changed")
        return finish_refresh(con,p,proof,w,s,body)
    except BaseException as exc:
        closed=invalidate(con,proof)
        raise release.ReleaseFailure(phase,exc,"closed" if closed else "gate_uncertain") from None


def stop(con,p,a,uid,*,expected=None):
    """Root explicit private withdrawal. Caller independently closes public."""
    from . import enrollment_release as release
    neg.root_context(con)
    invalidate(con,disabled=True)
    m=release.known_manifest(a,p)
    h.check(m is not None,"private_clear_unproved")
    proof=RuntimeProof(p,a,m,uid,12 if expected is not None else 6)
    if expected is not None:
        # Auto transition may have committed the NEXT desired revision. The
        # prior receipt is usable only to DISARM the still exact old worker,
        # never to issue a new entry. No reactivation across a missed lease.
        s,state=expected
        try:
            pin,w=proof.private_snapshot("closed")
            h.check(h.digest(m)==s["manifest_sha256"] and pin==s["runtime_pin"],"private_scope_changed")
            _live(proof,w,state)
        except BaseException:
            invalidate(con,proof,disabled=True)
            raise
    else:
        try:proof.role_snapshot()
        except (OSError,ValueError,RuntimeError):pass
    h.check(invalidate(con,proof,disabled=True),"private_clear_unproved")
    proof.worker("closed");proof.closed()
    return {"state":"private_withdrawn","physical_gate":"closed"}
