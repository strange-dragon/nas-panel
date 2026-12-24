"""Read-only setup planning for the dedicated, single-webMusic profile.

This is not a Compose editor, installer, migration, or authorization issuer.
The only Docker operations are exact bounded reads and one nonroot read-only
Panel catalog query. Expected endpoint addresses of Created containers are
explicitly NOT runtime proof. Full running preflight/enrollment still applies.
"""
from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import unicodedata

from . import enrollment_host as h
from . import enrollment_runtime as rt
from . import enrollment_transition as tr
from . import enrollment_preflight as pf
from .enrollment_files import secure_parents, directory, file_bytes, syncdir

STATE = Path("/var/lib/nas-panel-enrollment")
ROLE_NAMES = {"haproxy", "authelia", "panel", "webmusic"}
INPUT_NAMES = set(tr.INPUTS)
CERT_NAMES = {"public_cert", "upstream_cert"}
FILES = INPUT_NAMES | CERT_NAMES | {"idp_base"}
RELAY = "edge_private_tls_to_http"
DIRECT = "direct_https"
PANEL_BINDINGS = {
    "/run/nas-panel-enrollment": "false",
    "/run/nas-panel-enrollment-inbox": "true",
    "/run/nas-panel-active": "false",
}
ROLE_FMT = ('{{.Id}}|{{.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|'
            '{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Status}}|'
            '{{.State.Running}}|{{.State.Pid}}|{{index .Config.Labels "com.docker.compose.project.config_files"}}|'
            '{{index .Config.Labels "com.docker.compose.project.working_dir"}}|'
            '{{index .Config.Labels "com.docker.compose.config-hash"}}')
# Moby 29+ typed inspect fields use netip.Addr: an unset address stringifies
# as "invalid IP" but marshals to the same JSON empty string as older Engines.
# Encode only these address scalars, not the complete inspect (may hold secrets).
NETWORKS_FMT = ('{{range $name,$v := .NetworkSettings.Networks}}{{$name}}|{{$v.NetworkID}}|'
                '{{if $v.IPAMConfig}}{{json $v.IPAMConfig.IPv4Address}}{{else}}null{{end}}|'
                '{{if $v.IPAMConfig}}{{json $v.IPAMConfig.IPv6Address}}{{else}}null{{end}}|'
                '{{json $v.IPAddress}}|{{json $v.GlobalIPv6Address}};{{end}}')
IMAGE_FMT = "{{.Id}}|{{.Os}}|{{.Architecture}}"
NETWORK_FMT = ('{{.Id}}|{{.Name}}|{{.Driver}}|{{.Scope}}|{{.Internal}}|{{.EnableIPv6}}|'
               '{{json .IPAM.Config}}|{{range $id,$v := .Containers}}{{$id}}={{$v.IPv4Address}},{{$v.IPv6Address}};{{end}}')
PANEL_ARGS = ["-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8788","--forwarded-allow-ips",""]
# Scope-limited, fixed SQL; no app imports (config.py may create a data dir),
# no credential columns, arbitrary statements, token/password or account reads.
CATALOG_QUERY = """import json, os, pathlib, sqlite3, sys
# A hidden mounted dotenv may change the real path; do not guess a DB.
if pathlib.Path("/app/server/.env").exists(): raise ValueError("nonstandard dotenv")
path=pathlib.Path(os.environ.get("AUTH_DB_PATH","").strip() or "/app/server/data/auth.sqlite3")
if not path.is_absolute(): raise ValueError("absolute DB required")
with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2) as db:
 db.execute("PRAGMA query_only=ON")
 db.execute("PRAGMA trusted_schema=OFF")
 rows=db.execute("SELECT id,sso_revision,name,adapter_id,base_url,public_url,visibility,allowed_groups_json,credential_mode FROM services WHERE adapter_id=? AND public_url=? LIMIT 2",("webmusic",sys.argv[1])).fetchall()
print(json.dumps(rows,ensure_ascii=True))
"""


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _path(value):
    h.check(isinstance(value,str) and 0<len(value)<=1024 and not any(unicodedata.category(c)[0]=="C" for c in value)
            and not value.startswith("//") and "|" not in value and "," not in value, "unsafe_setup_path")
    p=Path(value)
    h.check(p.is_absolute() and str(p)==value and ".." not in p.parts and p!=Path("/"),"unsafe_setup_path")
    return p


def _read_root(value,*,private=True,limit=1048576):
    p=_path(value);secure_parents(p)
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    with os.fdopen(fd,"rb") as f:
        before=os.fstat(fd)
        h.check(stat.S_ISREG(before.st_mode) and before.st_uid==0 and before.st_nlink==1 and
                stat.S_IMODE(before.st_mode) in ((0o600,) if private else (0o600,0o644)) and
                0<before.st_size<=limit,"untrusted_setup_file")
        raw=f.read(limit+1);after=os.fstat(fd)
    h.check(len(raw)==before.st_size==after.st_size and before.st_ctime_ns==after.st_ctime_ns,"setup_file_changed")
    return raw


def _root_dir(value):
    p=_path(value);secure_parents(p)
    st=p.lstat()
    h.check(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,"untrusted_setup_directory")


def _fresh():
    # A plan is not authorization to overwrite an existing authority/profile.
    # Runtime-init's empty private directory layout is allowed.
    for p in (STATE/"authority.sqlite",STATE/"runtime"/"edge"/"current",
              STATE/"runtime"/"idp"/"current",STATE/"runtime"/"transition.json",
              Path("/run/nas-panel-active/active.json"),
              Path("/run/nas-panel-active-state/current.json"),Path("/run/nas-panel-native-admission/current.json")):
        h.check(not os.path.lexists(p),"setup_existing_lineage_requires_review")


def _id(value,allocate):
    if value is None:
        h.check(allocate,"setup_missing_identifier")
        return secrets.token_hex(16)
    return h.match(value,h.HEX)


def _image(value):
    # Only Docker image references, never command flags, transport URLs or shell.
    return h.match(value,r"[a-z0-9][a-z0-9._/-]{0,190}(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@sha256:[a-f0-9]{64})?")


def _network(spec):
    h.obj(spec,"name subnet gateway")
    h.match(spec["name"],h.NAME)
    net=ipaddress.IPv4Network(spec["subnet"])
    h.check(str(net)==spec["subnet"] and net.prefixlen<31 and
            any(net.subnet_of(n) for n in map(ipaddress.IPv4Network,("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"))),
            "setup_ipv4_subnet")
    gateway=ipaddress.IPv4Address(h.private_v4(spec["gateway"]))
    h.check(gateway in net and gateway not in (net.network_address,net.broadcast_address),"setup_gateway")
    return net


def expected_base(q):
    relay=q["profile"]==RELAY
    r=q["roles"]["haproxy" if relay else "webmusic"]["addresses"]
    ip=r["identity"];port=19765 if relay else q["candidate"]["native_port"]
    return f"https://{ip}"+(f":{port}" if port!=443 else "")


def normalize(request,*,allocate=False):
    q=copy.deepcopy(request)
    h.obj(q,"version profile deployment panel_uid panel_origin issuer_origin admin_groups roles networks candidate files idp_data_dir")
    h.integer(q["version"],1,1)
    h.check(q["profile"] in (DIRECT,RELAY),"setup_unsupported_profile")
    relay=q["profile"]==RELAY
    q["deployment"]=_id(q["deployment"],allocate)
    h.integer(q["panel_uid"],1,h.MAXREV)
    ph,ih=h.origin(q["panel_origin"]),h.origin(q["issuer_origin"])
    h.check(ph!=ih and ph.split(".",1)[1]==ih.split(".",1)[1],"setup_sibling_origins")
    admin=h.groups(q["admin_groups"],1)
    roles=q["roles"]
    h.check(isinstance(roles,dict) and set(roles)==ROLE_NAMES,"setup_single_webmusic")
    networks=q["networks"];names=set(networks) if isinstance(networks,dict) else set()
    h.check(names in ({"identity","app"},{"identity","app","egress"}) if relay else names=={"identity"},"setup_network_roles")
    nets={k:_network(v) for k,v in networks.items()}
    h.check(len({v["name"] for v in networks.values()})==len(nets) and all(
        not n.overlaps(m) for k,n in nets.items() for j,m in nets.items() if j!=k),"setup_network_overlap")
    expected={k:{"identity"} for k in ROLE_NAMES}
    if relay:
        expected["haproxy"]={"identity","app"}
        expected["webmusic"]={"app"}|({"egress"} if "egress" in nets else set())
    seen=set()
    projects={}
    for name,r in roles.items():
        h.obj(r,"compose_project compose_service compose_files working_dir image_ref addresses")
        pair=(h.match(r["compose_project"],h.NAME),h.match(r["compose_service"],h.NAME))
        h.check(pair not in seen,"setup_duplicate_role");seen.add(pair)
        _image(r["image_ref"]);_path(r["working_dir"])
        files=r["compose_files"]
        h.check(isinstance(files,list) and 1<=len(files)<=4 and len(set(files))==len(files),"setup_compose_files")
        for f in files:
            path=_path(f)
            h.check(path.is_relative_to(_path(r["working_dir"])),"setup_compose_outside_project")
        identity=(tuple(files),r["working_dir"])
        h.check(projects.setdefault(pair[0],identity)==identity,"setup_project_files_disagree")
        addresses=r["addresses"]
        h.check(isinstance(addresses,dict) and set(addresses)==expected[name],"setup_role_networks")
        for key,value in addresses.items():
            ip=ipaddress.IPv4Address(h.private_v4(value))
            n=nets[key]
            h.check(ip in n and ip not in (n.network_address,n.broadcast_address,ipaddress.IPv4Address(networks[key]["gateway"])),"setup_static_ip")
    all_ips=[ip for r in roles.values() for ip in r["addresses"].values()]
    h.check(len(set(all_ips))==len(all_ips),"setup_duplicate_ip")
    c=q["candidate"]
    h.obj(c,"candidate_id public_url allowed_groups upstream_tls_name native_port native_version"+
          (" allow_reenroll" if isinstance(c,dict) and "allow_reenroll" in c else ""))
    h.check(type(c.get("allow_reenroll",False)) is bool,"invalid_reenroll_policy")
    c["candidate_id"]=_id(c["candidate_id"],allocate)
    ah=h.origin(c["public_url"]);hn=h.tls_name(c["upstream_tls_name"])
    h.check(ah not in (ph,ih) and ah.split(".",1)[1]==ph.split(".",1)[1] and hn not in (ph,ih,ah),"setup_origins")
    h.check(set(admin)<=set(h.groups(c["allowed_groups"],1)),"setup_group_scope")
    if relay:
        h.integer(c["native_port"],7654,7654)
        h.match(c["native_version"],r"[0-9]{1,3}[.][0-9]{1,3}[.][0-9]{1,3}-web")
    else:
        h.integer(c["native_port"],1,65535)
        h.check(c["native_version"] is None,"setup_direct_version_hint_not_proof")
    h.check(isinstance(q["files"],dict) and set(q["files"])==FILES,"setup_input_files")
    for p in q["files"].values():_path(p)
    h.check(len(set(q["files"].values()))==len(FILES),"setup_duplicate_file")
    _path(q["idp_data_dir"])
    return q


def _cert(raw,*,ip=None,name=None,hosts=None):
    # Review exact on-disk leaf, never accept a first live untrusted peer.
    # Real TLS handshakes/chain validation are still required AFTER startup.
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    import datetime
    m=re.search(br"-----BEGIN CERTIFICATE-----\s+.+?\s+-----END CERTIFICATE-----",raw,re.S)
    h.check(m is not None,"setup_leaf_missing")
    c=x509.load_pem_x509_certificate(m[0])
    # Cryptography current API; dates are timezone-aware.
    now=datetime.datetime.now(datetime.timezone.utc)
    h.check(c.not_valid_before_utc<=now<c.not_valid_after_utc,"setup_leaf_dates")
    san=c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    dns=[v.lower() for v in san.get_values_for_type(x509.DNSName)]
    if name is not None:
        h.check(name in dns and ipaddress.ip_address(ip) in san.get_values_for_type(x509.IPAddress),"setup_leaf_exact_san")
    if hosts is not None:
        def covers(host):
            # Only ordinary one-label DNS wildcard; no CN fallback.
            return host in dns or ("*."+host.split(".",1)[1]) in dns
        h.check(all(covers(host) for host in hosts),"setup_public_leaf_san")
    return sha(c.public_bytes(serialization.Encoding.DER))


def _file_facts(q,*,seed=False):
    hashes={}
    _root_dir(q["idp_data_dir"])
    for r in q["roles"].values():
        _root_dir(r["working_dir"])
        for path in r["compose_files"]:
            hashes[path]=sha(_read_root(path,private=False))
    raw={k:_read_root(path) for k,path in q["files"].items()}
    for k,path in q["files"].items():hashes[path]=sha(raw[k])
    base=h.decode(raw["idp_base"])
    ih=h.origin(q["issuer_origin"]);ph=h.origin(q["panel_origin"])
    h.check(isinstance(base,dict) and base.get("access_control")=={"default_policy":"deny","rules":[{"domain":ih,"policy":"deny"}]},
            "setup_shared_idp_not_supported")
    cookies=base.get("session",{}).get("cookies")
    h.check(isinstance(cookies,list) and len(cookies)==1 and cookies[0].get("name")=="nas_panel_identity" and
            cookies[0].get("domain")==ph.split(".",1)[1] and cookies[0].get("authelia_url")==q["issuer_origin"] and
            base.get("server",{}).get("address")=="tcp://:9091/","setup_idp_shape")
    user_file=base.get("authentication_backend",{}).get("file",{}).get("path")
    h.check(isinstance(user_file,str) and re.fullmatch(r"/config/[A-Za-z0-9_.-]+",user_file),"setup_idp_identity_source")
    public=_cert(raw["public_cert"],hosts=[ph,ih,h.origin(q["candidate"]["public_url"])])
    relay=q["profile"]==RELAY
    ip=q["roles"]["haproxy" if relay else "webmusic"]["addresses"]["identity"]
    upstream=_cert(raw["upstream_cert"],ip=ip,name=q["candidate"]["upstream_tls_name"])
    if relay:h.check(upstream!=public,"setup_independent_relay_leaf")
    if seed:
        for path in (STATE,STATE/"runtime",STATE/"runtime"/"edge",STATE/"runtime"/"edge"/"inputs",
                     STATE/"runtime"/"idp",STATE/"runtime"/"control"):
            secure_parents(path)
            directory(path,0,0o700)
        for path,owner,mode in (("/run/nas-panel-enrollment",0,0o755),
                                ("/run/nas-panel-enrollment-inbox",q["panel_uid"],0o700),
                                ("/run/nas-panel-active",0,0o755)):
            directory(Path(path),owner,mode)
        for key in INPUT_NAMES:
            installed=STATE/"runtime"/"edge"/"inputs"/key
            h.check(_read_root(str(installed))==raw[key],"setup_runtime_input_not_installed")
    return {"sha256":hashes,"public_leaf":public,"upstream_leaf":upstream},base


def _images(q,run):
    out={}
    for name,r in sorted(q["roles"].items()):
        f=run(["image","inspect","--format",IMAGE_FMT,r["image_ref"]]).split("|")
        h.check(len(f)==3 and f[1:]==["linux","amd64"],"setup_image_platform")
        out[name]=h.match(f[0],"sha256:"+h.HASH)
    return out


def _networks(q,run):
    out={}
    for key,spec in sorted(q["networks"].items()):
        # Anchored filter and explicit exact-name readback: never use first hit.
        raw=run(["network","ls","--no-trunc","--format","{{.ID}}|{{.Name}}","--filter","name=^"+re.escape(spec["name"])+"$"])
        rows=[r.split("|") for r in raw.splitlines() if r]
        h.check(len(rows)<=1 and all(len(x)==2 and x[1]==spec["name"] for x in rows),"setup_ambiguous_network")
        if not rows:
            out[key]=None;continue
        nid=h.match(rows[0][0],h.HASH)
        f=run(["network","inspect","--format",NETWORK_FMT,nid]).split("|")
        internal="false" if key=="egress" else "true"
        h.check(len(f)==8 and f[:6]==[nid,spec["name"],"bridge","local",internal,"false"],"setup_network_shape")
        cfg=h.decode(f[6].encode())
        h.check(cfg==[{"Subnet":spec["subnet"],"Gateway":spec["gateway"]}],"setup_network_ipam")
        peers=pf._network_pairs(f[7],cidr=True)
        h.check(len(peers)<=len(ROLE_NAMES),"setup_unknown_network_peer")
        n=ipaddress.IPv4Network(spec["subnet"])
        h.check(all(v.network==n for v in peers.values()),"setup_peer_subnet")
        out[key]={"id":nid,"peers":{cid:str(v.ip) for cid,v in sorted(peers.items())}}
    return out


def _mount_source(value):
    source=_path(value)
    h.check(source.resolve(strict=True)==source,"setup_mount_source_symlink")
    return source


def _safe_mounts(q,name,rows):
    # No raw Inspect. The output is retained privately, never sent to Panel.
    h.check(len(rows)<=32 and all(len(x)==4 for x in rows),"setup_mount_shape")
    h.check(len({x[2] for x in rows})==len(rows),"setup_duplicate_mount")
    by={x[2]:x for x in rows}
    for typ,src,dst,rw in rows:
        h.check(typ in ("bind","volume") and rw in ("true","false"),"setup_mount_type")
        sp,dp=_mount_source(src),_path(dst)
        h.check("docker.sock" not in src and "docker.sock" not in dst and
                not any(sp==Path(x) or sp.is_relative_to(x) for x in ("/proc","/sys","/dev")) and
                not any(sp==Path(x) for x in ("/run","/var","/var/lib","/etc","/root","/home","/opt")),
                "setup_mount_unsafe")
        if name=="panel":
            forbidden=(STATE,Path("/run/nas-panel-active-state"),Path("/run/nas-panel-native-admission"),Path("/run/docker.sock"))
            h.check(not any(sp.is_relative_to(x) or x.is_relative_to(sp) for x in forbidden) and
                    (rw=="false" or dst in ("/app/server/data","/run/nas-panel-enrollment-inbox")) and
                    not dp.is_relative_to("/app/server/app") and not Path("/app/server/app").is_relative_to(dp) and
                    not dp.is_relative_to("/run/nas-proxy-control"),"setup_panel_control_mount")
    if name in ("haproxy","authelia"):
        expected=["bind",str(STATE/"runtime"/("edge" if name=="haproxy" else "idp")),rt.ROOT,"false"]
        h.check(by.get(rt.ROOT)==expected,"setup_not_dedicated_managed_role")
        h.check(all(dst==rt.ROOT or not (Path(dst).is_relative_to(rt.ROOT) or Path(rt.ROOT).is_relative_to(dst)) for dst in by),
                "setup_overlapping_runtime_mount")
        if name=="haproxy":
            h.check(by.get(tr.CONTROL)==["bind",str(STATE/"runtime"/"control"),tr.CONTROL,"true"] and
                    by.get(rt.EDGE)==["bind",q["files"]["public_cert"],rt.EDGE,"false"],"setup_edge_private_paths")
            edge_targets={rt.ROOT,tr.CONTROL,rt.EDGE}
            if q["profile"]==RELAY:
                h.check(by.get("/etc/nas-enrollment/relay.pem")==["bind",q["files"]["upstream_cert"],"/etc/nas-enrollment/relay.pem","false"],"setup_relay_cert_mount")
                edge_targets.add("/etc/nas-enrollment/relay.pem")
            h.check(set(by)==edge_targets,"setup_additional_edge_mount_refused")
        else:
            h.check(by.get("/config")==["bind",q["idp_data_dir"],"/config","true"] and set(by)=={"/config",rt.ROOT},"setup_idp_data_mount")
    if name=="panel":
        for path,rw in PANEL_BINDINGS.items():
            h.check(by.get(path)==["bind",path,path,rw],"setup_panel_projection_mount")
            h.check(all(dst==path or not (Path(dst).is_relative_to(path) or Path(path).is_relative_to(dst)) for dst in by),
                    "setup_overlapping_panel_projection")
        h.check("/app/server/data" in by and by["/app/server/data"][-1]=="true","setup_panel_data_mount")
    if name=="webmusic":
        for _,src,dst,_ in rows:
            h.check(not (Path(src).is_relative_to(STATE) or STATE.is_relative_to(src) or dst.startswith("/run/nas-")),"setup_app_root_controls")
            if q["profile"]==RELAY:
                # A data volume must not substitute the enrolled executable.
                executable=Path("/app/ypm_server")
                target=Path(dst)
                h.check(not (target.is_relative_to(executable) or executable.is_relative_to(target)),"setup_native_binary_mount")
    return h.digest(sorted(rows))


def _roles(q,images,nets,run,*,started=None):
    out={}
    for name,r in sorted(q["roles"].items()):
        raw=run(["ps","--all","--no-trunc","--quiet","--filter","label=com.docker.compose.project="+r["compose_project"],
                 "--filter","label=com.docker.compose.service="+r["compose_service"]])
        ids=raw.splitlines()
        h.check(len(ids)<=1,"setup_ambiguous_role")
        if not ids:
            out[name]=None;continue
        cid=h.match(ids[0],h.HASH)
        f=run(["inspect","--type","container","--format",ROLE_FMT,cid]).split("|")
        h.check(len(f)==10 and f[:4]==[cid,images[name],r["compose_project"],r["compose_service"]] and
                f[7]==",".join(r["compose_files"]) and f[8]==r["working_dir"],"setup_role_or_compose_changed")
        h.match(f[9],h.HASH)
        running=f[4]=="running"
        h.check((running and f[5]=="true" and int(f[6])>1) or
                (f[4]=="created" and f[5]=="false" and f[6]=="0"),"setup_role_not_fresh_or_running")
        # The original plan/create APIs never pass started. Only the second
        # host-approved start transaction supplies its own already-started CID.
        h.check(name not in ("haproxy","authelia") or not running or
                (started is not None and started.get(name)==cid),"setup_existing_running_gateway_refused")
        # Read configured and actual endpoints independently; a Created role
        # may legitimately lack an assigned runtime IP or network peer.
        raw=run(["inspect","--type","container","--format",NETWORKS_FMT,cid])
        h.check(raw.endswith(";"),"setup_role_network_format")
        entries=[v.split("|") for v in raw[:-1].split(";")]
        h.check(all(len(v)==6 for v in entries) and len({v[0] for v in entries})==len(entries),"setup_role_network_format")
        wanted={q["networks"][k]["name"]:k for k in r["addresses"]}
        h.check(set(v[0] for v in entries)==set(wanted),"setup_role_networks_changed")
        observed={}
        for n,nid,*raw_ips in entries:
            key=wanted[n];net=nets[key];ip=r["addresses"][key]
            h.check(net is not None and (nid==net["id"] if running else nid in ("",net["id"])),
                    "setup_endpoint_network_identity_mismatch")
            expected,v6,actual,actual_v6=(h.decode(v.encode()) for v in raw_ips)
            # Null/missing static config is not authority for an endpoint.
            # Created may have no live IPv4 yet; running must match exactly.
            h.check(expected==ip,"setup_endpoint_configured_ipv_mismatch")
            h.check(v6==actual_v6=="","setup_endpoint_ipv_six_not_supported")
            h.check(actual==ip if running else actual in ("",ip),"setup_endpoint_observed_ipv_mismatch")
            observed[key]=actual or None
        # Check exact program, user and critical mounts without running it.
        proc=run(["inspect","--type","container","--format",tr.PROC,cid]).split("|")
        h.check(len(proc)==3,"setup_process_shape")
        path,args,user=map(h.decode,(v.encode() for v in proc))
        if name=="haproxy":
            h.check(Path(path).name=="haproxy" and args==tr.ARGS_EDGE and user in ("0","0:0"),"setup_shared_edge_refused")
        elif name=="authelia":
            h.check(Path(path).name=="authelia" and args==tr.ARGS_IDP and user in ("0","0:0"),"setup_shared_idp_refused")
        elif name=="panel":
            h.check(Path(path).name in ("python","python3","python3.12") and args==PANEL_ARGS and
                    isinstance(user,str) and re.fullmatch(str(q["panel_uid"])+r"(?::[1-9][0-9]*)?",user),"setup_panel_entrypoint")
        elif q["profile"]==RELAY:
            h.check(path=="/app/ypm_server" and isinstance(user,str) and re.fullmatch(r"[1-9][0-9]*(?::[1-9][0-9]*)?",user),
                    "setup_native_entrypoint")
        shape=run(["inspect","--type","container","--format",pf.RELAY_SHAPE_FMT,cid]).split("|")
        h.check(len(shape)==9 and shape[:2]==["false","false"],"setup_privileged_role")
        ports,mode,added,dropped,security,pid,ipc=map(lambda v:h.decode(v.encode()),shape[2:])
        h.check(mode in wanted and pid in ("","private") and isinstance(ipc,str) and ipc!="host" and not ipc.startswith("container:") and
                not added and isinstance(security,list) and bool(security) and
                set(security)<={"no-new-privileges","no-new-privileges:true"},
                "setup_role_privilege_or_namespace")
        drops={x.removeprefix("CAP_") for x in (dropped or [])}
        if name=="panel":h.check("ALL" in drops,"setup_panel_capabilities")
        if q["profile"]==RELAY:h.check("ALL" in drops or {"NET_RAW","NET_ADMIN"}<=drops,"setup_relay_capabilities")
        if name!="haproxy":h.check(not ports,"setup_published_native_port")
        elif ports:
            h.check(isinstance(ports,dict) and set(ports)=={"443/tcp"} and isinstance(ports["443/tcp"],list) and ports["443/tcp"] and
                    all(isinstance(x,dict) and set(x)=={"HostIp","HostPort"} and x["HostPort"]=="443" for x in ports["443/tcp"]),
                    "setup_edge_port")
        rows=[x.split("|") for x in run(["inspect","--type","container","--format",tr.MOUNTS,cid]).splitlines() if x]
        mh=_safe_mounts(q,name,rows)
        out[name]={"cid":cid,"status":f[4],"config_hash":f[9],"observed":observed,"mounts_sha256":mh,
                   "shape_sha256":h.digest([path,args,user,ports,mode,added,dropped,security,pid,ipc])}
    cids=[r["cid"] for r in out.values() if r is not None]
    h.check(len(set(cids))==len(cids),"setup_duplicate_container")
    for key,net in nets.items():
        if net is None:continue
        possible={r["cid"]:q["roles"][k]["addresses"][key] for k,r in out.items() if r is not None and key in q["roles"][k]["addresses"]}
        running={r["cid"] for k,r in out.items() if r is not None and r["status"]=="running" and key in q["roles"][k]["addresses"]}
        h.check(set(net["peers"])<=set(possible) and running<=set(net["peers"]) and
                all(possible[cid]==ip for cid,ip in net["peers"].items()),"setup_unreviewed_network_peer")
    return out


def _catalog(q,role,run):
    if role is None or role["status"]!="running":return None
    raw=run(["exec","--user",str(q["panel_uid"]),role["cid"],"python","-IB","-c",CATALOG_QUERY,q["candidate"]["public_url"]])
    rows=h.decode(raw.encode())
    h.check(isinstance(rows,list) and len(rows)<=1,"setup_ambiguous_panel_service")
    if not rows:return None
    r=rows[0];h.check(isinstance(r,list) and len(r)==9,"setup_catalog_shape")
    sid,rev,label,adapter,actual_base,public,visibility,groups_json,mode=r
    h.match(sid,h.HEX);h.integer(rev,1,h.MAXREV)
    h.check(isinstance(label,str) and 1<=len(label)<=64 and all(unicodedata.category(ch)[0]!="C" for ch in label),
            "setup_label")
    h.check(adapter=="webmusic" and public==q["candidate"]["public_url"] and visibility in ("members","groups") and mode=="per-user",
            "setup_catalog_scope")
    pg=h.groups(h.decode(groups_json.encode()))
    if visibility=="groups":
        h.check(pg and set(q["candidate"]["allowed_groups"])<=set(pg+q["admin_groups"]),"setup_catalog_group_ceiling")
    # Do not transfer credentials. A wrong origin needs normal UI update and
    # the user's explicit reset; no new or existing binding fabricated here.
    h.check(isinstance(actual_base,str) and len(actual_base)<=2048,"setup_catalog_base")
    return {"service_id":sid,"config_revision":rev,"label":label,"visibility":visibility,
            "panel_groups":pg,"credential_mode":mode,"base_matches":actual_base==expected_base(q)}


def _observe(q,run,*,seed):
    _fresh()
    files,base=_file_facts(q,seed=seed)
    daemon=h.match(run(["info","--format","{{.ID}}"]),r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
    images=_images(q,run);nets=_networks(q,run);roles=_roles(q,images,nets,run)
    service=_catalog(q,roles["panel"],run)
    # Re-read identity/config sources to detect a changed view during review.
    h.check(run(["info","--format","{{.ID}}"])==daemon and _images(q,run)==images and
            _file_facts(q,seed=seed)[0]==files and _networks(q,run)==nets and _roles(q,images,nets,run)==roles,
            "setup_observation_changed")
    h.check(_catalog(q,roles["panel"],run)==service,"setup_catalog_changed")
    _fresh()
    return {"files":files,"daemon_id":daemon,"images":images,"networks":nets,"roles":roles,"service":service},base


def setup_plan(request,*,run=pf.docker):
    q=normalize(request,allocate=True);facts,_=_observe(q,run,seed=False)
    return {"version":1,"state":"setup_plan_not_applied","request":q,"facts":facts}


def _compare(old,new):
    h.check(set(old)==set(new) and old["files"]==new["files"] and old["daemon_id"]==new["daemon_id"] and
            old["images"]==new["images"],"setup_plan_identity_changed")
    h.check(set(old["networks"])==set(new["networks"]) and set(old["roles"])==set(new["roles"]),"setup_plan_shape_changed")
    for k,v in old["networks"].items():
        if v is not None:h.check(new["networks"][k] is not None and new["networks"][k]["id"]==v["id"],"setup_network_replaced")
    for k,v in old["roles"].items():
        if v is not None:
            n=new["roles"][k]
            h.check(n is not None and all(v[name]==n[name] for name in ("cid","config_hash","mounts_sha256","shape_sha256")),
                    "setup_container_replaced")
    current=old["service"]
    if current is not None:
        # The approved service row cannot be silently rebound or updated. If
        # address migration was needed, user explicitly edits then reviews a
        # NEW plan (including config revision and reset) before preparing seed.
        h.check(new["service"]==current,"setup_panel_service_changed")


def prepare_created(plan,plan_sha,*,run=pf.docker):
    h.check(h.digest(plan)==h.match(plan_sha,h.HASH),"setup_plan_digest_changed")
    h.obj(plan,"version state request facts")
    h.check(plan["version"]==1 and plan["state"]=="setup_plan_not_applied","setup_plan_type")
    q=normalize(plan["request"]);facts,base=_observe(q,run,seed=True)
    _compare(plan["facts"],facts)
    h.check(all(v is not None for v in facts["networks"].values()) and all(v is not None for v in facts["roles"].values()),"setup_create_roles_first")
    s=facts["service"]
    h.check(s is not None,"setup_panel_admin_association_required")
    h.check(s["base_matches"],"setup_normal_admin_update_and_rebind_required")
    # Materialize actual immutable identities, never copy policy CIDs/IPs from
    # a Panel request or use the Created IP as a claimed runtime observation.
    ids=facts["roles"];nets=facts["networks"]
    def r(name):
        source=q["roles"][name]
        return {"compose_project":source["compose_project"],"compose_service":source["compose_service"],"cid":ids[name]["cid"],
                "image_id":facts["images"][name],"ip":source["addresses"]["app" if name=="webmusic" and q["profile"]==RELAY else "identity"]}
    c={"candidate_id":q["candidate"]["candidate_id"],"service_id":s["service_id"],"config_revision":s["config_revision"],
       "label":s["label"],"adapter_id":"webmusic","base_url":expected_base(q),"public_url":q["candidate"]["public_url"],
       "visibility":s["visibility"],"panel_groups":s["panel_groups"],"credential_mode":s["credential_mode"],
       "allowed_groups":q["candidate"]["allowed_groups"],"qbit_version":None,"upstream_tls_name":q["candidate"]["upstream_tls_name"],
       "upstream_leaf_sha256":facts["files"]["upstream_leaf"],"role":r("webmusic")}
    if "allow_reenroll" in q["candidate"]:c["allow_reenroll"]=q["candidate"]["allow_reenroll"]
    if q["profile"]==RELAY:
        ep=None
        if "egress" in nets:ep={"network_id":nets["egress"]["id"],"ip":q["roles"]["webmusic"]["addresses"]["egress"],"gateway_ip":q["networks"]["egress"]["gateway"]}
        c["native_transport"]={"mode":RELAY,"native_port":7654,"relay_port":19765,"identity_network_id":nets["identity"]["id"],
                               "app_network_id":nets["app"]["id"],"edge_app_ip":q["roles"]["haproxy"]["addresses"]["app"],
                               "host_probe_ip":q["networks"]["identity"]["gateway"],"native_version":q["candidate"]["native_version"],"egress":ep}
    p=h.validate({"version":1,"deployment":q["deployment"],"daemon_id":facts["daemon_id"],"network_id":nets["identity"]["id"],
                 "panel_origin":q["panel_origin"],"issuer_origin":q["issuer_origin"],"admin_groups":q["admin_groups"],
                 "tls_cert_sha256":facts["files"]["public_leaf"],"roles":{k:r(k) for k in h.ROLES},"candidates":[c]})
    # Exact existing renderer checks the full dedicated IdP base and closed
    # initial plan in an in-memory DB. Still not a running parser/TLS proof.
    import sqlite3
    with sqlite3.connect(":memory:") as db:
        h.schema(db,p);plan0=h.render(db,p)
    h.check(not plan0["bindings"] and plan0["generation"]==0,"setup_not_pristine")
    rt.render(plan0,p,base,runtime_inputs={k:facts["files"]["sha256"][q["files"][k]] for k in INPUT_NAMES})
    return p,facts


def summary(plan):
    f=plan["facts"];s=f["service"]
    return {"state":"NOT_APPLIED","plan_sha256":h.digest(plan),
            "roles":{k:("not_created" if v is None else v["status"]) for k,v in f["roles"].items()},
            "networks":{k:("not_created" if v is None else "observed") for k,v in f["networks"].items()},
            "panel_service":("admin_association_required" if s is None else
                             "address_change_requires_explicit_reset_and_rebind" if not s["base_matches"] else "exact_instance_matched"),
            "runtime_proved":False,"authorization_issued":False}


def private_output(path,raw):
    """Root-private artifact, no overwrite of a previous/different review."""
    p=_path(str(path));secure_parents(p)
    h.check(not p.is_relative_to(STATE) and not p.is_relative_to("/run") and
            stat.S_IMODE(p.parent.lstat().st_mode)==0o700,"setup_output_private_directory_required")
    if os.path.lexists(p):
        h.check(file_bytes(p,0,0o600,len(raw))==raw,"setup_output_already_exists")
        return
    t=p.with_name(".setup-"+secrets.token_hex(16))
    try:
        fd=os.open(t,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
        with os.fdopen(fd,"wb") as f:
            f.write(raw);f.flush();os.fsync(f.fileno())
        os.link(t,p,follow_symlinks=False)
        syncdir(p.parent)
    finally:
        t.unlink(missing_ok=True)
