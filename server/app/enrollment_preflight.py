"""Read-only Docker preflight; no mutation or production validity claim."""
import copy
import hashlib
import ipaddress
import json
import socket
from urllib.parse import urlsplit
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
from . import enrollment_host as h
from .enrollment_files import file_bytes, secure_parents

# Never fetch the full inspect document (can include secrets). Docker itself resolves
# an exact immutable full CID, with project/service/image/network checked on both sides.
FMT='{{.Id}}|{{.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Running}}|{{range .NetworkSettings.Networks}}{{.NetworkID}}={{.IPAddress}},{{.GlobalIPv6Address}};{{end}}'
MOUNT='{{range .Mounts}}{{if eq .Destination "/etc/nas-enrollment/tls.pem"}}{{.Type}}|{{.Source}}|{{.RW}}{{end}}{{end}}'
RELAY_MOUNT='{{range .Mounts}}{{if eq .Destination "/etc/nas-enrollment/relay.pem"}}{{.Type}}|{{.Source}}|{{.RW}}{{end}}{{end}}'
PEERS_FMT='{{.Id}}|{{.Driver}}|{{.Internal}}|{{range $id,$v := .Containers}}{{$id}};{{end}}'
RELAY_NET_FMT='{{.Id}}|{{.Driver}}|{{.Scope}}|{{.Internal}}|{{.EnableIPv6}}|{{json .IPAM.Config}}|{{range $id,$v := .Containers}}{{$id}}={{$v.IPv4Address}},{{$v.IPv6Address}};{{end}}'
RELAY_SHAPE_FMT='{{.HostConfig.Privileged}}|{{.HostConfig.PublishAllPorts}}|{{json .HostConfig.PortBindings}}|{{json .HostConfig.NetworkMode}}|{{json .HostConfig.CapAdd}}|{{json .HostConfig.CapDrop}}|{{json .HostConfig.SecurityOpt}}|{{json .HostConfig.PidMode}}|{{json .HostConfig.IpcMode}}'
SOCKET='/run/docker.sock'


def docker(args,stdin=None,output=True,*,timeout=20):
    s=os.lstat(SOCKET)
    h.check(stat.S_ISSOCK(s.st_mode) and s.st_uid==0 and not (s.st_mode & 0o002),"untrusted_docker")
    # No inherited remote context, plugins or supplementary operator options.
    r=subprocess.run(["/usr/bin/docker","--host","unix://"+SOCKET,*args], input=stdin, env={"PATH":"/usr/bin:/bin","HOME":"/var/empty"},
                     stdout=subprocess.PIPE if output else subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=timeout,check=False)
    h.check(not r.returncode,"native_check_failed")
    out=r.stdout or b""
    h.check(len(out)<=8192,"docker_output_too_large")
    return out.decode("utf-8").strip()


def role_networks(p):
    """Expected actual attachment sets, keyed by immutable role CID."""
    h.validate(p)
    h.check("managed_profile" not in p,"dual_closed_candidate_only")
    n=h.native_transport(p["candidates"][0])
    roles=list(p["roles"].values())+[c["role"] for c in p["candidates"]]
    out={r["cid"]:{p["network_id"]:r["ip"]} for r in roles}
    if n is not None:
        app=p["candidates"][0]["role"]
        out[p["roles"]["haproxy"]["cid"]][n["app_network_id"]]=n["edge_app_ip"]
        out[app["cid"]]={n["app_network_id"]:app["ip"]}
        if n["egress"] is not None:
            out[app["cid"]][n["egress"]["network_id"]]=n["egress"]["ip"]
    return out


def _network_pairs(raw,*,cidr=False):
    if not raw:return {}
    h.check(raw.endswith(";"),"network_format")
    found={}
    for pair in raw[:-1].split(";"):
        name,sep,ips=pair.partition("=")
        h.check(sep and h.match(name,h.HASH) and name not in found,"network_format")
        vals=ips.split(",")
        h.check(len(vals)==2 and sum(bool(ip) for ip in vals)==1,"network_family_changed")
        value=next(v for v in vals if v)
        if cidr:
            ip=ipaddress.ip_interface(value)
            h.check(ip.version==4 and str(ip)==value,"network_endpoint_changed")
            found[name]=ip
        else:
            found[name]=h.addr(value)
    return found


def check_role_networks(p,role,raw):
    # Does not accept a mere IP match if another interface/family was added.
    expected=role_networks(p)[role["cid"]]
    h.check(_network_pairs(raw)==expected,"network_changed")
    return expected


def check_networks(p,run):
    """Independent network-side attachment readback; relay also pins IPAM.

    For the relay profile all bridge networks are distinct, local, IPv4,
    and have explicit exact membership. The identity/egress gateway is
    compared with the root-reviewed host probe/default route operand.
    """
    expected=role_networks(p)
    n=h.native_transport(p["candidates"][0])
    network_ids=set().union(*(set(nets) for nets in expected.values()))
    gateways={};subnets=[]
    for netid in sorted(network_ids):
        peers={cid:nets[netid] for cid,nets in expected.items() if netid in nets}
        if n is None:
            f=run(["network","inspect","--format",PEERS_FMT,netid]).split("|")
            h.check(len(f)==4 and f[:3]==[netid,"bridge","true"] and
                    set(f[3].removesuffix(";").split(";"))==set(peers),"unexpected_network_peers")
            gateways[netid]=None
            continue
        e=n["egress"]
        egress=e is not None and netid==e["network_id"]
        f=run(["network","inspect","--format",RELAY_NET_FMT,netid]).split("|")
        h.check(len(f)==7 and f[:5]==[netid,"bridge","local","false" if egress else "true","false"],
                "relay_network_unisolated")
        cfg=json.loads(f[5]);h.check(isinstance(cfg,list) and len(cfg)==1 and isinstance(cfg[0],dict),
                                    "relay_network_ipam")
        h.check(set(cfg[0])=={"Subnet","Gateway"},"relay_network_ipam")
        subnet=ipaddress.IPv4Network(cfg[0]["Subnet"])
        h.private_v4(str(subnet.network_address+1));h.private_v4(str(subnet.broadcast_address-1))
        h.check(subnet.prefixlen<31 and all(not subnet.overlaps(prior) for prior in subnets),"relay_network_overlap")
        subnets.append(subnet)
        gateway=h.private_v4(cfg[0]["Gateway"])
        h.check(ipaddress.IPv4Address(gateway) in subnet and gateway not in
                {str(subnet.network_address),str(subnet.broadcast_address),*peers.values()},"relay_gateway_changed")
        if netid==n["identity_network_id"]:h.check(gateway==n["host_probe_ip"],"relay_probe_gateway_changed")
        if egress:h.check(gateway==e["gateway_ip"],"relay_egress_gateway_changed")
        actual=_network_pairs(f[6],cidr=True)
        h.check(set(actual)==set(peers) and all(str(v.ip)==peers[cid] and v.network==subnet and not
                (v.ip in (subnet.network_address,subnet.broadcast_address)) for cid,v in actual.items()),
                "unexpected_relay_network_peers")
        gateways[netid]=gateway
    return gateways


def _relay_shape(p,run):
    roles=p["roles"]|{"app":p["candidates"][0]["role"]}
    for name,r in roles.items():
        f=run(["inspect","--type","container","--format",RELAY_SHAPE_FMT,r["cid"]]).split("|")
        h.check(len(f)==9 and f[:2]==["false","false"],"relay_role_privileged")
        ports,mode,added,dropped,security,pid,ipc=(json.loads(item) for item in f[2:])
        h.check(mode not in ("host","none","default","bridge") and isinstance(mode,str)
                and not mode.startswith("container:"),"relay_role_network_mode")
        h.check(pid in ("","private") and isinstance(ipc,str) and ipc!="host"
                and not ipc.startswith("container:"),"relay_role_shared_namespace")
        h.check(not added and isinstance(dropped,list) and all(isinstance(v,str) for v in dropped),
                "relay_role_capabilities")
        caps={v.removeprefix("CAP_") for v in dropped}
        h.check("ALL" in caps or {"NET_RAW","NET_ADMIN"}<=caps,"relay_role_capabilities")
        h.check(isinstance(security,list) and any(v in security for v in ("no-new-privileges","no-new-privileges:true")),
                "relay_role_privileges")
        if name!="haproxy":
            h.check(not ports,"relay_native_ports_published")
        else:
            if ports:
                h.check(isinstance(ports,dict) and set(ports)=={"443/tcp"} and isinstance(ports["443/tcp"],list)
                        and ports["443/tcp"] and all(isinstance(item,dict) and item.get("HostPort")=="443"
                        and set(item)=={"HostIp","HostPort"} for item in ports["443/tcp"]),"relay_private_port_published")


def pinned(p,run,cert_check):
    h.validate(p)
    # Existing root CLI must not enroll, preflight or activate an unproved
    # two-instance runtime through the old single-instance native driver.
    h.check("managed_profile" not in p,"dual_closed_candidate_only")
    h.check(run(["info","--format","{{.ID}}"])==p["daemon_id"],"daemon_changed")
    roles=list(p["roles"].values())+[c["role"] for c in p["candidates"]]
    relay=h.native_transport(p["candidates"][0])
    for r in roles:
        fields=run(["inspect","--type","container","--format",FMT,r["cid"]]).split("|")
        h.check(len(fields)==6 and fields[:5]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true"],"role_changed")
        check_role_networks(p,r,fields[5])
    if relay is None:
        net=run(["network","inspect","--format","{{.Id}}|{{.Driver}}|{{.Internal}}",p["network_id"]])
        h.check(net==p["network_id"]+"|bridge|true","network_unisolated")
    else:
        check_networks(p,run)
        _relay_shape(p,run)
    mount=run(["inspect","--type","container","--format",MOUNT,p["roles"]["haproxy"]["cid"]]).split("|")
    h.check(len(mount)==3 and mount[0]=="bind" and mount[2]=="false","tls_mount_changed")
    h.check(cert_check(mount[1])==p["tls_cert_sha256"],"tls_cert_changed")
    if relay is not None:
        r=run(["inspect","--type","container","--format",RELAY_MOUNT,p["roles"]["haproxy"]["cid"]]).split("|")
        h.check(len(r)==3 and r[0]=="bind" and r[2]=="false" and r[1]!=mount[1],"relay_tls_mount_changed")
        h.check(cert_check(r[1])==p["candidates"][0]["upstream_leaf_sha256"],"relay_tls_cert_changed")


def cert_sha(path):
    path=Path(path);secure_parents(path)
    buf=file_bytes(path,0,0o600,65536)
    first=re.search(br'-----BEGIN CERTIFICATE-----\s+.+?\s+-----END CERTIFICATE-----',buf,re.S)
    h.check(first is not None,"missing_tls_certificate")
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(first[0].decode("ascii"))).hexdigest()


def upstream_leaf(url,tls_name=None,*,cafile=None):
    """Verify IP SAN + optional independent DNS SAN on two exact-IP handshakes.

    HAProxy 3.2 matches DNS SAN/CN, not iPAddress SAN, so the runtime
    must bind a reviewed DNS identity as static SNI without resolving it.
    Require the same DER leaf and exact SAN identities (never rely on CN).
    """
    u=urlsplit(url);ip=str(ipaddress.ip_address(u.hostname))
    h.check(u.scheme=="https" and u.hostname==ip and u.username is None and u.password is None
            and u.port!=0 and u.path in ("","/") and not u.query and not u.fragment,"invalid_upstream_url")
    if tls_name is not None:h.tls_name(tls_name)
    ctx=ssl.create_default_context(cafile=cafile)
    if hasattr(ctx,"hostname_checks_common_name"):ctx.hostname_checks_common_name=False
    def check_peer(name,san_type):
        with socket.create_connection((ip,u.port or 443),timeout=3) as sock:
            with ctx.wrap_socket(sock,server_hostname=name) as tls:
                sans=tls.getpeercert().get("subjectAltName",())
                if san_type=="IP Address":
                    match=any(k==san_type and ipaddress.ip_address(v)==ipaddress.ip_address(name) for k,v in sans)
                else:
                    match=any(k==san_type and v.lower()==name for k,v in sans)
                h.check(match,"upstream_exact_san_required")
                return hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()
    bound=check_peer(ip,"IP Address")
    if tls_name is not None:
        h.check(check_peer(tls_name,"DNS")==bound,"upstream_san_leaf_mismatch")
    return bound


def prepare(template,*,run=docker,cert_check=cert_sha):
    """Resolve only operator-named Compose pairs. No global host enumeration, no discovery trust."""
    p=copy.deepcopy(template)
    h.obj(p,"version deployment panel_origin issuer_origin admin_groups roles candidates")
    h.check(isinstance(p["roles"],dict) and set(p["roles"])==h.ROLES and
            isinstance(p["candidates"],list) and 1<=len(p["candidates"])<=32)
    p["daemon_id"]=run(["info","--format","{{.ID}}"])
    relay=h.native_transport(p["candidates"][0])
    h.check(relay is None or len(p["candidates"])==1,"relay_single_instance_identity_network")
    netid=relay["identity_network_id"] if relay else None
    named=list(p["roles"].items())+[("app",c["role"]) for c in p["candidates"]]
    for name,role in named:
        h.obj(role,"compose_project compose_service")
        project=h.match(role["compose_project"],h.NAME);service=h.match(role["compose_service"],h.NAME)
        cid=h.match(run(["ps","--no-trunc","--quiet","--filter","label=com.docker.compose.project="+project,
                         "--filter","label=com.docker.compose.service="+service]),h.HASH)
        fields=run(["inspect","--type","container","--format",FMT,cid]).split("|")
        h.check(len(fields)==6 and fields[0]==cid and fields[2:5]==[project,service,"true"],"role_changed")
        actual=_network_pairs(fields[5])
        if relay is None:
            h.check(len(actual)==1,"network_changed")
            k,ip=next(iter(actual.items()))
            h.check(netid in (None,k),"no_common_network");netid=k
        else:
            verify=relay["app_network_id"] if name=="app" else netid
            h.check(verify in actual,"relay_network_identity")
            ip=actual[verify]
        role.update(cid=cid,image_id=fields[1],ip=h.addr(ip))
    p["network_id"]=netid
    mount=run(["inspect","--type","container","--format",MOUNT,p["roles"]["haproxy"]["cid"]]).split("|")
    h.check(len(mount)==3 and mount[0]=="bind" and mount[2]=="false","tls_mount_changed")
    p["tls_cert_sha256"]=cert_check(mount[1]);h.validate(p);pinned(p,run,cert_check)
    return p


def preflight(con,p,generation,plan_sha,*,run=docker,cert_check=cert_sha,leaf_check=upstream_leaf):
    plan=h.render(con,p)
    h.check(plan["generation"]==generation and h.digest(plan)==plan_sha,"plan_changed")
    pinned(p,run,cert_check)
    for c in p["candidates"]:
        if c["service_id"] in plan["bindings"]:
            name=c.get("upstream_tls_name")
            got=leaf_check(c["base_url"],name) if name is not None else leaf_check(c["base_url"])
            h.check(got==c["upstream_leaf_sha256"],"upstream_tls_changed")
    draft=plan["closed_haproxy"]
    c=p["candidates"][0]
    if h.native_transport(c) is not None:
        from .enrollment_runtime import private_native
        # Syntax-check this exact listener and route, without installing it.
        draft+=private_native(p,c,h.native_transport(c))
    run(["exec","-i",p["roles"]["haproxy"]["cid"],"haproxy","-c","-f","/dev/stdin"],
        stdin=draft.encode(),output=False)
    # Only validates the existing configuration, NEVER the pending groups/fragments.
    run(["exec",p["roles"]["authelia"]["cid"],"authelia","config","validate","--config","/config/configuration.yml"],output=False)
    pinned(p,run,cert_check)
    return {"version":1,"generation":generation,"plan_sha256":plan_sha,"closed_candidate_syntax":"valid",
            "existing_idp_config":"valid","installed":False,"active":False}
