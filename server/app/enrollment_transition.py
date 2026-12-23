"""Cooperative root, dedicated managed deployment, closed-only installation.

Production caller holds Host.db's exclusive lock throughout. Never accepts a
Panel command, parameterized executable, arbitrary Compose file or live proof.
"""
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import stat
import struct
import time

from . import enrollment_host as h
from .enrollment_files import directory, file_bytes, put, syncdir
from .enrollment_preflight import docker, pinned, cert_sha, upstream_leaf, SOCKET
from . import enrollment_runtime as rt
from . import enrollment_relay_runtime as relay

ROLES=("edge","idp")
INPUTS=("auth-request.lua","http.lua","lpeg.so","upstream-ca.pem")
MAX_FILE=1048576
MAX_GENERATIONS=128
MOUNTS=r'{{range .Mounts}}{{.Type}}|{{.Source}}|{{.Destination}}|{{.RW}}{{"\n"}}{{end}}'
ROLE='{{.Id}}|{{.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Running}}|{{.State.Pid}}'
PROC='{{json .Path}}|{{json .Args}}|{{json .Config.User}}'
IDP_STATUS='{{.State.Status}}|{{.State.Running}}|{{.State.Restarting}}|{{.State.OOMKilled}}|{{.State.ExitCode}}|{{json .State.Error}}|{{.State.StartedAt}}|{{.State.FinishedAt}}'


class PolicyMismatch(RuntimeError):
    """A completed native read reported a recognized, unexpected policy."""

CONTROL="/run/nas-proxy-control"
ARGS_EDGE=["-W","-db","-S",rt.MASTER+",mode,600,level,admin","-f",rt.CFG]
ARGS_IDP=["--config",rt.IDP_CFG]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def ensure_dir(path,uid):
    try:path.mkdir(0o700)
    except FileExistsError:pass
    directory(path,uid,0o700)


def wait(fn,seconds=20):
    end=time.monotonic()+seconds
    while True:
        try:return fn()
        except (OSError,ValueError,RuntimeError):
            if time.monotonic()>=end:raise
            time.sleep(.2)


class Artifacts:
    """Root-private two-view directory tree with relative atomic selectors."""
    input_names=INPUTS
    def __init__(self,root,uid=0):
        self.root=Path(root);self.uid=uid
        ensure_dir(self.root,uid)
        for role in ROLES:
            ensure_dir(self.root/role,uid)
            ensure_dir(self.root/role/"generations",uid)
        ensure_dir(self.root/"edge/inputs",uid)
        ensure_dir(self.root/"control",uid)

    def read(self,path):
        return file_bytes(path,self.uid,0o600,MAX_FILE)

    def inputs(self):
        d=self.root/"edge/inputs"
        directory(d,self.uid,0o700)
        h.check(set(p.name for p in d.iterdir())==set(self.input_names),"lua_ca_inputs")
        return {n:sha(self.read(d/n)) for n in self.input_names}

    def _render(self,plan,p,base,inputs):
        return rt.render(plan,p,base,runtime_inputs=inputs)

    def build(self,plan,p,base):
        inputs=self.inputs()
        r=self._render(plan,p,base,inputs)
        key=h.digest([r["source_sha256"],inputs])
        h.check((self.root/("manifest-"+key+".json")).exists() or len(list(self.root.glob("manifest-*.json")))<MAX_GENERATIONS,"generation_capacity")
        state={"version":1,"key":key,"authority_sha256":h.digest(p),"desired_generation":plan["generation"],
               "plan_sha256":h.digest(plan),"hold_marker":r["hold_marker"],"target_marker":r["target_marker"],
               "inputs":inputs,"hashes":{"hold.cfg":sha(r["hold.cfg"]),"target.cfg":sha(r["target.cfg"]),
                         "configuration.json":sha(r["configuration.json"]),"closed.map":sha(r["closed.map"])}}
        # Role dirs are private and generation keys are content-addressed. Existing
        # generation bytes are compared rather than rewritten.
        for role in ROLES:
            variants=("hold","target") if role=="edge" else ("idp",)
            for variant in variants:
                d=self.path(role,key,variant)
                ensure_dir(d,self.uid)
                files=({"haproxy.cfg":r[variant+".cfg"],"closed.map":r["closed.map"]} if role=="edge"
                       else {"configuration.json":r["configuration.json"]})
                for name,raw in files.items():
                    f=d/name
                    if f.exists() or f.is_symlink():h.check(self.read(f)==raw,"immutable_generation_changed")
                    else:put(f,raw,0o600)
                syncdir(d.parent)
        meta=self.root/("manifest-"+key+".json")
        if meta.exists():h.check(self.read(meta)==h.data(state))
        else:put(meta,h.data(state),0o600)
        return state

    def path(self,role,key,var):
        h.check(role in ROLES and var in ("hold","target","idp"));h.match(key,h.HASH)
        return self.root/role/"generations"/(key+"-"+var)

    def get(self,key,p):
        h.match(key,h.HASH)
        m=h.decode(self.read(self.root/("manifest-"+key+".json")))
        h.check(m["key"]==key and m["authority_sha256"]==h.digest(p) and m["inputs"]==self.inputs(),"generation_changed")
        for role,var,name,trace in (("edge","hold","haproxy.cfg","hold.cfg"),("edge","target","haproxy.cfg","target.cfg"),
                                   ("edge","hold","closed.map","closed.map"),("edge","target","closed.map","closed.map"),
                                   ("idp","idp","configuration.json","configuration.json")):
            d=self.path(role,key,var);directory(d,self.uid,0o700)
            h.check(sha(self.read(d/name))==m["hashes"][trace],"generation_bytes_changed")
        return m

    def select(self,role,key,var):
        d=self.path(role,key,var);directory(d,self.uid,0o700)
        parent=self.root/role
        tmp=parent/(".next-"+secrets.token_hex(12))
        tmp.symlink_to("generations/"+d.name)
        os.replace(tmp,parent/"current");syncdir(parent)

    def current(self,role):
        p=self.root/role/"current";h.check(p.is_symlink(),"unsupported_mount")
        m=re.fullmatch(r"generations/("+h.HASH+r")-(hold|target|idp)",os.readlink(p))
        h.check(m is not None and (m[2] in ("hold","target") if role=="edge" else m[2]=="idp"),"selector_unknown")
        return m[1],m[2]


class DockerEdge:
    """Real native process driver; socket rechecked against exact local daemon."""
    def __init__(self,p,a,*,run=docker):
        self.p=p;self.a=a;self.run=run
        self.hp=p["roles"]["haproxy"]["cid"];self.idp=p["roles"]["authelia"]["cid"]

    def identity(self,role,running=True):
        r=self.p["roles"][role]
        s=self.run(["inspect","--type","container","--format",ROLE,r["cid"]]).split("|")
        h.check(len(s)==6 and s[:5]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true" if running else "false"],
                "role_identity_changed")
        n=int(s[5]);h.check(n>1 if running else n==0,"wrong_process")
        return n

    def _pinned(self):
        pinned(self.p,self.run,cert_sha)

    def shape(self):
        self._pinned()
        for role,cid,path in (("edge",self.hp,"haproxy"),("idp",self.idp,"authelia")):
            rows=[s.split("|") for s in self.run(["inspect","--type","container","--format",MOUNTS,cid]).splitlines() if s]
            h.check(all(len(r)==4 for r in rows),"mount_format")
            target=next((r for r in rows if r[2]==rt.ROOT),None)
            h.check(target==["bind",str(self.a.root/role),rt.ROOT,"false"],"exact_directory_bind_required")
            for _,src,dst,rw in rows:
                if dst!=rt.ROOT:
                    h.check(not(dst.startswith(rt.ROOT+"/") or rt.ROOT.startswith(dst.rstrip("/")+"/")),"overlapping_mount")
            proc=self.run(["inspect","--type","container","--format",PROC,cid]).split("|")
            h.check(len(proc)==3 and Path(json.loads(proc[0])).name==path and json.loads(proc[1])==(ARGS_EDGE if role=="edge" else ARGS_IDP)
                    and json.loads(proc[2]) in ("0","0:0"),"unsupported_managed_entrypoint")
            if role=="edge":
                h.check([r for r in rows if r[2]==CONTROL]==[["bind",str(self.a.root/"control"),CONTROL,"true"]],
                        "exact_private_master_bind")
        return self.identity("haproxy"),self.identity("authelia")

    def _master_allowed(self,command):
        return command in ("show proc","reload") or re.fullmatch(r"@![1-9][0-9]* show (?:info|stat|map "+re.escape(rt.MAP)+")",command)

    def master(self,command):
        h.check(self._master_allowed(command),"unsupported_master_operation")
        pid=self.identity("haproxy")
        sock=self.a.root/"control/master.sock";t=sock.lstat()
        h.check(stat.S_ISSOCK(t.st_mode) and stat.S_IMODE(t.st_mode)==0o600 and t.st_uid==0,"master_socket_unsafe")
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
            s.settimeout(15);s.connect(str(sock))
            h.check(struct.unpack("3i",s.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))==(pid,0,0),"master_peer_changed")
            s.sendall((command+"\n").encode());s.shutdown(socket.SHUT_WR)
            with s.makefile("rb") as f:raw=f.read(65537)
        h.check(len(raw)<=65536)
        return raw.decode("ascii")

    def native_hash(self,cid,path,want):
        out=self.run(["exec",cid,"sha256sum",path]).split()
        h.check(out==[want,path],"runtime_bytes_changed")

    def worker(self,marker):
        rows=[s.split() for s in self.master("show proc").splitlines() if s.strip() and not s.startswith("#")]
        h.check(len(rows)==2 and rows[0][:2]==["1","master"] and rows[1][1]=="worker","worker_not_drained")
        i=int(rows[1][0]);info=self.master(f"@!{i} show info").splitlines()
        h.check(f"Pid: {i}" in info and "Stopping: 0" in info and "description: "+marker in info,"worker_generation_changed")
        h.check(re.fullmatch(r"0x[0-9a-fA-F]+ release closed",self.master(f"@!{i} show map "+rt.MAP).strip()),"worker_not_closed")
        return i

    def _closed_routes(self):
        return [(h.origin(self.p["candidates"][0]["public_url"]),"/"),
                (h.origin(self.p["panel_origin"]),"/api/browser-bridge/start")]

    def tls_closed(self,marker):
        # Probe actual TLS listener with trusted host CA and exact enrolled leaf,
        # not a header asserted by the proxy itself or a browser-supplied URL.
        ctx=ssl.create_default_context()
        for host,path in self._closed_routes():
            with socket.create_connection((self.p["roles"]["haproxy"]["ip"],443),timeout=3) as s,ctx.wrap_socket(s,server_hostname=host) as t:
                h.check(sha(t.getpeercert(binary_form=True))==self.p["tls_cert_sha256"],"public_tls_changed")
                t.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
                buf=b""
                while b"\r\n\r\n" not in buf and len(buf)<8192:
                    part=t.recv(4096)
                    if not part:break
                    buf+=part
                lines=buf.split(b"\r\n\r\n",1)[0].lower().split(b"\r\n")
                h.check(re.fullmatch(b"http/1.[01] 503(?: .*)?",lines[0]) and ("x-nasp-generation: "+marker).encode() in lines,"tls_gate_unproved")
        return True

    def verify_upstream(self):
        c=self.p["candidates"][0];name=h.tls_name(c.get("upstream_tls_name"))
        if relay.transport(self.p) is not None:
            # This profile's HTTPS address is our existing private HAProxy
            # listener, not a claim that the original application speaks TLS.
            # Independently verify the original HTTP listener and live native
            # response from the actual app-facing namespace.
            hp,idp=self.shape()
            app=self.run(["inspect","--type","container","--format",ROLE,c["role"]["cid"]]).split("|")
            r=c["role"]
            h.check(len(app)==6 and app[:5]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true"],"role_identity_changed")
            roles={"haproxy":relay.process(hp),"authelia":relay.process(idp),
                   "panel":relay.process(self.identity("panel")),"app":relay.process(int(app[5]))}
            before=relay.kernel_pin(self.p,roles)
            end=time.monotonic()+20
            ca=self.a.root/"edge/inputs/upstream-ca.pem"
            relay.root_probe(self.p,ca,lambda:end-time.monotonic())
            relay.native_probe(self.p,roles,lambda:end-time.monotonic())
            h.check(relay.kernel_pin(self.p,roles)==before,"relay_kernel_changed")
            return
        # First verify through the host trust store (matching Panel's IP
        # authority), then with the exact pinned CA file used by HAProxy.
        h.check(upstream_leaf(c["base_url"],name)==c["upstream_leaf_sha256"],"upstream_tls_changed")
        ca=str(self.a.root/"edge/inputs/upstream-ca.pem")
        h.check(upstream_leaf(c["base_url"],name,cafile=ca)==c["upstream_leaf_sha256"],"proxy_upstream_tls_changed")

    def backend_ready(self,marker,service_id):
        # Read only the exact worker's actual native TLS health check. Socket
        # output is never logged or used as an external authorization proof.
        w=self.worker(marker)
        data=self.master(f"@!{w} show stat")
        rows=list(csv.DictReader(data.strip().removeprefix("# ").splitlines()))
        names=["be_nasp_"+service_id] if service_id is not None else [];mode="L6OK"
        if relay.transport(self.p) is not None:
            names.append(rt.RELAY_BACKEND);mode="L7OK"
        for name in names:
            target=[r for r in rows if r.get("pxname")==name and r.get("svname")=="application"]
            h.check(len(target)==1 and target[0].get("status")=="UP" and target[0].get("check_status")==mode,
                    "proxy_upstream_tls_unready" if mode=="L6OK" else "relay_backend_unready")
        h.check(self.worker(marker)==w,"worker_changed_after_backend_check")
        return w

    def native_validate_edge(self,key,var,m):
        for file,want in m["inputs"].items():self.native_hash(self.hp,rt.LUA+"/"+file,want)
        path=rt.ROOT+"/generations/"+key+"-"+var+"/haproxy.cfg"
        self.native_hash(self.hp,path,m["hashes"][var+".cfg"])
        self.run(["exec",self.hp,"haproxy","-c","-f",path],output=False)

    def native_validate_idp(self,key,m):
        path=rt.ROOT+"/generations/"+key+"-idp/configuration.json"
        self.native_hash(self.idp,path,m["hashes"]["configuration.json"])
        self.run(["exec",self.idp,"authelia","config","validate","--config",path],output=False)

    def run_health(self):
        self.run(["exec",self.idp,"/app/healthcheck.sh"],output=False)

    def prove_idp_policy(self,plan):
        """Evaluate the actual applied Authelia policy, not MFA/browser proof."""
        c=self.p["candidates"][0]
        entry=plan["bindings"].get(c["service_id"])
        gs=entry["edge_groups"] if entry else []
        deny="nasp-probe-"+secrets.token_hex(8)
        def check(url,g,want):
            out=self.run(["exec",self.idp,"authelia","access-control","check-policy","--config",rt.IDP_CFG,
                "--url",url,"--username","nasp-policy-probe","--groups",g])
            matches=[m[1] for line in out.splitlines() if (m:=re.fullmatch(
                r"The policy '(deny|bypass|one_factor|two_factor)' .*will be applied to this request.*",line.strip()))]
            h.check(len(matches)==1,"idp_policy_answer_uncertain")
            if matches[0]!=want:raise PolicyMismatch("idp_policy_mismatch")
        for group in gs:check(c["public_url"]+"/",group,"two_factor")
        check(c["public_url"]+"/",deny,"deny")
        if gs:check(self.p["panel_origin"]+"/api/browser-bridge/start",gs[0],"two_factor")
        check(self.p["panel_origin"]+"/api/auth/callback",deny,"deny")

    def observe_edge(self,m,var):
        self.native_hash(self.hp,rt.CFG,m["hashes"][var+".cfg"])
        w=self.worker(m[var+"_marker"]);self.tls_closed(m[var+"_marker"])
        h.check(self.worker(m[var+"_marker"])==w,"worker_changed_after_probe")
        return w

    def reload(self,m,var):
        self.native_validate_edge(m["key"],var,m);before=self.identity("haproxy")
        self.a.select("edge",m["key"],var)
        h.check(self.master("reload").splitlines()[:1]==["Success=1"],"reload_unconfirmed")
        w=wait(lambda:self.observe_edge(m,var))
        h.check(self.identity("haproxy")==before,"master_changed")
        return w

    def restore(self,m):
        # Never infer that a stopped/replaced container is safe to start after
        # a failed operation. Caller has independently re-proved both live
        # roles, exact installed hold and completed prior operations.
        self.shape();self.reload(m,"hold");self.restart_idp(m);self.observe_edge(m,"hold")

    def idp_status(self,running,*,started=None):
        self.identity("authelia",running)
        status=self.run(["inspect","--type","container","--format",IDP_STATUS,self.idp]).split("|")
        h.check(len(status)==8 and status[:6]==["running" if running else "exited",
                "true" if running else "false","false","false","0",'""'],"idp_not_cleanly_running_or_stopped")
        stamp,end=status[6:]
        # Docker emits RFC3339Nano timestamps; validate shape and reject unset.
        rx=r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]{1,9})?Z"
        h.check(re.fullmatch(rx,stamp) and not stamp.startswith("0001-"),"idp_started_at_unknown")
        if started is not None:h.check(stamp==started,"idp_generation_changed")
        if not running:
            def ticks(t):
                sec,_,frac=t.removesuffix("Z").partition(".")
                return (sec,frac.ljust(9,"0"))
            h.check(re.fullmatch(rx,end) and not end.startswith("0001-") and ticks(end)>ticks(stamp),
                    "idp_graceful_exit_unproven")
        return stamp

    def restart_idp(self,m):
        before=self.identity("authelia");started=self.idp_status(True)
        self.native_validate_idp(m["key"],m);self.a.select("idp",m["key"],"idp")
        h.check(self.run(["info","--format","{{.ID}}"])==self.p["daemon_id"],"daemon_changed")
        h.check(self.identity("authelia")==before and self.idp_status(True)==started,"idp_changed_before_stop")
        # Important: -1 disables the daemon's automatic SIGKILL fallback.
        # The CLI transport is bounded; timeout means the daemon operation
        # may still be in flight. Do not inspect-to-guess, start or retry here.
        self.run(["stop","--signal","SIGTERM","--timeout=-1",self.idp],output=False)
        self.idp_status(False,started=started)
        h.check(self.run(["info","--format","{{.ID}}"])==self.p["daemon_id"],"daemon_changed")
        self.idp_status(False,started=started)
        self.run(["start",self.idp],output=False)
        def observe():
            self.shape();now=self.identity("authelia")
            h.check(now!=before and self.idp_status(True)!=started,"same_process_after_restart")
            self.native_hash(self.idp,rt.IDP_CFG,m["hashes"]["configuration.json"])
            self.run_health()
            return now
        return wait(observe,30)


def apply_closed(con,p,a,desired,engine,withdraw):
    """Exact desired generation; actual reload and same-CID IdP restart.

    Durable interrupted transitions block subsequent mutation. Root may inspect
    and recover manually; no retry of ambiguous stop/reload. No open operation.
    """
    h.check(len(p["candidates"])==1 and p["candidates"][0]["adapter_id"]=="webmusic","single_webmusic_profile")
    h.tls_name(p["candidates"][0].get("upstream_tls_name"))
    h.check(desired["authority_sha256"]==h.digest(p))
    plan=h.render(con,p)
    h.check(desired["desired_generation"]==plan["generation"] and desired["plan_sha256"]==h.digest(plan),"desired_cas_changed")
    desired=a.get(desired["key"],p)
    h.check(desired["desired_generation"]==plan["generation"] and desired["plan_sha256"]==h.digest(plan),"desired_cas_changed")
    journal=a.root/"transition.json"
    if journal.exists():
        old=h.decode(a.read(journal))
        h.check(old["stage"]=="closed_installed","unreconciled_transition")
    prev,var=a.current("edge");iprev,_=a.current("idp");h.check(prev==iprev,"unmatched_prior_selectors")
    previous=a.get(prev,p)
    engine.shape();engine.observe_edge(previous,var);engine.native_hash(engine.idp,rt.IDP_CFG,previous["hashes"]["configuration.json"])
    # Treat the currently running IdP as a prior proven baseline. A stale
    # generated file alone cannot be assumed healthy.
    engine.run_health()
    if plan["bindings"]:engine.verify_upstream()
    engine.native_validate_edge(desired["key"],"hold",desired)
    engine.native_validate_edge(desired["key"],"target",desired)
    engine.native_validate_idp(desired["key"],desired)
    def log(stage,**facts):
        entry={"version":1,"from":prev,"target":desired["key"],"stage":stage,**facts}
        put(journal,h.data(entry),0o600)
    # No active grant is allowed to survive a route or IdP policy transition.
    withdraw(con,p)
    phase="close_intent"
    log(phase)
    try:
        hw=engine.reload(desired,"hold");phase="hold_proved";log(phase,worker=hw)
        phase="idp_restart_intent";log(phase)
        ip=engine.restart_idp(desired);phase="idp_ready";log(phase,pid=ip)
        phase="idp_policy_check"
        engine.prove_idp_policy(plan)
        phase="target_reload_intent";log(phase);w=engine.reload(desired,"target")
        engine.shape();h.check(engine.identity("authelia")==ip,"idp_changed")
        h.check(engine.observe_edge(desired,"target")==w,"worker_changed")
        if plan["bindings"] or relay.transport(p) is not None:
            h.check(wait(lambda:engine.backend_ready(desired["target_marker"],next(iter(plan["bindings"]),None)),seconds=25)==w,
                    "worker_changed_after_backend_check")
        log("closed_installed",worker=w,idp_pid=ip,active=False)
        return h.decode(a.read(journal))
    except BaseException as exc:
        # A timeout or unknown reply to a mutation may mean it is still in
        # flight at the daemon/master. Never guess from a later observation
        # and send another stop/start/reload. Preserve the durable uncertainty.
        log("uncertain",failed_phase=phase)
        if phase=="idp_policy_check" and isinstance(exc,PolicyMismatch):
            # The only auto-recovery lane: both mutations completed and a
            # read-only native check returned a definite contrary semantic
            # result. Re-prove closure, selectors and liveness before recovery.
            try:
                h.check(a.current("edge")==(desired["key"],"hold") and
                        a.current("idp")==(desired["key"],"idp"),"selectors_changed")
                engine.shape();h.check(engine.identity("authelia")==ip,"idp_changed")
                h.check(engine.observe_edge(desired,"hold")==hw,"worker_changed")
                engine.native_hash(engine.idp,rt.IDP_CFG,desired["hashes"]["configuration.json"])
                engine.run_health()
                log("rollback_intent",failed_phase=phase)
                engine.restore(previous)
                log("uncertain",failed_phase=phase,restored_closed=True)
            except BaseException:
                # Persist uncertainty without repeating a partially completed recovery.
                log("uncertain",failed_phase="rollback_or_reproof")
        raise
