"""Read-only Docker preflight; no mutation or production validity claim."""
import copy
import hashlib
import ipaddress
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


def pinned(p,run,cert_check):
    h.check(run(["info","--format","{{.ID}}"])==p["daemon_id"],"daemon_changed")
    roles=list(p["roles"].values())+[c["role"] for c in p["candidates"]]
    for r in roles:
        fields=run(["inspect","--type","container","--format",FMT,r["cid"]]).split("|")
        h.check(len(fields)==6 and fields[:5]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true"],"role_changed")
        # Initial profile supports one exact internal user-defined network per role.
        # An extra network introduces a path that was not enrolled.
        net=fields[5].removesuffix(";").split("=")
        h.check(len(net)==2 and net[0]==p["network_id"] and r["ip"] in net[1].split(",") and ";" not in net[1],"network_changed")
    net=run(["network","inspect","--format","{{.Id}}|{{.Driver}}|{{.Internal}}",p["network_id"]])
    h.check(net==p["network_id"]+"|bridge|true","network_unisolated")
    mount=run(["inspect","--type","container","--format",MOUNT,p["roles"]["haproxy"]["cid"]]).split("|")
    h.check(len(mount)==3 and mount[0]=="bind" and mount[2]=="false","tls_mount_changed")
    h.check(cert_check(mount[1])==p["tls_cert_sha256"],"tls_cert_changed")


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
    netid=None
    for role in list(p["roles"].values())+[c["role"] for c in p["candidates"]]:
        h.obj(role,"compose_project compose_service")
        project=h.match(role["compose_project"],h.NAME);service=h.match(role["compose_service"],h.NAME)
        cid=h.match(run(["ps","--no-trunc","--quiet","--filter","label=com.docker.compose.project="+project,
                         "--filter","label=com.docker.compose.service="+service]),h.HASH)
        fields=run(["inspect","--type","container","--format",FMT,cid]).split("|")
        h.check(len(fields)==6 and fields[0]==cid and fields[2:5]==[project,service,"true"],"role_changed")
        m=re.fullmatch("("+h.HASH+")=([^;]+);",fields[5])
        h.check(m is not None,"network_changed")
        h.check(netid in (None,m[1]),"no_common_network");netid=m[1]
        ips=[ip for ip in m[2].split(",") if ip]
        h.check(len(ips)==1,"ambiguous_ip")
        role.update(cid=cid,image_id=fields[1],ip=h.addr(ips[0]))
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
    run(["exec","-i",p["roles"]["haproxy"]["cid"],"haproxy","-c","-f","/dev/stdin"],
        stdin=plan["closed_haproxy"].encode(),output=False)
    # Only validates the existing configuration, NEVER the pending groups/fragments.
    run(["exec",p["roles"]["authelia"]["cid"],"authelia","config","validate","--config","/config/configuration.yml"],output=False)
    pinned(p,run,cert_check)
    return {"version":1,"generation":generation,"plan_sha256":plan_sha,"closed_candidate_syntax":"valid",
            "existing_idp_config":"valid","installed":False,"active":False}
