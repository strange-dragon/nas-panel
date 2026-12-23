"""Actual original webMusic HTTP private-relay acceptance, disposable runner only.

This is a fixture, not another renderer, TLS transport service, native mock, or
production issuer. The original released AOT server listens on its own app
management IP; unchanged HAProxy is the only TLS transport.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import sys
import threading

import bridge_business_setup as s

DNS = "webmusic-relay.r09.test"
PORT = 19765
NATIVE_VERSION = "3.1.1-web"
BACKEND = "be_nasp_native_relay"


def subnet():
    return ipaddress.IPv4Network(f"172.{24+secrets.randbelow(6)}.{secrets.randbelow(240)+8}.0/24")


def create_networks(project, identity_subnet, created):
    identity_subnet=ipaddress.IPv4Network(identity_subnet)
    used={identity_subnet}
    networks={}
    for role in ("app","egress"):
        for _ in range(64):
            block=subnet()
            if block not in used:
                used.add(block);break
        else:
            raise RuntimeError("relay subnet capacity")
        name=project+"-"+role
        gateway=str(block.network_address+1)
        # No public port. Egress has a real default route and a locally bound
        # synthetic endpoint, but no fixture Internet traffic or NAT.
        opts=["--internal"] if role=="app" else ["--opt","com.docker.network.bridge.enable_ip_masquerade=false"]
        s.docker("network","create",*opts,"--subnet",str(block),"--gateway",gateway,name)
        created.append(name)
        fields=s.docker("network","inspect","--format",
            "{{.Id}}|{{.Driver}}|{{.Internal}}|{{range .IPAM.Config}}{{.Gateway}};{{end}}",name).decode().strip().split("|")
        s.require(len(fields)==4 and re.fullmatch("[a-f0-9]{64}",fields[0]) and
                  fields[1:]==["bridge","true" if role=="app" else "false",gateway+";"],"relay network identity")
        networks[role]={"name":name,"id":fields[0],"gateway":gateway,"edge":str(block.network_address+10),
                        "native":str(block.network_address+11)}
    return networks


def compose_spec(root,source,project,network,ips,panel,edge,certifi,cfg,env,tls,art,networks):
    # Start with the previously verified role/mount hardening. Remove the
    # witness service entirely and give the original AOT service its own
    # actual application + reviewed data-egress addresses.
    common=dict(ips,witness=networks["app"]["native"])
    value=s.compose_spec(root,source,project,network,common,panel,edge,certifi,cfg,env,tls,art)
    svc=value["services"];svc.pop("witness")
    panel_role=svc["panel"]
    panel_role["environment"]["UPSTREAM_ALLOWED_CIDRS"]=ips["haproxy"]+"/32"
    edge_role=svc["haproxy"]
    edge_role["networks"]["app"]={"ipv4_address":networks["app"]["edge"]}
    edge_role["volumes"].append({"type":"bind","source":str(tls/"relay.pem"),"target":"/etc/nas-enrollment/relay.pem",
        "read_only":True,"bind":{"create_host_path":False}})
    for role in ("haproxy","authelia"):
        svc[role]["cap_drop"]=["NET_ADMIN","NET_RAW"]
    native=svc["webmusic"];native.pop("network_mode");native.pop("depends_on")
    native["environment"]["YPM_HOST"]=networks["app"]["native"]
    native["networks"]={"app":{"ipv4_address":networks["app"]["native"]},
                        "egress":{"ipv4_address":networks["egress"]["native"],"gw_priority":1}}
    value["networks"].update({k:{"external":True,"name":n["name"]} for k,n in networks.items()})
    return value


def transport(network_id, identity_subnet, networks):
    return {"mode":"edge_private_tls_to_http","native_port":7654,"relay_port":PORT,
            "identity_network_id":network_id,"app_network_id":networks["app"]["id"],
            "edge_app_ip":networks["app"]["edge"],
            "host_probe_ip":str(ipaddress.IPv4Network(identity_subnet).network_address+1),
            "native_version":NATIVE_VERSION,
            "egress":{"network_id":networks["egress"]["id"],"ip":networks["egress"]["native"],
                       "gateway_ip":networks["egress"]["gateway"]}}


def certificates(root,edge_ip,inputs,browser):
    tls=s.certificates(root,edge_ip,inputs,browser,native_tls_name=DNS,native_cert_name="relay")
    # Dedicated private relay TLS file, separate from the public origins.
    s.write(tls/"relay.pem",(tls/"relay.crt").read_bytes()+(tls/"relay.key").read_bytes())
    return tls


def listener_addresses(path,port):
    found=[]
    for file in ("tcp","tcp6"):
        for line in (path/file).read_text().splitlines()[1:]:
            cols=line.split()
            addr,hex_port=cols[1].split(":")
            if cols[3]!="0A" or int(hex_port,16)!=port:
                continue
            if file=="tcp":
                found.append(str(ipaddress.IPv4Address(bytes.fromhex(addr)[::-1])))
            else:
                value=bytes.fromhex(addr)
                found.append(str(ipaddress.IPv6Address(b"".join(value[i:i+4][::-1] for i in range(0,16,4)))))
    return found


def observe_native(auth):
    # Additional independent actual-binary evidence. Production owns runtime
    # authorization; this readback cannot mint or renew a grant.
    from app import enrollment_host as h
    from app.enrollment_preflight import upstream_leaf
    from bridge_business_authority import started
    r=auth.native;candidate=auth.p["candidates"][0];t=candidate["native_transport"]
    h.check(auth.dk(["image","inspect","--format","{{.Id}}",s.NATIVE])==r["image_id"],"actual_webmusic_digest")
    fmt='{{.Id}}|{{.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Running}}|{{.State.Pid}}|{{.Config.User}}|{{.Path}}'
    row=auth.dk(["inspect","--type","container","--format",fmt,r["cid"]]).split("|")
    h.check(len(row)==8 and row[:5]==[r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true"]
            and row[6:]==["1000:1000","/app/ypm_server"],"actual_webmusic_container")
    pid=int(row[5]);proc=Path(f"/proc/{pid}")
    h.check(pid>1 and not os.path.samestat((proc/"ns/net").stat(),
            Path(f"/proc/{auth.e.identity('haproxy')}/ns/net").stat()),"actual_native_separate_namespace")
    uid=next(line for line in (proc/"status").read_text().splitlines() if line.startswith("Uid:"))
    h.check(uid.split()[1:]==["1000"]*4,"actual_webmusic_container")
    env=(proc/"environ").read_bytes().split(b"\0")
    h.check(env.count(("YPM_HOST="+r["ip"]).encode())==1 and env.count(b"YPM_PORT=7654")==1 and
            listener_addresses(proc/"net",t["native_port"])==[r["ip"]],"actual_native_listener")
    # Independently verify exact IP+DNS leaf against the same dedicated CA.
    h.check(upstream_leaf(candidate["base_url"],candidate["upstream_tls_name"],
                cafile=str(auth.a.root/"edge/inputs/upstream-ca.pem"))==candidate["upstream_leaf_sha256"],
                "actual_relay_tls_leaf")
    return started(pid)


def ns_pid(role):
    raw=s.docker("inspect","--type","container","--format","{{.Id}}|{{.State.Running}}|{{.State.Pid}}",role["cid"]).decode().strip().split("|")
    s.require(len(raw)==3 and raw[:2]==[role["cid"],"true"] and re.fullmatch("[1-9][0-9]*",raw[2]),"relay probe role")
    return int(raw[2])


# One exact bounded no-cookie generic transport proof in the known disposable
# namespaces. No remote shell, credentials, arbitrary destination or stdout
# body. HTTPS uses actual IP/DNS SAN and CA; refusals are fixed enums only.
PROBE = r"""
import http.client,ipaddress,json,socket,ssl,sys
mode,ip,port,source,ca,sni,method,path,host,kind=sys.argv[1:]
port=int(port)
sock=None
try:
    for a in (ip,source):
        if a:assert ipaddress.ip_address(a).version==4 and ipaddress.ip_address(a).is_private
    sock=socket.create_connection((ip,port),3,source_address=(source,0) if source else None)
    sock.settimeout(3)
    if mode=='connect':
        print('connected');sys.exit(0)
    if mode=='tls':
        c=ssl.create_default_context(cafile=ca)
        c.hostname_checks_common_name=False
        sock=c.wrap_socket(sock,server_hostname=sni)
    headers={'Host':host,'Connection':'close'}
    if kind=='identity':headers.update({'X-Forwarded-For':source or ip,'Remote-User':'fixture-fake','X-Nasp-Upstream-Cookie':'fake'})
    if kind=='cookie':headers['Cookie']='invalid=fixture'
    if kind=='authorization':headers['Authorization']='Bearer synthetic-invalid'
    request=method+' '+path+' HTTP/1.1\r\n'+''.join(k+': '+v+'\r\n' for k,v in headers.items())+'\r\n'
    sock.sendall(request.encode('ascii'))
    response=http.client.HTTPResponse(sock,method=method);response.begin()
    body=response.read(65537)
    if len(body)>65536:raise ValueError()
    if kind=='version':
        doc=json.loads(body)
        print('native-version' if response.status==200 and doc.get('version')=='3.1.1-web' else 'incorrect-native-version')
    elif kind=='bootstrap-version':
        if response.status!=200:print('http-'+str(response.status))
        else:
            doc=json.loads(body)
            print('native-version' if isinstance(doc,dict) and doc.get('version')=='3.1.1-web' else 'incorrect-native-version')
    elif kind=='bootstrap-anonymous':
        if response.status!=401:print('http-'+str(response.status))
        else:print('native-anonymous' if response.getheader('Set-Cookie') is None else 'incorrect-native-anonymous')
    elif kind=='egress':
        print('egress-ok' if response.status==200 and body==b'nasp-private-egress-fixture' else 'incorrect-egress')
    elif kind=='anonymous':
        print('native-anonymous' if response.status==401 and not response.getheader('Set-Cookie') else 'incorrect-native-anonymous')
    else:print('http-'+str(response.status))
except ssl.SSLCertVerificationError:print('tls-denied')
except (OSError,http.client.HTTPException):print('network-denied')
except Exception:print('probe-invalid')
finally:
    if sock:sock.close()
"""
_RESULTS={"connected","network-denied","tls-denied","probe-invalid","native-version","incorrect-native-version",
          "egress-ok","incorrect-egress","native-anonymous","incorrect-native-anonymous"}


def request(ip,port,*,source="",ca="",sni="",method="GET",path="/",host=None,kind="",pid=None,mode="tls"):
    # Actual fixed role namespace, not a synthetic identity header. The
    # caller pins CID and actual expected address before each use.
    args=[sys.executable,"-IB","-c",PROBE,mode,ip,str(port),source,str(ca),sni,method,path,
          host or (ip+":"+str(port)),kind]
    if pid is not None:args=["/usr/bin/nsenter","--target",str(pid),"--net","--",*args]
    output=s.cmd(args,timeout=12,limit=128).decode().strip()
    s.require(output in _RESULTS or re.fullmatch(r"http-[1-5][0-9]{2}",output),"relay probe output")
    return output


class EgressHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path!="/proof":self.send_error(404);return
        blob=b"nasp-private-egress-fixture"
        self.send_response(200);self.send_header("Content-Length",str(len(blob)));self.end_headers();self.wfile.write(blob)
    def log_message(self,*args):
        pass


def verify_egress(policy,panel_image,networks):
    # The original app is the sole reviewed ordinary egress endpoint. A
    # short-lived synthetic peer exits before the production authority reads
    # the exact network (the peer is not a relay or production service).
    candidate=policy["candidates"][0];native=candidate["role"];t=candidate["native_transport"];e=t["egress"]
    with ThreadingHTTPServer((e["gateway_ip"],0),EgressHandler) as server:
        th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
        try:
            code=request(e["gateway_ip"],server.server_port,source=e["ip"],path="/proof",kind="egress",
                         mode="http",pid=ns_pid(native))
            s.require(code=="egress-ok","relay native egress")
        finally:server.shutdown();th.join(5)
    edge=policy["roles"]["haproxy"]["ip"]
    # From the actual egress-side IP: no native WebUI listening on egress.
    s.require(request(e["ip"],7654,source=e["gateway_ip"],mode="connect")=="network-denied","relay egress listener")
    # The local external-bridge synthetic peer must not reach either original
    # app management WebUI or the auth-link private relay, even if it knows
    # both fixed IPs. It has no mounts or credentials and is removed by Docker.
    probe_py=("import socket,sys\n"
              "for ip,p in [(sys.argv[1],7654),(sys.argv[2],7654),(sys.argv[3],19765)]:\n"
              " try:\n  with socket.create_connection((ip,p),2):raise SystemExit(1)\n"
              " except OSError:pass\n"
              "print('isolated')")
    out=s.docker("run","--rm","--pull","never","--network",networks["egress"]["name"],"--user","10001:10001",
                 "--cap-drop","ALL","--security-opt","no-new-privileges","--entrypoint","python",panel_image,
                 "-IB","-c",probe_py,e["ip"],native["ip"],edge,timeout=15,limit=64).decode().strip()
    s.require(out=="isolated","relay egress peer isolation")
    print("PASS relay setup: actual native network namespace can use synthetic egress; egress listener/peer cannot reach native WebUI or private relay.",flush=True)


def verify_private(auth,tls):
    p=auth.p;c=p["candidates"][0];t=c["native_transport"];edge=p["roles"]["haproxy"]["ip"]
    host=t["host_probe_ip"];panel=p["roles"]["panel"];idp=p["roles"]["authelia"]
    ca=tls/"ca.pem";src=panel["ip"]
    def relay(**kw):
        return request(edge,PORT,ca=ca,sni=edge,source=host,**kw)
    # Actual root gateway and Panel each independently reach the native API
    # through the reviewed source and CA. No synthetic response accepted.
    s.require(relay(path="/api/version",kind="version")=="native-version","relay root version")
    s.require(relay(path="/api/me",kind="anonymous")=="native-anonymous","relay root anonymous")
    s.require(request(edge,PORT,ca=ca,sni=DNS,source=host,path="/api/me",kind="anonymous")=="native-anonymous","relay DNS proof")
    panel_pid=ns_pid(panel);idp_pid=ns_pid(idp)
    s.require(request(edge,PORT,ca=ca,sni=edge,source=src,path="/api/me",kind="anonymous",pid=panel_pid)=="native-anonymous","relay Panel source")
    # Capture the selected private/public backend server counters. The
    # setup has no live browser session, so a denied request must not cause
    # ANY cumulative application server session advance.
    def deny(label,call,backend=BACKEND):
        before=auth.server_counter(backend)
        result=call()
        s.require(result in ("http-400","http-403","http-404","http-405","http-411","http-421","network-denied","tls-denied")
                  and auth.server_counter(backend)==before,"relay denial:"+label)
    for label,options in (("wrong-host",{"host":"wrong.r09.test","path":"/api/version"}),
                    ("root-document",{"path":"/"}),("admin-api",{"path":"/api/users"}),
                    ("ambiguous-path",{"path":"/api//version"}),("encoded-path",{"path":"/api/%76ersion"}),
                    ("absolute-uri",{"path":"https://"+edge+":"+str(PORT)+"/api/version"}),
                    ("root-post",{"path":"/api/login","method":"POST"}),("root-cookie",{"path":"/api/me","kind":"cookie"}),
                    ("root-authorization",{"path":"/api/me","kind":"authorization"})):
        deny(label,lambda options=options:relay(**options))
    deny("idp-source",lambda:request(edge,PORT,ca=ca,sni=edge,source=idp["ip"],path="/api/version",kind="identity",pid=idp_pid))
    for label,options in (("panel-root-document",{"path":"/"}),("panel-admin-api",{"path":"/api/users"}),
                          ("panel-encoded-path",{"path":"/api/%76ersion"}),
                          ("panel-method",{"path":"/api/me","method":"POST"})):
        deny(label,lambda options=options:request(edge,PORT,ca=ca,sni=edge,source=src,pid=panel_pid,**options))
    # The Panel can use its approved private relay, but cannot dial the
    # original native HTTP management link directly.
    s.require(request(c["role"]["ip"],7654,source=src,pid=panel_pid,mode="connect")=="network-denied","relay Panel bypass")
    # App-facing HAProxy interface may not expose the private TLS listener.
    s.require(request(t["edge_app_ip"],PORT,source=c["role"]["ip"],mode="connect",pid=ns_pid(c["role"]))=="network-denied",
              "relay app interface listener")
    # Incorrect DNS or untrusted CA must fail before forwarding.
    deny("wrong-sni",lambda:request(edge,PORT,ca=ca,sni="wrong.r09.test",source=host,path="/api/version"))
    deny("wrong-ca",lambda:request(edge,PORT,ca="/etc/ssl/certs/ca-certificates.crt",sni=edge,source=host,path="/api/version"))
    deny("public-port-host",lambda:request(edge,443,ca=ca,sni="music.r09.test",source=host,path="/api/version",
                                 host=edge+":"+str(PORT)),backend="be_nasp_"+auth.sid)
    print("PASS relay setup: actual CA/IP/DNS peer and anonymous native identity; wrong Host/path/source/TLS denied without application backend counter advance; Panel direct bypass denied.",flush=True)


def verify_withdrawn(auth,tls):
    p=auth.p;c=p["candidates"][0];t=c["native_transport"];edge=p["roles"]["haproxy"]["ip"]
    ca=tls/"ca.pem";source=t["host_probe_ip"]
    # The business lease was actually withdrawn, not structural retirement.
    # Ordinary Panel collector access remains possible, while the public
    # route is closed. No native credentials are injected for this check.
    obs=auth.observe()
    s.require(not obs.gate_open and obs.grant_epoch is None,"relay withdrawn gate")
    before=auth.server_counter("be_nasp_"+auth.sid)
    s.require(request(edge,443,ca=ca,sni="music.r09.test",source=source,path="/api/me",
              host="music.r09.test")=="http-503" and auth.server_counter("be_nasp_"+auth.sid)==before,
              "relay withdrawn public denial")
    s.require(request(edge,PORT,ca=ca,sni=edge,source=source,path="/api/version",kind="version")=="native-version" and
              request(edge,PORT,ca=ca,sni=edge,source=source,path="/api/me",kind="anonymous")=="native-anonymous",
              "relay withdrawn collector")
    print("PASS relay: actual public business gate withdrawn; private native API remains separately available and authenticated.",flush=True)


_FAILURES={"relay native egress","relay egress listener","relay egress peer isolation","relay root version",
           "relay root anonymous","relay DNS proof","relay Panel source","relay Panel bypass","relay app interface listener",
           "relay denial:wrong-host","relay denial:root-document","relay denial:admin-api","relay denial:ambiguous-path",
           "relay denial:encoded-path","relay denial:absolute-uri","relay denial:root-post","relay denial:root-cookie",
           "relay denial:root-authorization","relay denial:idp-source","relay denial:panel-root-document",
           "relay denial:panel-admin-api","relay denial:panel-encoded-path","relay denial:panel-method",
           "relay denial:wrong-sni","relay denial:wrong-ca","relay denial:public-port-host","relay probe output",
           "relay probe role","relay subnet capacity","relay network identity","relay withdrawn gate",
           "relay withdrawn public denial","relay withdrawn collector"}


def public_failure(exc):
    # Only a fixed label from our own checked operations, never native
    # output, process arguments, exception detail, address, credential, etc.
    label=exc.args[0] if len(exc.args)==1 and type(exc.args[0]) is str else None
    return label if type(exc) is RuntimeError and label in _FAILURES else "relay_setup_refused"
