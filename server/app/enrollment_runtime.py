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
RELAY_CERT="/etc/nas-enrollment/relay.pem"
RELAY_FRONTEND="nasp_private_native"
RELAY_BACKEND="be_nasp_native_relay"
RELAY_TABLE="nasp_native_admission"
RELAY_KEY="reviewed"
RELAY_TTL=55
# Every path is an existing native broker/collector/control API contract,
# not an application route prefix, wildcard, or configurable proxy target.
RELAY_GET=("/api/version","/api/me","/api/v1/me","/api/v1/playback/session",
           "/api/v1/playback/devices","/api/v1/library/search")
RELAY_POST=("/api/login","/api/logout","/mcp","/api/mcp/playback/v1/target",
            "/api/mcp/playback/v1/commands","/api/v1/playback/authority/intent",
            "/api/v1/favorites/batch","/api/v1/favorites","/api/v1/plugins/list",
            "/api/v1/plugins/purewhite.unlock/invoke")
RELAY_DELETE=("/mcp",)
MASTER="/run/nas-proxy-control/master.sock"
STATUS=r"^/api/browser-bridge/status/[a-f0-9]{32}$"
CTRL="/api/browser-bridge/bind /api/browser-bridge/start /api/browser-bridge/unbind"


def native_admission_rules(*,anonymous_probe=False):
    """Credential admission in THIS worker, independent of the public SSO map.

    Read-only table lookups never touch expiry. Only an authenticated root
    master CLI refreshes the single entry after actual runtime proof. Linux
    monotonic ticks bound running time; the separate wall deadline also
    rejects a long host suspend or wall clock outside the issued window.
    There is no implicit fallback on a missing/invalid table value.
    """
    rule=f"""    http-request set-var(txn.nasp_native_now) date
    acl nasp_native_flag str({RELAY_KEY}),table_gpc0({RELAY_TABLE}) -m int eq 1
    acl nasp_native_mono str({RELAY_KEY}),table_expire({RELAY_TABLE},0) -m int 1:{RELAY_TTL*1000}
    acl nasp_native_wall str({RELAY_KEY}),table_gpt0({RELAY_TABLE}),sub(txn.nasp_native_now) -m int 1:{RELAY_TTL}
"""
    # The exception is meaningful only after private frontend rules proved
    # source gateway, exact GET target, and no credentials or body. The
    # public app backend has no exception at all (including root navigation).
    exception="nasp_relay_probe or " if anonymous_probe else ""
    return rule+f"    http-request return status 503 hdr Cache-Control no-store unless {exception}nasp_native_flag nasp_native_mono nasp_native_wall\n"


def private_native(p,c,transport):
    """Same proxy, separate listener and separate native response policy.

    Raw address ACLs are not browser headers. The host bridge gateway is
    restricted to unauthenticated exact probes; only the enrolled Panel
    peer may use native credential and MCP endpoints. No public route can
    select this backend, regardless of the public SSO release map.
    """
    h.validate(p)
    h.check(c==p["candidates"][0] and transport==h.native_transport(c) and transport is not None,
            "relay_policy_changed")
    edge=p["roles"]["haproxy"]["ip"];panel=p["roles"]["panel"]["ip"]
    host=transport["host_probe_ip"]
    authority=f"{edge}:{transport['relay_port']}"
    name=h.tls_name(c["upstream_tls_name"])
    text=f"""frontend {RELAY_FRONTEND}
    bind {authority} ssl crt {RELAY_CERT} ssl-min-ver TLSv1.2 alpn http/1.1
    acl nasp_relay_panel src {panel}/32
    acl nasp_relay_probe src {host}/32
    http-request deny unless nasp_relay_panel or nasp_relay_probe
    http-request deny if {{ ssl_fc_sni -m found }} !{{ ssl_fc_sni -m str {name} }}
    http-request deny unless {{ req.fhdr_cnt(host) eq 1 }} {{ req.fhdr(host) -m str {authority} }}
    http-request deny unless {{ url_beg / }}
    http-request deny if {{ req.fhdr_cnt(Upgrade) gt 0 }}
    acl nasp_relay_get method GET
    acl nasp_relay_post method POST
    acl nasp_relay_delete method DELETE
    acl nasp_relay_get_path path -m str {" ".join(RELAY_GET)}
    acl nasp_relay_post_path path -m str {" ".join(RELAY_POST)}
    acl nasp_relay_delete_path path -m str {" ".join(RELAY_DELETE)}
    http-request deny unless nasp_relay_get nasp_relay_get_path or nasp_relay_post nasp_relay_post_path or nasp_relay_delete nasp_relay_delete_path
    http-request deny if nasp_relay_probe !{{ method GET }}
    http-request deny if nasp_relay_probe !{{ url -m str /api/version /api/me }}
    http-request deny if nasp_relay_probe {{ req.fhdr_cnt(Cookie) gt 0 }}
    http-request deny if nasp_relay_probe {{ req.fhdr_cnt(Authorization) gt 0 }}
    http-request deny if nasp_relay_probe {{ req.fhdr_cnt(Proxy-Authorization) gt 0 }}
    http-request deny if nasp_relay_probe {{ req.fhdr_cnt(Transfer-Encoding) gt 0 }}
    http-request deny if nasp_relay_probe {{ req.fhdr_cnt(Content-Length) gt 0 }} !{{ req.fhdr(Content-Length) -m str 0 }}
    http-request del-header x-nasp- -m beg
    http-request del-header remote- -m beg
    http-request del-header Proxy-Authorization
    http-request del-header Forwarded
    http-request del-header x-forwarded- -m beg
    http-request del-header X-Real-IP
"""
    text+=native_admission_rules(anonymous_probe=True)
    text+=f"""    default_backend {RELAY_BACKEND}
backend {RELAY_BACKEND}
"""
    # The native Set-Cookie and Authorization/Cookie transport is needed for
    # real personal account binding and MCP. Unlike the public app backend,
    # no browser identity is asserted and native Set-Cookie is not collapsed.
    text+="".join("    "+line+"\n" for line in h.relay_http_backend(c,health=True))
    # Worker-local, empty on every new process. No peers, track-sc, stick
    # rules or any other request-driven writer (which could refresh expiry).
    # This table-only backend is never selected by ANY frontend.
    text+=f"""backend {RELAY_TABLE}
    stick-table type string len 16 size 1 expire {RELAY_TTL}s store gpc0,gpt0
"""
    return text


def _idp_base(p,idp_base):
    ph=h.origin(p["panel_origin"]);ih=h.origin(p["issuer_origin"])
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
    return base


def _edge_header(marker,allhosts,ph,ih,managed_hosts):
    return f"""global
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
    acl nasp_managed hdr(host) -i {managed_hosts}
    acl nasp_bridge path_beg -i /api/browser-bridge /internal/browser-bridge /bridge-launch /.nas-panel-bridge
    acl nasp_canonical path_reg ^/[A-Za-z0-9._~/-]*$
    acl nasp_ambiguous path_reg (//|/[.]{{1,2}}(/|$))
    http-request deny unless nasp_canonical !nasp_ambiguous
    acl nasp_release str(release),map({MAP},closed) -m str open
    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_managed !nasp_release
    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_panel nasp_bridge !nasp_release
"""


def _edge_rules():
    text=f"""    acl nasp_control path -m str {CTRL}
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
    return text


def _edge_backends(ph,ih,panel_ip,idp_ip):
    return f"""    use_backend nasp_normal_panel if nasp_panel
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
"""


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
    base=_idp_base(p,idp_base)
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
    transport=h.native_transport(c)
    inputs={"plan":plan,"policy":p,"idp_sha":h.hashlib.sha256(idp_bytes).hexdigest(),"runtime_inputs":runtime_inputs}
    if transport is not None:
        # No content-addressed alias to an old static relay generation.
        # Preserve exact direct HTTPS generation and marker bytes.
        inputs["native_admission_contract"]="worker-local-dual-deadline-v1"
    source=h.digest(inputs)
    allhosts=" ".join(hn for host in (ph,ih,ah) for hn in (host,host+":443"))
    app="be_nasp_"+sid
    formal=proxy_preview(c|{"id":sid},p["panel_origin"],authelia_backend="be_authelia",broker_backend="be_nasp_broker",app_backend=app)
    ip=c["role"]["ip"];port=urlsplit(c["base_url"]).port or 443
    panel_ip=p["roles"]["panel"]["ip"];idp_ip=p["roles"]["authelia"]["ip"]

    def cfg(phase):
        marker="nasp-"+h.digest([source,phase])
        text=_edge_header(marker,allhosts,ph,ih,ah+" "+ah+":443")
        # Hold is unconditionally closed even if somebody modifies its runtime map.
        if phase=="hold" or not b:
            text+=f"    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_managed\n"
            text+=f"    http-request return status 503 hdr X-Nasp-Generation {marker} if nasp_panel nasp_bridge\n"
        text+=_edge_rules()
        text+="".join("    "+line+"\n" for line in formal["frontend_rules"])
        text+=_edge_backends(ph,ih,panel_ip,idp_ip)+f"backend {app}\n"
        if transport is not None:
            # Public browser SSO can inject a genuine native cookie too.
            # Keep both existing auth stages intact, but do not deliver any
            # business request to the original HTTP endpoint on a stale
            # private transport grant. Native health checks carry no cookie.
            text+=native_admission_rules()
        text+="".join("    "+line+"\n" for line in formal["business_backend_response_rules"])
        if transport is None:
            health=f" check check-sni {name} inter 10s" if b else ""
            text+=f"    server application {ip}:{port} ssl verify required ca-file {CA} verifyhost {name} sni str({name}){health} ssl-min-ver TLSv1.2\n"
        else:
            text+="".join("    "+line+"\n" for line in h.relay_http_backend(c,health=bool(b)))
            text+=private_native(p,c,transport)
        return marker,text.encode()
    hm,hold=cfg("hold");tm,target=cfg("target")
    return {"source_sha256":source,"hold_marker":hm,"target_marker":tm,
            "hold.cfg":hold,"target.cfg":target,"configuration.json":idp_bytes,"closed.map":b"release closed\n"}
