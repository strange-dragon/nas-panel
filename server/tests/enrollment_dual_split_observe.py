"""Closed-only static identity classification for the split review candidate.

An explicit read-only preflight distinguishes the precisely reviewed stopped
container from an unknown/moved/replaced role. It issues no proof accepted by
any issuer and deliberately does not claim either application is healthy.
The live kernel/listener/TLS/auth/worker proofs and independently bounded
physical gate receipts do not exist for this profile yet.
"""
import ipaddress
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from app import enrollment_dual as dual, enrollment_host as h, enrollment_preflight as pf
from enrollment_dual_split_closed import PROFILE
from app import enrollment_dual_runtime as runtime, enrollment_relay_runtime as relay
from app.enrollment_release_runtime import process

# Only known 5 role CIDs are examined. No Docker discovery, exec, restart,
# dynamic context, root mutations or observations of credentials.
ROLE_FMT=('{{.Id}}|{{.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|'
          '{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Running}}|'
          '{{.State.Status}}|{{.State.Pid}}|{{.State.Paused}}|{{.State.Restarting}}|'
          '{{.RestartCount}}|{{.State.StartedAt}}|{{.State.FinishedAt}}|'
          '{{json .NetworkSettings.Networks}}|'+pf.RELAY_SHAPE_FMT)
_STAMP=re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+(?:Z|[+-][0-9]{2}:[0-9]{2})\Z")


def _shape(name,fields,p):
    h.check(len(fields)==9 and fields[:2]==["false","false"],"split_role_privileged")
    ports,mode,added,dropped,security,pid,ipc=(h.decode(v.encode()) for v in fields[2:])
    h.check(isinstance(mode,str) and mode not in ("host","none","default","bridge") and not mode.startswith("container:")
            and pid in ("","private") and isinstance(ipc,str) and ipc!="host" and not ipc.startswith("container:"),
            "split_role_namespace")
    h.check(not added and isinstance(dropped,list) and all(isinstance(v,str) for v in dropped),"split_role_caps")
    caps={v.removeprefix("CAP_") for v in dropped}
    h.check("ALL" in caps or {"NET_RAW","NET_ADMIN"}<=caps,"split_role_caps")
    h.check(isinstance(security,list) and any(v in security for v in ("no-new-privileges","no-new-privileges:true")),
            "split_role_privilege_escalation")
    dual._ports(name,ports,p)


def _role(name,row,r,expected,p):
    f=row.split("|")
    h.check(len(f)==22 and f[:4]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"]],
            "split_role_identity_changed")
    h.check(f[7:9]==["false","false"],"split_role_state_uncertain")
    h.check(re.fullmatch(r"0|[1-9][0-9]{0,9}",f[6]) and re.fullmatch(r"0|[1-9][0-9]{0,9}",f[9])
            and all(_STAMP.fullmatch(x) for x in f[10:12]),"split_role_state_uncertain")
    pid=int(f[6])
    running=f[4:6]==["true","running"] and pid>0
    # Not paused, restarting, created, unobserved or replaced. An exited
    # original container still has exact static configured endpoints.
    stopped=(name in ("webmusic","qbittorrent") and f[4:7]==["false","exited","0"])
    h.check(running or stopped,"split_role_state_uncertain")
    _shape(name,f[13:],p)
    configured=h.decode(f[12].encode())
    h.check(isinstance(configured,dict) and len(configured)==len(expected),"split_configured_links_changed")
    links={}
    for endpoint in configured.values():
        h.check(isinstance(endpoint,dict),"split_configured_links_changed")
        net=endpoint.get("NetworkID");h.check(net in expected and net not in links,"split_configured_links_changed")
        ip=expected[net];ipam=endpoint.get("IPAMConfig")
        # A stopped role with no verifiable fixed assignment is unknown,
        # not an omitted peer. Do not infer addresses from last live output.
        h.check(isinstance(ipam,dict) and ipam.get("IPv4Address")==ip and not ipam.get("IPv6Address")
                and not ipam.get("LinkLocalIPs"),"split_configured_endpoint_changed")
        h.check(endpoint.get("GlobalIPv6Address")=="" and endpoint.get("IPAddress")== (ip if running else ""),
                "split_actual_endpoint_changed")
        eid=endpoint.get("EndpointID")
        if running:h.match(eid,h.HASH)
        else:h.check(eid=="","split_stopped_endpoint_present")
        links[net]=eid
    h.check(set(links)==set(expected),"split_configured_links_changed")
    return running,links,pid


def _network_projection(p,read,expected,live):
    # Exact independently observed network geometry and membership. The
    # absence of an original stopped container is the only allowable
    # difference; its reviewed static address remains reserved in validation.
    egresses={};reviewed_gateways={}
    c0=p["candidates"][0]
    if (relay:=h.native_transport(c0)) is not None:reviewed_gateways[p["network_id"]]=relay["host_probe_ip"]
    for c in p["candidates"]:
        n=h.native_transport(c) or dual.direct_network(c)
        if (e:=n["egress"]) is not None:
            egresses[e["network_id"]]=e;reviewed_gateways[e["network_id"]]=e["gateway_ip"]
    subnets=[];raws=[]
    for net in sorted(set().union(*(set(n) for n in expected.values()))):
        raw=read(["network","inspect","--format",pf.RELAY_NET_FMT,net]);f=raw.split("|")
        wanted={cid:ns[net] for cid,ns in expected.items() if net in ns}
        h.check(len(f)==7 and f[:5]==[net,"bridge","local","false" if net in egresses else "true","false"],
                "split_network_unisolated")
        cfg=h.decode(f[5].encode())
        h.check(isinstance(cfg,list) and len(cfg)==1 and isinstance(cfg[0],dict) and set(cfg[0])=={"Subnet","Gateway"},"split_network_ipam")
        subnet=ipaddress.IPv4Network(cfg[0]["Subnet"])
        h.private_v4(str(subnet.network_address+1));h.private_v4(str(subnet.broadcast_address-1))
        h.check(subnet.prefixlen<31 and all(not subnet.overlaps(x) for x in subnets),"split_network_overlap")
        subnets.append(subnet)
        gw=cfg[0]["Gateway"];h.private_v4(gw)
        h.check(ipaddress.IPv4Address(gw) in subnet and gw not in {str(subnet.network_address),str(subnet.broadcast_address),*wanted.values()},
                "split_network_gateway")
        if net in reviewed_gateways:h.check(gw==reviewed_gateways[net],"split_network_gateway")
        h.check(all(ipaddress.IPv4Address(ip) in subnet and ip not in (str(subnet.network_address),str(subnet.broadcast_address)) for ip in wanted.values()),
                "split_network_endpoint_geometry")
        peers={cid:ip for cid,ip in wanted.items() if cid in live}
        actual=pf._network_pairs(f[6],cidr=True)
        h.check(set(actual)==set(peers) and all(str(v.ip)==peers[cid] and v.network==subnet for cid,v in actual.items()),
                "split_network_membership_changed")
        raws.append(raw)
    return raws


def _one(p,read,cert_check):
    h.check(read(["info","--format","{{.ID}}"])==p["daemon_id"],"split_daemon_changed")
    roles=p["roles"]|{c["adapter_id"]:c["role"] for c in p["candidates"]}
    expected=dual.role_networks(p);raws=[];live=set();stopped=[];eids=set();pids={}
    for name,r in sorted(roles.items()):
        row=read(["inspect","--type","container","--format",ROLE_FMT,r["cid"]]);raws.append(row)
        running,links,pid=_role(name,row,r,expected[r["cid"]],p)
        if running:
            live.add(r["cid"])
            h.check(pid not in pids.values(),"split_pid_overlap");pids[name]=pid
            h.check(not eids.intersection(links.values()) and len(set(links.values()))==len(links),"split_endpoint_overlap")
            eids.update(links.values())
        else:stopped.append(name)
    raws.extend(_network_projection(p,read,expected,live))
    edge=p["roles"]["haproxy"]["cid"]
    m=read(["inspect","--type","container","--format",pf.MOUNT,edge]).split("|")
    h.check(len(m)==3 and m[0]=="bind" and m[2]=="false" and cert_check(m[1])==p["tls_cert_sha256"],
            "split_public_cert_changed")
    raws.extend(m)
    if h.native_transport(p["candidates"][0]) is not None:
        n=read(["inspect","--type","container","--format",pf.RELAY_MOUNT,edge]).split("|")
        h.check(len(n)==3 and n[0]=="bind" and n[2]=="false" and n[1]!=m[1] and
                cert_check(n[1])==p["candidates"][0]["upstream_leaf_sha256"],"split_relay_cert_changed")
        raws.extend(n)
    return tuple(stopped),tuple(raws),pids


def observe_static_closed(p,*,read=pf.docker,cert_check=pf.cert_sha):
    """Read-only candidate diagnostic; not a positive shared/app proof.

    Independently observe twice. No result if shapes/identities/membership
    differ or known stopped status cannot be reproduced. Deliberately
    expose neither internal coordinates nor app authorization information.
    """
    dual.validate(p)
    before=_one(p,read,cert_check);after=_one(p,read,cert_check)
    h.check(before==after,"split_observation_changed")
    return {"profile":PROFILE,"state":"static_identity_only","installed":False,"active":False,
            "stopped_routes":list(after[0])}


def _kernel_shapes(p,pids):
    # Reuse the actual existing bound listener/process/route/owner checks.
    # Only the exact observed live subset may be examined. The absent
    # original container has no kernel proof, no inherited evidence, and
    # cannot contribute to another app's own listener/certificate verdict.
    h.check(set(p["roles"])<=set(pids)<=set(p["roles"])|{"webmusic","qbittorrent"},"split_kernel_roles")
    stamps={name:process(pid) for name,pid in pids.items()}
    namespaces={}
    for name,stamp in stamps.items():
        h.check(stamp[0]==pids[name],"split_kernel_pid_changed")
        relay.caps(stamp[0])
        namespaces[name]=Path(f"/proc/{stamp[0]}/ns/net").stat().st_ino
    h.check(len(set(namespaces.values()))==len(namespaces),"split_kernel_namespace_overlap")
    shapes={}
    for c in p["candidates"]:
        name=c["adapter_id"]
        if name not in stamps:continue
        pid=stamps[name][0]
        if h.native_transport(c) is not None:
            one,roles=runtime._relay_projection(p,stamps)
            shapes[name]=relay.kernel_pin(one,roles)
        else:
            n=dual.direct_network(c);port=urlsplit(c["base_url"]).port or 443
            listening=relay.listener(pid,c["role"]["ip"],port)
            route=relay.native_route(relay._proc_read(Path(f"/proc/{pid}/net/route"),65536),n)
            info=[listening,route]
            if name=="qbittorrent":
                exe=runtime._version_owner(listening);info.append(exe)
                if (q:=n["p2p"]) is not None:
                    data=relay.listener(pid,n["egress"]["ip"],q["port"])
                    h.check(data[3]==[exe[0]],"split_qbit_data_owner")
                    info.extend([data,runtime._udp_listener(pid,n["egress"]["ip"],q["port"],exe[0])])
            shapes[name]=info
    h.check(all(process(stamp[0])==stamp and
                Path(f"/proc/{stamp[0]}/ns/net").stat().st_ino==namespaces[name]
                for name,stamp in stamps.items()),"split_kernel_changed")
    return stamps,namespaces,shapes


def observe_kernel_closed(p):
    """Concrete read-only root review; NOT an issuer or admission proof.

    Re-read static and kernel shape on both sides to catch role/restart
    races. QBit executable and reviewed P2P listeners are not weakened;
    webMusic native-relay listener, route and live certificate probes
    retain their old contract. Missing health/account/worker/IdP/gate/
    private-cursor evidence must still be supplied by a future issuer.
    """
    dual.validate(p)
    h.check(os.getresuid()==(0,0,0),"split_root_review_only")
    first=_one(p,pf.docker,pf.cert_sha)
    kernel=_kernel_shapes(p,first[2])
    second=_one(p,pf.docker,pf.cert_sha)
    h.check(first==second and kernel==_kernel_shapes(p,second[2]),"split_closed_shape_changed")
    return {"profile":PROFILE,"state":"kernel_shape_review_only","installed":False,"active":False,
            "stopped_routes":list(second[0]),"observed_app_shapes":sorted(kernel[2])}
