"""Dedicated single-webMusic managed edge, always generated closed.

Root authority supplies all operands. Existing generic HAProxy configurations
and non-managed virtual hosts are not accepted as merge input.
"""
import copy
from urllib.parse import urlsplit
from . import enrollment_host as h
from .integrations.bridge_proxy_plan import build_preview as proxy_preview, _FIELDS

ROOT="/run/nas-managed"
CFG=ROOT+"/current/haproxy.cfg"
IDP_CFG=ROOT+"/current/configuration.json"
MAP=ROOT+"/current/closed.map"
CA=ROOT+"/inputs/upstream-ca.pem"
LUA=ROOT+"/inputs"
EDGE="/etc/nas-enrollment/tls.pem"
MASTER="/run/nas-proxy-control/master.sock"
STATUS=r"^/api/browser-bridge/status/[a-f0-9]{32}$"
CTRL="/api/browser-bridge/bind /api/browser-bridge/start /api/browser-bridge/unbind"


def render(plan,p,idp_base,*,runtime_inputs=None):
    """Return two coherent closed runtime generations and complete IdP JSON.

    Neither caller strings nor externally supplied generated fragments become
    proxy configuration text. The native app route is the official Panel rule
    generator; every other operand is typed host policy.
    """
    h.validate(p);h.check(len(p["candidates"])==1,"single_instance_profile")
    c=p["candidates"][0];h.check(c["adapter_id"]=="webmusic","single_webmusic_profile")
    name=h.tls_name(c.get("upstream_tls_name"))
    h.check(plan["stage"]=="candidate_not_applied" and plan["authority_sha256"]==h.digest(p))
    sid=c["service_id"];b=plan["bindings"].get(sid)
    h.check(set(plan["bindings"])<={sid})
    h.check(all(":" not in r["ip"] for r in list(p["roles"].values())+[c["role"]]),"ipv4_only")
    ph=h.origin(p["panel_origin"]);ih=h.origin(p["issuer_origin"]);ah=h.origin(c["public_url"])
    # This isn't a general YAML merger: an operator-owned dedicated IdP JSON
    # base with exactly our default-deny rule, and a single reviewed cookie.
    base=copy.deepcopy(idp_base)
    h.check(base.get("access_control")=={"default_policy":"deny","rules":[{"domain":ih,"policy":"deny"}]},
            "unmanaged_access_rules")
    cookies=base.get("session",{}).get("cookies")
    h.check(isinstance(cookies,list) and len(cookies)==1 and
            cookies[0].get("name")=="nas_panel_identity" and cookies[0].get("domain")==ph.split(".",1)[1] and
            cookies[0].get("authelia_url")==p["issuer_origin"],"unmanaged_cookie")
    h.check(base.get("server",{}).get("address")=="tcp://:9091/","idp_endpoint_mismatch")
    rules=base["access_control"]["rules"]
    if b:
        gs=h.groups(b["edge_groups"],1)
        h.check(set(p["admin_groups"])<=set(gs)<=set(c["allowed_groups"]))
        rules.extend([{"domain":ph,"resources":[r"^/api/browser-bridge/(bind|start|unbind|status/[a-f0-9]{32})$"],"policy":"two_factor"},
                      {"domain":ah,"policy":"two_factor","subject":["group:"+g for g in gs]},
                      {"domain":ah,"policy":"deny"}])
    else:
        rules.append({"domain":ah,"policy":"deny"})
    idp_bytes=h.data(base)+b"\n"
    source=h.digest({"plan":plan,"policy":p,"idp_sha":h.hashlib.sha256(idp_bytes).hexdigest(),"runtime_inputs":runtime_inputs})
    allhosts=" ".join(hn for host in (ph,ih,ah) for hn in (host,host+":443"))
    app="be_nasp_"+sid
    formal=proxy_preview(c|{"id":sid},p["panel_origin"],authelia_backend="be_authelia",broker_backend="be_nasp_broker",app_backend=app)
    ip=c["role"]["ip"];port=urlsplit(c["base_url"]).port or 443
    panel_ip=p["roles"]["panel"]["ip"];idp_ip=p["roles"]["authelia"]["ip"]

    def cfg(phase):
        marker="nasp-"+h.digest([source,phase])
        text=f"""global
    description {marker}
    master-worker no-exit-on-failure
    hard-stop-after 10s
    nbthread 1
    lua-prepend-path {LUA}/?.lua
    lua-prepend-path {LUA}/?.so cpath
    lua-load {LUA}/auth-request.lua
defaults
    mode http
    timeout connect 4s
    timeout client 35s
    timeout server 35s
frontend nasp_edge
    bind :443 ssl crt {EDGE} strict-sni ssl-min-ver TLSv1.2 alpn h2,http/1.1
    http-request deny unless {{ req.hdr_cnt(host) eq 1 }}
    http-request set-var(txn.nasp_sni) ssl_fc_sni,lower
    acl nasp_matching_sni req.hdr(host),lower,field(1,:),strcmp(txn.nasp_sni) eq 0
    acl nasp_known hdr(host) -i {allhosts}
    http-request return status 421 hdr Cache-Control no-store if {{ ssl_fc_alpn -m str h2 }} nasp_known !nasp_matching_sni
    http-request deny unless nasp_matching_sni nasp_known
    acl nasp_panel hdr(host) -i {ph} {ph}:443
    acl nasp_idp hdr(host) -i {ih} {ih}:443
    acl nasp_managed hdr(host) -i {ah} {ah}:443
    acl nasp_bridge path_beg -i /api/browser-bridge /internal/browser-bridge /bridge-launch /.nas-panel-bridge
    acl nasp_canonical path_reg ^/[A-Za-z0-9._~/-]*$
    acl nasp_ambiguous path_reg (//|/[.]{{1,2}}(/|$))
    http-request deny unless nasp_canonical !nasp_ambiguous
    acl nasp_release str(release),map({MAP},closed) -m str open
    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_managed !nasp_release
    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_panel nasp_bridge !nasp_release
"""
        # Hold is unconditionally closed even if somebody modifies its runtime map.
        if phase=="hold" or not b:
            text+=f"    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_managed\n"
            text+=f"    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_panel nasp_bridge\n"
        text+=f"""    acl nasp_control path -m str {CTRL}
    acl nasp_status path_reg {STATUS}
    acl nasp_launch path_reg ^/bridge-launch/[a-f0-9]{{32}}$
    http-request deny if nasp_panel nasp_bridge !nasp_control !nasp_status !nasp_launch
    http-request deny if nasp_idp {{ path_beg -i /api/authz /api/verify /internal/ }}
    http-request del-header Proxy-Authorization
    http-request del-header Forwarded
    http-request del-header X-Forwarded-For
    http-request set-header X-Forwarded-For %[src]
    http-request set-header X-Forwarded-Proto https
    http-request set-header X-Forwarded-Host %[req.hdr(Host)]
    http-request set-header X-Forwarded-Method %[method]
    http-request set-header X-Forwarded-URI %[pathq]
"""
        text+="".join("    http-request del-header "+key+"\n" for key in _FIELDS)
        text+="".join("    "+line+"\n" for line in formal["frontend_rules"])
        text+=f"""    use_backend nasp_normal_panel if nasp_panel
    use_backend nasp_portal if nasp_idp
    default_backend nasp_refuse
backend nasp_refuse
    http-request deny
backend nasp_normal_panel
    server panel {panel_ip}:8788
backend nasp_portal
    server idp {idp_ip}:9091
backend be_authelia
    server relay 127.0.0.1:19991
frontend nasp_authelia_relay
    bind 127.0.0.1:19991
    http-request deny unless {{ method HEAD }} {{ path -m str /api/authz/forward-auth }}
    http-request set-header Host {ih}
    default_backend nasp_portal
backend be_nasp_broker
    server relay 127.0.0.1:19992
frontend nasp_broker_relay
    bind 127.0.0.1:19992
    acl a path -m str /internal/browser-bridge/authorize
    acl ctr path -m str {CTRL}
    acl st path_reg {STATUS}
    acl red path -m str /.nas-panel-bridge/redeem /.nas-panel-bridge/logout
    http-request deny unless a or ctr or st or red
    http-request deny if a !{{ method HEAD }}
    http-request deny if ctr !{{ method POST }}
    http-request deny if st !{{ method GET }}
    http-request deny if red !{{ method POST }}
    http-request set-header Host {ph} if a
    default_backend nasp_normal_panel
backend {app}
"""
        text+="".join("    "+line+"\n" for line in formal["business_backend_response_rules"])
        health=f" check check-sni {name} inter 10s" if b else ""
        text+=f"    server application {ip}:{port} ssl verify required ca-file {CA} verifyhost {name} sni str({name}){health} ssl-min-ver TLSv1.2\n"
        return marker,text.encode()
    hm,hold=cfg("hold");tm,target=cfg("target")
    return {"source_sha256":source,"hold_marker":hm,"target_marker":tm,
            "hold.cfg":hold,"target.cfg":target,"configuration.json":idp_bytes,"closed.map":b"release closed\n"}
