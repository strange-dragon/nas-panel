"""Manual root-only positive dual profile, one global short public grant epoch.

Separate exact issuer/proof types. Existing single-profile issuers and the
dual closed observer cannot publish this grant or issue its private gate.
No external proof, user credential, MFA secret or caller-selected epoch.
"""
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from . import enrollment_active as deny, enrollment_host as h, enrollment_runtime as rt
from . import enrollment_dual as dual, enrollment_dual_runtime as closed
from . import enrollment_preflight as pf, enrollment_relay_runtime as relay
from . import enrollment_release as one, enrollment_private as private
from .enrollment_files import file_bytes, put
from .enrollment_release_runtime import RuntimeProof, process, _ROLE_FMT, sha

TTL=one.TTL


_REASONS=frozenset("""
dual_role_changed dual_role_readback dual_network_readback dual_runtime_changed dual_private_scope_changed
dual_private_clear_unproved dual_public_anonymous dual_inactive_not_closed dual_launch_not_protected
dual_live_idp_denial dual_panel_control_denial dual_broker_denial dual_active_head_changed
dual_private_closed_target_required dual_private_required dual_final_authority_changed
dual_publication_readback dual_closed_target_required dual_installed_worker_changed dual_unexpected_public_head
dual_anonymous_backend_hit dual_activation_uncertain dual_no_active_grant dual_qbit_binary_version
dual_qbit_anonymous_not_denied dual_webmusic_anonymous_unproved dual_cross_link_reachable
dual_egress_native_management_exposed dual_qbit_data_unreachable dual_qbit_private_relay_reachable
dual_native_backend_unready dual_panel_binding_or_mount dual_panel_transport_unproved
dual_relay_backend_not_reached dual_private_gate_not_empty dual_public_gate_not_closed
dual_executable_changed dual_process_changed dual_role_set dual_shared_namespace
dual_idp_policy_mismatch dual_qbit_executable dual_qbit_executable_changed dual_qbit_tcp_data_owner
dual_qbit_udp_data_listener dual_qbit_udp_data_owner dual_positive_command_forbidden
dual_concrete_proof_required
""".split())|one._REASONS


class DualReleaseFailure(RuntimeError):
    def __init__(self,phase,exc,closure):
        reason=str(exc) if isinstance(exc,ValueError) and str(exc) in _REASONS else type(exc).__name__
        self.safe_code=phase+"/"+reason+"/"+closure
        super().__init__(self.safe_code)


class DualAdmissionProof(closed.DualRuntimeProof):
    """Actual dual observer; only THIS exact concrete type may issue gates."""
    def master(self,command):
        h.check(type(self) is DualAdmissionProof,"dual_concrete_proof_required")
        return RuntimeProof.master(self,command)

    def role_snapshot(self):
        # One actual Docker role inspection and one network inspection per
        # snapshot. The local adapter supplies only those exact fresh bytes
        # back to the existing strict dual structural verifier; no cross-
        # cycle cached output or caller-injected proof.
        order=sorted(self.roles);ids=[self.roles[k]["cid"] for k in order]
        fmt=_ROLE_FMT+"|"+pf.RELAY_SHAPE_FMT
        rows=self.dk(["inspect","--type","container","--format",fmt,*ids]).splitlines()
        h.check(len(rows)==len(order),"dual_role_readback")
        expected=dual.role_networks(self.p);roles={};pids={}
        for name,line in zip(order,rows,strict=True):
            r=self.roles[name];f=line.split("|")
            h.check(len(f)==16 and f[:5]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true"] and
                    pf._network_pairs(f[5])==expected[r["cid"]],"dual_role_changed")
            roles[r["cid"]]=f;pids[name]=process(int(f[6]))
        # The pinned actual edge identity remains useful for DENY if a later
        # independently read network membership check fails.
        self.pids=pids
        nets=sorted(set().union(*(set(n) for n in expected.values())))
        raw=self.dk(["network","inspect","--format",pf.RELAY_NET_FMT,*nets]).splitlines()
        h.check(len(raw)==len(nets),"dual_network_readback")
        by_net={line.split("|",1)[0]:line for line in raw}
        h.check(set(by_net)==set(nets),"dual_network_readback")
        def fresh(args):
            if args[:4]==["inspect","--type","container","--format"] and len(args)==6:
                f=roles[args[-1]]
                if args[-2]==pf.FMT:return "|".join(f[:6])
                if args[-2]==pf.RELAY_SHAPE_FMT:return "|".join(f[7:])
            if args[:3]==["network","inspect","--format"] and args[-2]==pf.RELAY_NET_FMT:
                return by_net[args[-1]]
            return self.dk(args)
        dual.readback(self.p,run=fresh)
        h.check(all(process(v[0])==v for v in pids.values()),"dual_role_changed")
        return pids

    def snapshot(self,gate,*,variant="target"):
        pin,w=super().snapshot(gate,variant=variant)
        # Bind independent private approval to the full actually reviewed
        # shared role/worker/kernel/IdP generation, not to a one-app subset.
        self.private_pin=pin
        return pin,w

    def check_panel_open_private(self,plan,raw,opened):
        return self._panel_readback(plan,raw,private_open=opened)

    def negative(self,plan,*,initial):
        # Actual public anonymous protection on each staged route, and
        # independently hard closed for each inactive/retired app.
        for c in self.p["candidates"]:
            present=c["service_id"] in plan["bindings"]
            path="/api/v2/app/version" if c["adapter_id"]=="qbittorrent" else "/api/me"
            status,headers=self.edge_http(c["public_url"],path,headers={"Sec-Fetch-Site":"same-origin"})
            h.check(status==(403 if present else 503) and not any(k in headers for k in
                    (b"set-cookie",b"x-nasp-upstream-cookie",b"remote-user",b"remote-groups")),"dual_public_anonymous")
            if not present:
                h.check(headers.get(b"x-nasp-generation")==[self.m["target_marker"].encode()],"dual_inactive_not_closed")
            if initial:
                status,fields=self.edge_http(c["public_url"],"/")
                if present:
                    h.check(status==303 and fields.get(b"location")==[(self.p["panel_origin"]+"/bridge-launch/"+c["service_id"]).encode()],
                            "dual_launch_not_protected")
                else:h.check(status==503,"dual_inactive_not_closed")
            idp=self.roles["authelia"]["ip"]
            code,fields=self._http(idp,9091,h.origin(self.p["issuer_origin"]),"HEAD","/api/authz/forward-auth",
                 headers={"X-Forwarded-Proto":"https","X-Forwarded-Host":h.origin(c["public_url"]),
                          "X-Forwarded-Method":"GET","X-Forwarded-URI":path})
            h.check(code in (302,401,403) and not any(k in fields for k in
                    (b"remote-user",b"remote-groups",b"remote-email")),"dual_live_idp_denial")
        if initial:
            for c in self.p["candidates"]:
                code,fields=self.edge_http(self.p["panel_origin"],"/api/browser-bridge/status/"+c["service_id"])
                h.check(code==403 and b"x-nasp-upstream-cookie" not in fields,"dual_panel_control_denial")
            code,fields=self.edge_http(self.p["panel_origin"],"/internal/browser-bridge/authorize")
            h.check(code==403 and b"x-nasp-upstream-cookie" not in fields,"dual_panel_control_denial")
            code,fields=self._http(self.roles["panel"]["ip"],8788,h.origin(self.p["panel_origin"]),
                                    "HEAD","/internal/browser-bridge/authorize")
            h.check(code==403 and b"x-nasp-upstream-cookie" not in fields,"dual_broker_denial")

    def counts(self,w,plan):
        return closed.health_rows(self.master(f"@!{w} show stat"),self.p,plan)

    def public_counts(self,w,plan):
        return {k:v for k,v in self.counts(w,plan).items() if k!=rt.RELAY_BACKEND}

    def observe(self,plan,raw,gate,*,private_open,initial):
        # Exact current worker, live upstream checks and data path. Every
        # renewal rechecks anonymous TLS/native/cross-link denial; only the
        # unchanged full IdP policy semantics are reused via source/hash pin.
        pin,w=self.snapshot(gate)
        if gate=="closed":self.closed()
        if initial:
            self.native.run_health();self.native.prove_idp_policy(plan)
        self.counts(w,plan)
        self.check_panel_open_private(plan,raw,private_open)
        self._native_probes(w,plan,initial=initial,parallel=not initial)
        self.readback(raw)
        h.check(self.snapshot(gate)==(pin,w),"dual_runtime_changed")
        return pin,w


def context(con,p,a,uid):
    dual.validate(p);deny.root_context(con)
    h.check(type(a) is closed.DualArtifacts and a.root==deny._STATE/"runtime" and a.uid==0 and os.getresuid()==(0,0,0),
            "root_dual_required")
    h.integer(uid,1,2**31-1)
    h.check(not con.execute("SELECT 1 FROM sqlite_master WHERE name IN ('auto_apply_scope','boot_recovery_scope')").fetchone(),
            "dual_no_single_lineage_migration")
    one._authority(con,p)
    q=private.scope(con)
    h.check(q is None or q["policy_sha256"]==h.digest(p),"dual_no_single_lineage_migration")


def _proof(p,proof):
    h.check(type(proof) is DualAdmissionProof and proof.p==p and type(proof.a) is closed.DualArtifacts and
            proof.a.root==deny._STATE/"runtime" and proof.a.uid==0 and os.getresuid()==(0,0,0),
            "dual_concrete_proof_required")
    proof.remaining()


def _records(p,plan,epoch):
    bs=dual._bindings(plan,p);h.integer(epoch,1,deny._MAX_GEN)
    return {sid:{"config_revision":r["config_revision"],"binding_sha256":r["binding_sha256"],
                 "qbit_version":r["qbit_version"],"grant_epoch":epoch,"edge_groups":h.groups(r["edge_groups"],1)}
            for sid,r in bs.items()}


def require_continuous(con,p,a,uid,b):
    """Read-only outer CAS prerequisite. Never a live proof or fresh issuer."""
    context(con,p,a,uid)
    h.check(b is not None and one.block(con)==b,"dual_prior_public_changed")
    one._valid_block(con,p,b,deny._clock())
    plan=one._plan(con,p,b);m=a.get(b["runtime_key"],p);j=one._journal(a)
    h.check(h.digest(m)==b["manifest_sha256"] and j["profile"]==dual.PROFILE and
            j["stage"]=="dual_active_admission" and j["target"]==m["key"],"dual_activation_uncertain")
    state,_=_previous(b,p,plan)
    return state


def _public_body(p,plan,b,gen,now):
    h.integer(gen,b["start"],b["end"])
    grants=_records(p,plan,b["epoch"])
    h.check(grants,"dual_empty_public_activation")
    return h.data({"schema":2,"deployment":p["deployment"],"generation":gen,"issued_at":now,
                   "expires_at":now+TTL,"services":grants})


def _previous(b,p,plan):
    state=h.decode(one._read(one.CURRENT,0o600))
    h.obj(state,"block_sha256 phase generation head_sha256 boot wall_ns elapsed_ns expires_at")
    h.check(state["phase"]=="ready" and state["block_sha256"]==h.digest(b) and
            b["deployment"]==p["deployment"] and state["boot"]==b["boot"],"lease_reservation_unfinished")
    h.integer(state["generation"],b["start"],b["end"])
    raw=one._read(one.HEAD,0o644);data=h.decode(raw)
    h.check(state["head_sha256"]==sha(raw) and data["deployment"]==p["deployment"] and data["schema"]==2 and
            data["generation"]==state["generation"] and data["expires_at"]==state["expires_at"] and
            data["services"]==_records(p,plan,b["epoch"]),"dual_active_head_changed")
    one._continuous(state,deny._clock())
    return state,raw


def _private_scope(con,p,proof):
    _proof(p,proof);q=private.scope(con)
    h.check(proof.relay is not None and isinstance(q,dict),"dual_private_scope_changed")
    h.obj(q,"phase policy_sha256 deployment boot desired_generation plan_sha256 runtime_key manifest_sha256 runtime_pin")
    h.check(q["phase"]=="ready" and q["policy_sha256"]==h.digest(p) and q["deployment"]==p["deployment"] and
            q["boot"]==deny._clock()[0] and q["desired_generation"]==one._authority(con,p) and
            q["runtime_key"]==proof.m["key"] and q["manifest_sha256"]==h.digest(proof.m) and
            q["plan_sha256"]==proof.m["plan_sha256"] and q["desired_generation"]==proof.m["desired_generation"] and
            q["runtime_pin"]==proof.private_pin,"dual_private_scope_changed")
    return q


def _private_live(con,p,proof,w,*,minimum=0):
    q=_private_scope(con,p,proof);state=private._cursor(q)
    private._live(proof,w,state,minimum=minimum)
    return q,state


def _private_finish(con,p,proof,w,q,body):
    h.check(_private_scope(con,p,proof)==q,"dual_private_scope_changed")
    private._live(proof,w,body)
    put(private.CURRENT,h.data(body|{"phase":"ready"}),0o600)
    return {"state":"dual_private_active","expires_at":body["expires_at"]}


def _private_open(con,p,plan,m,proof,w,raw,pin):
    _proof(p,proof)
    h.check(proof.relay is not None and proof.m==m and proof.private_pin==pin and
            m["plan_sha256"]==h.digest(plan) and one.block(con) is None and one._authority(con,p)==plan["generation"] and
            one._journal(proof.a)["stage"]=="dual_closed_installed","dual_private_closed_target_required")
    private.directory_check();deny._remove(private.CURRENT)
    private._clear(proof,w)
    q={"phase":"ready","policy_sha256":h.digest(p),"deployment":p["deployment"],
       "boot":deny._clock()[0],"desired_generation":plan["generation"],"plan_sha256":h.digest(plan),
       "runtime_key":m["key"],"manifest_sha256":h.digest(m),"runtime_pin":pin}
    private._save(con,q|{"phase":"intent"})
    # Actual closed same-generation proof was just completed. The pending
    # cursor is before the only fixed positive table write.
    body=private._write_gate(con,q,proof,w)
    proof.check_panel_open_private(plan,raw,True)
    h.check(proof.snapshot("closed")== (pin,w),"dual_runtime_changed")
    private._save(con,q)
    return _private_finish(con,p,proof,w,q,body)


def _private_refresh(con,p,proof,w):
    q,prior=_private_live(con,p,proof,w,minimum=3500)
    return q,private._write_gate(con,q,proof,w,prior)


def _private_required(p,plan):
    c=p["candidates"][0]
    return h.native_transport(c) is not None and c["service_id"] in plan["bindings"]


def _private_expected(con,p,plan):
    q=private.scope(con)
    return _private_required(p,plan) or (q is not None and q["phase"]=="ready")


def _publish(con,p,plan,b,proof,w,pin,gen,*,private_active,previous=None):
    _proof(p,proof)
    h.check(one._authority(con,p)==b["desired_generation"] and one.block(con)==b and
            proof.snapshot("open")== (pin,w),"dual_final_authority_changed")
    h.check(not _private_required(p,plan) or private_active,"dual_private_required")
    refresh=None
    if private_active:
        if previous is None:_private_live(con,p,proof,w)
        else:refresh=_private_refresh(con,p,proof,w)
    elif proof.relay is not None:proof._table_empty(w)
    clock=deny._clock();boot,wall,elapsed=clock;one._valid_block(con,p,b,clock)
    if previous is not None:one._continuous(previous,clock)
    now=wall//1_000_000_000;raw=_public_body(p,plan,b,gen,now)
    state={"block_sha256":h.digest(b),"phase":"pending","generation":gen,"head_sha256":sha(raw),
           "boot":boot,"wall_ns":wall,"elapsed_ns":elapsed,"expires_at":now+TTL}
    put(one.CURRENT,h.data(state),0o600)
    proof.remaining()
    if previous is not None:one._continuous(previous,deny._clock())
    put(one.HEAD,raw,0o644)
    proof.readback(raw)
    h.check(proof.snapshot("open")== (pin,w) and one._authority(con,p)==b["desired_generation"] and
            one.block(con)==b and one._read(one.HEAD,0o644)==raw,"dual_publication_readback")
    clock=deny._clock();one._continuous(state,clock);one._valid_block(con,p,b,clock)
    if refresh is not None:_private_finish(con,p,proof,w,*refresh)
    elif private_active:_private_live(con,p,proof,w)
    elif proof.relay is not None:proof._table_empty(w)
    proof.remaining();put(one.CURRENT,h.data(state|{"phase":"ready"}),0o600)
    return {"state":"dual_active_admission","generation":gen,"epoch":b["epoch"],"expires_at":now+TTL,
            "active_services":len(plan["bindings"]),"private_active":private_active,"user_business_verified":False}


def _note(a,stage,**fields):
    put(a.root/"transition.json",h.data({"version":1,"profile":dual.PROFILE,"stage":stage,
        "active":stage=="dual_active_admission",**fields}),0o600)


def _known(a,p):
    try:
        key,var=a.current("edge")
        j=one._journal(a)
        h.check(var=="target" and j["profile"]==dual.PROFILE and j["target"]==key)
        return a.get(key,p)
    except (OSError,ValueError,KeyError,TypeError):return None


def _negative_edge(proof):
    # Actual exact edge identity alone suffices for a NEGATIVE command
    # against its exact manifest worker even if another app is stopped.
    h.check(proof.dk(["info","--format","{{.ID}}"])==proof.p["daemon_id"],"daemon_changed")
    r=proof.roles["haproxy"];f=proof.dk(["inspect","--type","container","--format",_ROLE_FMT,r["cid"]]).split("|")
    h.check(len(f)==7 and f[:5]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true"],"dual_edge_changed")
    proof.pids={"haproxy":process(int(f[6]))}


def _close(con,p,a,uid,m=None,*,stop_private=False,uncertain=False,known_intent=False,expected_private=None):
    # Independent deny first. Never derive authority from the old head.
    error=None
    try:deny.withdraw_for_policy(con,p)
    except BaseException as exc:error=exc
    if m is None:m=_known(a,p)
    if m is None:
        if stop_private:private.invalidate(con,disabled=True)
        if error is not None:raise error
        return {"state":"dual_withdrawn","physical_gate":"unknown","private_revoked":False}
    proof=DualAdmissionProof(p,a,m,uid,20 if expected_private is not None else 10)
    try:
        j=one._journal(a);structural=True
        # Revoke the actually known edge first, even when an application
        # has stopped. A failed whole-topology read cannot delay this deny.
        _negative_edge(proof);edge=proof.pids["haproxy"]
        try:w,_=proof.worker("closed")
        except ValueError:
            w,_=proof.worker("open");proof.switch(w,"open","closed")
        proof.closed();h.check(proof.worker("closed")[0]==w,"dual_worker_changed")
        if stop_private and proof.relay is not None:
            if expected_private is not None:
                # The typed desired commit may already be the next revision.
                # Observe the still exact old actual table before clearing;
                # a missed continuity window cannot become an automatic
                # fresh authorization. This input is used only for DENIAL.
                q,state=expected_private
                try:
                    pin,observed=proof.snapshot("closed")
                    h.check(observed==w and private.scope(con)==q and private._cursor(q)==state and
                            q["policy_sha256"]==h.digest(p) and q["runtime_key"]==m["key"] and
                            q["manifest_sha256"]==h.digest(m) and q["runtime_pin"]==pin,
                            "dual_private_scope_changed")
                    private._live(proof,w,state)
                except BaseException:
                    private.invalidate(con,proof,disabled=True)
                    raise
            h.check(private.invalidate(con,proof,disabled=True),"dual_private_clear_unproved")
        try:proof.role_snapshot()
        except (OSError,ValueError,RuntimeError):
            structural=False;_negative_edge(proof)
        h.check(proof.pids["haproxy"]==edge and proof.worker("closed")[0]==w,"dual_worker_changed")
        bad=(uncertain or not structural or error is not None or
             (j["stage"] not in ("dual_closed_installed","dual_active_admission") and not known_intent))
        if bad:_note(a,"dual_uncertain",target=m["key"],failed_phase="dual_close")
        else:_note(a,"dual_closed_installed",target=m["key"],worker=w,idp_pid=proof.pids["authelia"][0])
    except BaseException:
        try:
            if stop_private:private.invalidate(con,disabled=True)
        finally:_note(a,"dual_uncertain",target=m["key"],failed_phase="dual_close")
        raise
    if error is not None:raise error
    return {"state":"dual_withdrawn","physical_gate":"closed","private_revoked":bool(stop_private and proof.relay is not None)}


def _target(con,p,a,generation,plan_sha,key):
    plan=one._plan(con,p);m=a.get(h.match(key,h.HASH),p);j=one._journal(a)
    h.check(j["profile"]==dual.PROFILE and j["stage"]=="dual_closed_installed" and j["target"]==key and
            generation==plan["generation"]==m["desired_generation"] and h.digest(plan)==h.match(plan_sha,h.HASH)==m["plan_sha256"] and
            one.block(con) is None,"dual_closed_target_required")
    return plan,m,j


def _prepare_closed(con,p,plan,m,j,proof,*,enable_private):
    _proof(p,proof)
    proof.initial_shape()
    pin,w=proof.snapshot("closed")
    h.check(j["worker"]==w and j["idp_pid"]==proof.pids["authelia"][0],"dual_installed_worker_changed")
    raw=one._read(one.HEAD,0o644);h.check(not h.decode(raw)["services"],"dual_unexpected_public_head")
    previous=False
    if proof.relay is not None:
        existing=private.scope(con)
        if existing is not None and existing["phase"]=="ready":
            try:_private_live(con,p,proof,w);previous=True
            except (OSError,ValueError,TypeError,KeyError):
                h.check(private.invalidate(con,proof),"dual_private_clear_unproved")
        if not previous:
            # A physically positive table without a valid root cursor is
            # NEVER counted as business proof; explicitly clear first.
            if private.entry(proof,w) is not None:private._clear(proof,w)
            proof._table_empty(w)
    if previous:
        h.check(proof.observe(plan,raw,"closed",private_open=True,initial=True)==(pin,w),"dual_runtime_changed")
    else:
        facts=proof.closed_readback(plan,raw,deny_unexpected=True)
        h.check((facts["runtime_pin"],facts["worker"])==(pin,w),"dual_runtime_changed")
    want=proof.relay is not None and (enable_private or previous or _private_required(p,plan))
    if want and not previous:_private_open(con,p,plan,m,proof,w,raw,pin)
    if want:_private_live(con,p,proof,w)
    return proof,pin,w,want


def activate(con,p,a,generation,plan_sha,key,uid,*,enable_private=False):
    context(con,p,a,uid);one.private_dir()
    h.check(type(enable_private) is bool)
    plan,m,j=_target(con,p,a,generation,plan_sha,key)
    h.check(plan["bindings"],"dual_empty_public_activation")
    h.check(not enable_private or h.native_transport(p["candidates"][0]) is not None,"dual_private_not_supported")
    deny.withdraw_for_policy(con,p)
    proof=DualAdmissionProof(p,a,m,uid,120);intent=False;confirmed=False;phase="dual_closed_proof"
    try:
        proof,pin,w,want=_prepare_closed(con,p,plan,m,j,proof,enable_private=enable_private)
        _note(a,"dual_open_intent",target=key,worker=w,idp_pid=proof.pids["authelia"][0])
        phase="dual_open_gate";intent=True;proof.switch(w,"closed","open");confirmed=True
        phase="dual_anonymous";before=proof.public_counts(w,plan);proof.negative(plan,initial=True)
        h.check(proof.public_counts(w,plan)==before and proof.snapshot("open")== (pin,w),"dual_anonymous_backend_hit")
        proof.until=min(proof.until,time.monotonic()+18)
        phase="dual_reserve";b=one._reserve(con,p,plan,m,pin,deny._clock())
        phase="dual_publish";out=_publish(con,p,plan,b,proof,w,pin,b["start"],private_active=want)
        _note(a,"dual_active_admission",target=key,worker=w,idp_pid=proof.pids["authelia"][0])
        return out
    except BaseException as exc:
        try:
            try:private.invalidate(con,proof)
            finally:
                if intent and not confirmed:
                    try:deny.withdraw_for_policy(con,p)
                    finally:_note(a,"dual_uncertain",target=key,failed_phase="open_gate")
                    closure="gate_uncertain"
                else:
                    result=_close(con,p,a,uid,m,stop_private=not proof.private_mutation_uncertain,uncertain=True,known_intent=confirmed)
                    closure=result["physical_gate"]
        except BaseException:closure="closure_uncertain"
        raise DualReleaseFailure(phase,exc,closure) from None


def renew(con,p,a,uid):
    context(con,p,a,uid);one.private_dir()
    b=one.block(con)
    if b is None:
        if private.has_cursor():return private_renew(con,p,a,uid)
        raise ValueError("dual_no_active_grant")
    proof=None;m=None;phase="dual_lineage"
    try:
        one._valid_block(con,p,b,deny._clock())
        m=a.get(b["runtime_key"],p);j=one._journal(a)
        h.check(h.digest(m)==b["manifest_sha256"] and j["stage"]=="dual_active_admission" and j["target"]==m["key"],
                "dual_activation_uncertain")
        plan=one._plan(con,p,b);old,raw=_previous(b,p,plan)
        phase="dual_snapshot";proof=DualAdmissionProof(p,a,m,uid,18)
        pin,w=proof.snapshot("open");h.check(pin==b["runtime_pin"],"dual_runtime_changed")
        want=_private_expected(con,p,plan)
        if want:_private_live(con,p,proof,w)
        elif proof.relay is not None:proof._table_empty(w)
        phase="dual_native_proof";proof.counts(w,plan)
        proof.check_panel_open_private(plan,raw,want)
        proof._native_probes(w,plan,initial=False,parallel=True)
        # Unlike empty-head activation, legitimate concurrent authenticated
        # business traffic may advance counters during ordinary renewal.
        # Each actual anonymous response must still be a refusal, not a 503
        # for a staged route nor a native cookie/identity.
        proof.negative(plan,initial=False)
        one._continuous(old,deny._clock())
        gen=old["generation"]+1
        if gen>b["end"]:
            b=one._reserve(con,p,plan,m,pin,deny._clock(),prior=b)
            h.check(gen==b["start"])
        phase="dual_publish"
        return _publish(con,p,plan,b,proof,w,pin,gen,private_active=want,previous=old)
    except BaseException as exc:
        try:
            try:private.invalidate(con,proof)
            finally:result=_close(con,p,a,uid,m,stop_private=proof is None or not proof.private_mutation_uncertain,uncertain=True)
            closure=result["physical_gate"]
        except BaseException:closure="closure_uncertain"
        raise DualReleaseFailure(phase,exc,closure) from None


def private_enable(con,p,a,generation,plan_sha,key,uid):
    context(con,p,a,uid)
    h.check(h.native_transport(p["candidates"][0]) is not None,"dual_private_not_supported")
    plan,m,j=_target(con,p,a,generation,plan_sha,key)
    proof=DualAdmissionProof(p,a,m,uid,120)
    try:
        proof,pin,w,want=_prepare_closed(con,p,plan,m,j,proof,enable_private=True)
        h.check(want)
        _,state=_private_live(con,p,proof,w)
        return {"state":"dual_private_active","expires_at":state["expires_at"]}
    except BaseException as exc:
        # Do not claim positive result or retry an uncertain actual write.
        try:physical=private.invalidate(con,proof)
        except BaseException:physical=False
        raise DualReleaseFailure("dual_private_enable",exc,"closed" if physical else "gate_uncertain") from None


def private_renew(con,p,a,uid):
    context(con,p,a,uid)
    h.check(one.block(con) is None,"dual_public_active_use_shared_renew")
    private.directory_check()
    proof=None;phase="dual_private_lineage"
    try:
        q=private.scope(con);h.check(q is not None and q["phase"]=="ready","dual_private_scope_changed")
        plan=one._plan(con,p,q);m=a.get(q["runtime_key"],p);j=one._journal(a)
        h.check(j["stage"]=="dual_closed_installed" and j["target"]==m["key"],"dual_activation_uncertain")
        proof=DualAdmissionProof(p,a,m,uid,18);pin,w=proof.snapshot("closed")
        _private_live(con,p,proof,w)
        phase="dual_private_proof";raw=one._read(one.HEAD,0o644);h.check(not h.decode(raw)["services"],"dual_unexpected_public_head")
        h.check(proof.observe(plan,raw,"closed",private_open=True,initial=False)==(pin,w),"dual_runtime_changed")
        phase="dual_private_publish";q,body=_private_refresh(con,p,proof,w)
        h.check(proof.snapshot("closed")== (pin,w),"dual_runtime_changed")
        return _private_finish(con,p,proof,w,q,body)
    except BaseException as exc:
        try:physical=private.invalidate(con,proof)
        except BaseException:physical=False
        raise DualReleaseFailure(phase,exc,"closed" if physical else "gate_uncertain") from None


def withdraw(con,p,a,uid,*,stop_private=False):
    context(con,p,a,uid)
    return _close(con,p,a,uid,stop_private=stop_private)


def withdraw_for_transition(con,p,a,uid,prior):
    """Root internal deny-only path before an automatic structural mutation."""
    context(con,p,a,uid)
    h.obj(prior,"public private")
    expected=prior["public"]
    if expected is not None:
        b,state=expected
        # A proposal has committed the NEXT desired revision. This old
        # root lineage is useful only to deny, and must still be continuous
        # at the explicit maintenance boundary (no missed-lease reopening).
        h.check(one.block(con)==b and h.decode(one._read(one.CURRENT,0o600))==state and
                sha(one._read(one.HEAD,0o644))==state["head_sha256"],"dual_prior_public_changed")
        one._continuous(state,deny._clock())
    else:h.check(one.block(con) is None,"dual_prior_public_changed")
    expected_private=prior["private"]
    h.check(h.native_transport(p["candidates"][0]) is not None if expected_private is not None else True,
            "dual_private_scope_changed")
    return _close(con,p,a,uid,stop_private=True,expected_private=expected_private)
