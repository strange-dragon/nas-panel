"""Read-only pre-migration review of an already closed old dual lineage.

No migration/issuer/positive call. This is deliberately a check of the
original installed profile, not evidence that the split candidate can run.
It does not install the split config, stop containers, publish, or expose
credentials. Caller must already have arranged the old closed maintenance
state. Missing durable closure or any ambiguity denies review.
"""
import hashlib
import os

from app import enrollment_active as deny, enrollment_dual as dual, enrollment_host as h
from app import enrollment_dual_runtime as runtime, enrollment_private as private
from app import enrollment_release as release, enrollment_dual_auto as automatic
import enrollment_dual_split_observe as observe
from enrollment_dual_split_closed import PROFILE


def _old_empty(con,p,desired):
    h.check(release.block(con) is None and not os.path.lexists(release.CURRENT) and
            not private.has_cursor(),"split_legacy_cursor_present")
    if automatic.configured(con):
        scope=automatic._row(con,automatic.SCOPE)
        h.check(isinstance(scope,dict) and scope.get("enabled") is False,"split_legacy_automation_armed")
    q=private.scope(con)
    h.check(q is None or (q.get("phase")=="disabled" and q.get("deployment")==p["deployment"]
            and q.get("policy_sha256")==h.digest(p)),"split_legacy_private_uncertain")
    # Never read/copy old positive authority or import a highwater from an
    # active projection. Only examine a matching already withdrawn record.
    rows=con.execute("""SELECT deployment,generation,desired_generation,boot_id,wall_ns,elapsed_ns,
        digest,state FROM active_lease_ledger WHERE singleton=1""").fetchall()
    h.check(len(rows)==1,"split_legacy_withdrawal_missing")
    deploy,gen,rev,boot,wall,elapsed,digest,state=rows[0]
    h.integer(gen,1,deny._MAX_GEN-1)
    now=deny._clock()
    h.check(deploy==p["deployment"] and rev==desired and state=="withdrawn" and now[0]==boot and
            now[1]>=wall and now[2]>=elapsed and abs((now[1]-wall)-(now[2]-elapsed))<=2_000_000_000,
            "split_legacy_withdrawal_uncertain")
    raw=release._read(release.HEAD,0o644)
    h.check(isinstance(digest,str) and hashlib.sha256(raw).hexdigest()==digest,"split_legacy_head_changed")
    data=h.decode(raw)
    h.obj(data,"schema deployment generation issued_at expires_at services")
    h.check(type(data["schema"]) is int and data["schema"]==2 and data["deployment"]==deploy and
            type(data["generation"]) is int and data["generation"]==gen and data["services"]=={} and
            type(data["issued_at"]) is int and type(data["expires_at"]) is int and
            data["issued_at"]==wall//10**9 and 0<data["expires_at"]-data["issued_at"]<=60,
            "split_legacy_head_not_empty")
    return rows[0],digest


def _legacy_generation(con,p,a):
    # Pure readback, never call root_context/ensure_dir or any stage method.
    h.check(not con.execute("SELECT 1 FROM sqlite_master WHERE name IN ('auto_apply_scope','boot_recovery_scope')").fetchone(),
            "split_legacy_no_single_lineage")
    desired=release._authority(con,p)
    plan=release._plan(con,p);key,var=a.current("edge")
    manifest=a.get(key,p);journal=release._journal(a)
    h.check(var=="target" and a.current("idp")== (key,"idp") and journal["profile"]==dual.PROFILE and
            journal["stage"]=="dual_closed_installed" and journal["target"]==key and journal["active"] is False and
            manifest["desired_generation"]==plan["generation"]==desired and manifest["plan_sha256"]==h.digest(plan) and
            a.plan(key,p)==plan,"split_legacy_generation_uncertain")
    return desired,plan,manifest,journal,_old_empty(con,p,desired)


def observe_closed_legacy(con,p,a,uid):
    """Closed legacy readiness review; never returns an epoch or grant.

    Reuse the exact old mounted-file/Panel-shape/worker/proc/private-table
    and IdP-policy verifier without the old all-app kernel proof. The
    independent closed-only static/kernel review rejects unobserved roles.
    This is not a replacement for the split shared worker/route verifier:
    that new installed version does not exist yet.
    """
    dual.validate(p)
    h.check(os.getresuid()==(0,0,0) and type(a) is runtime.DualArtifacts and a.uid==0 and
            a.root==deny._STATE/"runtime","split_legacy_root_review")
    h.integer(uid,1,2**31-1)
    old=_legacy_generation(con,p,a)
    desired,plan,m,journal,_=old
    static=observe._one(p,observe.pf.docker,observe.pf.cert_sha)
    kernel=observe._kernel_shapes(p,static[2])
    proof=runtime.DualRuntimeProof(p,a,m,uid,120) # this exact type cannot issue positive commands
    proof.pids=kernel[0]
    proof._panel_shape()
    files=proof._files()
    worker=proof.worker("closed")
    h.check(journal["worker"]==worker[0] and journal["idp_pid"]==proof.pids["authelia"][0],
            "split_legacy_worker_changed")
    proof._table_empty(worker[0])
    proof.native.prove_idp_policy(plan)
    # Actual anonymous closed TLS routes in the old installed generation.
    # Only use this on the already explicitly reviewed maintenance target.
    proof.closed()
    proof.remaining()
    h.check(_legacy_generation(con,p,a)==old and observe._one(p,observe.pf.docker,observe.pf.cert_sha)==static and
            observe._kernel_shapes(p,static[2])==kernel and proof._files()==files and proof.worker("closed")==worker,
            "split_legacy_review_changed")
    proof._table_empty(worker[0])
    return {"profile":PROFILE,"state":"legacy_closed_review_only","installed":False,"active":False,
            "observed_app_shapes":sorted(kernel[2]),"stopped_routes":list(static[0])}
