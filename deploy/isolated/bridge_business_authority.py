"""Independent business evidence and actual production CLI, disposable CI only.

This wrapper never fabricates grants, writes an active head or sends a gate
mutation. The exact installed root CLI is solely responsible for release,
renewal and closure. Browser evidence is additional, not a release input.
"""
from __future__ import annotations

import hashlib
import csv
import json
import os
from pathlib import Path
import re
import socket
import ssl
from urllib.parse import urlsplit
import stat
import struct
import subprocess
import sys
import time

from app import enrollment_host as h
from app import enrollment_runtime as rt
from app import enrollment_transition as transition
from app.enrollment_preflight import FMT
from app.enrollment_files import file_bytes
import bridge_business_setup as setup
import bridge_business_browser as browser
import bridge_business_tls_witness as witness

WEBMUSIC_IMAGE="ghcr.io/strange-dragon/webmusic@"+browser._IMAGE
PANEL_HEAD="/run/nas-panel-active"
WITNESS_DB="/observer/observations.sqlite"


def sha(value):
    return hashlib.sha256(value).hexdigest()


def cli_rejection(raw):
    # Only the actual CLI's fixed redacted schema. Never relay stderr or an
    # exception string. Its allowlist comes from the trusted tested release.
    from app.enrollment_release import _REASONS
    # The installed CLI raises these fixed SystemExit strings before its
    # parser or operation try/except. Do not misclassify them as proof failure,
    # and do not print arbitrary Python startup or argparse stderr.
    early={b"untrusted release\n":"startup_untrusted_release",
           b"run with a root-owned Python interpreter: python -IB /opt/nas-panel/server/enrollment_admin.py\n":
               "startup_root_interpreter_required"}
    if raw in early:
        return early[raw]
    match=re.fullmatch(rb"Enrollment operation refused \(([A-Za-z_]+(?:/[A-Za-z_]+){0,2})\)\. Check operator policy, directory ownership, capacity and container pins\.\n?",raw)
    if not match:
        return "unclassified"
    code=match[1].decode("ascii")
    classes={"ValueError","OSError","RuntimeError","TimeoutError","TimeoutExpired","KeyError","TypeError","AssertionError"}
    if code in classes:
        return code
    parts=code.split("/")
    if len(parts)==3 and parts[0] in {"initial_shape","idp_policy","native_tls","closed_snapshot","panel_binding",
            "open_gate","anonymous_live","reserve","publish","lineage","snapshot","private_lineage","private_enable","private_proof","private_publish"} and parts[1] in _REASONS|classes|{"private_expired"} and parts[2] in {
                "closed","gate_uncertain","closure_uncertain"}:
        return code
    return "unclassified"


def started(pid):
    # Host kernel process incarnation rather than namespace PID alone.
    value=Path(f"/proc/{pid}/stat").read_text()
    return [pid,int(value.rsplit(")",1)[1].split()[19])]


def worker_start(master_pid, local_pid):
    children=Path(f"/proc/{master_pid}/task/{master_pid}/children").read_text().split()
    matches=[]
    for child in children:
        lines=Path(f"/proc/{child}/status").read_text().splitlines()
        pids=next((line.split()[1:] for line in lines if line.startswith("NSpid:")),[])
        if pids and int(pids[-1])==local_pid:
            matches.append(started(int(child)))
    h.check(len(matches)==1,"worker_pid_incarnation")
    return matches[0]


class ProductionFixtureAuthority:
    def __init__(self, engine: transition.DockerEdge, manifest: dict, plan: dict,
                 active_dir: Path, native_role: dict, observer: Path, source: Path, *, observed_active_epoch=None):
        h.check(os.geteuid()==0 and os.getenv("RUNNER_ENVIRONMENT")=="github-hosted" and
                os.getenv("GITHUB_ACTIONS")=="true" and os.getenv("CI")=="true" and
                os.getenv("GITHUB_REF")=="refs/heads/main" and
                os.getenv("GITHUB_REPOSITORY")=="strange-dragon/nas-panel" and
                os.getenv("GITHUB_EVENT_NAME")=="push","disposable_root_only")
        h.check(type(engine) is transition.DockerEdge,"actual_host_driver_required")
        self.e,self.m,self.plan = engine,manifest,plan
        self.p,self.a,self.dk=engine.p,engine.a,engine.run
        h.validate(self.p)
        expected=self.p["candidates"][0]
        self.sid,self.record=expected["service_id"],plan["bindings"][expected["service_id"]]
        self.marker=manifest["target_marker"]
        self.panel=self.p["roles"]["panel"]["cid"]
        self.relay=expected.get("native_transport") is not None
        self.witness=None if self.relay else expected["role"]["cid"]
        self.native=native_role
        self.active_dir=Path(active_dir)
        self.observer=None if self.relay else Path(observer)
        self.source=Path(source)
        root=self.source.parent
        h.check(re.fullmatch(r"nasp-biz-[a-z0-9-]+",root.name) and root.parent==Path("/run") and
                self.active_dir==setup.ACTIVE and self.source==root/"source" and
                ((observer is None and native_role==expected["role"]) if self.relay else
                 self.observer==root/"observer/observations.sqlite"),"fixture_paths_only")
        h.check(root==root.resolve() and root.stat().st_uid==0 and not(root.stat().st_mode&0o077),
                "private_fixture_root")
        h.check(self.a.root==setup.STATE/"runtime" and self.a.root.resolve()==self.a.root,"fixture_artifact_root")
        project=self.p["roles"]["haproxy"]["compose_project"]
        roles=[*self.p["roles"].values(),expected["role"]]
        services={"haproxy","authelia","panel","webmusic"}
        if not self.relay:
            roles.append(native_role)
            services.add("witness")
        h.check(re.fullmatch(r"naspbiz[a-f0-9]+",project) and
                all(r["compose_project"]==project for r in roles) and
                len({r["cid"] for r in roles})==len(services) and
                {r["compose_service"] for r in roles}==services,"fixture_project")
        h.check(browser.PANEL==self.p["panel_origin"] and browser.AUTH==self.p["issuer_origin"] and
                browser.APP==expected["public_url"],"fixture_origins")
        h.check(manifest["plan_sha256"]==h.digest(plan) and manifest["desired_generation"]==plan["generation"] and
                set(plan["bindings"])=={self.sid},"selected_plan")
        self.last_epoch=0
        self.activations=0
        self._counter_worker=None
        self._check_mounts()
        pin,gate=self._runtime()
        self.pin=pin
        first=self.observe()
        if observed_active_epoch is None:
            h.check(not gate and first.grant_epoch is None and not first.gate_open,"fixture_must_start_closed")
        else:
            # Auto reconciliation has already called the real production
            # issuer. This only observes that exact committed grant; it is
            # never a way to issue or change it.
            h.check(gate and first.gate_open and type(observed_active_epoch) is int
                    and first.grant_epoch==observed_active_epoch and first.binding_sha256==self.record["binding_sha256"]
                    and first.expires_at>time.time(),"production_publication_readback")
            self.last_epoch=observed_active_epoch

    def _mounts(self,cid):
        rows=[x.split("|") for x in self.dk(["inspect","--type","container","--format",transition.MOUNTS,cid]).splitlines() if x]
        h.check(all(len(r)==4 for r in rows),"fixture_mount_shape")
        return rows

    def _check_mounts(self):
        d=self.active_dir
        st=d.lstat()
        h.check(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not(st.st_mode&0o022) and d.resolve()==d,
                "fixture_active_dir")
        panel_rows=self._mounts(self.panel)
        h.check([r for r in panel_rows if r[2]==PANEL_HEAD]==[["bind",str(d),PANEL_HEAD,"false"]],"fixture_lease_bind")
        for _,_,dst,rw in panel_rows:
            h.check(dst==PANEL_HEAD or not(dst.startswith(PANEL_HEAD+"/") or PANEL_HEAD.startswith(dst.rstrip("/")+"/")),
                    "overlapping_lease_mount")
            h.check("docker.sock" not in dst and dst!="/run/nas-proxy-control","fixture_panel_no_root_controls")
        if self.relay:
            target="/etc/nas-enrollment/relay.pem"
            edge_rows=self._mounts(self.e.hp)
            h.check([r for r in edge_rows if r[2]==target]==[["bind",str(self.source.parent/"tls/relay.pem"),target,"false"]]
                    and all(r[2] not in (target,"/observer","/fixture/witness.py") for r in self._mounts(self.native["cid"])),
                    "actual_relay_mount")
        else:
            ws=self._mounts(self.witness)
            h.check([r for r in ws if r[2]=="/observer"]==[["bind",str(self.observer.parent),"/observer","true"]],
                    "actual_witness_mount")
        # Not merely a tmpfs parent. This is a distinct host mount source.
        target=str(d).encode()
        with open("/proc/self/mountinfo","rb") as info:
            rows=[line for line in info if line.split(b" - ",1)[0].split()[4]==target]
        h.check(len(rows)==1 and rows[0].split(b" - ",1)[1].split()[0]==b"tmpfs","fixture_tmpfs_required")

    def _command(self,command):
        h.check(command=="show proc" or re.fullmatch(
            r"@![1-9][0-9]* show (?:info|stat|map "+re.escape(rt.MAP)+")",command),"fixture_master_command")
        pid=self.e.identity("haproxy")
        sock=self.a.root/"control/master.sock"
        t=sock.lstat()
        h.check(stat.S_ISSOCK(t.st_mode) and stat.S_IMODE(t.st_mode)==0o600 and t.st_uid==0,"fixture_master_socket")
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
            conn.settimeout(15);conn.connect(str(sock))
            h.check(struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))==(pid,0,0),
                    "fixture_master_peer")
            conn.sendall((command+"\n").encode());conn.shutdown(socket.SHUT_WR)
            with conn.makefile("rb") as f: raw=f.read(65537)
        h.check(len(raw)<=65536,"fixture_master_reply")
        return raw.decode("ascii")

    def _worker(self):
        rows=[s.split() for s in self._command("show proc").splitlines() if s.strip() and not s.startswith("#")]
        h.check(len(rows)==2 and rows[0][:2]==["1","master"] and rows[1][1]=="worker","fixture_single_worker")
        worker=int(rows[1][0]);info=self._command(f"@!{worker} show info").splitlines()
        h.check(f"Pid: {worker}" in info and "Stopping: 0" in info and "description: "+self.marker in info,"fixture_worker_generation")
        value=self._command(f"@!{worker} show map "+rt.MAP).strip()
        match=re.fullmatch(r"0x[0-9a-fA-F]+ release (open|closed)",value)
        h.check(match is not None,"fixture_map_shape")
        return worker,match[1]=="open"

    def _native(self):
        if self.relay:
            from bridge_business_private_relay import observe_native
            return observe_native(self)
        r=self.native
        h.check(self.dk(["image","inspect","--format","{{.Id}}",WEBMUSIC_IMAGE])==r["image_id"],"actual_webmusic_digest")
        fmt='{{.Id}}|{{.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Running}}|{{.State.Pid}}|{{.HostConfig.NetworkMode}}|{{.Config.User}}|{{.Path}}'
        fields=self.dk(["inspect","--type","container","--format",fmt,r["cid"]]).split("|")
        h.check(len(fields)==9 and fields[:5]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true"]
                and fields[6:]==["container:"+self.witness,"1000:1000","/app/ypm_server"],"actual_webmusic_container")
        pid=int(fields[5])
        witness_pid=int(self.dk(["inspect","--type","container","--format","{{.State.Pid}}",self.witness]))
        h.check(pid>1 and witness_pid>1 and pid!=witness_pid and
                os.path.samestat(os.stat(f"/proc/{pid}/ns/net"),os.stat(f"/proc/{witness_pid}/ns/net")) and
                r["ip"]==self.p["candidates"][0]["role"]["ip"],"native_shared_namespace")
        # The actual non-root AOT CID is an independent process, not a
        # fabricated witness API. Only the TLS terminator has a bridge endpoint.
        u=next(line for line in Path(f"/proc/{pid}/status").read_text().splitlines() if line.startswith("Uid:"))
        h.check(u.split()[1:]==["1000"]*4,"native_shared_namespace")
        net=self.dk(["network","inspect","--format",'{{range $id,$v := .Containers}}{{$id}};{{end}}',self.p["network_id"]])
        h.check(set(net.rstrip(";").split(";"))=={x["cid"] for x in self.p["roles"].values()}|{self.witness},
                "native_shared_namespace")
        target=self.dk(["exec",self.witness,"python","-c","import os;print(os.environ['NASP_FIXTURE_NATIVE_IP'])"])
        h.check(target==r["ip"],"actual_witness_target")
        # Witness runs exactly the reviewed Python transport, not a fabricated
        # native endpoint. The fixture owner mounts this exact source read-only.
        path=Path(witness.__file__)
        source=[m for m in self._mounts(self.witness) if m[2]=="/fixture/witness.py"]
        h.check(len(source)==1 and source[0][0]=="bind" and source[0][3]=="false","fixture_witness_source_mount")
        self.e.native_hash(self.witness,"/fixture/witness.py",sha(path.read_bytes()))
        proc=self.dk(["inspect","--type","container","--format",transition.PROC,self.witness]).split("|")
        h.check(len(proc)==3 and Path(json.loads(proc[0])).name in ("python","python3","python3.12") and
                json.loads(proc[1])==["/fixture/witness.py","--disposable-peer"],"fixture_witness_process")
        candidate=self.p["candidates"][0]
        endpoint=urlsplit(candidate["base_url"])
        dns_name=candidate["upstream_tls_name"]
        h.check(dns_name=="witness.r09.test","actual_witness_tls_leaf")
        ctx=ssl.create_default_context(cafile=str(self.a.root/"edge/inputs/upstream-ca.pem"))
        # Both independent TLS clients must reach the exact same leaf on the
        # pinned numeric IP. HTTPX verifies iPAddress SAN; HAProxy 3.2 uses
        # dNSName SAN for its strict SNI/verifyhost callback. No DNS dial,
        # wildcard, CN-only or CA-only fallback is permitted for this fixture.
        for kind,name in (("IP Address",endpoint.hostname),("DNS",dns_name)):
            with socket.create_connection((endpoint.hostname,endpoint.port or 443),timeout=3) as sock:
                with ctx.wrap_socket(sock,server_hostname=name) as tls:
                    h.check((kind,name) in tls.getpeercert().get("subjectAltName",()) and
                            sha(tls.getpeercert(binary_form=True))==self.record["upstream_leaf_sha256"],
                            "actual_witness_tls_leaf")
        return started(pid)

    def _runtime(self):
        master,idp=self.e.shape()
        h.check(self.a.current("edge")== (self.m["key"],"target") and
                self.a.current("idp")== (self.m["key"],"idp") and
                self.a.get(self.m["key"],self.p)==self.m,"actual_generation_selection")
        self._check_mounts()
        self.e.native_hash(self.e.hp,rt.CFG,self.m["hashes"]["target.cfg"])
        self.e.native_hash(self.e.idp,rt.IDP_CFG,self.m["hashes"]["configuration.json"])
        for name,digest in self.m["inputs"].items():self.e.native_hash(self.e.hp,rt.LUA+"/"+name,digest)
        worker,gate=self._worker()
        panel=int(self.dk(["inspect","--type","container","--format","{{.State.Pid}}",self.panel]))
        identity=next(line for line in Path(f"/proc/{panel}/status").read_text().splitlines() if line.startswith("Uid:"))
        h.check(all(int(uid)>0 for uid in identity.split()[1:]),"actual_panel_nonroot")
        native=self._native()
        extra=[] if self.relay else [started(int(self.dk(["inspect","--type","container","--format","{{.State.Pid}}",self.witness])))]
        # Actual registry data: exact identity, config revision and digest
        # must agree with host-reviewed plan, never trust staged self-report.
        code=("import sys,json;from app.integrations import store,bridge_lease;"
              "s=store.get_service(sys.argv[1]);"
              "print(json.dumps([s['sso_revision'],bridge_lease.binding_digest(s,None)]))")
        got=json.loads(self.dk(["exec",self.panel,"python","-c",code,self.sid]))
        h.check(got==[self.record["config_revision"],self.record["binding_sha256"]],"actual_panel_binding")
        # Closed worker is verified by real enrolled leaf/SNI and HTTP 503
        # before issuing any temporary test grant; keep open runtime checks
        # separate from production closed-only driver.
        if not gate:self.e.tls_closed(self.marker)
        h.check(self._worker()==(worker,gate) and self.e.identity("authelia")==idp,"fixture_runtime_changed")
        return h.digest([self.m,started(master),worker_start(master,worker),started(idp),
                         started(panel),*extra,native]),gate

    def observe(self):
        pin,gate=self._runtime()
        h.check(pin==self.pin,"fixture_runtime_pin_changed")
        raw=file_bytes(self.active_dir/"active.json",0,0o644,32768)
        data=h.decode(raw)
        h.check(type(data) is dict and data.get("schema")==2 and data.get("deployment")==self.p["deployment"]
                and isinstance(data.get("services"),dict) and set(data["services"])<={self.sid},"actual_production_head")
        # Read the exact root-published head through the real nonroot Panel.
        code=("import hashlib;from app.integrations.bridge_lease import _read_head;"
              "print(hashlib.sha256(_read_head()).hexdigest())")
        h.check(self.dk(["exec",self.panel,"python","-c",code])==sha(raw),"actual_panel_lease_read")
        record=data["services"].get(self.sid)
        if record:
            h.check(record["edge_groups"]==self.record["edge_groups"],"actual_approved_edge_groups")
        return browser.Observation(pin,self.marker,data["generation"],record["grant_epoch"] if record else None,
                                    record["binding_sha256"] if record else None,data["expires_at"],gate)

    def _invoke(self,*args,rejected=None):
        # Actual trusted production CLI, fixed paths, actual Host.db flock,
        # no replacement publisher/proof, no shell/argv supplied by browser.
        argv=[sys.executable,"-IB",str(self.source/"server/enrollment_admin.py"),
              "--panel-uid",str(setup.PANEL_UID),*map(str,args)]
        env=setup.CLEAN|{"SSL_CERT_FILE":os.environ["SSL_CERT_FILE"]}
        result=subprocess.run(argv,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,timeout=110 if args[0]=="runtime-activate" else 35)
        classification=None
        if result.returncode!=0:
            classification=cli_rejection(result.stderr)
            print("Production CLI "+args[0]+" result: "+classification,flush=True)
        if rejected is not None:
            h.check(result.returncode==1 and classification==rejected,
                    "production_negative_accepted")
            return None
        h.check(result.returncode==0 and len(result.stdout)<=8192,
                {"runtime-activate":"production_activate_refused","runtime-renew":"production_renew_refused",
                 "runtime-withdraw":"production_withdraw_refused"}[args[0]])
        return h.decode(result.stdout)

    def _closed(self, *, restore=False):
        pin,gate=self._runtime()
        h.check(pin==self.pin and not gate,"production_gate_not_closed")
        if restore:
            # A negative command may purge the projection. Recreate a real
            # empty head only via the production withdrawal operation.
            return self.close_fixture()
        obs=self.observe()
        h.check(obs.grant_epoch is None and not obs.gate_open,"production_gate_not_closed")
        return obs

    def preflight_negative(self):
        self._closed()
        self._invoke("runtime-activate",self.plan["generation"]+1,self.m["plan_sha256"],self.m["key"],
                     "--enable",rejected="ValueError")
        self._closed()
        if self.relay:
            # Private-only renewal is separately authorized in this mode, so
            # the direct fixture's no-public-block assumption is not valid.
            print("PASS production CLI stale activation denied; actual public gate closed.",flush=True)
            return
        self._invoke("runtime-renew",rejected="lineage/no_active_reservation/gate_uncertain")
        self._closed(restore=True)
        print("PASS production CLI negative tests: stale activation and renewal without grant denied; actual gate closed.",flush=True)

    def open_fixture(self):
        self._closed()
        h.check(self.activations<2,"fixture_open_once")
        out=self._invoke("runtime-activate",self.plan["generation"],self.m["plan_sha256"],self.m["key"],"--enable")
        obs=self.observe()
        h.check(out.get("state")=="active_admission" and out.get("user_business_verified") is False
                and obs.gate_open and obs.grant_epoch==out["epoch"]>self.last_epoch
                and obs.lease_generation==out["generation"] and obs.expires_at==out["expires_at"]
                and obs.binding_sha256==self.record["binding_sha256"],"production_publication_readback")
        self.last_epoch=obs.grant_epoch
        self.activations+=1
        print("PASS actual production activation, admission only; no user business success inferred.",flush=True)

    def renew_fixture(self):
        before=self.observe()
        h.check(before.gate_open and before.grant_epoch==self.last_epoch and time.time()<before.expires_at,"fixture_renew_continuity")
        out=self._invoke("runtime-renew")
        after=self.observe()
        h.check(out.get("state")=="active_admission" and out.get("user_business_verified") is False
                and after.gate_open and after.grant_epoch==before.grant_epoch==out["epoch"]
                and after.lease_generation==out["generation"]>before.lease_generation
                and after.expires_at==out["expires_at"],"production_publication_readback")
        print("PASS actual production lease renewed, same grant epoch.",flush=True)

    def withdraw_fixture(self):
        self.close_fixture()
        if self.relay:
            # Public withdraw must preserve the independently admitted data
            # path. Observe the actual live table and renew it via the distinct
            # root CLI only, without reactivating any public lease.
            from bridge_business_private_gate import Readback,renew
            readback=Readback(self.e,self.m,"target")
            renew(self.source,readback)
            self._closed()
            from bridge_business_private_relay import verify_withdrawn
            verify_withdrawn(self,self.source.parent/"tls")
            print("PASS actual public withdrawal retained independent private admission and real private-only renewal.",flush=True)
            return
        self._invoke("runtime-renew",rejected="lineage/no_active_reservation/gate_uncertain")
        self._closed(restore=True)
        print("PASS actual production withdrawal and renewal-after-withdrawal refusal.",flush=True)

    def expire_fixture(self):
        before=self.observe()
        h.check(before.gate_open and before.grant_epoch==self.last_epoch and time.time()>=before.expires_at,
                "production_gate_not_closed")
        self._invoke("runtime-renew",rejected="lineage/lease_gap_or_clock/closed")
        # Do not repair an incorrectly open gate here: the real expired-lease
        # renewal command itself must fail closed, including physical closure.
        self._closed()
        print("PASS production renewal refused real expired grant and closed the actual gate.",flush=True)

    def close_fixture(self):
        out=self._invoke("runtime-withdraw")
        h.check(out=={"state":"withdrawn","physical_gate":"closed"},"production_gate_not_closed")
        return self._closed()

    def server_counter(self,backend):
        h.check(backend=="be_nasp_"+self.sid or (self.relay and backend==rt.RELAY_BACKEND),"fixture_backend_counter")
        master=self.e.identity("haproxy")
        worker,gate=self._worker()
        pin=worker_start(master,worker)
        h.check(self._counter_worker in (None,pin),"fixture_backend_counter")
        self._counter_worker=pin
        rows=list(csv.DictReader(self._command(f"@!{worker} show stat").strip().removeprefix("# ").splitlines()))
        target=[r for r in rows if r.get("pxname")==backend and r.get("svname")=="application"]
        h.check(len(target)==1 and re.fullmatch(r"[0-9]{1,20}",target[0].get("stot","")) and
                self._worker()==(worker,gate) and self.e.identity("haproxy")==master and worker_start(master,worker)==pin,
                "fixture_backend_counter")
        return int(target[0]["stot"])

    def as_harness(self):
        return browser.Harness(self.observe,self.open_fixture,self.renew_fixture,self.withdraw_fixture,
                               self.close_fixture,None if self.relay else lambda marker:witness.hits(self.observer,marker),
                               self.expire_fixture,
                               (lambda:self.server_counter("be_nasp_"+self.sid)) if self.relay else None)
