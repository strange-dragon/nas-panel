"""Production runtime readback for the dedicated enrolled webMusic gateway.

No proof files, test authorities, probe login accounts or external command
strings. Every opening and renewal re-derives actual pinned runtime facts.
"""
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import struct
import time
from urllib.parse import urlsplit
from . import enrollment_host as h, enrollment_runtime as rt
from . import enrollment_relay_runtime as relay
from .enrollment_files import file_bytes
from .enrollment_preflight import docker, FMT
from .enrollment_transition import DockerEdge, MOUNTS, PROC

HEAD="/run/nas-panel-active"
_UID_LINE=re.compile(r"Uid:\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)")
_ROLE_FMT=FMT+"|{{.State.Pid}}"
_NETWORK_FMT='{{.Id}}|{{.Driver}}|{{.Internal}}|{{range $id,$v := .Containers}}{{$id}};{{end}}'


def sha(b):return hashlib.sha256(b).hexdigest()


def process(pid):
    # Kernel starttime, not a recyclable container-local PID.
    h.integer(pid,2,2**31-1)
    raw=Path(f"/proc/{pid}/stat").read_text()
    return [pid,int(raw.rsplit(")",1)[1].split()[19])]


def child(master,worker):
    ids=Path(f"/proc/{master}/task/{master}/children").read_text().split()
    h.check(len(ids)<=32,"worker_children")
    matches=[]
    for p in ids:
        status=Path(f"/proc/{p}/status").read_text()
        ns=next(line.split()[1:] for line in status.splitlines() if line.startswith("NSpid:"))
        if int(ns[-1])==worker:matches.append(process(int(p)))
    h.check(len(matches)==1,"worker_incarnation")
    return matches[0]


def mount_ro(pid,target,*,tmpfs=False):
    # Exact mountpoint and no overlapping child mounts.
    with open(f"/proc/{pid}/mountinfo","rb") as f:
        raw=f.read(1024*1024+1)
    h.check(len(raw)<=1024*1024,"mountinfo_bound")
    name=target.encode()
    matched=[]
    for line in raw.splitlines():
        meta,fs=line.split(b" - ",1)
        m=meta.split()
        if m[4]==name:matched.append((m,fs.split()))
        else:h.check(not m[4].startswith(name+b"/"),"overlapping_runtime_mount")
    h.check(len(matched)==1 and b"ro" in matched[0][0][5].split(b",") and
            (not tmpfs or matched[0][1][0]==b"tmpfs"),"runtime_mount_unsafe")


class RuntimeProof:
    """Concrete host observer. Production constructor has no injectable driver."""
    def __init__(self,p,a,m,panel_uid,seconds):
        h.validate(p);h.check(len(p["candidates"])==1 and p["candidates"][0]["adapter_id"]=="webmusic")
        h.check(type(panel_uid) is int and panel_uid>0 and os.getresuid()==(0,0,0),"root_only")
        self.p,self.a,self.m,self.uid=p,a,m,panel_uid
        self.until=time.monotonic()+seconds
        self.c=p["candidates"][0]
        self.sid=self.c["service_id"]
        self.relay=relay.transport(p)
        self.roles=p["roles"]|{"app":self.c["role"]}
        self.native=DockerEdge(p,a,run=self.dk)
        self.pids={}
        self.private_pin=None
        self.private_mutation_uncertain=False

    def remaining(self):
        n=self.until-time.monotonic()
        h.check(n>0,"proof_deadline")
        return n

    def dk(self,args,stdin=None,output=True):
        return docker(args,stdin,output,timeout=min(8,self.remaining()))

    def role_snapshot(self):
        h.check(self.dk(["info","--format","{{.ID}}"])==self.p["daemon_id"],"daemon_changed")
        order=sorted(self.roles)
        rows=self.dk(["inspect","--type","container","--format",_ROLE_FMT,
                      *[self.roles[name]["cid"] for name in order]]).splitlines()
        h.check(len(rows)==len(order),"role_readback")
        out={}
        for name,line in zip(order,rows,strict=True):
            r=self.roles[name];f=line.split("|")
            expected=[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true"]
            h.check(len(f)==7 and f[:5]==expected,"role_changed")
            if self.relay is not None:
                from .enrollment_preflight import check_role_networks
                check_role_networks(self.p,r,f[5])
            else:
                h.check(f[5]==self.p["network_id"]+"="+r["ip"]+",;","role_changed")
            out[name]=process(int(f[6]))
        self.pids=out
        if self.relay is not None:
            from .enrollment_preflight import check_networks
            check_networks(self.p,self.dk)
        else:
            fields=self.dk(["network","inspect","--format",_NETWORK_FMT,self.p["network_id"]]).split("|")
            h.check(len(fields)==4 and fields[:3]==[self.p["network_id"],"bridge","true"] and
                    set(fields[3].removesuffix(";").split(";"))=={r["cid"] for r in self.roles.values()},
                    "unexpected_network_peers")
        self.pids=out
        return out

    def master(self,command):
        # Only commands assembled internally for actual private worker state.
        permitted=command=="show proc" or re.fullmatch(
            r"@![1-9][0-9]* (?:show (?:info|stat|map "+re.escape(rt.MAP)+r")|set map "+
            re.escape(rt.MAP)+r" release (?:open|closed))",command)
        if self.relay is not None:
            table=re.escape(rt.RELAY_TABLE);key=re.escape(rt.RELAY_KEY)
            allowed=re.fullmatch(r"@![1-9][0-9]* (?:show table "+table+r"|clear table "+table+r" key "+key+r")",command)
            set_gate=re.fullmatch(r"@![1-9][0-9]* set table "+table+r" key "+key+r" data[.]gpc0 1 data[.]gpt0 ([0-9]{1,10})",command)
            if set_gate:
                deadline=int(set_gate[1]);now=int(time.time())
                h.check(now<deadline<=now+rt.RELAY_TTL and deadline<2**32,"private_deadline")
            permitted=permitted or allowed or set_gate
        h.check(permitted,"private_command")
        pid=self.pids["haproxy"][0]
        h.check(process(pid)==self.pids["haproxy"],"master_incarnation")
        sock=self.a.root/"control/master.sock"
        st=sock.lstat()
        h.check(stat.S_ISSOCK(st.st_mode) and st.st_uid==0 and stat.S_IMODE(st.st_mode)==0o600,"master_socket")
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
            s.settimeout(min(3,self.remaining()));s.connect(str(sock))
            h.check(struct.unpack("3i",s.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))==(pid,0,0),"master_peer")
            s.sendall((command+"\n").encode());s.shutdown(socket.SHUT_WR)
            raw=bytearray()
            while len(raw)<=65536:
                s.settimeout(min(3,self.remaining()));b=s.recv(min(4096,65537-len(raw)))
                if not b:break
                raw.extend(b)
            h.check(len(raw)<=65536,"master_output")
        return raw.decode("ascii")

    def worker(self,gate,*,variant="target"):
        h.check(variant in ("hold","target"),"worker_generation")
        rows=[r.split() for r in self.master("show proc").splitlines() if r.strip() and not r.startswith("#")]
        h.check(len(rows)==2 and rows[0][:2]==["1","master"] and rows[1][1]=="worker","old_worker")
        worker=int(rows[1][0]);h.integer(worker,2,2**31-1)
        info=self.master(f"@!{worker} show info").splitlines()
        h.check(f"Pid: {worker}" in info and "Stopping: 0" in info and
                "description: "+self.m[variant+"_marker"] in info,"worker_generation")
        h.check(re.fullmatch(r"0x[0-9a-fA-F]+ release "+gate,
                 self.master(f"@!{worker} show map "+rt.MAP).strip()),"worker_gate")
        return worker,child(self.pids["haproxy"][0],worker)

    def _backend_counts(self,worker,*,private_only=False):
        data=self.master(f"@!{worker} show stat")
        rows=list(csv.DictReader(data.strip().removeprefix("# ").splitlines()))
        names=["be_nasp_"+self.sid];mode="L6OK"
        if self.relay is not None:
            names.append(rt.RELAY_BACKEND);mode="L7OK"
        if private_only:
            h.check(self.relay is not None);names=[rt.RELAY_BACKEND]
        counts={}
        for name in names:
            target=[r for r in rows if r.get("pxname")==name and r.get("svname")=="application"]
            h.check(len(target)==1 and target[0].get("status")=="UP" and target[0].get("check_status")==mode,
                    "native_tls_worker_health" if mode=="L6OK" else "relay_backend_unready")
            counts[name]=int(target[0]["stot"])
        return counts

    def backend(self,worker):
        return self._backend_counts(worker)["be_nasp_"+self.sid]

    def _files(self,*,private_only=False,variant="target"):
        h.check(variant in ("hold","target"),"selector_changed")
        p=self.pids
        h.check(self.a.current("edge")== (self.m["key"],variant) and
                self.a.current("idp")== (self.m["key"],"idp"),"selector_changed")
        h.check(h.decode(self.a.read(self.a.root/("manifest-"+self.m["key"]+".json")))==self.m,"manifest_changed")
        for role,cid,var,filename,hash_name in [
          ("edge","haproxy",variant,"haproxy.cfg",variant+".cfg"),
          ("edge","haproxy",variant,"closed.map","closed.map"),
          ("idp","authelia","idp","configuration.json","configuration.json")]:
            if private_only and role=="idp":continue
            root=Path(f"/proc/{p[cid][0]}/root")
            native=root/rt.ROOT.lstrip("/")/"current"/filename
            expected=self.a.path(role,self.m["key"],var)/filename
            h.check(native.stat()==expected.stat() and sha(file_bytes(native,0,0o600,1048576))==self.m["hashes"][hash_name],
                    "mounted_generation_changed")
        for name,want in self.m["inputs"].items():
            native=Path(f"/proc/{p['haproxy'][0]}/root")/rt.LUA.lstrip("/")/name
            h.check(native.stat()==(self.a.root/"edge/inputs"/name).stat() and
                    sha(file_bytes(native,0,0o600,1048576))==want,"mounted_input_changed")
        for n in ("haproxy","authelia"):mount_ro(p[n][0],rt.ROOT)
        panel=p["panel"][0];status=Path(f"/proc/{panel}/status").read_text()
        u=next(line for line in status.splitlines() if line.startswith("Uid:"))
        caps=dict(line.split(":",1) for line in status.splitlines() if ":" in line)
        h.check(_UID_LINE.fullmatch(u) and [int(x) for x in u.split()[1:]]==[self.uid]*4 and
                all(int(caps[k].strip(),16)==0 for k in ("CapInh","CapPrm","CapEff","CapAmb")) and
                caps["NoNewPrivs"].strip()=="1",
                "panel_nonroot_changed")
        mount_ro(panel,HEAD,tmpfs=True)
        h.check((Path(f"/proc/{panel}/root")/HEAD.lstrip("/")).stat()==Path(HEAD).stat(),"active_directory_changed")
        if private_only:return None
        # Dedicated, root-managed file backend only in this first profile. No
        # household data is read or logged. Detect source replacement/edit by
        # inode and kernel change stamp so old group proofs cannot renew.
        cfg=h.decode(self.a.read(self.a.path("idp",self.m["key"],"idp")/"configuration.json"))
        file=cfg.get("authentication_backend",{}).get("file",{}).get("path")
        h.check(isinstance(file,str) and re.fullmatch(r"/config/[A-Za-z0-9_.-]+",file),"unreviewed_identity_backend")
        src=Path(f"/proc/{p['authelia'][0]}/root")/file.lstrip("/")
        st=src.lstat()
        h.check(stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022 and st.st_nlink==1,
                "identity_file_unsafe")
        return [st.st_dev,st.st_ino,st.st_size,st.st_ctime_ns,st.st_mtime_ns]

    def snapshot(self,gate):
        roles=self.role_snapshot()
        source=self._files()
        worker,stamp=self.worker(gate)
        values=[self.m["key"],roles,stamp,source]
        if self.relay is not None:
            kernel=relay.kernel_pin(self.p,roles)
            self.private_pin=h.digest([self.m["key"],roles,stamp,kernel])
            values.append(kernel)
        return h.digest(values),worker

    def private_snapshot(self,gate):
        h.check(self.relay is not None)
        roles=self.role_snapshot()
        self._files(private_only=True)
        worker,stamp=self.worker(gate)
        kernel=relay.kernel_pin(self.p,roles)
        self.private_pin=h.digest([self.m["key"],roles,stamp,kernel])
        return self.private_pin,worker

    def readback(self,raw):
        """Actual Panel mount bytes; caller also checks stable process identity."""
        p=Path(f"/proc/{self.pids['panel'][0]}/root")/HEAD.lstrip("/")/"active.json"
        h.check(file_bytes(p,0,0o644,32768)==raw,"panel_projection_changed")

    def check_panel(self,plan,raw,*,transport_check=True):
        # Only the exact current registered service and read-only mounted bytes.
        # No user credentials or full environment/DB reads.
        code=("import json,hashlib,sys;from app import config;from app.integrations import store,bridge_lease,bridge_activation;"
              "a=bridge_activation.ACTIVE;s=store.get_service(sys.argv[1]);"
              "out=[a.lease.schema,a.lease.deployment,a.networks,config.PANEL_PUBLIC_ORIGIN,"
              "config.OIDC_ISSUER_URL,sorted(config.OIDC_ADMIN_GROUPS),s['config_revision'],"
              "bridge_lease.binding_digest(s,None),hashlib.sha256(bridge_lease._read_head()).hexdigest()]")
        if self.relay is not None and transport_check:
            # The real nonroot Panel uses its own CA/SSRF/HTTP transport, no
            # credentials. This catches a private relay that only the root
            # probe can reach or which Panel does not actually trust.
            code+=("\nimport asyncio,httpx\nfrom app.integrations.upstream import upstream_client\n"
                   "async def probe():\n"
                   " async with asyncio.timeout(5):\n"
                   "  async with await upstream_client(s['base_url'],timeout=httpx.Timeout(2),limit=8192,credentials=True,request_deadline=3) as c:\n"
                   "   a=await c.get(s['base_url']+'/api/version');c.cookies.clear()\n"
                   "   b=await c.get(s['base_url']+'/api/me')\n"
                   "   d=a.json() if a.status_code==200 else {}\n"
                   "   return [a.status_code,d.get('version')==sys.argv[2]==d.get('server'),"
                   "str(d.get('repo','')).rstrip('/').lower()=='https://github.com/strange-dragon/webmusic',"
                   "b.status_code,not any(k in a.headers or k in b.headers for k in ('set-cookie','x-nasp-upstream-cookie','x-nasp-gateway-secret','remote-user'))]\n"
                   "out.append(asyncio.run(probe()))")
        code+="\nprint(json.dumps(out))"
        args=[self.sid]+([self.relay["native_version"]] if self.relay is not None else [])
        got=json.loads(self.dk(["exec","--user",str(self.uid),self.roles["panel"]["cid"],"python","-B","-c",code,*args]))
        b=plan["bindings"].get(self.sid)
        if b is None:
            h.check(self.relay is not None,"panel_binding_or_mount")
            c=self.c
            b={"config_revision":c["config_revision"],"binding_sha256":h.digest([
               "nas-panel-bridge-binding-v1",self.p["panel_origin"],self.sid,c["config_revision"],c["adapter_id"],
               c["base_url"],c["public_url"],c["visibility"],c["panel_groups"],c["credential_mode"],None])}
        expected=[2,self.p["deployment"],[self.roles["haproxy"]["ip"]+"/32"],self.p["panel_origin"],
                  self.p["issuer_origin"],sorted(self.p["admin_groups"]),b["config_revision"],b["binding_sha256"],sha(raw)]
        if self.relay is None or not transport_check:h.check(got==expected,"panel_binding_or_mount")
        else:
            h.check(isinstance(got,list) and len(got)==len(expected)+1 and got[:-1]==expected,"panel_binding_or_mount")
            h.check(got[-1] in ([200,True,True,401,True],[200,True,True,403,True]),"relay_panel_transport_unproved")

    def initial_shape(self):
        self.native.shape()
        # Runtime inspection never enumerates container secrets. Fail closed
        # on existing publicly exposed upstream/Panel/IdP or privileged peer.
        fmt="{{.HostConfig.Privileged}}|{{json .HostConfig.PortBindings}}|{{json .HostConfig.NetworkMode}}"
        for name,r in self.roles.items():
            f=self.dk(["inspect","--type","container","--format",fmt,r["cid"]]).split("|")
            h.check(len(f)==3 and f[0]=="false" and json.loads(f[2]) not in ("host","none") and
                    (name=="haproxy" or not json.loads(f[1])),"unisolated_role")
        self._panel_shape()

    def _panel_shape(self):
        rows=[s.split("|") for s in self.dk(["inspect","--type","container","--format",MOUNTS,self.roles["panel"]["cid"]]).splitlines() if s]
        h.check(all(len(r)==4 for r in rows) and [r for r in rows if r[2]==HEAD]==[["bind",HEAD,HEAD,"false"]],"panel_active_mount")
        for _,src,dst,rw in rows:
            source=Path(src).resolve();target=Path(dst)
            forbidden=[Path(x) for x in ("/var/lib/nas-panel-enrollment","/run/nas-panel-active-state","/run/nas-panel-native-admission","/run/docker.sock")]
            h.check(not any(source.is_relative_to(x) or x.is_relative_to(source) for x in forbidden) and
                    "docker.sock" not in dst and not dst.startswith("/run/nas-proxy-control") and
                    (rw=="false" or dst in ("/app/server/data","/run/nas-panel-enrollment-inbox")) and
                    not target.is_relative_to("/app/server/app") and not Path("/app/server/app").is_relative_to(target),
                    "panel_root_controls")
        # Current production image contract: Uvicorn must not trust forwarded peer rewriting.
        proc=self.dk(["inspect","--type","container","--format",PROC,self.roles["panel"]["cid"]]).split("|")
        h.check(len(proc)==3 and Path(json.loads(proc[0])).name in ("python","python3","python3.12") and
                json.loads(proc[1])==["-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8788","--forwarded-allow-ips",""],
                "panel_entrypoint")

    def _http(self,ip,port,host,method,path,*,tls=False,leaf=None,headers=None,cafile=None):
        with socket.create_connection((ip,port),timeout=min(3,self.remaining())) as raw:
            if tls:
                ctx=ssl.create_default_context(cafile=cafile)
                if hasattr(ctx,"hostname_checks_common_name"):ctx.hostname_checks_common_name=False
                with ctx.wrap_socket(raw,server_hostname=host) as sock:
                    h.check(sha(sock.getpeercert(binary_form=True))==leaf,"tls_leaf_changed")
                    return self._headers(sock,host,method,path,headers or {})
            fields=dict(headers or {})
            if path=="/api/authz/forward-auth":
                fields["X-Forwarded-For"]=raw.getsockname()[0]
            return self._headers(raw,host,method,path,fields)

    def _headers(self,sock,host,method,path,headers):
        req=f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n"
        req+="".join(k+": "+v+"\r\n" for k,v in headers.items())
        sock.settimeout(min(3,self.remaining()));sock.sendall((req+"\r\n").encode("ascii"))
        buf=bytearray()
        while b"\r\n\r\n" not in buf and len(buf)<8192:
            sock.settimeout(min(3,self.remaining()));b=sock.recv(min(4096,8192-len(buf)))
            if not b:break
            buf.extend(b)
        h.check(b"\r\n\r\n" in buf,"response_header_unproved")
        lines=bytes(buf).split(b"\r\n\r\n",1)[0].split(b"\r\n")
        status=re.fullmatch(rb"HTTP/1\.[01] (\d{3})(?: .*)?",lines[0]);h.check(status is not None,"response_status")
        fields={}
        for line in lines[1:]:
            k,sep,v=line.partition(b":");h.check(sep and re.fullmatch(rb"[A-Za-z0-9-]+",k),"response_field")
            fields.setdefault(k.lower(),[]).append(v.strip())
        return int(status[1]),fields

    def edge_http(self,origin,path,method="GET",headers=None):
        host=h.origin(origin)
        return self._http(self.roles["haproxy"]["ip"],443,host,method,path,tls=True,
                          leaf=self.p["tls_cert_sha256"],headers=headers)

    def closed(self):
        for origin,path in [(self.c["public_url"],"/"),(self.p["panel_origin"],"/api/browser-bridge/start")]:
            code,headers=self.edge_http(origin,path)
            h.check(code==503 and headers.get(b"x-nasp-generation")==[self.m["target_marker"].encode()],"closed_tls")

    def private_negative(self,worker,*,initial):
        h.check(self.relay is not None)
        ca=self.a.root/"edge/inputs/upstream-ca.pem"
        before=self._backend_counts(worker,private_only=True)[rt.RELAY_BACKEND]
        relay.root_probe(self.p,ca,self.remaining,initial=initial)
        h.check(self._backend_counts(worker,private_only=True)[rt.RELAY_BACKEND]>=before+2,"relay_backend_not_reached")
        relay.native_probe(self.p,self.pids,self.remaining)
        relay.isolation_probes(self.p,self.pids,ca,self.remaining)

    def negative(self,*,initial,private_already=False):
        if self.relay is not None:
            if not private_already:
                worker,_=self.worker("open")
                self.private_negative(worker,initial=initial)
        else:
            # Actual direct TLS native API denies an anonymous caller.
            u=urlsplit(self.c["base_url"]);code,fields=self._http(u.hostname,u.port or 443,h.tls_name(self.c["upstream_tls_name"]),
                  "GET","/api/me",tls=True,leaf=self.c["upstream_leaf_sha256"],cafile=str(self.a.root/"edge/inputs/upstream-ca.pem"))
            h.check(code in (401,403) and b"set-cookie" not in fields,"native_anonymous")
        code,fields=self.edge_http(self.c["public_url"],"/api/me",headers={"Sec-Fetch-Site":"same-origin"})
        h.check(code==403 and b"x-nasp-upstream-cookie" not in fields and b"set-cookie" not in fields,"live_forward_auth_denial")
        # A 503 here would not prove that the real auth path was reached.
        if initial:
            code,fields=self.edge_http(self.c["public_url"],"/")
            h.check(code==303 and fields.get(b"location")==[(self.p["panel_origin"]+"/bridge-launch/"+self.sid).encode()],
                    "live_launch_redirect")
            for path in ("/api/browser-bridge/status/"+self.sid,"/internal/browser-bridge/authorize"):
                code,fields=self.edge_http(self.p["panel_origin"],path)
                h.check(code==403 and b"x-nasp-upstream-cookie" not in fields,"panel_control_denial")
            code,fields=self._http(self.roles["panel"]["ip"],8788,h.origin(self.p["panel_origin"]),
                                    "HEAD","/internal/browser-bridge/authorize")
            h.check(code==403 and b"x-nasp-upstream-cookie" not in fields,"direct_broker_denial")
        # Direct actual ForwardAuth refusal from the trusted local host;
        # there is no cookie, username, secret or authenticated header.
        idp=self.roles["authelia"]["ip"]
        code,fields=self._http(idp,9091,h.origin(self.p["issuer_origin"]),"HEAD","/api/authz/forward-auth",
             headers={"X-Forwarded-Proto":"https","X-Forwarded-Host":h.origin(self.c["public_url"]),
                      "X-Forwarded-Method":"GET","X-Forwarded-URI":"/api/me"})
        h.check(code in (302,401,403) and not any(x in fields for x in (b"remote-user",b"remote-groups",b"remote-email")),
                "live_idp_unproved")

    def switch(self,worker,old,new):
        h.check(old in ("closed","open") and new in ("closed","open") and old!=new)
        h.check(self.worker(old)[0]==worker,"worker_changed_before_gate")
        self.master(f"@!{worker} set map "+rt.MAP+" release "+new)
        h.check(self.worker(new)[0]==worker,"worker_gate_unconfirmed")
