"""Explicit root admission/renewal for one independently proved managed route.

Called only under Host.db's exclusive flock, from a trusted installed release.
No external proof/epoch/path input. An admission grants no user identity: all
normal Authelia, OIDC, personal binding and native account checks still apply.
"""
from pathlib import Path
import os
import time

from . import enrollment_active as neg
from . import enrollment_host as h
from . import enrollment_relay_runtime as relay
from . import enrollment_private as native_gate
from .enrollment_files import directory, file_bytes, put, secure_parents, syncdir
from .enrollment_transition import Artifacts
from .enrollment_release_runtime import RuntimeProof, sha

PRIVATE=Path("/run/nas-panel-active-state")
ACTIVE=neg._ACTIVE
HEAD=ACTIVE/"active.json"
CURRENT=PRIVATE/"current.json"
BLOCK=512
TTL=55
TABLE="active_release_batch"

# Fixed safe stage labels. Do not echo Docker output, paths, credentials, or
# arbitrary exception messages. Diagnostics remain actionable on real CI.
_REASONS=frozenset("""root_only runtime_mount_unsafe role_changed daemon_changed role_readback unexpected_network_peers
 worker_generation worker_gate worker_incarnation old_worker master_peer master_socket mounted_generation_changed
 mounted_input_changed selector_changed manifest_changed panel_nonroot_changed active_directory_changed identity_file_unsafe
 unreviewed_identity_backend panel_binding_or_mount panel_active_mount panel_root_controls unisolated_role panel_entrypoint
 tls_leaf_changed response_header_unproved response_status response_field native_anonymous live_forward_auth_denial live_launch_redirect
 panel_control_denial direct_broker_denial live_idp_unproved private_command native_tls_worker_health closed_tls proof_deadline
 installed_process_changed closed_runtime_changed anonymous_upstream_or_runtime_changed final_authority_changed runtime_changed
 publication_readback desired_changed desired_projection_changed authority_changed lease_gap_or_clock reserved_highwater_changed
 no_active_reservation active_head_changed activation_uncertain lease_reservation_unfinished lease_highwater_uncertain
 artifact_root block_changed native_check_failed upstream_tls_changed proxy_upstream_tls_changed idp_policy_mismatch
 worker_gate_unconfirmed worker_changed_before_gate
 relay_role_capabilities relay_proc_bound relay_proc_ipv4 relay_proc_tcp relay_listener_address relay_process_bound relay_fd_bound
 relay_listener_process_changed relay_listener_owner relay_proc_route unexpected_native_default_route native_egress_route
 native_egress_interface relay_cert_mount relay_cert_leaf relay_probe_source relay_namespace_probe relay_namespace_changed
 relay_native_http_unproved relay_tls_anonymous_unproved relay_probe_scope relay_panel_bypass relay_unauthorized_peer relay_egress_bypass
 relay_kernel_changed relay_backend_unready relay_backend_not_reached anonymous_probe_failed relay_panel_transport_unproved private_transport_admission_required private_expired private_table_readback private_deadline private_scope_changed private_clear_unproved private_transport_required""".split())


class ReleaseFailure(RuntimeError):
    def __init__(self,phase,exc,closure):
        reason=str(exc) if isinstance(exc,ValueError) and str(exc) in _REASONS else type(exc).__name__
        self.safe_code=phase+"/"+reason+"/"+closure
        super().__init__(self.safe_code)




def private_dir():
    secure_parents(PRIVATE)
    try:PRIVATE.mkdir(0o700)
    except FileExistsError:pass
    directory(PRIVATE,0,0o700)
    h.check(neg._tmpfs(PRIVATE),"private_state_not_tmpfs")


def _table(con):
    con.execute("CREATE TABLE IF NOT EXISTS active_release_batch (singleton INTEGER PRIMARY KEY CHECK(singleton=1), body BLOB NOT NULL)")


def block(con):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name=?",(TABLE,)).fetchone():return None
    row=con.execute("SELECT body FROM active_release_batch WHERE singleton=1").fetchone()
    return h.decode(row[0]) if row else None


def _read(path,mode):
    return file_bytes(path,0,mode,32768)


def retire_block(con,p):
    """Negative path. A persisted block's entire unused range is burned.

    Used by the existing withdrawal/closed-install authority. It does not
    accept a head or tmpfs cursor as a generation source.
    """
    # Make the renewal timer ineligible even if the durable block is damaged
    # or has already been retired. No external cursor supplies authority.
    if os.path.lexists(PRIVATE):
        private_dir()
        neg._remove(CURRENT)
    b=block(con)
    if b is None:return
    neg._remove(HEAD)
    h.check(not con.in_transaction,"uncommitted_authority")
    with con:
        con.execute("BEGIN IMMEDIATE")
        row=con.execute("SELECT deployment,generation,state FROM active_lease_ledger WHERE singleton=1").fetchone()
        h.check(row==(p["deployment"],b["end"],"withdrawn") and b["deployment"]==p["deployment"],"block_lineage")
        con.execute("DELETE FROM active_release_batch WHERE singleton=1")


def _authority(con,p):
    row=con.execute("SELECT policy,generation FROM authority").fetchall()
    h.check(len(row)==1 and row[0][0]==h.data(p),"authority_changed")
    return h.integer(row[0][1],0,h.MAXREV)


def _plan(con,p,b=None):
    # Full rendering is only necessary on initial activation. An unchanged
    # continuation reads the committed generation and the exact stored bytes.
    desired=_authority(con,p)
    if b is None:
        plan=h.render(con,p)
        h.check(file_bytes(neg._STATE/"desired.json",0,0o600,1048576)==h.data(plan),"desired_projection_changed")
        return plan
    raw=file_bytes(neg._STATE/"desired.json",0,0o600,1048576)
    plan=h.decode(raw)
    h.check(h.digest(plan)==b["plan_sha256"] and plan["generation"]==desired==b["desired_generation"] and
            plan["authority_sha256"]==h.digest(p),"desired_changed")
    return plan


def _reserve(con,p,plan,m,pin,clock,prior=None):
    """Durable high-water allocation, before any generation may be used."""
    boot,wall,elapsed=clock
    _table(con)
    with con:
        con.execute("BEGIN IMMEDIATE")
        h.check(_authority(con,p)==plan["generation"] and block(con)==prior,"authority_changed")
        row=con.execute("SELECT deployment,generation,desired_generation,boot_id,wall_ns,elapsed_ns,state FROM active_lease_ledger WHERE singleton=1").fetchone()
        h.check(row is not None and row[0]==p["deployment"] and row[6]=="withdrawn" and
                row[2]<=plan["generation"] and wall>=row[4] and
                (row[3]!=boot or (elapsed>=row[5] and abs((wall-row[4])-(elapsed-row[5]))<=2_000_000_000)),
                "lease_highwater_uncertain")
        high=h.integer(row[1],1,neg._MAX_GEN-BLOCK)
        if prior is not None:
            h.check(prior["end"]==high and prior["runtime_pin"]==pin and prior["boot"]==boot,"block_changed")
        start=high+1;end=high+BLOCK
        b={"deployment":p["deployment"],"desired_generation":plan["generation"],"plan_sha256":h.digest(plan),
           "runtime_key":m["key"],"manifest_sha256":h.digest(m),"runtime_pin":pin,"boot":boot,
           "start":start,"end":end,"epoch":start if prior is None else prior["epoch"]}
        con.execute("INSERT OR REPLACE INTO active_release_batch VALUES(1,?)",(h.data(b),))
        con.execute("""UPDATE active_lease_ledger SET generation=?,desired_generation=?,boot_id=?,wall_ns=?,elapsed_ns=?,digest=NULL
                       WHERE singleton=1""",(end,plan["generation"],boot,wall,elapsed))
    return b


def _valid_block(con,p,b,now):
    boot,wall,elapsed=now
    h.obj(b,"deployment desired_generation plan_sha256 runtime_key manifest_sha256 runtime_pin boot start end epoch")
    h.integer(b["start"],1,neg._MAX_GEN);h.integer(b["end"],b["start"],neg._MAX_GEN)
    h.integer(b["epoch"],1,b["start"]);h.check(b["end"]-b["start"]+1==BLOCK)
    for k in ("plan_sha256","runtime_key","manifest_sha256","runtime_pin"):h.match(b[k],h.HASH)
    row=con.execute("""SELECT deployment,generation,desired_generation,boot_id,wall_ns,elapsed_ns,digest,state
                        FROM active_lease_ledger WHERE singleton=1""").fetchone()
    h.check(row is not None and row[:4]==(p["deployment"],b["end"],b["desired_generation"],b["boot"]) and
            b["deployment"]==p["deployment"] and boot==b["boot"] and row[6:]==(None,"withdrawn") and
            row[4]<=wall and row[5]<=elapsed and abs((wall-row[4])-(elapsed-row[5]))<=2_000_000_000,
            "reserved_highwater_changed")


def _continuous(state,now):
    boot,wall,elapsed=now
    h.check(state["boot"]==boot and state["wall_ns"]<=wall and state["elapsed_ns"]<=elapsed and
            abs((wall-state["wall_ns"])-(elapsed-state["elapsed_ns"]))<=2_000_000_000 and
            wall<state["expires_at"]*1_000_000_000 and
            elapsed-state["elapsed_ns"]<state["expires_at"]*1_000_000_000-state["wall_ns"],"lease_gap_or_clock")


def _previous(b,p):
    state=h.decode(_read(CURRENT,0o600))
    h.obj(state,"block_sha256 phase generation head_sha256 boot wall_ns elapsed_ns expires_at")
    h.check(state["phase"]=="ready" and state["block_sha256"]==h.digest(b) and
            b["deployment"]==p["deployment"] and state["boot"]==b["boot"],"lease_reservation_unfinished")
    h.integer(state["generation"],b["start"],b["end"])
    raw=_read(HEAD,0o644);data=h.decode(raw)
    h.check(state["head_sha256"]==sha(raw) and data["deployment"]==p["deployment"] and
            data["schema"]==2 and data["generation"]==state["generation"] and data["expires_at"]==state["expires_at"] and
            data["services"][p["candidates"][0]["service_id"]]["grant_epoch"]==b["epoch"],"active_head_changed")
    _continuous(state,neg._clock())
    return state,raw


def _same_grant(p,b,plan,raw):
    sid=p["candidates"][0]["service_id"];r=plan["bindings"][sid]
    expected={sid:{"config_revision":r["config_revision"],"binding_sha256":r["binding_sha256"],
                   "qbit_version":None,"grant_epoch":b["epoch"],"edge_groups":h.groups(r["edge_groups"],1)}}
    data=h.decode(raw)
    h.check(data["schema"]==2 and data["services"]==expected,"active_head_changed")


def require_continuous(con,p,b):
    """Read-only lineage guard before an outer apply accepts new desired state.

    This is NOT runtime proof, and never authorizes opening or renewal.
    Caller must use the same root Host.db flock.
    """
    h.check(os.getresuid()==(0,0,0) and b is not None and block(con)==b,"block_changed")
    _valid_block(con,p,b,neg._clock())
    previous,raw=_previous(b,p)
    plan=_plan(con,p,b)
    _same_grant(p,b,plan,raw)
    j=h.decode(file_bytes(neg._STATE/"runtime/transition.json",0,0o600,1048576))
    h.check(j["stage"]=="active_admission" and j["target"]==b["runtime_key"],"activation_uncertain")
    return previous


def _publish(con,p,plan,b,proof,worker,pin,gen,previous=None):
    # Only concrete root observer; no mock/caller-supplied proof API.
    h.check(type(proof) is RuntimeProof and os.getresuid()==(0,0,0),"root_runtime_required")
    # Compare the still-current authority before consuming a volatile number.
    proof.remaining()
    h.check(_authority(con,p)==b["desired_generation"] and block(con)==b and
            proof.snapshot("open")== (pin,worker),"final_authority_changed")
    private_refresh=None
    if relay.transport(p) is not None:
        if previous is None:native_gate.require_live(con,p,proof,worker)
        else:private_refresh=native_gate.refresh_with_proof(con,p,proof,worker)
    boot,wall,elapsed=neg._clock()
    _valid_block(con,p,b,(boot,wall,elapsed))
    if previous is not None:_continuous(previous,(boot,wall,elapsed))
    h.integer(gen,b["start"],b["end"])
    sid=p["candidates"][0]["service_id"];r=plan["bindings"][sid]
    now=wall//1_000_000_000
    body=h.data({"schema":2,"deployment":p["deployment"],"generation":gen,"issued_at":now,"expires_at":now+TTL,
            "services":{sid:{"config_revision":r["config_revision"],"binding_sha256":r["binding_sha256"],
                             "qbit_version":None,"grant_epoch":b["epoch"],"edge_groups":h.groups(r["edge_groups"],1)}}})
    state={"block_sha256":h.digest(b),"phase":"pending","generation":gen,"head_sha256":sha(body),
           "boot":boot,"wall_ns":wall,"elapsed_ns":elapsed,"expires_at":now+TTL}
    # Pending cursor first: interrupted write cannot reissue this number or
    # accidentally renew an old lease. Both files are on private host tmpfs.
    put(CURRENT,h.data(state),0o600)
    proof.remaining()
    if previous is not None:_continuous(previous,neg._clock())
    put(HEAD,body,0o644)
    proof.readback(body)
    h.check(proof.snapshot("open")== (pin,worker) and _authority(con,p)==b["desired_generation"] and
            block(con)==b and _read(HEAD,0o644)==body,"publication_readback")
    current_clock=neg._clock()
    _continuous(state,current_clock)
    _valid_block(con,p,b,current_clock)
    proof.remaining()
    if private_refresh is not None:native_gate.finish_refresh(con,p,proof,worker,*private_refresh)
    elif relay.transport(p) is not None:native_gate.require_live(con,p,proof,worker)
    put(CURRENT,h.data({**state,"phase":"ready"}),0o600)
    return {"state":"active_admission","generation":gen,"epoch":b["epoch"],"expires_at":now+TTL,
            "user_business_verified":False}


def _journal(a):
    return h.decode(a.read(a.root/"transition.json"))


def _note(a,stage,**fields):
    put(a.root/"transition.json",h.data({"version":1,"stage":stage,**fields}),0o600)


def known_manifest(a,p):
    try:
        j=_journal(a);return a.get(j["target"],p)
    except (OSError,ValueError,KeyError,TypeError):
        return None


def _close(con,p,a,m,uid,*,confirmed_intent=False,force_uncertain=False):
    """Always revoke first. Native closure is separately proved, not inferred."""
    error=None
    try:previous_stage=_journal(a)["stage"]
    except (OSError,ValueError,TypeError,KeyError):previous_stage="uncertain"
    try:neg.withdraw_for_policy(con,p)
    except BaseException as exc:error=exc
    if m is None:
        h.check(error is None,"withdrawal_uncertain")
        return {"state":"withdrawn","physical_gate":"unknown"}
    try:
        proof=RuntimeProof(p,a,m,uid,6)
        proof.role_snapshot()
        try:proof.worker("closed")
        except ValueError:
            w,_=proof.worker("open");proof.switch(w,"open","closed")
        proof.closed()
        w,_=proof.worker("closed")
        unresolved=previous_stage in ("uncertain","open_intent") and not confirmed_intent
        stage="uncertain" if error is not None or unresolved or force_uncertain else "closed_installed"
        _note(a,stage,target=m["key"],worker=w,idp_pid=proof.pids["authelia"][0],active=False)
    except BaseException:
        _note(a,"uncertain",target=m["key"],failed_phase="release_close")
        raise
    if error is not None:raise error
    return {"state":"withdrawn","physical_gate":"closed"}


def activate(con,p,a,generation,plan_sha,key,uid):
    """One explicit root operation, only an installed CLOSED target."""
    neg.root_context(con);private_dir()
    h.check(type(a) is Artifacts and a.root==neg._STATE/"runtime" and a.uid==0,"artifact_root")
    h.check(block(con) is None,"withdraw_before_activation")
    plan=_plan(con,p)
    h.check(plan["generation"]==generation and h.digest(plan)==h.match(plan_sha,h.HASH),"desired_changed")
    m=a.get(h.match(key,h.HASH),p);j=_journal(a)
    h.check(m["desired_generation"]==generation and m["plan_sha256"]==plan_sha and
            j["stage"]=="closed_installed" and j["target"]==key and
            set(plan["bindings"])=={p["candidates"][0]["service_id"]},"closed_target_required")
    neg.withdraw_for_policy(con,p)
    proof=RuntimeProof(p,a,m,uid,90)
    gate_intent=False;gate_confirmed=False;phase="initial_shape"
    try:
        proof.initial_shape()
        phase="idp_policy";proof.native.prove_idp_policy(plan);proof.native.run_health()
        phase="native_tls";proof.native.verify_upstream()
        phase="closed_snapshot";pin,w=proof.snapshot("closed")
        h.check(j["worker"]==w and j["idp_pid"]==proof.pids["authelia"][0],"installed_process_changed")
        proof.closed()
        old=_read(HEAD,0o644)
        phase="panel_binding"
        if relay.transport(p) is not None:
            native_gate.open_with_proof(con,p,plan,m,proof,w,old,public_pin=pin)
        else:
            proof.check_panel(plan,old)
            h.check(proof.snapshot("closed")== (pin,w),"closed_runtime_changed")
        # While actual root head has an empty grant set the worker can exercise
        # negative live paths without allowing business/native session injection.
        _note(a,"open_intent",target=key,worker=w,idp_pid=proof.pids["authelia"][0])
        gate_intent=True;phase="open_gate"
        proof.switch(w,"closed","open")
        gate_confirmed=True
        phase="anonymous_live";count=proof.backend(w)
        proof.negative(initial=True,private_already=relay.transport(p) is not None)
        h.check(proof.backend(w)==count and proof.snapshot("open")== (pin,w),"anonymous_upstream_or_runtime_changed")
        # New short proof window before any reserve/publish; no old closed
        # receipt alone may authorize a positive lease.
        proof.until=min(proof.until,time.monotonic()+18)
        phase="reserve";b=_reserve(con,p,plan,m,pin,neg._clock())
        phase="publish";out=_publish(con,p,plan,b,proof,w,pin,b["start"])
        _note(a,"active_admission",target=key,worker=w,idp_pid=proof.pids["authelia"][0],active=True)
        return out
    except BaseException as exc:
        try:
            if relay.transport(p) is not None:native_gate.invalidate(con,proof)
        except BaseException:pass
        try:
            if gate_intent and not gate_confirmed:
                # Unknown mutation may still be in flight; no second command.
                try:neg.withdraw_for_policy(con,p)
                finally:_note(a,"uncertain",target=key,failed_phase="gate_open")
                closure="gate_uncertain"
            else:
                _close(con,p,a,m,uid,confirmed_intent=gate_confirmed)
                closure="closed"
        except BaseException:closure="closure_uncertain"
        raise ReleaseFailure(phase,exc,closure) from None


def renew(con,p,a,uid):
    neg.root_context(con);m=None;proof=None;phase="lineage"
    try:
        h.check(type(a) is Artifacts and a.root==neg._STATE/"runtime" and a.uid==0,"artifact_root")
        private_dir()
        b=block(con)
        if b is None:
            neg.withdraw_for_policy(con,p)
            raise ReleaseFailure("lineage",ValueError("no_active_reservation"),"gate_uncertain")
        _valid_block(con,p,b,neg._clock())
        m=h.decode(a.read(a.root/("manifest-"+h.match(b["runtime_key"],h.HASH)+".json")))
        j=_journal(a)
        h.check(h.digest(m)==b["manifest_sha256"] and j["stage"]=="active_admission" and
                j["target"]==b["runtime_key"],"activation_uncertain")
        prior,raw=_previous(b,p)
        plan=_plan(con,p,b)
        _same_grant(p,b,plan,raw)
        proof=RuntimeProof(p,a,m,uid,18)
        phase="snapshot";pin,w=proof.snapshot("open")
        h.check(pin==b["runtime_pin"],"runtime_changed")
        if relay.transport(p) is not None:native_gate.require_live(con,p,proof,w)
        phase="panel_binding";proof.backend(w);proof.check_panel(plan,raw)
        phase="anonymous_live";proof.negative(initial=False)
        _continuous(prior,neg._clock())
        gen=prior["generation"]+1
        if gen>b["end"]:
            # Existing grant remains continuous across a durable reservation
            # extension. Power loss between block and volatile cursor denies.
            b=_reserve(con,p,plan,m,pin,neg._clock(),prior=b)
            h.check(gen==b["start"])
        phase="publish";return _publish(con,p,plan,b,proof,w,pin,gen,previous=prior)
    except ReleaseFailure:
        raise
    except BaseException as exc:
        # Drift/failure of the actual common runtime withdraws both channels.
        # Public lineage failure before runtime observation does not by itself
        # invalidate independently root-approved private transport.
        if proof is not None and relay.transport(p) is not None:
            try:native_gate.invalidate(con,proof)
            except BaseException:pass
        # Changed identity sources can leave old groups cached at the IdP.
        # Do not authorize any automatic reopen from uncertain runtime.
        try:
            # Clock/ledger errors may precede loading the batch manifest.
            # This is a deny-only use of the independently installed target.
            if m is None:m=known_manifest(a,p)
            closed=_close(con,p,a,m,uid,force_uncertain=True)
            closure="closed" if closed["physical_gate"]=="closed" else "gate_uncertain"
        except BaseException:closure="closure_uncertain"
        raise ReleaseFailure(phase,exc,closure) from None


def withdraw(con,p,a,uid):
    # An absent or corrupt manifest must never inhibit the independent deny.
    return _close(con,p,a,known_manifest(a,p),uid)
