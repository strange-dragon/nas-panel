"""Concrete, dual-application CLOSED-only runtime observer and transition.

The existing release issuer requires the exact single application types.
This candidate can never open a public map, publish a positive head, or set
a private credential gate. It accepts no caller-provided runtime proof.
"""
import csv
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import urlsplit

from . import enrollment_active as deny, enrollment_host as h
from . import enrollment_dual as dual, enrollment_runtime as rt
from . import enrollment_preflight as pf, enrollment_relay_runtime as relay
from . import enrollment_release as release, enrollment_private as native_gate
from .enrollment_files import file_bytes, put
from .enrollment_transition import Artifacts, DockerEdge, PolicyMismatch, wait
from .enrollment_release_runtime import RuntimeProof, process, _ROLE_FMT, sha

QBIT_BINARY="/usr/bin/qbittorrent-nox"


class DualArtifacts(Artifacts):
    input_names=dual.INPUTS

    def _render(self,plan,p,base,inputs):
        return dual.render_closed(plan,p,base,runtime_inputs=inputs)

    def build(self,plan,p,base):
        dual.validate(p)
        m=super().build(plan,p,base)
        path=self.root/("plan-"+m["key"]+".json")
        raw=h.data(plan)
        if os.path.lexists(path):h.check(self.read(path)==raw,"dual_plan_changed")
        else:put(path,raw,0o600)
        return m

    def get(self,key,p):
        dual.validate(p)
        m=super().get(key,p)
        dual.check_inputs(p,m["inputs"])
        plan=h.decode(self.read(self.root/("plan-"+key+".json")))
        dual._bindings(plan,p)
        h.check(h.digest(plan)==m["plan_sha256"] and plan["generation"]==m["desired_generation"],"dual_plan_changed")
        return m

    def plan(self,key,p):
        self.get(key,p)
        return h.decode(self.read(self.root/("plan-"+key+".json")))


def qbit_version(raw,approved):
    # Official release-5.2.4 src/app/main.cpp displayVersion prints
    # applicationName + QBT_VERSION. Strict complete stable release only.
    h.check(isinstance(raw,str) and isinstance(approved,str) and
            re.fullmatch(r"qBittorrent v?"+re.escape(approved.removeprefix("v")),raw) is not None,
            "dual_qbit_binary_version")
    return approved.removeprefix("v")


def _version_owner(pin):
    owners=pin[3]
    h.check(len(owners)==1,"dual_qbit_listener_owner")
    stamp=owners[0];pid=stamp[0];proc=Path(f"/proc/{pid}")
    h.check(process(pid)==stamp and os.readlink(proc/"exe")==QBIT_BINARY,"dual_qbit_executable")
    binary=proc/"root"/QBIT_BINARY.lstrip("/")
    actual=(proc/"exe").stat();disk=binary.stat()
    h.check(stat.S_ISREG(disk.st_mode) and disk.st_uid==0 and not disk.st_mode&0o022 and
            (actual.st_dev,actual.st_ino,actual.st_size)==(disk.st_dev,disk.st_ino,disk.st_size),
            "dual_qbit_executable")
    return [stamp,disk.st_dev,disk.st_ino,disk.st_size,disk.st_ctime_ns,disk.st_mtime_ns]


def udp_rows(raw,port,*,ipv6=False):
    entries=[]
    for line in raw.splitlines()[1:]:
        f=line.split();h.check(len(f)>=10,"dual_udp_proc")
        addr,p=f[1].split(":")
        if int(p,16)==port:entries.append(("ipv6" if ipv6 else relay._ipv4(addr),int(f[9])))
    return entries


def _udp_listener(pid,ip,port,owner):
    root=Path(f"/proc/{pid}");rows=udp_rows(relay._proc_read(root/"net/udp",1048576),port)
    if (root/"net/udp6").exists():rows+=udp_rows(relay._proc_read(root/"net/udp6",1048576),port,ipv6=True)
    h.check(0<len(rows)<=8 and len(set(rows))==len(rows) and all(a==ip and n>0 for a,n in rows),"dual_qbit_udp_data_listener")
    own=Path(f"/proc/{owner[0]}/fd")
    expected={f"socket:[{n}]" for _,n in rows};seen=set()
    with os.scandir(own) as it:
        for i,f in enumerate(it,1):
            h.check(i<=8192,"relay_fd_bound")
            try:value=os.readlink(f.path)
            except FileNotFoundError:continue
            if value in expected:seen.add(value)
    h.check(seen==expected and process(owner[0])==owner,"dual_qbit_udp_data_owner")
    return [ip,port,sorted(n for _,n in rows),owner]


def _relay_projection(p,pids):
    # Exact subset of an already independently checked 5-role topology;
    # used only for the established native HTTP relay kernel/probe helpers.
    c={k:v for k,v in p["candidates"][0].items() if k!="upstream_ca_sha256"}
    one={k:v for k,v in p.items() if k not in ("managed_profile","candidates")}
    one["candidates"]=[c];h.validate(one)
    roles={k:pids[k] for k in p["roles"]};roles["app"]=pids["webmusic"]
    return one,roles


def kernel_pin(p,pids):
    dual.validate(p)
    h.check(set(pids)==set(p["roles"])|{"webmusic","qbittorrent"},"dual_role_set")
    nets=[]
    for name,stamp in sorted(pids.items()):
        h.check(process(stamp[0])==stamp,"dual_process_changed");relay.caps(stamp[0])
        nets.append(Path(f"/proc/{stamp[0]}/ns/net").stat().st_ino)
    h.check(len(set(nets))==5,"dual_shared_namespace")
    out=[nets]
    for c in p["candidates"]:
        adapter=c["adapter_id"];pid=pids[adapter][0]
        if h.native_transport(c) is not None:
            one,roles=_relay_projection(p,pids)
            out.append(relay.kernel_pin(one,roles))
            continue
        n=dual.direct_network(c);port=urlsplit(c["base_url"]).port or 443
        listening=relay.listener(pid,c["role"]["ip"],port)
        route=relay.native_route(relay._proc_read(Path(f"/proc/{pid}/net/route"),65536),n)
        info=[adapter,listening,route]
        if adapter=="qbittorrent":
            exe=_version_owner(listening);info.append(exe)
            if (q:=n["p2p"]) is not None:
                data=relay.listener(pid,n["egress"]["ip"],q["port"])
                h.check(data[3]==[exe[0]],"dual_qbit_tcp_data_owner")
                info.extend([data,_udp_listener(pid,n["egress"]["ip"],q["port"],exe[0])])
        out.append(info)
    h.check(all(process(v[0])==v for v in pids.values()),"dual_process_changed")
    return out


def health_rows(raw,p,plan,*,private=True):
    rows=list(csv.DictReader(raw.strip().removeprefix("# ").splitlines()))
    expected={}
    for c in p["candidates"]:
        sid=c["service_id"]
        if sid in plan["bindings"]:
            expected["be_nasp_"+sid]="L7OK" if h.native_transport(c) is not None else "L6OK"
    if private and h.native_transport(p["candidates"][0]) is not None:expected[rt.RELAY_BACKEND]="L7OK"
    out={}
    for name,mode in expected.items():
        v=[r for r in rows if r.get("pxname")==name and r.get("svname")=="application"]
        h.check(len(v)==1 and v[0].get("status")=="UP" and v[0].get("check_status")==mode,"dual_native_backend_unready")
        out[name]=int(v[0]["stot"])
    return out


class DualDockerEdge(DockerEdge):
    def __init__(self,p,a,*,run=pf.docker):
        dual.validate(p);h.check(type(a) is DualArtifacts)
        super().__init__(p,a,run=run)

    def _pinned(self):
        dual.readback(self.p,run=self.run)

    def _master_allowed(self,command):
        return super()._master_allowed(command) or (h.native_transport(self.p["candidates"][0]) is not None and
                re.fullmatch(r"@![1-9][0-9]* show table "+re.escape(rt.RELAY_TABLE),command))

    def private_empty(self,marker,w):
        if h.native_transport(self.p["candidates"][0]) is not None:
            h.check(self.worker(marker)==w,"dual_worker_changed")
            h.check(native_gate.parse_table(self.master(f"@!{w} show table {rt.RELAY_TABLE}")) is None,"dual_private_gate_not_empty")
            h.check(self.worker(marker)==w,"dual_worker_changed")

    def _closed_routes(self):
        out=[(h.origin(c["public_url"]),"/") for c in self.p["candidates"]]
        out.append((h.origin(self.p["panel_origin"]),"/api/browser-bridge/start"))
        return out

    def prove_idp_policy(self,plan):
        import secrets
        dual._bindings(plan,self.p)
        outsider="nasp-probe-"+secrets.token_hex(8)
        def check(url,g,want):
            out=self.run(["exec",self.idp,"authelia","access-control","check-policy","--config",rt.IDP_CFG,
                          "--url",url,"--username","nasp-policy-probe","--groups",g])
            matches=[m[1] for line in out.splitlines() if (m:=re.fullmatch(
                r"The policy '(deny|bypass|one_factor|two_factor)' .*will be applied to this request.*",line.strip()))]
            h.check(len(matches)==1,"idp_policy_answer_uncertain")
            if matches[0]!=want:raise PolicyMismatch("dual_idp_policy_mismatch")
        all_groups=set().union(*(set(c["allowed_groups"]) for c in self.p["candidates"]))
        for c in self.p["candidates"]:
            entry=plan["bindings"].get(c["service_id"])
            allowed=set(entry["edge_groups"]) if entry is not None else set()
            for g in sorted(all_groups|{outsider}):
                check(c["public_url"]+"/",g,"two_factor" if g in allowed else "deny")
        for g in self.p["admin_groups"]:
            check(self.p["panel_origin"]+"/api/browser-bridge/start",g,"two_factor" if plan["bindings"] else "deny")
        check(self.p["panel_origin"]+"/api/auth/callback",outsider,"deny")

    def verify_upstream(self):
        dual.verify_upstreams(self.p,self.a.root/"edge/inputs")


class DualRuntimeProof(RuntimeProof):
    """Actual only. Positive commands are deliberately not in its allowlist."""
    def __init__(self,p,a,m,uid,seconds=120):
        dual.validate(p)
        h.check(type(a) is DualArtifacts and os.getresuid()==(0,0,0),"root_dual_required")
        h.integer(uid,1,2**31-1)
        self.p,self.a,self.m,self.uid=p,a,m,uid
        self.until=time.monotonic()+seconds
        self.c=p["candidates"][0];self.sid=self.c["service_id"]
        self.relay=h.native_transport(self.c)
        self.roles=p["roles"]|{c["adapter_id"]:c["role"] for c in p["candidates"]}
        self.native=DualDockerEdge(p,a,run=self.dk)
        self.pids={};self.private_pin=None;self.private_mutation_uncertain=False
        self.kernel=None

    def master(self,command):
        # Base master verifies root-owned UDS and SO_PEERCRED, but its positive
        # operations remain strictly FORBIDDEN in this dual candidate.
        h.check(not re.search(r"\bset (?:table|map)\b",command) or
                re.fullmatch(r"@![1-9][0-9]* set map "+re.escape(rt.MAP)+r" release closed",command),
                "dual_positive_command_forbidden")
        return super().master(command)

    def role_snapshot(self):
        dual.readback(self.p,run=self.dk)
        order=sorted(self.roles);expected=dual.role_networks(self.p)
        rows=self.dk(["inspect","--type","container","--format",_ROLE_FMT,*[self.roles[k]["cid"] for k in order]]).splitlines()
        h.check(len(rows)==len(order),"dual_role_readback")
        out={}
        for name,line in zip(order,rows,strict=True):
            r=self.roles[name];f=line.split("|")
            h.check(len(f)==7 and f[:5]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true"] and
                    pf._network_pairs(f[5])==expected[r["cid"]],"dual_role_changed")
            out[name]=process(int(f[6]))
        self.pids=out
        return out

    def initial_shape(self):
        self.native.shape()
        self._panel_shape()

    def snapshot(self,gate,*,variant="target"):
        roles=self.role_snapshot();source=self._files(variant=variant)
        w,stamp=self.worker(gate,variant=variant)
        self.kernel=kernel_pin(self.p,roles)
        return h.digest([self.m["key"],roles,stamp,source,self.kernel]),w

    def closed(self,*,variant="target"):
        routes=[(c["public_url"],"/") for c in self.p["candidates"]]
        routes += [(self.p["panel_origin"],"/api/browser-bridge/start"),
                   (self.p["panel_origin"],"/internal/browser-bridge/authorize")]
        for origin,path in routes:
            status,headers=self.edge_http(origin,path)
            h.check(status==503 and headers.get(b"x-nasp-generation")==[self.m[variant+"_marker"].encode()],"dual_public_gate_not_closed")

    def _table_empty(self,w):
        if self.relay is not None:
            h.check(native_gate.entry(self,w) is None,"dual_private_gate_not_empty")

    def check_panel(self,plan,raw,*,transport_check=True):
        return self._panel_readback(plan,raw,private_open=False)

    def _panel_readback(self,plan,raw,*,private_open=False):
        # Exact two configured service identities, no credential/user record.
        code=("import asyncio,json,hashlib,sys,httpx;from app import config;"
              "from app.integrations import store,bridge_lease,bridge_activation;"
              "from app.integrations.upstream import upstream_client;"
              "a=bridge_activation.ACTIVE;"
              "out=[a.lease.schema,a.lease.deployment,a.networks,config.PANEL_PUBLIC_ORIGIN,"
              "config.OIDC_ISSUER_URL,sorted(config.OIDC_ADMIN_GROUPS),hashlib.sha256(bridge_lease._read_head()).hexdigest()]\n"
              "async def probe():\n"
              " async with asyncio.timeout(9):\n"
              "  rows=[]\n"
              "  for sid,ver,path,version in json.loads(sys.argv[1]):\n"
              "   s=store.get_service(sid)\n"
              "   row=[s['config_revision'],bridge_lease.binding_digest(s,ver)]\n"
              "   async with await upstream_client(s['base_url'],timeout=httpx.Timeout(2),limit=8192,credentials=True,request_deadline=4) as c:\n"
              "    r=await c.get(s['base_url']+path)\n"
              "    row += [r.status_code,not any(k in r.headers for k in ('set-cookie','remote-user','remote-groups','remote-email','x-nasp-upstream-cookie','x-nasp-gateway-secret'))]\n"
              "    if version is not None:\n"
              "     v=await c.get(s['base_url']+'/api/version');d=v.json() if v.status_code==200 else {}\n"
              "     row += [v.status_code==200 and d.get('version')==version==d.get('server') and str(d.get('repo','')).rstrip('/').lower()=='https://github.com/strange-dragon/webmusic' and 'set-cookie' not in v.headers]\n"
              "   rows.append(row)\n"
              "  return rows\n"
              "out.append(asyncio.run(probe()));print(json.dumps(out))")
        args=[];expected=[]
        for c in self.p["candidates"]:
            path="/api/v2/app/version" if c["adapter_id"]=="qbittorrent" else "/api/me"
            version=h.native_transport(c)["native_version"] if h.native_transport(c) is not None and private_open else None
            args.append([c["service_id"],c["qbit_version"],path,version])
            vector=["nas-panel-bridge-binding-v1",self.p["panel_origin"],c["service_id"],c["config_revision"],
                    c["adapter_id"],c["base_url"],c["public_url"],c["visibility"],c["panel_groups"],c["credential_mode"],c["qbit_version"]]
            expected.append([c["config_revision"],h.digest(vector)])
        got=json.loads(self.dk(["exec","--user",str(self.uid),self.roles["panel"]["cid"],"python","-B","-c",code,json.dumps(args)]))
        prefix=[2,self.p["deployment"],[self.roles["haproxy"]["ip"]+"/32"],self.p["panel_origin"],
                self.p["issuer_origin"],sorted(self.p["admin_groups"]),sha(raw)]
        h.check(isinstance(got,list) and len(got)==8 and got[:-1]==prefix and isinstance(got[-1],list) and len(got[-1])==2,
                "dual_panel_binding_or_mount")
        for row,want,c in zip(got[-1],expected,self.p["candidates"],strict=True):
            relay_c=h.native_transport(c) is not None
            allowed=(503,) if relay_c and not private_open else (401,403)
            h.check(isinstance(row,list) and len(row)==(5 if relay_c and private_open else 4) and row[:2]==want and row[2] in allowed and row[3] is True and
                    (not(relay_c and private_open) or row[4] is True),
                    "dual_panel_transport_unproved")

    def _native_probes(self,w,plan,*,initial=True,parallel=False):
        if initial:self.native.verify_upstream()
        for c in self.p["candidates"]:
            product=c["adapter_id"]
            ca=self.a.root/"edge/inputs"/dual.CA_FILES[product]
            if h.native_transport(c) is not None:
                one,roles=_relay_projection(self.p,self.pids)
                before=health_rows(self.master(f"@!{w} show stat"),self.p,plan)[rt.RELAY_BACKEND]
                relay.root_probe(one,ca,self.remaining,initial=initial)
                h.check(health_rows(self.master(f"@!{w} show stat"),self.p,plan)[rt.RELAY_BACKEND]>=before+2,
                        "dual_relay_backend_not_reached")
                relay.native_probe(one,roles,self.remaining)
                relay.isolation_probes(one,roles,ca,self.remaining)
                continue
            n=dual.direct_network(c);port=urlsplit(c["base_url"]).port or 443
            vals=relay.ns_probe(self.pids["haproxy"][0],["native-tls",n["edge_ip"],c["role"]["ip"],str(port),
                         c["upstream_tls_name"],c["upstream_leaf_sha256"],str(ca),product],self.remaining,dual=True)
            h.check(isinstance(vals,list) and len(vals)==2,"dual_native_tls_unproved")
            if product=="qbittorrent":
                h.check(all(relay.refused(v) for v in vals),"dual_qbit_anonymous_not_denied")
                pin=relay.listener(self.pids[product][0],c["role"]["ip"],port)
                before=_version_owner(pin)
                actual=self.dk(["exec",c["role"]["cid"],QBIT_BINARY,"--version"])
                qbit_version(actual,c["qbit_version"])
                h.check(_version_owner(relay.listener(self.pids[product][0],c["role"]["ip"],port))==before,
                        "dual_qbit_executable_changed")
            else:
                ver=vals[0].get("version")
                h.check(isinstance(ver,str) and relay.version_ok(vals[0],ver) and relay.refused(vals[1]),"dual_webmusic_anonymous_unproved")
        # Verify actual cross-application/identity network refusal, not merely
        # Docker metadata. Source binds are the reviewed endpoint IPs.
        apps=self.p["candidates"];tasks=[]
        for i,c in enumerate(apps):
            other=apps[1-i]
            port=h.native_transport(other)["native_port"] if h.native_transport(other) is not None else (urlsplit(other["base_url"]).port or 443)
            sources=[(self.pids[c["adapter_id"]][0],c["role"]["ip"]),(self.pids["authelia"][0],self.roles["authelia"]["ip"])]
            n=h.native_transport(c) or dual.direct_network(c)
            if n["egress"] is not None:sources.append((self.pids[c["adapter_id"]][0],n["egress"]["ip"]))
            for pid,src in sources:
                tasks.append((pid,["tcp-denied",src,other["role"]["ip"],str(port)],True,True,"dual_cross_link_reachable"))
            if n["egress"] is not None:
                eg=n["egress"];mgmt_port=h.native_transport(c)["native_port"] if h.native_transport(c) is not None else (urlsplit(c["base_url"]).port or 443)
                tasks.append((None,["tcp-denied",eg["gateway_ip"],eg["ip"],str(mgmt_port)],True,True,"dual_egress_native_management_exposed"))
                if c["adapter_id"]=="qbittorrent" and n["p2p"] is not None:
                    tasks.append((None,["tcp-reachable",eg["gateway_ip"],eg["ip"],str(n["p2p"]["port"])],True,False,"dual_qbit_data_unreachable"))
        if self.relay is not None:
            # The other application (qBit), including its optional egress,
            # cannot access the reviewed Panel-private TLS relay at all as
            # a credential channel; exact root anonymous probe is separate.
            c=apps[1];n=dual.direct_network(c);u=urlsplit(apps[0]["base_url"])
            ca=self.a.root/"edge/inputs"/dual.CA_FILES["webmusic"]
            sources=[c["role"]["ip"]]+([n["egress"]["ip"]] if n["egress"] is not None else [])
            args=[u.hostname,str(u.port),f"{u.hostname}:{u.port}",apps[0]["upstream_tls_name"],apps[0]["upstream_leaf_sha256"],str(ca)]
            for src in sources:
                tasks.append((self.pids["qbittorrent"][0],["relay-isolated",src,*args],False,None,"dual_qbit_private_relay_reachable"))
        def run(task):
            pid,args,dual_probe,blocked,reason=task
            res=relay.ns_probe(pid,args,self.remaining,dual=dual_probe)
            if blocked is None:
                h.check(len(res)==1 and (res[0]=={"blocked":True} or
                        (res[0].get("status")==403 and relay._noauth(res[0]))),reason)
            else:h.check(res==[{"blocked":blocked}],reason)
        if parallel:
            from concurrent.futures import ThreadPoolExecutor
            # At most three temporary subprocesses. Still actual bounded
            # reads of every reviewed source, no inter-renewal cache.
            with ThreadPoolExecutor(max_workers=3) as executor:
                list(executor.map(run,tasks))
        else:
            for task in tasks:run(task)

    def closed_readback(self,plan,raw,*,variant="target",deny_unexpected=False):
        dual._bindings(plan,self.p)
        h.check(h.digest(plan)==self.m["plan_sha256"] and not h.decode(raw)["services"],"dual_nonempty_or_changed")
        self.initial_shape()
        try:pin,w=self.snapshot("closed",variant=variant)
        except ValueError as exc:
            if str(exc)=="worker_gate" and deny_unexpected:
                # A known open worker can only be closed, never accepted.
                _,w=self.snapshot("open",variant=variant)
                self.master(f"@!{w} set map "+rt.MAP+" release closed")
                self.closed(variant=variant)
                if self.relay is not None:native_gate._clear(self,w)
            raise
        self.closed(variant=variant)
        if self.relay is not None and native_gate.entry(self,w) is not None:
            if deny_unexpected:native_gate._clear(self,w)
            raise ValueError("dual_unexpected_private_entry")
        self.native.run_health();self.native.prove_idp_policy(plan)
        # Staged target backends and independent relay health must actually be UP.
        wait(lambda:health_rows(self.master(f"@!{w} show stat"),self.p,plan),seconds=25)
        before=health_rows(self.master(f"@!{w} show stat"),self.p,plan)
        self.check_panel(plan,raw)
        if self.relay is not None:
            h.check(health_rows(self.master(f"@!{w} show stat"),self.p,plan)[rt.RELAY_BACKEND]==before[rt.RELAY_BACKEND],
                    "dual_panel_relay_gate_bypassed")
        self._native_probes(w,plan)
        self.readback(raw);self.closed(variant=variant);self._table_empty(w)
        h.check(self.snapshot("closed",variant=variant)==(pin,w),"dual_runtime_changed")
        self.remaining()
        return {"worker":w,"idp_pid":self.pids["authelia"][0],"runtime_pin":pin}


def _root(con,p,a,uid):
    dual.validate(p);deny.root_context(con)
    h.check(type(a) is DualArtifacts and a.root==deny._STATE/"runtime" and a.uid==0 and os.getresuid()==(0,0,0),"root_dual_required")
    h.integer(uid,1,2**31-1)
    q=native_gate.scope(con)
    h.check(release.block(con) is None and not os.path.lexists(native_gate.CURRENT) and
            (q is None or (q["phase"]=="disabled" and q["policy_sha256"]==h.digest(p))),"dual_no_single_lineage_migration")
    h.check(not con.execute("SELECT 1 FROM sqlite_master WHERE name IN ('auto_apply_scope','boot_recovery_scope')").fetchone(),"dual_no_single_lineage_migration")
    release._authority(con,p)


def _note(a,stage,**data):
    put(a.root/"transition.json",h.data({"version":1,"profile":dual.PROFILE,"stage":stage,"active":False,**data}),0o600)


def verify_seed(con,p,a,uid):
    _root(con,p,a,uid)
    h.check(not os.path.lexists(a.root/"transition.json"),"dual_prior_transition")
    plan=h.render(con,p);key,variant=a.current("edge");m=a.get(key,p)
    h.check(variant=="hold" and not plan["bindings"] and plan["generation"]==0==m["desired_generation"] and
            m["plan_sha256"]==h.digest(plan),"dual_seed_mismatch")
    deny.withdraw_for_policy(con,p)
    try:
        proof=DualRuntimeProof(p,a,m,uid)
        facts=proof.closed_readback(plan,release._read(release.HEAD,0o644),variant="hold",deny_unexpected=True)
        _note(a,"dual_seed_verified",target=key,**facts)
        return {"state":"dual_seed_verified","active":False,"production_enable":False}
    except BaseException:
        _note(a,"dual_uncertain",target=key,failed_phase="seed_proof")
        raise


def prove_closed(con,p,a,uid):
    _root(con,p,a,uid)
    j=release._journal(a);key,var=a.current("edge")
    h.check(j["profile"]==dual.PROFILE and j["stage"] in ("dual_seed_verified","dual_closed_installed") and j["target"]==key,
            "dual_prior_transition")
    m=a.get(key,p);plan=a.plan(key,p)
    fact=DualRuntimeProof(p,a,m,uid).closed_readback(plan,release._read(release.HEAD,0o644),variant=var)
    return {"state":"dual_closed_proved","generation":plan["generation"],"active":False,"production_enable":False,**fact}


def apply_closed(con,p,a,generation,plan_sha,key,uid):
    _root(con,p,a,uid)
    plan=h.render(con,p);m=a.get(h.match(key,h.HASH),p)
    h.check(generation==plan["generation"]==m["desired_generation"] and h.digest(plan)==h.match(plan_sha,h.HASH)==m["plan_sha256"] and
            file_bytes(deny._STATE/"desired.json",0,0o600,1048576)==h.data(plan),"dual_desired_changed")
    j=release._journal(a);prior_key,prior_var=a.current("edge");old=a.get(prior_key,p)
    h.check(j["profile"]==dual.PROFILE and j["stage"] in ("dual_seed_verified","dual_closed_installed") and j["target"]==prior_key,
            "dual_prior_transition")
    h.check(key!=prior_key,"dual_already_installed")
    # Every managed public route and independent relay gate must be closed
    # before the shared HAProxy/IdP structural maintenance. No positive issue.
    deny.withdraw_for_policy(con,p)
    driver=DualDockerEdge(p,a)
    phase="prior_proof"
    try:
        old_plan=a.plan(prior_key,p)
        prior=DualRuntimeProof(p,a,old,uid).closed_readback(old_plan,release._read(release.HEAD,0o644),variant=prior_var,deny_unexpected=True)
        h.check(prior["worker"]==j["worker"] and prior["idp_pid"]==j["idp_pid"],"dual_prior_worker_changed")
        driver.native_validate_edge(key,"hold",m);driver.native_validate_edge(key,"target",m);driver.native_validate_idp(key,m)
        phase="global_close_intent";_note(a,"dual_close_intent",target=key,previous=prior_key)
        hold=driver.reload(m,"hold")
        h.check(hold!=prior["worker"],"dual_hold_worker_not_replaced")
        driver.private_empty(m["hold_marker"],hold)
        phase="hold_proved";_note(a,"dual_hold_proved",target=key,worker=hold)
        phase="idp_restart_intent";_note(a,"dual_idp_restart_intent",target=key,worker=hold)
        ident=driver.restart_idp(m)
        phase="idp_policy";driver.prove_idp_policy(plan);h.check(driver.observe_edge(m,"hold")==hold,"dual_hold_changed")
        driver.private_empty(m["hold_marker"],hold)
        phase="target_reload_intent";_note(a,"dual_target_reload_intent",target=key,worker=hold,idp_pid=ident)
        w=driver.reload(m,"target")
        h.check(w!=hold,"dual_target_worker_not_replaced")
        driver.private_empty(m["target_marker"],w)
        phase="target_proof"
        facts=DualRuntimeProof(p,a,m,uid).closed_readback(plan,release._read(release.HEAD,0o644),deny_unexpected=True)
        h.check(facts["worker"]==w and facts["idp_pid"]==ident and release._authority(con,p)==generation,
                "dual_target_changed")
        _note(a,"dual_closed_installed",target=key,**facts)
        return {"state":"dual_closed_installed","generation":generation,"active":False,"production_enable":False}
    except BaseException:
        # Prior independent empty head remains the deny. Never issue another
        # reload or restart after an ambiguous external mutation.
        _note(a,"dual_uncertain",target=key,failed_phase=phase)
        raise
