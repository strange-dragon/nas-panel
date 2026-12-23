#!/usr/bin/env python3
"""Opt-in disposable hosted CI only: exercise the exact queue-generated closed bytes.
Never accepts a production CID, edit path, config, Docker context or network.
"""
import hashlib,os,re,secrets,socket,ssl,subprocess,sys,tempfile,time
from pathlib import Path

ROOT=Path(__file__).absolute().parents[2]

def must(x,m):
    if not x:raise RuntimeError(m)

def run(argv,**kw):
    return subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          timeout=25,check=True,**kw).stdout.decode().strip()

def main():
    must(sys.argv[1:]==["--disposable-runner"] and os.getenv("RUNNER_ENVIRONMENT")=="github-hosted"
         and os.getenv("CI")=="true","dedicated GitHub-hosted Linux CI only")
    # Reuse the tracked trusted-main promotion check from recovered R29, not
    # its disposable one-host R27 activation fixture (which requires unrelated proofs).
    must(os.getuid()==os.geteuid()!=0 and not sys.flags.optimize and
         all(os.getenv(k)==v for k,v in {"GITHUB_ACTIONS":"true","GITHUB_EVENT_NAME":"push","GITHUB_REF":"refs/heads/main",
         "RUNNER_OS":"Linux","RUNNER_ARCH":"X64","GITHUB_REPOSITORY":"strange-dragon/nas-panel"}.items()),"trusted main push only")
    sha=os.getenv("GITHUB_SHA","")
    must(re.fullmatch("[0-9a-f]{40}",sha) and ROOT==Path(os.environ["GITHUB_WORKSPACE"]).resolve() and
         run(["/usr/bin/git","-C",str(ROOT),"rev-parse","HEAD"])==sha and
         not run(["/usr/bin/git","-C",str(ROOT),"status","--porcelain","--untracked-files=normal","--","server/app","server/tests","deploy/enrollment"]),
         "unexpected checkout")
    sys.path[:0]=[str(ROOT/"server"),str(ROOT/"server/tests")]
    from test_host_enrollment import policy,req
    from app import enrollment_host as h
    from app.enrollment_files import Host,put
    image="haproxy:3.2-trixie"
    tag=secrets.token_hex(16);name="nasp-enroll-"+tag
    with tempfile.TemporaryDirectory(prefix="nasp-enroll-") as tmp:
        t=Path(tmp);(t/"docker").mkdir();(t/"cfg").mkdir()
        def dk(*args):
            return run(["/usr/bin/docker","--config",str(t/"docker"),"--host","unix:///run/docker.sock",*args],
                       env={"PATH":"/usr/bin:/bin","HOME":tmp})
        dirs=[t/x for x in ("state","public","inbox")]
        for d,m in zip(dirs,[0o700,0o755,0o700]):d.mkdir();d.chmod(m)
        host=Host(*dirs,os.getuid(),os.getuid());p=policy();host.enroll(p)
        A=h.decode((dirs[0]/"desired.json").read_bytes())
        q=req(1);f=dirs[2]/(q["request_id"]+".json");f.write_bytes(h.data(q));f.chmod(0o600)
        must(host.poll()==["candidate_not_applied"],"queue did not stage")
        B=h.decode((dirs[0]/"desired.json").read_bytes())
        must(B["generation"]==1 and A["generation"]==0,"stage lineage wrong")
        cfg=t/"cfg/active.cfg"
        def select(plan):put(cfg,plan["closed_haproxy"].encode(),0o644)
        select(A)
        cert=t/"cert";key=t/"key";pem=t/"tls.pem"
        run(["/usr/bin/openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=closed.example.test",
             "-addext","subjectAltName=DNS:closed.example.test","-out",str(cert),"-keyout",str(key)])
        pem.write_bytes(cert.read_bytes()+key.read_bytes());pem.chmod(0o600)
        n,cid=None,None
        iid=dk("image","inspect","--format","{{.Id}}",image)
        must(re.fullmatch("sha256:[0-9a-f]{64}",iid),"missing local HAProxy image")
        try:
            n=dk("network","create","--internal","--label","nasp.enroll.test="+tag,name)
            must(re.fullmatch(h.HASH,n),"unexpected temporary network")
            cid=dk("run","-d","--pull=never","--network",n,"--label","nasp.enroll.test="+tag,
                   "--user",f"{os.getuid()}:{os.getgid()}","--cap-drop=ALL","--sysctl","net.ipv4.ip_unprivileged_port_start=0","--read-only","--security-opt","no-new-privileges",
                   "--mount",f"type=bind,source={cfg.parent},target=/cfg,readonly",
                   "--mount",f"type=bind,source={pem},target=/etc/nas-enrollment/tls.pem,readonly",
                   "--entrypoint","haproxy",iid,"-W","-db","-f","/cfg/active.cfg")
            must(re.fullmatch(h.HASH,cid),"invalid temporary container id")
            def pinned():
                must(dk("inspect","--format",'{{.Id}}|{{.Image}}|{{index .Config.Labels "nasp.enroll.test"}}',cid)
                     ==cid+"|"+iid+"|"+tag,"fixture identity changed")
            ctx=ssl.create_default_context(cafile=str(cert))
            def observed(gen):
                pinned()
                ip=dk("inspect","--format","{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",cid)
                with socket.create_connection((h.addr(ip),443),timeout=2) as sock,ctx.wrap_socket(sock,server_hostname="closed.example.test") as s:
                    s.sendall(b"GET / HTTP/1.0\r\nHost: closed.example.test\r\n\r\n")
                    buf=b""
                    while b"\r\n\r\n" not in buf and len(buf)<8192:
                        part=s.recv(4096)
                        if not part:break
                        buf+=part
                    lines=buf.lower().split(b"\r\n\r\n")[0].split(b"\r\n")
                    return bool(re.fullmatch(b"http/1.[01] 503(?: .*)?",lines[0]) and
                                ("x-nasp-closed: "+p["deployment"]+"-"+str(gen)).encode() in lines)
            def wait(gen):
                end=time.monotonic()+12
                while time.monotonic()<end:
                    try:
                        if observed(gen):return
                    except (OSError,RuntimeError,ValueError,subprocess.SubprocessError):pass
                    time.sleep(.16)
                raise RuntimeError("no verified TLS closed generation "+str(gen))
            def validates(expected):
                try: dk("exec",cid,"haproxy","-c","-f","/cfg/active.cfg")
                except subprocess.CalledProcessError: success=False
                else: success=True
                must(success==expected,"native syntax result mismatch")
            wait(0);select(B);validates(True);pinned();dk("kill","--signal","USR2",cid);wait(1)
            put(cfg,b"not_a_section\n",0o644);validates(False)
            # An invalid candidate never receives a reload; previous generation remains served.
            wait(1);select(A);validates(True);pinned()
            dk("stop","--timeout","3",cid);pinned();dk("start",cid);wait(0)
            print("PASS real closed plan: TLS gen0 -> same-CID HAProxy reload gen1 -> bad syntax withheld -> same-CID stop/start rollback gen0. NO activation.")
        finally:
            if cid and re.fullmatch(h.HASH,cid):
                must(dk("inspect","--format",'{{index .Config.Labels "nasp.enroll.test"}}',cid)==tag,"not fixture")
                dk("rm","-f",cid)
            if n and re.fullmatch(h.HASH,n):
                must(dk("network","inspect","--format",'{{index .Labels "nasp.enroll.test"}}',n)==tag,"not fixture network")
                dk("network","rm",n)
if __name__=="__main__": main()
