"""Explicit two-app structural candidate; no production apply or lease issuer.

Shared host policy and public renderer primitives are reused. Never select
this profile in the existing single-webMusic transition or renewal drivers.
"""
from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
from pathlib import Path
from urllib.parse import urlsplit

from . import enrollment_host as h, enrollment_preflight as pf, enrollment_runtime as rt
from .enrollment_files import file_bytes, secure_parents
from .integrations.browser_session import qbit_native_basic_supported
from .integrations.bridge_proxy_plan import build_preview as proxy_preview

PROFILE="dual_webmusic_qbittorrent_closed_v1"
CA_FILES={"webmusic":"upstream-webmusic-ca.pem","qbittorrent":"upstream-qbittorrent-ca.pem"}
INPUTS=("auth-request.lua","http.lua","lpeg.so",*CA_FILES.values())
_TOP="version deployment daemon_id network_id panel_origin issuer_origin admin_groups tls_cert_sha256 roles candidates"


def direct_network(c):
    n=h.obj(c["direct_network"],"network_id edge_ip panel_ip egress p2p")
    h.match(n["network_id"],h.HASH)
    for k in ("edge_ip","panel_ip"):h.private_v4(n[k])
    e=n["egress"]
    if e is not None:
        h.obj(e,"network_id ip gateway_ip")
        h.match(e["network_id"],h.HASH)
        h.private_v4(e["ip"]);h.private_v4(e["gateway_ip"])
    q=n["p2p"]
    if q is not None:
        h.check(c["adapter_id"]=="qbittorrent" and e is not None,"dual_p2p_requires_reviewed_egress")
        h.obj(q,"port host_ips")
        port=h.integer(q["port"],1024,65535)
        h.check(port not in (urlsplit(c["base_url"]).port or 443,8788,9091,h.RELAY_PORT),
                "dual_p2p_overlaps_management")
        ips=q["host_ips"]
        h.check(isinstance(ips,list) and 1<=len(ips)<=8,"dual_p2p_bind_required")
        for v in ips:
            ip=ipaddress.IPv4Address(v)
            h.check(isinstance(v,str) and str(ip)==v and not(ip.is_multicast or ip.is_reserved or ip.is_link_local),
                    "dual_p2p_ipv4_only")
        h.check(ips==sorted(set(ips)) and ("0.0.0.0" not in ips or ips==["0.0.0.0"]),"dual_p2p_bind_overlap")
    return n


def validate(p):
    h.obj(p,_TOP+" managed_profile")
    h.check(p["managed_profile"]==PROFILE,"unsupported_managed_profile")
    cs=p["candidates"]
    h.check(isinstance(cs,list) and len(cs)==2 and all(isinstance(c,dict) for c in cs)
            and [c.get("adapter_id") for c in cs]==["webmusic","qbittorrent"],
            "dual_exact_webmusic_qbit_order")
    # Reuse the existing strongly typed per-service schema (including old
    # revisions, origins, visibility, credential model and group ceilings).
    # Validate each actual candidate directly, with only the new host-owned
    # topology/CA fields removed for the legacy per-service validator.
    for c in cs:
        h.match(c.get("upstream_ca_sha256"),h.HASH)
        ext={"upstream_ca_sha256"}
        if "native_transport" in c:
            h.check(c["adapter_id"]=="webmusic" and "direct_network" not in c,"dual_transport_conflict")
        else:
            ext.add("direct_network")
            h.check("direct_network" in c,"dual_direct_network_required")
            direct_network(c)
        if c["adapter_id"]=="qbittorrent":
            ext.add("shared_admin_confirmed")
            h.check(c.get("shared_admin_confirmed") is True and c.get("credential_mode")=="shared"
                    and c.get("visibility")=="admin" and c.get("panel_groups")==[]
                    and qbit_native_basic_supported(c.get("qbit_version")),
                    "dual_qbit_shared_native_basic_required")
            h.match(c["qbit_version"],r"v?[0-9]{1,4}(?:[.][0-9]{1,4}){2}")
        one={k:v for k,v in p.items() if k not in ("managed_profile","candidates")}
        one["candidates"]=[{k:v for k,v in c.items() if k not in ext}]
        h.validate(one)
        h.tls_name(c.get("upstream_tls_name"))
    # Global uniqueness and compartment boundaries. Neither app is in the
    # IdP identity network; only an explicit direct TLS app-link includes
    # the Panel, and no app can participate in the other app's data network.
    for k in ("candidate_id","service_id","public_url","base_url","upstream_tls_name","upstream_leaf_sha256"):
        h.check(len({c[k] for c in cs})==2,"dual_candidate_overlap")
    public={h.origin(p["panel_origin"]),h.origin(p["issuer_origin"]),*[h.origin(c["public_url"]) for c in cs]}
    h.check(not any(c["upstream_tls_name"] in public or c["upstream_leaf_sha256"]==p["tls_cert_sha256"]
                    for c in cs),"dual_upstream_identity_overlap_public")
    roles=list(p["roles"].values())+[c["role"] for c in cs]
    h.check(len({r["cid"] for r in roles})==5 and
            len({(r["compose_project"],r["compose_service"]) for r in roles})==5,"dual_role_overlap")
    ips=[h.private_v4(r["ip"]) for r in roles];nets=[p["network_id"]]
    for c in cs:
        n=h.native_transport(c)
        if n is not None:
            h.check(n["identity_network_id"]==p["network_id"],"dual_relay_identity_network")
            nets.append(n["app_network_id"]);ips.extend([n["edge_app_ip"],n["host_probe_ip"]])
        else:
            n=direct_network(c)
            nets.append(n["network_id"]);ips.extend([n["edge_ip"],n["panel_ip"]])
        if n["egress"] is not None:
            e=n["egress"]
            nets.append(e["network_id"]);ips.extend([e["ip"],e["gateway_ip"]])
    h.check(len(set(nets))==len(nets) and len(set(ips))==len(ips),"dual_network_identity_overlap")
    return p


def role_networks(p):
    validate(p)
    out={r["cid"]:{p["network_id"]:r["ip"]} for r in p["roles"].values()}
    edge=out[p["roles"]["haproxy"]["cid"]];panel=out[p["roles"]["panel"]["cid"]]
    for c in p["candidates"]:
        n=h.native_transport(c)
        if n is not None:
            net=n["app_network_id"];edge[net]=n["edge_app_ip"]
        else:
            n=direct_network(c);net=n["network_id"]
            edge[net]=n["edge_ip"];panel[net]=n["panel_ip"]
        app={net:c["role"]["ip"]};out[c["role"]["cid"]]=app
        if n["egress"] is not None:
            app[n["egress"]["network_id"]]=n["egress"]["ip"]
    return out


def direct_backend(c,*,health):
    n=direct_network(c);ip=h.private_v4(c["role"]["ip"])
    u=urlsplit(c["base_url"]);port=h.integer(u.port or 443,1,65535)
    h.check(c["base_url"]=="https://"+ip+(f":{port}" if port!=443 else ""),"dual_native_https_required")
    name=h.tls_name(c["upstream_tls_name"])
    ca=rt.LUA+"/"+CA_FILES[c["adapter_id"]]
    check=f" check check-sni {name} inter 10s" if health else ""
    # Only a native TLS handshake for qBit health: protected version/API
    # probes require genuine Basic/SID and never enter a health interval.
    return [f"server application {ip}:{port} source {n['edge_ip']} ssl verify required "
            f"ca-file {ca} verifyhost {name} sni str({name}){check} ssl-min-ver TLSv1.2"]


def _bindings(plan,p):
    h.obj(plan,"version generation stage authority_sha256 bindings review_fragments closed_haproxy managed_profile production_enable")
    h.integer(plan["version"],1,1)
    h.check(plan["stage"]=="candidate_not_applied"
            and plan["managed_profile"]==PROFILE and plan["production_enable"] is False
            and plan["authority_sha256"]==h.digest(p),"dual_candidate_changed")
    h.integer(plan["generation"],0,h.MAXREV)
    bs=plan["bindings"];cs={c["service_id"]:c for c in p["candidates"]}
    h.check(isinstance(bs,dict) and set(bs)<=set(cs) and (not bs or plan["generation"]>0),"dual_bindings")
    for sid,b in bs.items():
        c=cs[sid]
        h.obj(b,"config_revision binding_sha256 edge_groups desired_revision qbit_version upstream_leaf_sha256 upstream_tls_name")
        vector=["nas-panel-bridge-binding-v1",p["panel_origin"],sid,c["config_revision"],c["adapter_id"],
                c["base_url"],c["public_url"],c["visibility"],c["panel_groups"],c["credential_mode"],c["qbit_version"]]
        h.integer(b["config_revision"],1,h.MAXREV)
        h.check(b["config_revision"]==c["config_revision"] and b["binding_sha256"]==h.digest(vector)
                and b["qbit_version"]==c["qbit_version"] and b["upstream_leaf_sha256"]==c["upstream_leaf_sha256"]
                and b["upstream_tls_name"]==c["upstream_tls_name"],"dual_binding_changed")
        h.integer(b["desired_revision"],1,plan["generation"])
        gs=h.groups(b["edge_groups"],1)
        h.check(set(p["admin_groups"])<=set(gs)<=set(c["allowed_groups"]),"dual_group_scope")
    return bs


def check_inputs(p,runtime_inputs):
    h.check(isinstance(runtime_inputs,dict) and set(runtime_inputs)==set(INPUTS),"dual_runtime_inputs")
    for value in runtime_inputs.values():h.match(value,h.HASH)
    for c in p["candidates"]:
        h.check(runtime_inputs[CA_FILES[c["adapter_id"]]]==c["upstream_ca_sha256"],"dual_ca_changed")


def render_closed(plan,p,idp_base,*,runtime_inputs):
    """Review-only exact complete HOLD and target defaults-closed generation.

    One common map, one root maintenance transaction/IdP, one gateway.
    No runtime mutation or positive lease authorization in this module.
    """
    validate(p);check_inputs(p,runtime_inputs);bindings=_bindings(plan,p)
    cs=p["candidates"];ph=h.origin(p["panel_origin"]);ih=h.origin(p["issuer_origin"])
    hosts=[h.origin(c["public_url"]) for c in cs]
    base=rt._idp_base(p,idp_base);rules=base["access_control"]["rules"]
    if bindings:
        rules.append({"domain":ph,"resources":[r"^/api/browser-bridge/(bind|start|unbind|status/[a-f0-9]{32})$"],
                      "policy":"two_factor"})
    for c,host in zip(cs,hosts,strict=True):
        if (b:=bindings.get(c["service_id"])) is not None:
            rules.append({"domain":host,"policy":"two_factor","subject":["group:"+g for g in b["edge_groups"]]})
        rules.append({"domain":host,"policy":"deny"})
    idp=h.data(base)+b"\n"
    source=h.digest({"profile":PROFILE,"plan":plan,"policy":p,"idp_sha":hashlib.sha256(idp).hexdigest(),
                     "runtime_inputs":runtime_inputs,"native_admission_contract":"worker-local-dual-deadline-v1"})
    allhosts=" ".join(v for name in (ph,ih,*hosts) for v in (name,name+":443"))
    managed_hosts=" ".join(v for name in hosts for v in (name,name+":443"))
    formals=[proxy_preview(c|{"id":c["service_id"]},p["panel_origin"],authelia_backend="be_authelia",
                           broker_backend="be_nasp_broker",app_backend="be_nasp_"+c["service_id"]) for c in cs]
    common=formals[0]["panel_gateway_rules"]
    h.check(all(f["panel_gateway_rules"]==common for f in formals),"dual_shared_panel_gateway_changed")
    # App-specific ACL names are host-derived and unique. Do not merge any
    # ambient proxy/IdP config or duplicate the Panel ForwardAuth rule.
    app_acls=[{line.split()[1] for line in f["app_frontend_rules"] if line.startswith("acl ")} for f in formals]
    h.check(not app_acls[0]&app_acls[1] and all(not ac&{line.split()[1] for line in common if line.startswith("acl ")}
                                              for ac in app_acls),"dual_acl_collision")
    def cfg(phase):
        marker="nasp-"+h.digest([source,phase])
        text=rt._edge_header(marker,allhosts,ph,ih,managed_hosts)
        if phase=="hold" or not bindings:
            text+=f"    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_managed\n"
            text+=f"    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_panel nasp_bridge\n"
        # Any available/retired instance remains hard closed even if the
        # global release map is later opened for another approved route.
        inactive=[host for c,host in zip(cs,hosts,strict=True) if c["service_id"] not in bindings]
        if inactive:
            denied=" ".join(v for name in inactive for v in (name,name+":443"))
            text+=f"    acl nasp_dual_inactive hdr(host) -i {denied}\n"
            text+=f"    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_dual_inactive\n"
        text+=rt._edge_rules()
        text+="".join("    "+line+"\n" for line in common)
        for f in formals:
            text+="".join("    "+line+"\n" for line in f["app_frontend_rules"])
        text+=rt._edge_backends(ph,ih,p["roles"]["panel"]["ip"],p["roles"]["authelia"]["ip"])
        for c,f in zip(cs,formals,strict=True):
            sid=c["service_id"];staged=sid in bindings
            text+=f"backend be_nasp_{sid}\n"
            if h.native_transport(c) is not None:text+=rt.native_admission_rules()
            text+="".join("    "+line+"\n" for line in f["business_backend_response_rules"])
            lines=h.relay_http_backend(c,health=staged) if h.native_transport(c) is not None else direct_backend(c,health=staged)
            text+="".join("    "+line+"\n" for line in lines)
        if (n:=h.native_transport(cs[0])) is not None:text+=rt.private_native(p,cs[0],n)
        return marker,text.encode()
    hm,hold=cfg("hold");tm,target=cfg("target")
    health={c["service_id"]:{"backend":"be_nasp_"+c["service_id"],"server":"application",
              "check_status":"L7OK" if h.native_transport(c) is not None else "L6OK"}
            for c in cs if c["service_id"] in bindings}
    return {"profile":PROFILE,"production_enable":False,"maintenance_scope":"all_managed_routes",
            "source_sha256":source,"hold_marker":hm,"target_marker":tm,"hold.cfg":hold,
            "target.cfg":target,"configuration.json":idp,"closed.map":b"release closed\n",
            "health":health}


def check_networks(p,run=pf.docker):
    """Independent exact Docker network membership, not a runtime proof."""
    expected=role_networks(p)
    egresses={};reviewed_gateways={}
    cs=p["candidates"]
    if (relay:=h.native_transport(cs[0])) is not None:
        reviewed_gateways[p["network_id"]]=relay["host_probe_ip"]
    for c in cs:
        n=h.native_transport(c) or direct_network(c)
        if n["egress"] is not None:
            e=n["egress"];egresses[e["network_id"]]=e;reviewed_gateways[e["network_id"]]=e["gateway_ip"]
    netids=set().union(*(set(n) for n in expected.values()))
    gateways={};subnets=[]
    for net in sorted(netids):
        peers={cid:ns[net] for cid,ns in expected.items() if net in ns}
        f=run(["network","inspect","--format",pf.RELAY_NET_FMT,net]).split("|")
        h.check(len(f)==7 and f[:5]==[net,"bridge","local","false" if net in egresses else "true","false"],
                "dual_network_unisolated")
        cfg=json.loads(f[5])
        h.check(isinstance(cfg,list) and len(cfg)==1 and isinstance(cfg[0],dict) and set(cfg[0])=={"Subnet","Gateway"},
                "dual_network_ipam")
        subnet=ipaddress.IPv4Network(cfg[0]["Subnet"])
        h.private_v4(str(subnet.network_address+1));h.private_v4(str(subnet.broadcast_address-1))
        h.check(subnet.prefixlen<31 and all(not subnet.overlaps(x) for x in subnets),"dual_network_overlap")
        subnets.append(subnet)
        gw=h.private_v4(cfg[0]["Gateway"])
        h.check(ipaddress.IPv4Address(gw) in subnet and gw not in {str(subnet.network_address),str(subnet.broadcast_address),*peers.values()},
                "dual_network_gateway")
        if net in reviewed_gateways:h.check(gw==reviewed_gateways[net],"dual_reviewed_gateway_changed")
        actual=pf._network_pairs(f[6],cidr=True)
        h.check(set(actual)==set(peers) and all(str(v.ip)==peers[cid] and v.network==subnet
                    and v.ip not in (subnet.network_address,subnet.broadcast_address) for cid,v in actual.items()),
                "dual_unexpected_network_peers")
        gateways[net]=gw
    return gateways


def _ports(role,ports,p):
    """Only reviewed public HTTPS and exact qBit data TCP+UDP are permitted."""
    if role=="haproxy":
        if ports:
            h.check(isinstance(ports,dict) and set(ports)=={"443/tcp"} and isinstance(ports["443/tcp"],list)
                    and ports["443/tcp"] and all(isinstance(v,dict) and set(v)=={"HostIp","HostPort"}
                    and v["HostPort"]=="443" for v in ports["443/tcp"]),"dual_edge_private_port_published")
        return
    q=direct_network(p["candidates"][1])["p2p"] if role=="qbittorrent" else None
    if q is None:
        h.check(not ports,"dual_unreviewed_published_port")
        return
    want={f"{q['port']}/{proto}":{(ip,str(q["port"])) for ip in q["host_ips"]} for proto in ("tcp","udp")}
    h.check(isinstance(ports,dict) and set(ports)==set(want),"dual_qbit_p2p_port_drift")
    for k,items in ports.items():
        h.check(isinstance(items,list) and all(isinstance(v,dict) and set(v)=={"HostIp","HostPort"}
                    and isinstance(v["HostIp"],str) and isinstance(v["HostPort"],str) for v in items)
                and len(items)==len(want[k]) and {(v["HostIp"],v["HostPort"]) for v in items}==want[k],
                "dual_qbit_p2p_bind_drift")


def readback(p,*,run=pf.docker,cert_check=pf.cert_sha):
    """Read only explicit role/daemon/network/cert pins. No native mutation.

    Kept separate from the old enrollment CLI to avoid enabling an unproved
    two-application production scope. Actual listeners/worker/IdP/probe and
    independent release proof are still required.
    """
    validate(p);expected=role_networks(p)
    h.check(run(["info","--format","{{.ID}}"])==p["daemon_id"],"daemon_changed")
    roles=p["roles"]|{c["adapter_id"]:c["role"] for c in p["candidates"]}
    for name,r in roles.items():
        f=run(["inspect","--type","container","--format",pf.FMT,r["cid"]]).split("|")
        h.check(len(f)==6 and f[:5]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true"] and
                pf._network_pairs(f[5])==expected[r["cid"]],"dual_role_changed")
        f=run(["inspect","--type","container","--format",pf.RELAY_SHAPE_FMT,r["cid"]]).split("|")
        h.check(len(f)==9 and f[:2]==["false","false"],"dual_role_privileged")
        ports,mode,added,dropped,security,pid,ipc=(json.loads(v) for v in f[2:])
        h.check(isinstance(mode,str) and mode not in ("host","none","default","bridge") and not mode.startswith("container:")
                and pid in ("","private") and isinstance(ipc,str) and ipc!="host" and not ipc.startswith("container:"),
                "dual_role_namespace")
        h.check(not added and isinstance(dropped,list) and all(isinstance(v,str) for v in dropped),"dual_role_caps")
        caps={v.removeprefix("CAP_") for v in dropped}
        h.check("ALL" in caps or {"NET_RAW","NET_ADMIN"}<=caps,"dual_role_caps")
        h.check(isinstance(security,list) and any(v in security for v in ("no-new-privileges","no-new-privileges:true")),
                "dual_role_privilege_escalation")
        _ports(name,ports,p)
    gateways=check_networks(p,run)
    edge=p["roles"]["haproxy"]["cid"]
    m=run(["inspect","--type","container","--format",pf.MOUNT,edge]).split("|")
    h.check(len(m)==3 and m[0]=="bind" and m[2]=="false" and cert_check(m[1])==p["tls_cert_sha256"],
            "dual_public_cert_changed")
    if h.native_transport(p["candidates"][0]) is not None:
        n=run(["inspect","--type","container","--format",pf.RELAY_MOUNT,edge]).split("|")
        h.check(len(n)==3 and n[0]=="bind" and n[2]=="false" and n[1]!=m[1] and
                cert_check(n[1])==p["candidates"][0]["upstream_leaf_sha256"],"dual_relay_cert_changed")
    return {"profile":PROFILE,"network_gateways":gateways,"installed":False,"active":False}


def verify_upstreams(p,inputs_dir,*,leaf_check=pf.upstream_leaf):
    """Exact per-app CA hash and dual SAN/leaf handshakes, no credentials.

    Root inputs must be secure local files. No replacement or install.
    This is preflight only; paired actual role/native business proof later.
    """
    validate(p);root=Path(inputs_dir);secure_parents(root)
    for c in p["candidates"]:
        ca=root/CA_FILES[c["adapter_id"]]
        secure_parents(ca)
        raw=file_bytes(ca,0,0o600,1048576)
        h.check(hashlib.sha256(raw).hexdigest()==c["upstream_ca_sha256"],"dual_ca_changed")
        pin=c["upstream_leaf_sha256"];url=c["base_url"];name=c["upstream_tls_name"]
        h.check(leaf_check(url,name)==pin and leaf_check(url,name,cafile=str(ca))==pin,"dual_upstream_tls_changed")
        secure_parents(ca)
        h.check(file_bytes(ca,0,0o600,1048576)==raw,"dual_ca_changed_during_proof")
    return True
