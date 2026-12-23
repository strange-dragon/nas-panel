"""Read-only real timed gate observation for the disposable original-app fixture.

The only private admission writer is the actual root production CLI. This test
has no table mutation command, no proof file, no substitute source policy, or
clock shim. It may execute only in the existing disposable trusted-main runner.
"""
from dataclasses import dataclass
import csv
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys
import time

from app import enrollment_host as h, enrollment_runtime as rt
from app.enrollment_transition import DockerEdge
import bridge_business_setup as s
from bridge_business_authority import started, worker_start


@dataclass(frozen=True)
class Gate:
    expires_ms: int
    deadline: int
    enabled: int

    def live(self):
        return self.enabled==1 and 0<self.expires_ms<=rt.RELAY_TTL*1000 and 0<self.deadline-int(time.time())<=rt.RELAY_TTL


def parse_table(raw):
    # Strict shape of native HAProxy stick-table query, one reviewed key.
    # No arbitrary values are printed or returned to the user.
    lines=raw.strip().splitlines()
    pattern=r"# table:\s*"+re.escape(rt.RELAY_TABLE)+r",\s*type:\s*string,\s*size:\s*1,\s*used:\s*([01])"
    header=re.fullmatch(pattern,lines[0]) if lines else None
    h.check(header is not None and len(lines) in (1,2),"fixture_private_table_shape")
    if len(lines)==1:
        h.check(header[1]=="0","fixture_private_table_shape")
        return None
    row=re.fullmatch(r"0x[0-9a-fA-F]+:\s+(.+)",lines[1])
    h.check(row is not None and header[1]=="1","fixture_private_table_shape")
    pairs={}
    for word in row[1].split():
        key,sep,val=word.partition("=")
        h.check(sep and key not in pairs,"fixture_private_table_shape")
        pairs[key]=val
    fields={"key","use","exp","gpc0","gpt0"}
    h.check(set(pairs) in (fields,fields|{"shard"}) and pairs["key"]==rt.RELAY_KEY and
            all(re.fullmatch(r"[0-9]{1,10}",v) for k,v in pairs.items() if k!="key"),
            "fixture_private_table_shape")
    h.check(0<=int(pairs["exp"])<=rt.RELAY_TTL*1000 and int(pairs["gpc0"]) in (0,1) and int(pairs["gpt0"])<2**32,
            "fixture_private_table_shape")
    return Gate(int(pairs["exp"]),int(pairs["gpt0"]),int(pairs["gpc0"]))


class Readback:
    """Actual selected HAProxy worker and counter, including hold or retired."""
    def __init__(self,engine,manifest,variant):
        h.check(os.geteuid()==0 and os.getenv("GITHUB_ACTIONS")=="true" and os.getenv("CI")=="true" and
                os.getenv("RUNNER_ENVIRONMENT")=="github-hosted" and os.getenv("GITHUB_REF")=="refs/heads/main" and
                os.getenv("GITHUB_EVENT_NAME")=="push" and os.getenv("GITHUB_REPOSITORY")=="strange-dragon/nas-panel" and
                type(engine) is DockerEdge and variant in ("hold","target") and
                engine.p["candidates"][0].get("native_transport") is not None,"fixture_private_readback")
        self.e,self.m,self.variant=engine,manifest,variant
        self.marker=manifest[variant+"_marker"];self.sid=engine.p["candidates"][0]["service_id"]
        self.master=engine.identity("haproxy")
        self.master_start=started(self.master)
        self.worker=self._worker()
        self.worker_start=worker_start(self.master,self.worker)

    def _call(self,cmd):
        # Dedicated root control socket, fixed finite read-only operations.
        # No arbitrary CLI mutation can pass this helper.
        h.check(cmd=="show proc" or re.fullmatch(r"@![1-9][0-9]* show (?:info|stat|table "+
                 re.escape(rt.RELAY_TABLE)+r"|map "+re.escape(rt.MAP)+")",cmd),
                 "fixture_private_command")
        h.check(self.e.identity("haproxy")==self.master and started(self.master)==self.master_start,
                "fixture_private_worker")
        path=self.e.a.root/"control/master.sock";meta=path.lstat()
        h.check(stat.S_ISSOCK(meta.st_mode) and stat.S_IMODE(meta.st_mode)==0o600 and meta.st_uid==0,
                "fixture_private_socket")
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
            conn.settimeout(6);conn.connect(str(path))
            h.check(struct.unpack("3i",conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))==(self.master,0,0),
                    "fixture_private_socket")
            conn.sendall((cmd+"\n").encode("ascii"));conn.shutdown(socket.SHUT_WR)
            with conn.makefile("rb") as stream:
                raw=stream.read(65537)
        h.check(len(raw)<=65536,"fixture_private_output")
        return raw.decode("ascii")

    def _worker(self):
        # Exact selector, marker and drain check; no stale worker accepted.
        h.check(self.e.a.current("edge")==(self.m["key"],self.variant) and
                self.e.a.get(self.m["key"],self.e.p)==self.m,"fixture_private_generation")
        rows=[line.split() for line in self._call("show proc").splitlines() if line.strip() and not line.startswith("#")]
        h.check(len(rows)==2 and rows[0][:2]==["1","master"] and rows[1][1]=="worker","fixture_private_worker")
        worker=int(rows[1][0])
        info=self._call(f"@!{worker} show info").splitlines()
        h.check(f"Pid: {worker}" in info and "Stopping: 0" in info and "description: "+self.marker in info,
                "fixture_private_worker")
        return worker

    def checked(self,cmd):
        h.check(self._worker()==self.worker and worker_start(self.master,self.worker)==self.worker_start,
                "fixture_private_worker")
        raw=self._call(f"@!{self.worker} "+cmd)
        h.check(self._worker()==self.worker and worker_start(self.master,self.worker)==self.worker_start,
                "fixture_private_worker")
        return raw

    def gate(self):
        return parse_table(self.checked("show table "+rt.RELAY_TABLE))

    def public_gate(self):
        raw=self.checked("show map "+rt.MAP).strip()
        m=re.fullmatch(r"0x[0-9a-fA-F]+ release (open|closed)",raw)
        h.check(m is not None,"fixture_private_worker")
        return m[1]=="open"

    def counter(self,backend):
        h.check(backend in (rt.RELAY_BACKEND,"be_nasp_"+self.sid),"fixture_private_counter")
        raw=self.checked("show stat")
        rows=list(csv.DictReader(raw.strip().removeprefix("# ").splitlines()))
        target=[r for r in rows if r.get("pxname")==backend and r.get("svname")=="application"]
        h.check(len(target)==1 and re.fullmatch(r"[0-9]{1,20}",target[0].get("stot","")),"fixture_private_counter")
        return int(target[0]["stot"])


PANEL_PROBE=r"""
import asyncio,sys
import httpx
from app.integrations.upstream import upstream_client
async def run():
    base,path=sys.argv[1:]
    try:
        async with await upstream_client(base,credentials=(path=='/api/v1/me'),timeout=httpx.Timeout(4),limit=8192) as client:
            headers={'Authorization':'Bearer nasp-disposable-invalid'} if path=='/api/v1/me' else {}
            r=await client.get(base+path,headers=headers)
            if r.status_code==503:result='gate-closed'
            elif path=='/api/version' and r.status_code==200 and r.json().get('version')=='3.1.1-web':result='native-version'
            elif path=='/api/me' and r.status_code==401 and not r.headers.get('set-cookie'):result='native-anonymous'
            else:result='unexpected'
    except Exception:
        result='probe-refused'
    print(result)
asyncio.run(run())
"""


def panel_probe(engine,path):
    h.check(path in ("/api/version","/api/me","/api/v1/me"),"fixture_private_probe")
    base=engine.p["candidates"][0]["base_url"]
    result=engine.run(["exec",engine.p["roles"]["panel"]["cid"],"python","-B","-c",PANEL_PROBE,base,path])
    h.check(result in ("native-version","native-anonymous","gate-closed","unexpected","probe-refused"),
            "fixture_private_probe")
    return result


def assert_denied(readback):
    # Actual nonroot Panel HTTPS client, with exact configured relay base/CA.
    # The root gateway exception is irrelevant to these two requests.
    before=readback.counter(rt.RELAY_BACKEND)
    for path in ("/api/version","/api/me","/api/v1/me"):
        s.require(panel_probe(readback.e,path)=="gate-closed","private gate Panel denial")
    s.require(readback.counter(rt.RELAY_BACKEND)==before,"private gate denied backend hit")


def assert_admitted(readback):
    gate=readback.gate()
    s.require(gate is not None and gate.live(),"private gate admission")
    before=readback.counter(rt.RELAY_BACKEND)
    s.require(panel_probe(readback.e,"/api/version")=="native-version" and
              panel_probe(readback.e,"/api/me")=="native-anonymous","private gate native probe")
    s.require(readback.counter(rt.RELAY_BACKEND)>=before+2,"private gate actual native hits")
    return gate


def verify_expiry(readback):
    # No caller can renew during this function. All requests below are actual
    # permitted GETs from the ordinary Panel role; no synthetic clock/table.
    gate=assert_admitted(readback)
    bound=time.monotonic()+gate.expires_ms/1000+2
    wall=gate.deadline
    old=gate.expires_ms
    successes=0
    while time.monotonic()<bound:
        start=time.monotonic()
        result=panel_probe(readback.e,"/api/version")
        observed=readback.gate()
        if result=="gate-closed":
            s.require(observed is None or not observed.live(),"private gate premature denial")
            break
        s.require(result=="native-version","private gate repeated probe")
        successes+=1
        if observed is None or not observed.live():
            break # expiration occurred between actual HTTP response and readback
        # Actual decreasing worker timer, immutable wall deadline. Repeated
        # ordinary traffic can neither write nor prolong either deadline.
        s.require(observed.deadline==wall and observed.expires_ms<=old and
                  time.monotonic()+observed.expires_ms/1000<=bound,"private gate read touched deadline")
        old=observed.expires_ms
        time.sleep(max(0,0.7-(time.monotonic()-start)))
    final=readback.gate()
    # The wall clock may deny just before the worker's millisecond expiry;
    # require that the actual table also reaches natural expiration.
    while final is not None and final.expires_ms>0 and time.monotonic()<bound:
        s.require(final.deadline==wall and final.expires_ms<=old,"private gate read touched deadline")
        old=final.expires_ms
        time.sleep(.2);final=readback.gate()
    s.require(successes>=5 and (final is None or final.expires_ms==0),"private gate actual expiry")
    assert_denied(readback)
    print("PASS timed private gate: repeated actual ordinary Panel reads did not refresh worker or wall deadline; natural expiry denied before native backend.",flush=True)


def invoke(source,action,*args,rejected=False):
    # Exact installed production CLI; the fixture never sets/clears HAProxy
    # stick-table keys or submits a caller-supplied proof.
    from bridge_business_authority import cli_rejection
    s.require(action in ("runtime-private-enable","runtime-private-renew","runtime-private-withdraw"),"private CLI action")
    argv=[sys.executable,"-IB",str(source/"server/enrollment_admin.py"),"--panel-uid",str(s.PANEL_UID),action,*map(str,args)]
    result=subprocess.run(argv,env=s.CLEAN|{"SSL_CERT_FILE":os.environ["SSL_CERT_FILE"]},stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=90)
    if result.returncode:
        print("Disposable private CLI "+action+": "+cli_rejection(result.stderr),flush=True)
    if rejected:
        # Startup/syntax errors cannot be mistaken for a successful negative.
        code=cli_rejection(result.stderr)
        s.require(result.returncode==1 and code.startswith("private_lineage/") and
                  (rejected is True or code==rejected),"private CLI expected refusal")
        return None
    s.require(result.returncode==0 and len(result.stdout)<=8192,"private CLI refused")
    return h.decode(result.stdout)


def enable(source,readback,plan):
    s.require(not readback.public_gate(),"private enable needs closed public")
    data=invoke(source,"runtime-private-enable",plan["generation"],h.digest(plan),readback.m["key"],"--enable")
    gate=assert_admitted(readback)
    s.require(data=={"state":"private_active","expires_at":gate.deadline},"private CLI enable readback")
    return gate


def renew(source,readback):
    before=readback.gate()
    s.require(before is not None and before.live() and not readback.public_gate(),"private renew needs valid private and closed public")
    # Real seconds, not a mocked clock, so a new wall deadline is observable.
    delay=before.deadline-rt.RELAY_TTL-int(time.time())+1.1
    if delay>0:
        s.require(delay<=2,"private CLI clock")
        time.sleep(delay)
    data=invoke(source,"runtime-private-renew")
    after=assert_admitted(readback)
    s.require(data=={"state":"private_active","expires_at":after.deadline} and after.deadline>before.deadline,
              "private CLI renew readback")
    return after


def withdraw(source,readback=None):
    data=invoke(source,"runtime-private-withdraw")
    s.require(data=={"state":"private_withdrawn","physical_gate":"closed"},"private CLI withdrawal")
    if readback is not None:
        s.require(not readback.public_gate() and readback.gate() is None,"private CLI withdrawal readback")
        assert_denied(readback)


# Only the deliberately restarted disposable native process may use this
# bounded readiness retry. Authentication/version/TLS mismatches are hard
# failures, not transient readiness. Existing hold/expiry proof stays a
# single strict pair. No request here can issue private admission.
_BOOTSTRAP_TRANSIENT={"http-500","http-502","http-503","http-504","network-denied"}
_BOOTSTRAP_DIAGNOSTIC=_BOOTSTRAP_TRANSIENT|{"native-version","native-anonymous","incorrect-native-version",
    "incorrect-native-anonymous","tls-denied","probe-invalid"}


def bootstrap_status(value):
    return value if type(value) is str and (value in _BOOTSTRAP_DIAGNOSTIC or
        re.fullmatch(r"http-[1-5][0-9]{2}",value)) else "unclassified"


def verify_root_bootstrap(readback,tls,*,after_restart=False):
    # Actual root gateway exception, not the nonroot Panel connector. Even
    # while private admission is absent/expired, only these anonymous fixed
    # targets are available for the next root proof.
    from bridge_business_private_relay import request
    p=readback.e.p;c=p["candidates"][0];t=c["native_transport"];edge=p["roles"]["haproxy"]["ip"]
    def closed():
        current=readback.gate()
        s.require((current is None or not current.live()) and not readback.public_gate(),"private bootstrap while closed")
    def req(**kwargs):
        return request(edge,t["relay_port"],source=t["host_probe_ip"],ca=tls/"ca.pem",sni=edge,**kwargs)
    deadline=time.monotonic()+60 if after_restart else None
    while True:
        closed()
        before=readback.counter(rt.RELAY_BACKEND)
        # Always exercise both paths. A successful version response alone
        # after startup does not prove that native account/auth is ready.
        version=req(path="/api/version",kind="bootstrap-version")
        identity=req(path="/api/me",kind="bootstrap-anonymous")
        if version=="native-version" and identity=="native-anonymous":
            # Same exact selected worker, real backend counters. A small
            # read-only catchup covers stat observation lag; never send
            # extra HTTP requests to make an insufficient counter pass.
            end=time.monotonic()+2
            count=readback.counter(rt.RELAY_BACKEND)
            s.require(count>=before,"private bootstrap native counter")
            while count<before+2 and time.monotonic()<end:
                time.sleep(.10)
                nxt=readback.counter(rt.RELAY_BACKEND)
                s.require(nxt>=count,"private bootstrap native counter")
                count=nxt
            s.require(count>=before+2,"private bootstrap native counter")
            if after_restart:s.require(time.monotonic()<=deadline,"private native restart unready")
            closed()
            break
        print("Disposable root bootstrap observation: version="+bootstrap_status(version)+
              ", anonymous="+bootstrap_status(identity),flush=True)
        retry=(version=="native-version" or version in _BOOTSTRAP_TRANSIENT) and (
               identity=="native-anonymous" or identity in _BOOTSTRAP_TRANSIENT)
        if not after_restart or not retry:
            if version!="native-version" and version not in _BOOTSTRAP_TRANSIENT:
                raise RuntimeError("private bootstrap native version mismatch")
            if identity!="native-anonymous" and identity not in _BOOTSTRAP_TRANSIENT:
                raise RuntimeError("private bootstrap native anonymous mismatch")
            raise RuntimeError("private bootstrap actual native")
        s.require(time.monotonic()<deadline,"private native restart unready")
        time.sleep(min(1,max(0,deadline-time.monotonic())))
        s.require(time.monotonic()<deadline,"private native restart unready")
    before=readback.counter(rt.RELAY_BACKEND)
    for options in ({"path":"/api/version?synthetic=1"},{"path":"/api/me","kind":"authorization"},
                    {"path":"/api/me","kind":"cookie"},{"path":"/api/login","method":"POST"}):
        s.require(req(**options) in ("http-400","http-403","http-405"),"private bootstrap credential/path refusal")
    s.require(readback.counter(rt.RELAY_BACKEND)==before,"private bootstrap denied backend hit")
    closed()
    print("PASS timed private gate closed: exact root anonymous probes reach native; root credential/other targets denied before backend.",flush=True)


def lifecycle(source,readback,plan,tls):
    s.require(not readback.public_gate() and readback.gate() is None,"private gate initial default closed")
    assert_denied(readback)
    verify_root_bootstrap(readback,tls)
    enable(source,readback,plan)
    renew(source,readback)
    verify_expiry(readback)
    invoke(source,"runtime-private-renew",rejected="private_lineage/private_expired/closed")
    expired=readback.gate()
    s.require(expired is None or not expired.live(),"private expiry renewal rearmed")
    assert_denied(readback)
    verify_root_bootstrap(readback,tls)
    enable(source,readback,plan)
    print("PASS timed private gate: actual initial enable and renewal, expired renew refusal, fresh root proof restored.",flush=True)


def verify_unreviewed_peer(source,readback,plan,panel_image,network_name):
    # Genuine extra management-link CID; the live original app remains
    # healthy. No credentials, published ports, native response emulation,
    # or permanent transport process in this negative test.
    s.require(readback.gate() is not None and readback.gate().live() and not readback.public_gate(),"private drift precondition")
    cid=s.docker("run","--detach","--rm","--pull","never","--network",network_name,
          "--user","10001:10001","--cap-drop","ALL","--security-opt","no-new-privileges",
          "--entrypoint","python",panel_image,"-IB","-c","import time;time.sleep(120)",timeout=15,limit=128).decode().strip()
    s.require(re.fullmatch("[a-f0-9]{64}",cid),"private drift fixture CID")
    try:
        invoke(source,"runtime-private-renew",rejected=True)
        # A demonstrably invalid topology must never extend admission. If
        # the implementation could not safely clear immediately, the finite
        # issued TTL is the absolute limit and the test verifies it expires.
        wait_refused(readback)
    finally:
        # Remove only the CID created above. Docker --rm may already remove
        # it on exit; in that case the exact production network proof below
        # must nevertheless demonstrate the reviewed original endpoints.
        s.docker("rm","--force",cid,timeout=20)
    assert_denied(readback)
    enable(source,readback,plan)
    print("PASS timed private gate: actual unreviewed app-link peer refused renewal; removal did not rearm, fresh root proof restored exact topology.",flush=True)


def wait_refused(readback):
    initial=readback.gate()
    limit=time.monotonic()+rt.RELAY_TTL+2
    while initial is not None and initial.live() and time.monotonic()<limit:
        time.sleep(.4);after=readback.gate()
        if after is not None:
            s.require(after.deadline==initial.deadline and after.expires_ms<=initial.expires_ms,"private drift extended grant")
        initial=after
    s.require(initial is None or not initial.live(),"private drift admission")
    assert_denied(readback)


def verify_native_stop(source,readback,plan,tls):
    # Deliberately stop only the exact disposable original native CID, with
    # public authority already closed. No same-IP replacement is fabricated;
    # this proves actual native process disappearance and same-approved-CID
    # revival never automatically reauthorizes the connector.
    from bridge_business_private_relay import ns_pid
    p=readback.e.p;c=p["candidates"][0];native=c["role"]
    gate=readback.gate()
    s.require(gate is not None and gate.live() and not readback.public_gate(),"private native fault precondition")
    old=started(ns_pid(native));cid=native["cid"]
    s.docker("stop","--time","15",cid,timeout=30)
    try:
        stopped=s.docker("inspect","--type","container","--format","{{.Id}}|{{.State.Running}}",cid).decode().strip()
        s.require(stopped==cid+"|false","private native actual stop")
        invoke(source,"runtime-private-renew",rejected=True)
        wait_refused(readback)
    finally:
        s.docker("start",cid,timeout=30)
    restarted=started(ns_pid(native))
    s.require(restarted!=old,"private native process did not restart")
    # Prove actual Panel denial independently of any root readiness query.
    # Root's narrowly allowed anonymous responses may recover only while
    # the same process and the physical private/public gates stay closed.
    assert_denied(readback)
    verify_root_bootstrap(readback,tls,after_restart=True)
    s.require(started(ns_pid(native))==restarted,"private native process changed during restart proof")
    assert_denied(readback)
    enable(source,readback,plan)
    print("PASS timed private gate: actual original CID stop blocked renewal; same approved CID restart did not rearm, fresh actual root proof restored.",flush=True)


_FAILURES={"private gate Panel denial","private gate denied backend hit","private gate admission",
           "private gate native probe","private gate actual native hits","private gate premature denial",
           "private gate repeated probe","private gate read touched deadline","private gate actual expiry",
           "private CLI action","private CLI expected refusal","private CLI refused","private enable needs closed public",
           "private CLI enable readback","private renew needs valid private and closed public","private CLI clock",
           "private CLI renew readback","private CLI withdrawal","private CLI withdrawal readback",
           "private gate initial default closed","private expiry renewal rearmed","private drift precondition",
           "private drift fixture CID","private drift extended grant","private drift admission","private hold must be closed",
           "private bootstrap while closed","private bootstrap actual native","private bootstrap credential/path refusal",
           "private bootstrap native version mismatch","private bootstrap native anonymous mismatch","private bootstrap native counter",
           "private bootstrap denied backend hit","private native fault precondition","private native actual stop",
           "private native restart unready","private native process did not restart","private native process changed during restart proof",
           "fixture_private_table_shape","fixture_private_readback","fixture_private_worker","fixture_private_socket",
           "fixture_private_output","fixture_private_generation","fixture_private_counter","fixture_private_probe",
           "fixture_private_command"}


def public_failure(exc):
    label=exc.args[0] if len(exc.args)==1 and type(exc.args[0]) is str else None
    return label if type(exc) in (RuntimeError,ValueError) and label in _FAILURES else "private_gate_fixture_refused"
