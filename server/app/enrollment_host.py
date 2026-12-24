"""Host-only enrollment authority. Never imported by the Panel HTTP application."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata
from types import SimpleNamespace
from urllib.parse import urlsplit

from .integrations.browser_session import qbit_stable_version
from .integrations.provisioning import build_preview, combine_bridge_previews, _host_label

HEX = r"[a-f0-9]{32}"
HASH = r"[a-f0-9]{64}"
NAME = r"[a-z0-9][a-z0-9_-]{0,62}"
GROUP = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}"
MAXREV = 2**31-1
MAX_RECORDS = 4096
ROLES = {"haproxy", "authelia", "panel"}
RELAY_MODE = "edge_private_tls_to_http"
RELAY_PORT = 19765
NATIVE_PORT = 7654


def check(ok, msg="invalid_request"):
    if not ok:
        raise ValueError(msg)


def obj(val, keys):
    check(isinstance(val, dict) and set(val) == set(keys.split()))
    return val


def match(val, pattern):
    check(isinstance(val, str) and re.fullmatch(pattern, val))
    return val


def integer(val, low, high):
    check(type(val) is int and low <= val <= high)
    return val


def data(val):
    return json.dumps(val, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(val):
    return hashlib.sha256(data(val)).hexdigest()


def decode(blob):
    def pairs(items):
        d = dict(items)
        check(len(d) == len(items))
        return d
    return json.loads(blob.decode("utf-8"), object_pairs_hook=pairs, parse_constant=lambda _: check(False))


def groups(gs, minimum=0):
    check(isinstance(gs, list) and minimum <= len(gs) <= 16)
    for g in gs:
        match(g, GROUP)
    check(gs == sorted(set(gs)))
    return gs


def addr(value):
    ip = ipaddress.ip_address(value)
    check(ip.is_private and not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local or ip.is_reserved))
    check(str(ip) == value)
    return value


def origin(s):
    h = _host_label(s)[1]
    check(s == "https://"+h)
    return h


def tls_name(name):
    """Exact reviewed DNS identity; never a URL, IP, wildcard, or lookup."""
    check(isinstance(name,str) and 0<len(name)<=253 and "." in name,"upstream_dns_identity_required")
    labs=name.split(".")
    check(all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",label) for label in labs)
          and not labs[-1].isdigit(),"invalid_upstream_dns_identity")
    return name


def private_v4(value):
    ip=ipaddress.IPv4Address(addr(value))
    check(any(ip in net for net in map(ipaddress.ip_network,
              ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"))),"relay_private_ipv4_required")
    return str(ip)


def native_transport(c):
    """Only explicitly reviewed, bounded native HTTP via the existing edge."""
    if "native_transport" not in c:
        return None
    n=obj(c["native_transport"],
          "mode native_port relay_port identity_network_id app_network_id edge_app_ip host_probe_ip native_version egress")
    check(n["mode"]==RELAY_MODE and c["adapter_id"]=="webmusic","unsupported_native_transport")
    integer(n["native_port"],NATIVE_PORT,NATIVE_PORT)
    integer(n["relay_port"],RELAY_PORT,RELAY_PORT)
    for k in ("identity_network_id","app_network_id"):match(n[k],HASH)
    private_v4(n["edge_app_ip"]);private_v4(n["host_probe_ip"])
    match(n["native_version"],r"[0-9]{1,3}(?:[.][0-9]{1,3})[.][0-9]{1,3}-web")
    if n["egress"] is not None:
        e=obj(n["egress"],"network_id ip gateway_ip")
        match(e["network_id"],HASH);private_v4(e["ip"]);private_v4(e["gateway_ip"])
    return n


def relay_policy(p,c,n):
    check(len(p["candidates"])==1 and n["identity_network_id"]==p["network_id"],
          "relay_single_instance_identity_network")
    nets=[n["identity_network_id"],n["app_network_id"]]
    roles=list(p["roles"].values())+[c["role"]]
    ips=[private_v4(r["ip"]) for r in roles]+[n["edge_app_ip"],n["host_probe_ip"]]
    if n["egress"] is not None:
        nets.append(n["egress"]["network_id"])
        ips.extend([n["egress"]["ip"],n["egress"]["gateway_ip"]])
    check(len(set(nets))==len(nets) and len(set(ips))==len(ips),"relay_network_identity_overlap")
    check(c["base_url"]==f"https://{p['roles']['haproxy']['ip']}:{n['relay_port']}",
          "relay_authority_mismatch")
    check("upstream_tls_name" in c and c["upstream_leaf_sha256"]!=p["tls_cert_sha256"],
          "relay_independent_tls_required")


def relay_http_backend(c,*,health):
    # The only permitted HTTP leg; used both in the staged preview and the
    # actual managed renderer, never as a general transport fallback.
    n=native_transport(c);check(n is not None)
    ip=private_v4(c["role"]["ip"])
    lines=[]
    if health:
        lines.extend(["option httpchk",
                      f"http-check send meth GET uri /api/version ver HTTP/1.1 hdr Host {ip}:{n['native_port']}",
                      "http-check expect status 200"])
    lines.append(f"server application {ip}:{n['native_port']} source {n['edge_app_ip']}"
                 +(" check inter 10s" if health else ""))
    return lines


def validate(policy):
    if isinstance(policy,dict) and "managed_profile" in policy:
        # Explicit structural dual candidate only; the old multi-candidate
        # staging format is not silently promoted to a managed runtime.
        from .enrollment_dual import validate as validate_dual
        return validate_dual(policy)
    p = obj(policy, "version deployment daemon_id network_id panel_origin issuer_origin admin_groups tls_cert_sha256 roles candidates")
    integer(p["version"], 1, 1); match(p["deployment"], HEX)
    match(p["daemon_id"], r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
    match(p["network_id"], HASH); match(p["tls_cert_sha256"], HASH)
    admin = groups(p["admin_groups"], 1)
    ph, ih = origin(p["panel_origin"]), origin(p["issuer_origin"])
    check(ph != ih and ph.split(".", 1)[1] == ih.split(".", 1)[1])
    roles = p["roles"]
    check(isinstance(roles, dict) and ROLES == set(roles))
    def role(r):
        obj(r, "compose_project compose_service cid image_id ip")
        match(r["compose_project"], NAME); match(r["compose_service"], NAME); match(r["cid"], HASH); match(r["image_id"], "sha256:"+HASH); addr(r["ip"])
    for r in roles.values():
        role(r)
    cs = p["candidates"]
    check(isinstance(cs, list) and 1 <= len(cs) <= 32)
    for c in cs:
        fields="candidate_id service_id label adapter_id config_revision base_url public_url visibility panel_groups credential_mode allowed_groups qbit_version upstream_leaf_sha256 role"
        # Old staged ledgers remain readable, but runtime requires an explicit
        # reviewed DNS SAN. Never derive it from a label or public hostname.
        obj(c,fields+(" upstream_tls_name" if isinstance(c,dict) and "upstream_tls_name" in c else "")
             +(" native_transport" if isinstance(c,dict) and "native_transport" in c else "")
             +(" allow_reenroll" if isinstance(c,dict) and "allow_reenroll" in c else ""))
        check(type(c.get("allow_reenroll",False)) is bool,"invalid_reenroll_policy")
        match(c["candidate_id"], HEX); match(c["service_id"], HEX)
        check(isinstance(c["label"],str) and 1 <= len(c["label"]) <= 64 and
              all(unicodedata.category(ch)[0] != "C" for ch in c["label"]))
        integer(c["config_revision"],1,MAXREV); match(c["upstream_leaf_sha256"],HASH); role(c["role"])
        up = urlsplit(c["base_url"]); ip = addr(c["role"]["ip"])
        n=native_transport(c)
        if n is None:
            endpoint = "["+ip+"]" if ":" in ip else ip
            check(up.port != 0 and c["base_url"] == "https://"+endpoint+(":"+str(up.port) if up.port not in (443,None) else ""))
        else:
            relay_policy(p,c,n)
        ah = origin(c["public_url"])
        check(ah not in {ph, ih} and ah.split(".", 1)[1] == ph.split(".", 1)[1])
        if "upstream_tls_name" in c:
            check(tls_name(c["upstream_tls_name"]) not in {ph,ih,ah},"upstream_identity_overlaps_public_host")
        ceiling = groups(c["allowed_groups"],1); pg = groups(c["panel_groups"])
        check(set(admin) <= set(ceiling))
        if c["adapter_id"] == "webmusic":
            check(c["qbit_version"] is None and c["credential_mode"] == "per-user" and c["visibility"] in ("groups","members"))
            if c["visibility"] == "groups":
                check(pg and set(ceiling) <= set(pg+admin))
        else:
            check(c["adapter_id"] == "qbittorrent" and qbit_stable_version(c["qbit_version"])
                  and c["visibility"] == "admin" and c["credential_mode"] in ("per-user","shared")
                  and ceiling == admin)
    for key in ("candidate_id", "service_id","public_url","base_url"):
        check(len({c[key] for c in cs}) == len(cs))
    allroles = list(roles.values())+[c["role"] for c in cs]
    check(len({(r["compose_project"],r["compose_service"]) for r in allroles}) == len(allroles))
    for key in ("ip","cid"):
        check(len({r[key] for r in allroles}) == len(allroles))
    return p


def schema(con, policy):
    validate(policy)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS authority(policy BLOB NOT NULL,generation INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS desired(id TEXT PRIMARY KEY, rev INTEGER NOT NULL, state TEXT NOT NULL, groups_json TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, body_hash TEXT NOT NULL, receipt BLOB NOT NULL);
    """)
    with con:
        con.execute("BEGIN IMMEDIATE")
        old = con.execute("SELECT policy FROM authority").fetchone()
        if old:
            check(old[0] == data(policy), "authority_changed")
            return
        con.execute("INSERT INTO authority VALUES(?,0)",(data(policy),))
        con.executemany("INSERT INTO desired VALUES(?,0,'available','[]')",[(c["candidate_id"],) for c in policy["candidates"]])


def review_tls_identity(con,old,new,check_leaf,*,state_root,active_path):
    """Root operator migration of a never-installed stage, no history reset.
    Caller must hold the host flock, verify live pins and absence of managed
    runtime/positive authorization state before invoking this transaction.
    """
    validate(old);validate(new)
    # Conservative staging-only migration: an existing selector or any
    # lease ledger (even withdrawn/unknown) requires separate reconciliation.
    r=Path(state_root)/"runtime"
    check(not any(os.path.lexists(x) for x in (r/"edge/current",r/"idp/current",r/"transition.json",Path(active_path))),
          "runtime_or_lease_reconciliation_required")
    check(con.execute("SELECT 1 FROM sqlite_master WHERE name='active_lease_ledger'").fetchone() is None,
          "runtime_or_lease_reconciliation_required")
    clean=json.loads(data(new))
    h_old=json.loads(data(old))
    for before,after in zip(h_old["candidates"],clean["candidates"],strict=True):
        check("upstream_tls_name" in after,"upstream_dns_identity_required")
        if "upstream_tls_name" not in before:
            name=after.pop("upstream_tls_name")
            tls_name(name)
    check(clean==h_old,"only_new_dns_identity_allowed")
    check(old!=new,"nothing_to_review")
    for c in new["candidates"]:
        check(check_leaf(c["base_url"],c["upstream_tls_name"])==c["upstream_leaf_sha256"],"upstream_tls_changed")
    with con:
        con.execute("BEGIN IMMEDIATE")
        row=con.execute("SELECT policy,generation FROM authority").fetchone()
        check(row is not None and row[0]==data(old),"authority_changed")
        con.execute("UPDATE authority SET policy=?, generation=generation+1",(data(new),))
        render(con,new)

def retired_receipt(con, cid, revision):
    # At most one pointer per opted-in candidate. This references the exact
    # accepted retire, not the most recent (possibly rejected) inbox message.
    if not con.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='reenroll_retirements'").fetchone():
        return None
    row=con.execute("""SELECT t.receipt_id,r.body_hash,r.receipt FROM reenroll_retirements t
        JOIN receipts r ON r.id=t.receipt_id WHERE t.candidate_id=? AND t.revision=?""",(cid,revision)).fetchone()
    if row is None:return None
    rid=match(row[0],HEX)
    req={"version":1,"request_id":rid,"candidate_id":cid,"verb":"retire","expected_revision":revision-1,"groups":[]}
    rec={"version":1,"request_id":rid,"candidate_id":cid,"revision":revision,"code":"ok","state":"candidate_not_applied"}
    return rid if row[1]==digest(req) and row[2]==data(rec) else None


def catalog(con, p):
    rows = []
    for c in p["candidates"]:
        rev,state,gs = con.execute("SELECT rev,state,groups_json FROM desired WHERE id=?",(c["candidate_id"],)).fetchone()
        rows.append({**{k:c[k] for k in ("candidate_id","service_id","label","adapter_id","allowed_groups","config_revision")},
                     "required_groups":p["admin_groups"],"groups":json.loads(gs),"revision":rev,"state":state})
        if c.get("allow_reenroll") is True and state=="retired":
            rid=retired_receipt(con,c["candidate_id"],rev)
            if rid is not None:rows[-1].update(allow_reenroll=True,retirement_receipt=rid)
    return {"version":1,"candidates":rows}


def render(con,p):
    gen = con.execute("SELECT generation FROM authority").fetchone()[0]
    cfg = SimpleNamespace(PANEL_PUBLIC_ORIGIN=p["panel_origin"],OIDC_ISSUER_URL=p["issuer_origin"],
                          AUTHELIA_COOKIE_DOMAIN=origin(p["panel_origin"]).split(".",1)[1],
                          OIDC_ADMIN_GROUPS=p["admin_groups"],SESSION_COOKIE_SECURE=True)
    plans, bindings = [], {}
    for c,r in zip(p["candidates"],catalog(con,p)["candidates"],strict=True):
        if r["state"] != "staged": continue
        sid, revision, adapter = c["service_id"],c["config_revision"],c["adapter_id"]
        s = dict(id=sid,revision=revision,adapter_id=adapter,name=c["label"],public_url=c["public_url"],
                 base_url=c["base_url"],visibility=c["visibility"],allowed_groups=r["groups"],settings={"authelia_groups":r["groups"]})
        plan = build_preview(s,"session_bridge",reviewed_qbit_version=c["qbit_version"],_deployment=cfg)
        name=c.get("upstream_tls_name")
        if native_transport(c) is not None:
            # Generic previews are not executable relay profiles. Keep the
            # public app path consistent with managed rendering, without
            # forwarding the browser back through the private connector.
            lines=plan["haproxy_backend"].splitlines()
            server=[line for line in lines if line.startswith("    server application ")]
            check(len(server)==1 and server[0]==lines[-1],"renderer_relay_contract_changed")
            plan["haproxy_backend"]="\n".join(lines[:-1]+
                ["    "+line for line in relay_http_backend(c,health=True)])+"\n"
        elif "managed_profile" in p:
            from .enrollment_dual import direct_backend
            lines=plan["haproxy_backend"].splitlines()
            server=[line for line in lines if line.startswith("    server application ")]
            check(len(server)==1 and server[0]==lines[-1],"dual_renderer_contract_changed")
            plan["haproxy_backend"]="\n".join(lines[:-1]+
                ["    "+line for line in direct_backend(c,health=True)])+"\n"
        elif name is not None:
            ip=c["role"]["ip"]
            old=" verifyhost "+ip+("" if ":" in ip else f" sni str({ip}) check-sni {ip}")
            new=f" verifyhost {name} sni str({name}) check-sni {name}"
            check(plan["haproxy_backend"].count(old)==1,"renderer_tls_contract_changed")
            plan["haproxy_backend"]=plan["haproxy_backend"].replace(old,new)
        plans.append(plan)
        vector = ["nas-panel-bridge-binding-v1",p["panel_origin"],sid,revision,adapter,c["base_url"],c["public_url"],
                  c["visibility"],c["panel_groups"],c["credential_mode"],c["qbit_version"]]
        bindings[sid] = {"config_revision":revision,"binding_sha256":digest(vector),"edge_groups":r["groups"],
                         "desired_revision":r["revision"],"qbit_version":c["qbit_version"],"upstream_leaf_sha256":c["upstream_leaf_sha256"]}
        if name is not None:bindings[sid]["upstream_tls_name"]=name
    review = combine_bridge_previews(plans)
    if review:
        if "managed_profile" in p:review["requires_dedicated_managed_dual"]=True
        if any(native_transport(c) is not None for c in p["candidates"]):
            review["requires_dedicated_managed_relay"]=True
        # Never leave mutable Docker DNS aliases in the checked host plan.
        for old,role,port in [("authelia:9091","authelia",9091),("nas-panel:8788","panel",8788)]:
            ip=p["roles"][role]["ip"]
            check(review["haproxy_backends"].count(old)==1,"renderer_contract_changed")
            review["haproxy_backends"]=review["haproxy_backends"].replace(old,(("["+ip+"]") if ":" in ip else ip)+":"+str(port))
    # A standalone, *closed* candidate: no forwarding backend, no forwarding rules,
    # no client identity headers, no reliance on the state of an old runtime map.
    # Deliberately NOT a replacement for the operator's existing shared HAProxy config.
    closed = ("global\n    master-worker no-exit-on-failure\n    maxconn 256\ndefaults\n    mode http\n    timeout connect 3s\n"
              "    timeout client 10s\n    timeout server 10s\nfrontend enrollment_closed\n"
              "    bind :443 ssl crt /etc/nas-enrollment/tls.pem\n"
              f"    http-request return status 503 content-type text/plain string closed hdr X-Nasp-Closed {p['deployment']}-{gen}\n")
    result={"version":1,"generation":gen,"stage":"candidate_not_applied","authority_sha256":digest(p),
            "bindings":bindings,"review_fragments":review,"closed_haproxy":closed}
    if "managed_profile" in p:
        result.update(managed_profile=p["managed_profile"],production_enable=False)
    return result


def process(con,p,request,*,confirmed_retired=()):
    req=obj(request,"version request_id candidate_id verb expected_revision groups")
    key=match(req["request_id"],HEX); cid=match(req["candidate_id"],HEX)
    integer(req["version"],1,1); integer(req["expected_revision"],0,MAXREV)
    verb=req["verb"];check(verb in ("create","update","retire","reenroll")); gs=groups(req["groups"])
    with con:
        con.execute("BEGIN IMMEDIATE")
        old=con.execute("SELECT body_hash,receipt FROM receipts WHERE id=?",(key,)).fetchone()
        if old:
            check(old[0]==digest(req),"id_conflict")
            return decode(old[1])
        check(con.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]<MAX_RECORDS,"capacity")
        c=next((c for c in p["candidates"] if c["candidate_id"]==cid),None)
        revision=0; code="unknown_candidate"
        if c is not None:
            revision,state,oldgs=con.execute("SELECT rev,state,groups_json FROM desired WHERE id=?",(cid,)).fetchone()
            if req["expected_revision"]!=revision or revision==MAXREV: code="revision_conflict"
            elif (verb=="reenroll" and (state!="retired" or oldgs!="[]" or not c.get("allow_reenroll") or
                  (cid,revision) not in confirmed_retired or not retired_receipt(con,cid,revision)) or
                  verb=="create" and state!="available" or verb in ("update","retire") and state!="staged"
                  or verb=="update" and json.loads(oldgs)==gs): code="invalid_transition"
            elif (verb=="retire" and gs or verb!="retire" and
                  not set(p["admin_groups"]) <= set(gs) <= set(c["allowed_groups"])): code="group_scope"
            else:
                revision+=1; code="ok"
                con.execute("UPDATE desired SET rev=?,state=?,groups_json=? WHERE id=?",
                            (revision,"retired" if verb=="retire" else "staged",json.dumps(gs),cid))
                con.execute("UPDATE authority SET generation=generation+1")
                render(con,p) # renderer failure rolls back both desired state and receipt
        receipt={"version":1,"request_id":key,"candidate_id":cid,"revision":revision,"code":code,
                 "state":"candidate_not_applied" if code=="ok" else "rejected"}
        con.execute("INSERT INTO receipts VALUES(?,?,?)",(key,digest(req),data(receipt)))
        if code=="ok" and c.get("allow_reenroll") is True:
            if verb=="retire":
                con.execute("""CREATE TABLE IF NOT EXISTS reenroll_retirements (
                    candidate_id TEXT PRIMARY KEY,revision INTEGER NOT NULL,receipt_id TEXT NOT NULL UNIQUE)""")
                con.execute("INSERT OR REPLACE INTO reenroll_retirements VALUES(?,?,?)",(cid,revision,key))
            elif verb=="reenroll":
                con.execute("DELETE FROM reenroll_retirements WHERE candidate_id=?",(cid,))
        return receipt
