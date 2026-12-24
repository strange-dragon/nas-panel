"""Explicit root opt-in page orchestration for the fixed two-app profile.

One Host.db flock, at most one typed proposal/desired generation per cycle,
one global closed maintenance. A root-reviewed relay permission is independent
of whether either public SSO route remains staged. No caller-provided proof
or automatic retry of an unknown native mutation.
"""
import hashlib
import os
from pathlib import Path
import stat

from . import enrollment_active as deny, enrollment_host as h
from . import enrollment_dual as dual, enrollment_dual_runtime as runtime
from . import enrollment_dual_release as release, enrollment_release as single
from . import enrollment_private as private, enrollment_auto as old_auto
from .enrollment_files import file_bytes, put, secure_parents

SCOPE="dual_auto_scope"
JOB="dual_auto_job"
BASE="dual-auto-idp-base.json"
PUBLIC=Path("/run/nas-panel-enrollment")
STATUS="auto-apply.json"
FILES=("enrollment_dual_admin.py","app/enrollment_dual.py","app/enrollment_dual_runtime.py",
       "app/enrollment_dual_probe.py","app/enrollment_dual_release.py","app/enrollment_dual_auto.py")
TERMINAL={"applied","retired_closed"}
PHASES={"intent","withdrawing","building","installing","activating","blocked"}|TERMINAL


def sha(b):return hashlib.sha256(b).hexdigest()


def _release_pin():
    # Shared exact trusted source pin plus the dedicated implementation;
    # no arbitrary dynamic import or root executable from the inbox.
    root=Path(__file__).absolute().parents[1]
    sums={}
    for name in FILES:
        f=root/name;secure_parents(f)
        fd=os.open(f,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
        with os.fdopen(fd,"rb") as stream:
            st=os.fstat(fd)
            h.check(stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022 and st.st_nlink==1 and
                    0<st.st_size<=1048576,"dual_automatic_untrusted_release")
            raw=stream.read(1048577);after=os.fstat(fd)
        h.check(len(raw)==st.st_size==after.st_size and st.st_ctime_ns==after.st_ctime_ns,"dual_automatic_release_changed")
        sums[name]=sha(raw)
    return h.digest([old_auto._release_pin(),sums])


def _row(con,table):
    h.check(table in (SCOPE,JOB))
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():return None
    rows=con.execute(f"SELECT singleton,body FROM {table}").fetchall()
    h.check(len(rows)<=1 and (not rows or rows[0][0]==1),"dual_auto_ledger_invalid")
    return h.decode(rows[0][1]) if rows else None


def _write(con,table,body):
    h.check(table in (SCOPE,JOB) and not con.in_transaction,"dual_auto_uncommitted")
    with con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(f"CREATE TABLE IF NOT EXISTS {table} (singleton INTEGER PRIMARY KEY CHECK(singleton=1),body BLOB NOT NULL)")
        con.execute(f"INSERT OR REPLACE INTO {table} VALUES(1,?)",(h.data(body),))


def configured(con):
    # Explicitly disabled/blocked history cannot silently become manual.
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(SCOPE,)).fetchone())


def _policy(con):
    rows=con.execute("SELECT policy,generation FROM authority").fetchall();h.check(len(rows)==1)
    return dual.validate(h.decode(rows[0][0])),h.integer(rows[0][1],0,h.MAXREV)


def _desired(con,p):
    return [{k:r[k] for k in ("candidate_id","revision","state","groups")} for r in h.catalog(con,p)["candidates"]]


def _job(con,p):
    j=_row(con,JOB)
    if j is None:return None
    h.obj(j,"version candidate_id revision request_id generation plan_sha256 desired phase runtime_key epoch private_active")
    h.check(j["version"]==1 and j["phase"] in PHASES and type(j["private_active"]) is bool)
    h.match(j["request_id"],h.HEX);h.match(j["plan_sha256"],h.HASH)
    h.integer(j["generation"],1,h.MAXREV);h.integer(j["revision"],1,h.MAXREV)
    wanted=[c["candidate_id"] for c in p["candidates"]]
    h.check(isinstance(j["desired"],list) and len(j["desired"])==2)
    for r,c in zip(j["desired"],p["candidates"],strict=True):
        h.obj(r,"candidate_id revision state groups")
        h.check(r["candidate_id"]==c["candidate_id"] and r["state"] in ("available","staged","retired"))
        h.integer(r["revision"],0,h.MAXREV);h.groups(r["groups"])
        h.check((r["state"]=="available")==(r["revision"]==0) and (r["state"]=="staged")==bool(r["groups"]) and
                set(r["groups"])<=set(c["allowed_groups"]),"dual_auto_job_invalid")
    h.check(j["candidate_id"] in wanted and next(r["revision"] for r in j["desired"] if r["candidate_id"]==j["candidate_id"])==j["revision"])
    if j["runtime_key"] is not None:h.match(j["runtime_key"],h.HASH)
    if j["phase"] in TERMINAL:
        h.check(j["runtime_key"] is not None)
        staged=any(r["state"]=="staged" for r in j["desired"])
        h.check(staged==(j["phase"]=="applied"))
        if staged:h.integer(j["epoch"],1,deny._MAX_GEN)
        else:h.check(j["epoch"] is None)
    else:h.check(j["epoch"] is None and j["private_active"] is False)
    return j


def _status(public,rows,phase,epoch=None):
    items=[]
    for r in rows:
        state=phase
        if phase in TERMINAL or phase=="ready":
            state={"available":"ready","staged":"applied","retired":"retired_closed"}[r["state"]]
        elif phase in PHASES and phase!="blocked":state="applying"
        h.check(state in ("ready","applied","retired_closed","applying","blocked","disabled"))
        if state=="applied":h.integer(epoch,1,deny._MAX_GEN)
        items.append({"candidate_id":r["candidate_id"],"revision":r["revision"],"state":state,
                      "epoch":epoch if state=="applied" else None})
    # One root-owned atomic two-row projection. It is display only; "applied"
    # still requires the current live public grant's exact epoch.
    put(public/STATUS,h.data({"version":2,"maintenance_scope":"all_managed_routes","items":items}),0o644)


def _record(con,public,j,phase,*,epoch=None,private_active=False):
    body=j|{"phase":phase,"epoch":epoch,"private_active":private_active}
    _write(con,JOB,body);_status(public,body["desired"],phase,epoch)
    return body


def _checked(con,p,a,uid,*,render):
    release.context(con,p,a,uid)
    s=_row(con,SCOPE)
    h.obj(s,"version enabled policy_sha256 base_sha256 inputs_sha256 release_sha256 uid boot private_approved seed_key")
    h.check(s["version"]==1 and s["enabled"] is True and s["uid"]==uid and
            s["policy_sha256"]==h.digest(p) and s["inputs_sha256"]==h.digest(a.inputs()) and
            s["release_sha256"]==_release_pin() and s["boot"]==deny._clock()[0] and
            type(s["private_approved"]) is bool and s["private_approved"]==(h.native_transport(p["candidates"][0]) is not None),
            "dual_automatic_scope_changed")
    raw=file_bytes(a.root.parent/BASE,0,0o600,1048576)
    h.check(sha(raw)==s["base_sha256"],"dual_automatic_base_changed")
    j=_job(con,p);rows=_desired(con,p)
    gen=single._authority(con,p)
    if render:
        plan=h.render(con,p)
        h.check(file_bytes(a.root.parent/"desired.json",0,0o600,1048576)==h.data(plan),"dual_auto_projection_changed")
    else:
        plan=h.decode(file_bytes(a.root.parent/"desired.json",0,0o600,1048576))
        dual._bindings(plan,p)
    h.check(plan["generation"]==gen==(j["generation"] if j else 0) and
            (j is None or (j["phase"] in TERMINAL and j["desired"]==rows and j["plan_sha256"]==h.digest(plan) and
                           j["private_active"]==s["private_approved"])),"dual_auto_desired_unreconciled")
    if j is None:
        key=h.match(s["seed_key"],h.HASH);var="hold";stage="dual_seed_verified"
        h.check(not plan["bindings"] and all(r["state"]=="available" for r in rows),"dual_auto_seed_changed")
    else:
        key=j["runtime_key"];var="target";stage="dual_active_admission" if j["phase"]=="applied" else "dual_closed_installed"
    m=a.get(key,p);journal=single._journal(a)
    h.check(a.current("edge")== (key,var) and a.current("idp")== (key,"idp") and journal["profile"]==dual.PROFILE and
            journal["stage"]==stage and journal["target"]==key and m["desired_generation"]==gen and m["plan_sha256"]==h.digest(plan),
            "dual_auto_prior_runtime_changed")
    return s,j,plan,rows,h.decode(raw)


def _continuity(con,p,a,uid,s,j):
    """Read-only pre-poll/renew fences; actual issuer still proves live roles."""
    b=single.block(con);public=None
    if j is not None and j["phase"]=="applied":
        h.check(b is not None and b["desired_generation"]==j["generation"] and b["plan_sha256"]==j["plan_sha256"] and
                b["runtime_key"]==j["runtime_key"] and b["epoch"]==j["epoch"],"dual_auto_prior_public_lost")
        public=(b,release.require_continuous(con,p,a,uid,b))
    else:h.check(b is None,"dual_auto_unexpected_public")
    if j is not None and s["private_approved"]:
        q,state=private.lineage(con,p)
        h.check(q["desired_generation"]==j["generation"] and q["plan_sha256"]==j["plan_sha256"] and
                q["runtime_key"]==j["runtime_key"],"dual_auto_prior_private_lost")
        return {"public":public,"private":(q,state)}
    h.check(not private.has_cursor() and private.scope(con) is None,"dual_auto_unexpected_private")
    return {"public":public,"private":None}


def _deny(con,p,*,preserve_disabled=False):
    # Negative only. No repeated native command after an ambiguous attempt.
    try:deny.withdraw_for_policy(con,p)
    finally:
        disabled=False
        try:
            if preserve_disabled:
                q=private.scope(con)
                disabled=isinstance(q,dict) and q.get("phase")=="disabled"
        finally:
            # Explicit stop's durable disarm is not a positive runtime proof.
            # Preserve only an already disabled scope; unknown/failed state
            # remains uncertain. Even a scope read error MUST remove the
            # private cursor via the ordinary deny primitive.
            private.invalidate(con,disabled=disabled)


def _failed(con,p,public,*,a=None,uid=None,completed=False):
    try:
        if completed:
            # A concrete positive call returned successfully, but the outer
            # transaction/status did not complete. Revoke this actual known
            # installed target; there is no retry of a mutation.
            try:release.withdraw(con,p,a,uid,stop_private=True)
            finally:_deny(con,p)
        else:_deny(con,p)
    finally:
        rows=_desired(con,p)
        try:j=_job(con,p)
        except (OSError,ValueError,TypeError,KeyError):j=None
        if j is not None:_write(con,JOB,j|{"phase":"blocked","epoch":None,"private_active":False})
        else:
            try:s=_row(con,SCOPE)
            except (OSError,ValueError,TypeError,KeyError):s=None
            if isinstance(s,dict):_write(con,SCOPE,s|{"enabled":False})
        _status(public,rows,"blocked")


def enable(host,uid,base_path,*,enable_private=False):
    with host.db() as con:
        deny.root_context(con)
        h.check(host.uid==0 and host.panel_uid==uid and not configured(con) and _row(con,JOB) is None,
                "dual_automatic_already_configured")
        p,gen=_policy(con);a=runtime.DualArtifacts(host.state/"runtime")
        release.context(con,p,a,uid)
        h.check(type(enable_private) is bool and enable_private==(h.native_transport(p["candidates"][0]) is not None),
                "dual_automatic_private_opt_in_required")
        h.check(gen==0 and single.block(con) is None and private.scope(con) is None and not private.has_cursor(),
                "dual_auto_pristine_required")
        j=single._journal(a);key,var=a.current("edge");m=a.get(key,p);plan=h.render(con,p)
        h.check(j["stage"]=="dual_seed_verified" and j["profile"]==dual.PROFILE and j["target"]==key and var=="hold" and
                a.current("idp")== (key,"idp") and not plan["bindings"] and m["plan_sha256"]==h.digest(plan),
                "dual_auto_seed_required")
        secure_parents(base_path);raw=file_bytes(base_path,0,0o600,1048576);inputs=a.inputs()
        r=dual.render_closed(plan,p,h.decode(raw),runtime_inputs=inputs)
        h.check(h.digest([r["source_sha256"],inputs])==key,"dual_auto_base_not_seeded")
        # No seed receipt alone is proof: actual exact closed seed now.
        observed=runtime.prove_closed(con,p,a,uid)
        h.check(observed["state"]=="dual_closed_proved" and observed["worker"]==j["worker"] and
                observed["idp_pid"]==j["idp_pid"],"dual_auto_seed_unproved")
        put(host.state/BASE,raw,0o600)
        _write(con,SCOPE,{"version":1,"enabled":True,"policy_sha256":h.digest(p),"base_sha256":sha(raw),
               "inputs_sha256":h.digest(inputs),"release_sha256":_release_pin(),"uid":uid,"boot":deny._clock()[0],
               "private_approved":enable_private,"seed_key":key})
        _status(host.public,_desired(con,p),"ready")
        return {"state":"dual_automatic_ready","active":False,"private_approved":enable_private,"maintenance_scope":"all_managed_routes"}


def reconcile(host,uid):
    with host.db() as con:
        p,_=_policy(con)
        h.check(configured(con) and host.panel_uid==uid and host.uid==0,"dual_auto_not_enabled")
        a=None;completed=False
        try:
            current=_row(con,SCOPE)
            if isinstance(current,dict) and current.get("enabled") is False:return {"state":"disabled","processed":0}
            last=_job(con,p)
            if last is not None and last["phase"]=="blocked":return {"state":"blocked","processed":0}
            a=runtime.DualArtifacts(host.state/"runtime")
            s,last,plan,rows,base=_checked(con,p,a,uid,render=True)
            prior=_continuity(con,p,a,uid,s,last)
            # _checked validates the exact committed terminal pair, installed
            # runtime and its journal; _continuity covers the independent
            # public/private grants. Neither the inbox nor a stage-only poll
            # can claim any retirement was physically completed.
            closed={(r["candidate_id"],r["revision"]) for r in rows if last is not None and r["state"]=="retired"}
            receipts=host.poll_locked(con,p,limit=1,details=True,confirmed_retired=closed)
            new=h.render(con,p);after=_desired(con,p)
            if new["generation"]==plan["generation"]:
                h.check(after==rows,"dual_auto_unexpected_revision")
                return {"state":"retired_closed" if last and last["phase"]=="retired_closed" else "idle","processed":len(receipts)}
            h.check(new["generation"]==plan["generation"]+1 and len(receipts)==1 and receipts[0]["code"]=="ok" and
                    receipts[0]["state"]=="candidate_not_applied","dual_auto_proposal_lineage")
            receipt=receipts[0];cid=receipt["candidate_id"]
            delta=[i for i,(old,nxt) in enumerate(zip(rows,after,strict=True)) if old!=nxt]
            h.check(len(delta)==1 and after[delta[0]]["candidate_id"]==cid and
                    after[delta[0]]["revision"]==rows[delta[0]]["revision"]+1==receipt["revision"],"dual_auto_proposal_lineage")
            job={"version":1,"candidate_id":cid,"revision":receipt["revision"],"request_id":receipt["request_id"],
                 "generation":new["generation"],"plan_sha256":h.digest(new),"desired":after,"runtime_key":None,
                 "phase":"intent","epoch":None,"private_active":False}
            job=_record(con,host.public,job,"intent")
            job=_record(con,host.public,job,"withdrawing")
            if last is None:_deny(con,p)
            else:
                result=release.withdraw_for_transition(con,p,a,uid,prior)
                h.check(result["physical_gate"]=="closed" and result["private_revoked"]==s["private_approved"],
                        "dual_auto_prior_gate_unproved")
            job=_record(con,host.public,job,"building")
            m=a.build(new,p,base);job=job|{"runtime_key":h.match(m["key"],h.HASH)}
            job=_record(con,host.public,job,"installing")
            result=runtime.apply_closed(con,p,a,job["generation"],job["plan_sha256"],m["key"],uid)
            h.check(result["state"]=="dual_closed_installed" and result["active"] is False and result["generation"]==job["generation"],
                    "dual_auto_install_unproved")
            epoch=None;private_active=False
            if new["bindings"]:
                job=_record(con,host.public,job,"activating")
                opened=release.activate(con,p,a,job["generation"],job["plan_sha256"],m["key"],uid,enable_private=s["private_approved"])
                completed=True
                h.check(opened["state"]=="dual_active_admission" and opened["active_services"]==len(new["bindings"]) and
                        opened["private_active"]==s["private_approved"],"dual_auto_activation_unproved")
                epoch=h.integer(opened["epoch"],1,deny._MAX_GEN)
                if last is not None and last["epoch"] is not None:h.check(epoch>last["epoch"],"dual_auto_epoch_reuse")
                private_active=opened["private_active"]
            elif s["private_approved"]:
                job=_record(con,host.public,job,"activating")
                connected=release.private_enable(con,p,a,job["generation"],job["plan_sha256"],m["key"],uid)
                completed=True
                h.check(connected["state"]=="dual_private_active","dual_auto_private_unproved")
                private_active=True
            # Outer durable result must exactly match still-continuous root
            # grants; no positive schedule if process exits before this commit.
            endphase="applied" if new["bindings"] else "retired_closed"
            terminal=job|{"phase":endphase,"epoch":epoch,"private_active":private_active}
            _continuity(con,p,a,uid,s,terminal)
            _record(con,host.public,job,endphase,epoch=epoch,private_active=private_active)
            return {"state":endphase,"processed":1,"private_active":private_active}
        except BaseException:
            _failed(con,p,host.public,a=a,uid=uid,completed=completed)
            raise


def renew_if_allowed(con,p,a,uid):
    if not configured(con):return release.renew(con,p,a,uid)
    try:s=_row(con,SCOPE)
    except (OSError,ValueError,TypeError,KeyError):
        _failed(con,p,PUBLIC);raise
    if isinstance(s,dict) and s.get("enabled") is False:
        _deny(con,p,preserve_disabled=True);raise ValueError("dual_auto_disabled")
    try:
        h.check(isinstance(s,dict),"dual_auto_scope_invalid")
        s,j,plan,rows,_=_checked(con,p,a,uid,render=False)
        h.check(j is not None and j["phase"] in TERMINAL,"dual_auto_attempt_uncommitted")
        _continuity(con,p,a,uid,s,j)
        if j["epoch"] is None and not j["private_active"]:
            return {"state":"retired_closed","active":False,"private_active":False}
        return release.renew(con,p,a,uid)
    except BaseException:
        _failed(con,p,PUBLIC)
        raise


def stop(con,p,a,uid):
    """Explicit full dual stop. No implicit fallback to manual operation."""
    h.check(configured(con),"dual_auto_not_enabled")
    error=None
    try:
        s=_row(con,SCOPE);h.check(isinstance(s,dict),"dual_auto_scope_invalid")
        _write(con,SCOPE,s|{"enabled":False})
    except BaseException as exc:error=exc
    try:return release.withdraw(con,p,a,uid,stop_private=True)
    finally:
        _status(PUBLIC,_desired(con,p),"disabled")
        if error is not None:raise error
