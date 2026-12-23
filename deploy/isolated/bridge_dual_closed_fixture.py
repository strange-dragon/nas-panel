"""Reusable isolated five-role dual CLOSED fixture setup.

No real deployment, alternate renderer, app source mutation, or positive
authorization. Use only from the guarded disposable trusted-main test runner.
The future runner owns actual Docker startup, root dual closed CLI and cleanup.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys

import bridge_business_setup as setup
import bridge_business_private_relay as music
import qbit_native_docker_fixture as qb

PROFILE = "dual_webmusic_qbittorrent_closed_v1"
QBIT_VERSION = "5.2.4"
QBIT_IMAGE = qb.IMAGES[QBIT_VERSION][0]+"@"+qb.IMAGES[QBIT_VERSION][1]
PUBLIC_HOSTS = (*setup.HOSTS, qb.PUBLIC)
ADMIN_GROUP = "nas-admins"
MUSIC_GROUPS = ["nasp-fixture-family-a", "nasp-fixture-family-b"]
SUBJECTS = {
    "a": ("nasp-fixture-alice", MUSIC_GROUPS[0]),
    "b": ("nasp-fixture-bob", MUSIC_GROUPS[1]),
    "admin_a": ("nasp-fixture-admin-alice", ADMIN_GROUP),
    "admin_b": ("nasp-fixture-admin-bob", ADMIN_GROUP),
    "outside": ("nasp-fixture-outsider", "nasp-fixture-outsiders"),
}


def qbit_networks(project, created, *, egress=False):
    """Create only the additional closed fixture bridge(s).

    Existing original relay helper creates music 'app'/'egress' first.
    qbit.choose_subnet reads actual existing host routes, so these do not
    collide with previously created identity/music Docker bridges.
    Caller retains exact created names immediately for bounded cleanup.
    No external user data or torrent traffic is requested.
    """
    out={}
    for key in (("app","egress") if egress else ("app",)):
        block=qb.choose_subnet();name=project+"-qb-"+key
        gw=str(block.network_address+1)
        opts=["--internal"] if key=="app" else ["--opt","com.docker.network.bridge.enable_ip_masquerade=false"]
        setup.docker("network","create",*opts,"--subnet",str(block),"--gateway",gw,name)
        created.append(name)
        raw=setup.docker("network","inspect","--format",
            "{{.Id}}|{{.Driver}}|{{.Internal}}|{{range .IPAM.Config}}{{.Gateway}};{{end}}",name).decode().strip().split("|")
        setup.require(len(raw)==4 and re.fullmatch("[a-f0-9]{64}",raw[0]) and
                      raw[1:]==["bridge","true" if key=="app" else "false",gw+";"],"dual fixture qbit bridge")
        out[key]={"name":name,"id":raw[0],"gateway":gw,"edge":str(block.network_address+10),
                  "panel":str(block.network_address+12),"native":str(block.network_address+11)}
    return out


def prepare_tls(root, identity_edge_ip, qbit_ip, actual_inputs, browser):
    """Reuse actual cert helpers, with per-application trust input files.

    The previous relay fixture certificate has the three old public SANs.
    Issue a distinct public leaf covering all FOUR exact fixture names, under
    that same disposable browser CA; keep the original dedicated private
    relay leaf unchanged. qBit has its separate native CA and its own
    unchanged application's native TLS configuration.
    """
    staging=root/"dual-tls-staging";setup.ensure(staging)
    tls=music.certificates(root,identity_edge_ip,staging,browser)
    qroot=root/"qbit-fixture";setup.ensure(qroot)
    qtls,qnative=qb.certs(qroot,qbit_ip)
    def openssl(*args):
        setup.cmd(["/usr/bin/openssl",*args],cwd=tls,timeout=30)
    openssl("req","-new","-newkey","rsa:2048","-noenc","-subj","/CN=dual-disposable-edge",
            "-keyout","dual-edge.key","-out","dual-edge.csr")
    setup.write(tls/"dual-edge.ext",("subjectAltName="+",".join("DNS:"+v for v in PUBLIC_HOSTS)
                    +"\nextendedKeyUsage=serverAuth\n").encode())
    openssl("x509","-req","-in","dual-edge.csr","-CA","ca.pem","-CAkey","ca.key","-CAcreateserial",
            "-days","1","-extfile","dual-edge.ext","-out","dual-edge.crt")
    os.chmod(tls/"dual-edge.crt",0o600);os.chmod(tls/"dual-edge.key",0o600)
    setup.write(tls/"dual-edge.pem",(tls/"dual-edge.crt").read_bytes()+(tls/"dual-edge.key").read_bytes())
    # Do not put the generic previous upstream-ca.pem in dual Artifacts:
    # the actual reviewed input set is exact and per-app.
    mca=(tls/"ca.pem").read_bytes();qca=(qtls/"ca.crt").read_bytes()
    setup.require(mca!=qca,"dual independent CA")
    setup.write(actual_inputs/"upstream-webmusic-ca.pem",mca)
    setup.write(actual_inputs/"upstream-qbittorrent-ca.pem",qca)
    combined=root/"dual-panel-ca.pem"
    setup.write(combined,mca.rstrip()+b"\n"+qca.rstrip()+b"\n",0o644)
    os.environ["SSL_CERT_FILE"]=str(combined)  # process-local/root CLI only
    return {"edge":tls,"qbit":qtls,"qbit_native_mount":qnative,"qbit_root":qroot,
            "panel_ca":combined,"music_ca":actual_inputs/"upstream-webmusic-ca.pem",
            "qbit_ca":actual_inputs/"upstream-qbittorrent-ca.pem"}


def prepare_qbit_profile(bundle,qbit_ip,password):
    state=bundle["qbit_root"]/"state"
    qb.qbit_config(state,qbit_ip,password,QBIT_VERSION)
    return state


def compose_spec(root,source,project,identity_name,identity_ips,panel_image,edge_image,certifi,cfg,env,
                 bundle,art,music_nets,qbit_nets,qbit_state):
    """Exactly the five actual service roles; no witness or second proxy."""
    spec=music.compose_spec(root,source,project,identity_name,identity_ips,panel_image,edge_image,certifi,
                            cfg,env,bundle["edge"],art,music_nets)
    roles=spec["services"];net=qbit_nets["app"]
    edge=roles["haproxy"];panel=roles["panel"]
    edge["networks"]["qb-app"]={"ipv4_address":net["edge"]}
    panel["networks"]["qb-app"]={"ipv4_address":net["panel"]}
    # Actual source-specific connector URLs only: edge auth-link relay and
    # native qBit management IP (not app subnet or egress subnet).
    panel["environment"]["UPSTREAM_ALLOWED_CIDRS"]=identity_ips["haproxy"]+"/32,"+net["native"]+"/32"
    for role,dst,path in ((edge,"/etc/nas-enrollment/tls.pem",bundle["edge"]/"dual-edge.pem"),
                          (panel,certifi,bundle["panel_ca"])):
        hits=[m for m in role["volumes"] if m["target"]==dst and m["read_only"]]
        setup.require(len(hits)==1,"dual fixture expected mount")
        hits[0]["source"]=str(path)
    def mount(src,dst,ro=True):
        return {"type":"bind","source":str(src),"target":dst,"read_only":ro,"bind":{"create_host_path":False}}
    qnets={"qb-app":{"ipv4_address":net["native"]}}
    if "egress" in qbit_nets:
        qnets["qb-egress"]={"ipv4_address":qbit_nets["egress"]["native"],"gw_priority":1}
    roles["qbittorrent"]={
        "image":QBIT_IMAGE,"user":f"{qb.UID}:{qb.UID}","pull_policy":"never","restart":"no",
        "security_opt":["no-new-privileges:true"],"cap_drop":["ALL"],"read_only":True,
        "pids_limit":128,"mem_limit":"768m","tmpfs":["/tmp:rw,nosuid,nodev,size=32m,mode=1777"],
        "entrypoint":["/usr/bin/qbittorrent-nox"],"command":["--confirm-legal-notice","--profile=/fixture/state",
                    f"--webui-port={qb.PORT}","--torrenting-port=6881"],
        "environment":{"HOME":"/fixture/state/home","XDG_RUNTIME_DIR":"/fixture/state/runtime","LANG":"C"},
        "networks":qnets,"volumes":[mount(bundle["qbit_native_mount"],"/fixture/native-tls"),
                                     mount(qbit_state,"/fixture/state",False)],
    }
    spec["networks"]["qb-app"]={"external":True,"name":net["name"]}
    if "egress" in qbit_nets:
        spec["networks"]["qb-egress"]={"external":True,"name":qbit_nets["egress"]["name"]}
    setup.require(set(roles)=={"haproxy","authelia","panel","webmusic","qbittorrent"} and
                  all(not r.get("ports") and not r.get("network_mode") for r in roles.values()),
                  "dual fixture exact roles")
    return spec


def service_payloads(identity_ips,qbit_nets):
    """Write these through existing real Panel store after the real DB starts."""
    qip=qbit_nets["app"]["native"]
    return {
        "webmusic":{"name":"Fixture music","adapter_id":"webmusic",
            "base_url":"https://"+identity_ips["haproxy"]+":"+str(music.PORT),
            "public_url":"https://music.r09.test","visibility":"groups","allowed_groups":MUSIC_GROUPS,
            "credential_mode":"per-user"},
        "qbittorrent":{"name":"Fixture qBit","adapter_id":"qbittorrent","base_url":f"https://{qip}:{qb.PORT}",
            "public_url":"https://"+qb.PUBLIC,"visibility":"admin","allowed_groups":[],"credential_mode":"shared"},
    }


def file_hashes(bundle):
    # Actual public leaf, actual relay leaf, actual qBit native leaf and
    # independent exact reviewed CA bytes. No synthetic positive root proof.
    def leaf(path):
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(path.read_text())).hexdigest()
    return {"edge":leaf(bundle["edge"]/"dual-edge.crt"),"music_leaf":leaf(bundle["edge"]/"relay.crt"),
            "qbit_leaf":leaf(bundle["qbit"]/"leaf.crt"),
            "music_ca":hashlib.sha256(bundle["music_ca"].read_bytes()).hexdigest(),
            "qbit_ca":hashlib.sha256(bundle["qbit_ca"].read_bytes()).hexdigest()}


def policy(deployment,daemon,identity_id,identity_subnet,roles,services,candidate_ids,identity_ips,music_nets,qbit_nets,pins):
    """Use real Docker role pins and actual Panel service rows when running CI."""
    from app import enrollment_host as h
    payloads=service_payloads(identity_ips,qbit_nets);app=qbit_nets["app"]
    qdirect={"network_id":app["id"],"edge_ip":app["edge"],"panel_ip":app["panel"],"egress":None,"p2p":None}
    if "egress" in qbit_nets:
        e=qbit_nets["egress"]
        qdirect["egress"]={"network_id":e["id"],"ip":e["native"],"gateway_ip":e["gateway"]}
    result={"version":1,"managed_profile":PROFILE,"deployment":deployment,"daemon_id":daemon,
            "network_id":identity_id,"panel_origin":"https://panel.r09.test","issuer_origin":"https://auth.r09.test",
            "admin_groups":[ADMIN_GROUP],"tls_cert_sha256":pins["edge"],
            "roles":{k:roles[k] for k in ("haproxy","panel","authelia")},"candidates":[]}
    for adapter in ("webmusic","qbittorrent"):
        item=payloads[adapter];row=services[adapter]
        config={ "candidate_id":candidate_ids[adapter],"service_id":row["id"],"label":item["name"],
                 "adapter_id":adapter,"config_revision":row["config_revision"],"base_url":item["base_url"],
                 "public_url":item["public_url"],"visibility":item["visibility"],"panel_groups":item["allowed_groups"],
                 "credential_mode":item["credential_mode"],"role":roles[adapter],
                 "allowed_groups":sorted([ADMIN_GROUP,*item["allowed_groups"]]),
                 "qbit_version":None if adapter=="webmusic" else QBIT_VERSION,
                 "upstream_tls_name":music.DNS if adapter=="webmusic" else qb.TLS_NAME,
                 "upstream_leaf_sha256":pins["music_leaf" if adapter=="webmusic" else "qbit_leaf"],
                 "upstream_ca_sha256":pins["music_ca" if adapter=="webmusic" else "qbit_ca"]}
        if adapter=="webmusic":
            config["native_transport"]=music.transport(identity_id,identity_subnet,music_nets)
        else:
            config["shared_admin_confirmed"]=True;config["direct_network"]=qdirect
        result["candidates"].append(config)
    return h.validate(result)


def wait_qbit_native(bundle,native_ip,pin):
    """Only actual original native startup and strict anonymous TLS readiness."""
    from app.enrollment_preflight import upstream_leaf
    base=f"https://{native_ip}:{qb.PORT}"
    observed=qb.native_tls_wait(base,qb.TLS_NAME,bundle["qbit_ca"],pin,upstream_leaf)
    setup.require(observed["production_peer"]=="verified","dual native qbit TLS")
    try:
        upstream_leaf(base,music.DNS,cafile=str(bundle["qbit_ca"]))
    except ssl.SSLCertVerificationError:
        pass
    else:
        raise RuntimeError("dual wrong qbit TLS name")
    try:
        upstream_leaf(base,qb.TLS_NAME,cafile=str(bundle["music_ca"]))
    except ssl.SSLCertVerificationError:
        pass
    else:
        raise RuntimeError("dual wrong qbit CA")
    return True


def dual_cli(source, action, *args):
    """Invoke only the actual isolated dual closed root CLI, never positive."""
    from app import enrollment_host as h
    source=Path(source)
    setup.require(os.getresuid()==(0,0,0) and source==source.resolve() and
                  source.parent.parent==Path("/run") and source.name=="source" and
                  re.fullmatch(r"nasp-biz-[a-z0-9-]+",source.parent.name) and source.parent.stat().st_uid==0 and
                  not(source.parent.stat().st_mode&0o077) and
                  all(os.getenv(k)==v for k,v in {"GITHUB_ACTIONS":"true","CI":"true","RUNNER_ENVIRONMENT":"github-hosted",
                      "GITHUB_REF":"refs/heads/main","GITHUB_EVENT_NAME":"push","GITHUB_REPOSITORY":"strange-dragon/nas-panel"}.items()),
                  "dual closed fixture root only")
    arity={"runtime-dual-seed":2,"runtime-dual-enroll":1,"runtime-dual-poll":0,
           "runtime-dual-stage":1,"runtime-dual-install-closed":4,"runtime-dual-prove-closed":0}
    setup.require(action in arity and len(args)==arity[action],"dual closed CLI action")
    if action=="runtime-dual-install-closed":
        setup.require(args[-1]=="--maintenance","dual closed CLI maintenance")
    ans=subprocess.run([sys.executable,"-IB",str(source/"server/enrollment_dual_admin.py"),
                        "--panel-uid",str(setup.PANEL_UID),action,*map(str,args)],stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=240,
                       env=setup.CLEAN|{"SSL_CERT_FILE":os.environ["SSL_CERT_FILE"]})
    # No raw CLI errors, credentials, request or source paths emitted.
    setup.require(ans.returncode==0 and len(ans.stdout)<=65536,"dual closed CLI refused")
    value=h.decode(ans.stdout)
    setup.require(type(value) is dict and value.get("active",False) is False and
                  value.get("production_enable",False) is False,"dual closed CLI result")
    if action in ("runtime-dual-enroll","runtime-dual-install-closed","runtime-dual-prove-closed"):
        expected={"runtime-dual-enroll":"dual_seed_verified","runtime-dual-install-closed":"dual_closed_installed",
                  "runtime-dual-prove-closed":"dual_closed_proved"}[action]
        setup.require(value.get("state")==expected,"dual closed CLI phase")
    if action=="runtime-dual-seed":
        setup.require(value.get("seeded") is True and re.fullmatch("[a-f0-9]{64}",value.get("runtime_key","")),
                      "dual closed CLI seed readback")
    return value
