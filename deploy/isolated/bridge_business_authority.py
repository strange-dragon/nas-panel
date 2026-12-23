"""Root-owned temporary business gate, scoped to ONLY a disposable CI fixture.

This never interacts with the production active publisher, its paths or its
database. It is not an install command and never emits an activation receipt.
Only the already selected actual host renderer target is eligible.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import socket
import ssl
from urllib.parse import urlsplit
import stat
import struct
import time

from app import enrollment_host as h
from app import enrollment_runtime as rt
from app import enrollment_transition as transition
from app.enrollment_preflight import FMT
from app.enrollment_files import put
import bridge_business_browser as browser
import bridge_business_tls_witness as witness

WEBMUSIC_IMAGE="ghcr.io/strange-dragon/webmusic@"+browser._IMAGE
PANEL_HEAD="/run/nas-panel-active"
WITNESS_DB="/observer/observations.sqlite"


def sha(value):
    return hashlib.sha256(value).hexdigest()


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


class FixtureAuthority:
    def __init__(self, engine: transition.DockerEdge, manifest: dict, plan: dict,
                 active_dir: Path, native_role: dict, observer: Path):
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
        self.witness=expected["role"]["cid"]
        self.native=native_role
        self.active_dir=Path(active_dir)
        self.observer=Path(observer)
        root=self.active_dir.parent
        h.check(re.fullmatch(r"nasp-biz-[a-z0-9-]+",root.name) and root.parent==Path("/run") and
                self.active_dir.name=="active" and self.observer==root/"observer/observations.sqlite","fixture_paths_only")
        h.check(root==root.resolve() and root.stat().st_uid==0 and not(root.stat().st_mode&0o077),
                "private_fixture_root")
        h.check(self.a.root.is_relative_to(root) and self.a.root.resolve()==self.a.root,"fixture_artifact_root")
        project=self.p["roles"]["haproxy"]["compose_project"]
        roles=[*self.p["roles"].values(),expected["role"],native_role]
        h.check(re.fullmatch(r"naspbiz[a-f0-9]+",project) and
                all(r["compose_project"]==project for r in roles) and
                len({r["cid"] for r in roles})==5 and
                {r["compose_service"] for r in roles}=={"haproxy","authelia","panel","witness","webmusic"},
                "fixture_project")
        h.check(browser.PANEL==self.p["panel_origin"] and browser.AUTH==self.p["issuer_origin"] and
                browser.APP==expected["public_url"],"fixture_origins")
        h.check(manifest["plan_sha256"]==h.digest(plan) and manifest["desired_generation"]==plan["generation"] and
                set(plan["bindings"])=={self.sid},"selected_plan")
        h.check(not (self.active_dir/"active.json").exists(),"fresh_private_lease_required")
        self.generation=0
        self.epoch=None
        self.mode=False
        self.pin=None
        self.retired=False
        self._check_mounts()
        # Initialize with EMPTY grant. No route is ever opened before actual
        # selected worker, TLS and IdP readback plus real MFA identities.
        pin,gate=self._runtime()
        h.check(not gate,"fixture_must_start_closed")
        self.pin=pin
        self._publish(False)
        self.observe()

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
        ws=self._mounts(self.witness)
        h.check([r for r in ws if r[2]=="/observer"]==[["bind",str(self.observer.parent),"/observer","true"]],
                "actual_witness_mount")
        # Not merely a tmpfs parent. This is a distinct host mount source.
        target=str(d).encode()
        with open("/proc/self/mountinfo","rb") as info:
            rows=[line for line in info if line.split(b" - ",1)[0].split()[4]==target]
        h.check(len(rows)==1 and rows[0].split(b" - ",1)[1].split()[0]==b"tmpfs","fixture_tmpfs_required")

    def _command(self,command):
        # All operands derived from the actual observed worker. Never accepts
        # external argument text or operates on production fixed paths.
        allowed=(command=="show proc" or re.fullmatch(r"@![1-9][0-9]* (?:show info|show map "+re.escape(rt.MAP)+
                 r"|set map "+re.escape(rt.MAP)+r" release (?:open|closed))",command))
        h.check(allowed,"fixture_master_command")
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
        r=self.native
        h.check(self.dk(["image","inspect","--format","{{.Id}}",WEBMUSIC_IMAGE])==r["image_id"],"actual_webmusic_digest")
        fields=self.dk(["inspect","--type","container","--format",FMT,r["cid"]]).split("|")
        h.check(fields==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true",
                         self.p["network_id"]+"="+r["ip"]+",;"],"actual_webmusic_container")
        pid=int(self.dk(["inspect","--type","container","--format","{{.State.Pid}}",r["cid"]]))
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
        witness_pid=int(self.dk(["inspect","--type","container","--format","{{.State.Pid}}",self.witness]))
        # Actual registry data: exact identity, config revision and digest
        # must agree with host-reviewed plan, never trust staged self-report.
        code=("import sys,json;from app.integrations import store,bridge_lease;"
              "s=store.get_service(sys.argv[1]);"
              "print(json.dumps([s['revision'],bridge_lease.binding_digest(s,None)]))")
        got=json.loads(self.dk(["exec",self.panel,"python","-c",code,self.sid]))
        h.check(got==[self.record["config_revision"],self.record["binding_sha256"]],"actual_panel_binding")
        # Closed worker is verified by real enrolled leaf/SNI and HTTP 503
        # before issuing any temporary test grant; keep open runtime checks
        # separate from production closed-only driver.
        if not gate:self.e.tls_closed(self.marker)
        h.check(self._worker()==(worker,gate) and self.e.identity("authelia")==idp,"fixture_runtime_changed")
        return h.digest([self.m,started(master),worker_start(master,worker),started(idp),
                         started(panel),started(witness_pid),native]),gate

    def _publish(self,grant):
        self.generation+=1
        now=int(time.time())
        entry={}
        if grant:
            if self.epoch is None:self.epoch=self.generation
            entry[self.sid]={"config_revision":self.record["config_revision"],
                         "binding_sha256":self.record["binding_sha256"],"qbit_version":None,"grant_epoch":self.epoch}
        raw=h.data({"schema":1,"deployment":self.p["deployment"],"generation":self.generation,
                    "issued_at":now,"expires_at":now+60,"services":entry})
        # Root-owned file at test namespace path. Keep read-only bind mounted
        # by directory; file is replaced atomically, not written through.
        put(self.active_dir/"active.json",raw,0o644)
        self.raw=raw
        self.mode=grant

    def observe(self):
        pin,gate=self._runtime()
        h.check(pin==self.pin,"fixture_runtime_pin_changed")
        raw=(self.active_dir/"active.json").read_bytes()
        h.check(raw==self.raw,"fixture_head_bytes_changed")
        # Execute the exact production read-only mount validator as actual
        # nonroot Panel process identity, not a simulation or patched read.
        code=("import hashlib;from app.integrations.bridge_lease import _read_head;"
              "print(hashlib.sha256(_read_head()).hexdigest())")
        h.check(self.dk(["exec",self.panel,"python","-c",code])==sha(raw),"actual_panel_lease_read")
        data=json.loads(raw)
        record=data["services"].get(self.sid)
        return browser.Observation(pin,self.marker,data["generation"],record["grant_epoch"] if record else None,
                                    record["binding_sha256"] if record else None,data["expires_at"],gate)

    def _gate(self,release):
        worker,old=self._worker()
        if old!=release:
            self._command(f"@!{worker} set map "+rt.MAP+" release "+("open" if release else "closed"))
        h.check(self._worker()==(worker,release),"fixture_gate_not_observed")

    def open_fixture(self):
        obs=self.observe()
        h.check(not self.retired and not self.mode and not obs.gate_open and self.epoch is None,"fixture_open_once")
        self.e.prove_idp_policy(self.plan)
        self._publish(True)
        self._gate(True)
        self.observe()

    def renew_fixture(self):
        obs=self.observe()
        h.check(not self.retired and self.mode and obs.gate_open and time.time()<obs.expires_at,"fixture_renew_continuity")
        self._publish(True)
        self.observe()

    def withdraw_fixture(self):
        self.observe()
        self.retired=True
        if self.mode:self._publish(False)
        self.observe()

    def close_fixture(self):
        # Close worker before replacing positive head; if runtime changed,
        # head revocation still occurs, and fixture owner must stop containers.
        self.retired=True
        try:
            self._gate(False)
        finally:
            if self.mode:self._publish(False)

    def as_harness(self):
        return browser.Harness(self.observe,self.open_fixture,self.renew_fixture,self.withdraw_fixture,
                               self.close_fixture,lambda marker:witness.hits(self.observer,marker))
