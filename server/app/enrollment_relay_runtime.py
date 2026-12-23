"""Kernel and actual anonymous source proof for the explicit HTTP relay mode."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import stat
import struct
import subprocess
from urllib.parse import urlsplit

from . import enrollment_host as h, enrollment_runtime as rt
from .enrollment_files import file_bytes, secure_parents

FORBIDDEN_CAPS=sum(1<<n for n in (12,13,16,19,21,39))


def transport(p):
    if len(p["candidates"])!=1:return None
    return p["candidates"][0].get("native_transport")


def process(pid):
    h.integer(pid,2,2**31-1)
    return [pid,int(Path(f"/proc/{pid}/stat").read_text().rsplit(")",1)[1].split()[19])]


def caps(pid):
    text=Path(f"/proc/{pid}/status").read_text()
    fields=dict(line.split(":",1) for line in text.splitlines() if ":" in line)
    h.check(all(int(fields[k].strip(),16)&FORBIDDEN_CAPS==0 for k in ("CapInh","CapPrm","CapEff","CapAmb")) and
            fields["NoNewPrivs"].strip()=="1","relay_role_capabilities")


def _proc_read(path,limit):
    with open(path,"rb") as f:raw=f.read(limit+1)
    h.check(len(raw)<=limit,"relay_proc_bound")
    return raw.decode("ascii")


def _ipv4(word):
    h.check(re.fullmatch("[0-9A-Fa-f]{8}",word),"relay_proc_ipv4")
    return str(ipaddress.IPv4Address(struct.pack("=I",int(word,16))))


def listener_rows(raw,port,*,ipv6=False):
    """Return kernel listening addresses/inodes only for exact expected port."""
    result=[]
    for line in raw.splitlines()[1:]:
        fields=line.split()
        h.check(len(fields)>=10,"relay_proc_tcp")
        address,p=fields[1].split(":")
        if fields[3]=="0A" and int(p,16)==port:
            result.append(("ipv6" if ipv6 else _ipv4(address),int(fields[9])))
    return result


def listener(pid,ip,port):
    root=Path(f"/proc/{pid}")
    entries=listener_rows(_proc_read(root/"net/tcp",1048576),port)
    # No v6 or wildcard/egress address for this listener.
    tcp6=root/"net/tcp6"
    if tcp6.exists():entries+=listener_rows(_proc_read(tcp6,1048576),port,ipv6=True)
    h.check(len(entries)==1 and entries[0][0]==ip and entries[0][1]>0,"relay_listener_address")
    inode=entries[0][1];queue=[pid];seen=set();owners=[];fds=0
    while queue:
        n=queue.pop()
        if n in seen:continue
        seen.add(n);h.check(len(seen)<=128,"relay_process_bound")
        start=process(n)
        with os.scandir(f"/proc/{n}/fd") as it:
            for entry in it:
                fds+=1;h.check(fds<=8192,"relay_fd_bound")
                try:dest=os.readlink(entry.path)
                except FileNotFoundError:continue
                if dest==f"socket:[{inode}]":
                    if start not in owners:owners.append(start)
        h.check(process(n)==start,"relay_listener_process_changed")
        if owners:
            # Owning the actual socket at the CID init itself is sufficient;
            # no unrelated process enumeration. Otherwise follow its bounded
            # actual kernel child list until a genuine owner is found.
            break
        children=_proc_read(Path(f"/proc/{n}/task/{n}/children"),8192).split()
        queue.extend(int(c) for c in children)
    h.check(owners,"relay_listener_owner")
    for owner in owners:caps(owner[0])
    return [ip,port,inode,sorted(owners)]


def native_route(raw,t):
    rows=[]
    for line in raw.splitlines()[1:]:
        f=line.split();h.check(len(f)>=8,"relay_proc_route")
        rows.append((f[0],_ipv4(f[1]),_ipv4(f[2]),int(f[3],16),_ipv4(f[7])))
    defaults=[x for x in rows if x[1]=="0.0.0.0" and x[4]=="0.0.0.0"]
    eg=t["egress"]
    if eg is None:
        h.check(not defaults,"unexpected_native_default_route")
        return None
    h.check(len(defaults)==1 and defaults[0][2]==eg["gateway_ip"] and defaults[0][3]&3==3,"native_egress_route")
    iface=defaults[0][0]
    addr=int(ipaddress.IPv4Address(eg["ip"]));gw=int(ipaddress.IPv4Address(eg["gateway_ip"]))
    connected=[]
    for device,dest,gateway,flags,mask in rows:
        if device!=iface or gateway!="0.0.0.0" or not flags&1:continue
        net=int(ipaddress.IPv4Address(dest));bits=int(ipaddress.IPv4Address(mask))
        if bits and addr&bits==net and gw&bits==net:connected.append((dest,mask))
    h.check(len(connected)==1,"native_egress_interface")
    return [iface,eg["gateway_ip"],connected[0]]


def relay_certificate(pid,c):
    # Actual live container mount, not only an operator-side certificate file.
    meta=_proc_read(Path(f"/proc/{pid}/mountinfo"),1048576)
    matches=[]
    for line in meta.splitlines():
        fields=line.split(" - ",1)[0].split()
        if fields[4]==rt.RELAY_CERT:matches.append(fields)
    h.check(len(matches)==1 and "ro" in matches[0][5].split(","),"relay_cert_mount")
    file=Path(f"/proc/{pid}/root")/rt.RELAY_CERT.lstrip("/")
    raw=file_bytes(file,0,0o600,65536)
    pem=re.search(br"-----BEGIN CERTIFICATE-----\s+.+?\s+-----END CERTIFICATE-----",raw,re.S)
    h.check(pem is not None and hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem[0].decode("ascii"))).hexdigest()==
            c["upstream_leaf_sha256"],"relay_cert_leaf")
    st=file.stat()
    return [st.st_dev,st.st_ino,st.st_size,st.st_ctime_ns,st.st_mtime_ns,c["upstream_leaf_sha256"]]


def kernel_pin(p,pids):
    t=transport(p)
    h.check(t is not None)
    c=p["candidates"][0];hp=pids["haproxy"][0];app=pids["app"][0]
    for _,stamp in pids.items():
        h.check(process(stamp[0])==stamp,"relay_kernel_changed")
        caps(stamp[0])
    pin=[listener(hp,p["roles"]["haproxy"]["ip"],t["relay_port"]),
            listener(app,c["role"]["ip"],t["native_port"]),
            native_route(_proc_read(Path(f"/proc/{app}/net/route"),65536),t),
            relay_certificate(hp,c)]
    h.check(all(process(stamp[0])==stamp for stamp in pids.values()),"relay_kernel_changed")
    return pin


def ns_probe(pid,args,remaining,*,dual=False):
    """A bounded fixed command inside the actual enrolled role net namespace."""
    before=process(pid) if pid is not None else None
    path=Path(f"/proc/{pid}/ns/net") if pid is not None else Path("/proc/self/ns/net")
    ns=path.stat().st_ino
    script=Path(__file__).with_name("enrollment_dual_probe.py" if dual else "enrollment_relay_probe.py")
    secure_parents(script);st=script.lstat()
    h.check(stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022 and st.st_nlink==1,
            "relay_probe_source")
    left=remaining();h.check(left>0,"proof_deadline")
    prefix=["/usr/bin/nsenter","--net="+str(path),"--"] if pid is not None else []
    out=subprocess.run([*prefix,"/usr/bin/python3","-IB",str(script),*args],
          stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
          env={"PATH":"/usr/bin:/bin","HOME":"/var/empty"},timeout=min(7,left),check=False)
    h.check(out.returncode==0 and 0<len(out.stdout)<=4096,"relay_namespace_probe")
    data=h.decode(out.stdout)
    h.check(set(data)=={"namespace","responses"} and data["namespace"]==ns and
            path.stat().st_ino==ns and (pid is None or process(pid)==before),
            "relay_namespace_changed")
    return data["responses"]


def _noauth(result):
    return result.get("cookie") is False and result.get("identity") is False


def version_ok(result,version):
    return (result.get("status")==200 and result.get("version")==version==result.get("server") and
            result.get("repo","").rstrip("/").lower()=="https://github.com/strange-dragon/webmusic" and _noauth(result))


def refused(result):
    return result.get("status") in (401,403) and _noauth(result)


def native_probe(p,pids,remaining):
    c=p["candidates"][0];t=transport(p)
    host=c["role"]["ip"]+":"+str(t["native_port"])
    values=ns_probe(pids["haproxy"][0],["native",t["edge_app_ip"],c["role"]["ip"],
                    str(t["native_port"]),host],remaining)
    h.check(isinstance(values,list) and len(values)==2 and version_ok(values[0],t["native_version"]) and refused(values[1]),
            "relay_native_http_unproved")


def root_probe(p,cafile,remaining,*,initial=False):
    c=p["candidates"][0];t=transport(p);u=urlsplit(c["base_url"])
    host=u.hostname+":"+str(u.port)
    # Host process in its own actual namespace, with a hard subprocess
    # deadline even if a reviewed endpoint trickles data. Both TLS handshakes
    # are independent; the HTTP authority is always the numeric relay IP:port.
    values=ns_probe(None,["root-relay",t["host_probe_ip"],u.hostname,str(u.port),host,
                           c["upstream_tls_name"],c["upstream_leaf_sha256"],str(cafile),
                           "initial" if initial else "renewal"],remaining)
    h.check(len(values)==(5 if initial else 2) and version_ok(values[0],t["native_version"]) and
            refused(values[1]),"relay_tls_anonymous_unproved")
    for result in values[2:]:
        h.check(result.get("status")==403 and _noauth(result),"relay_probe_scope")


def isolation_probes(p,pids,cafile,remaining):
    c=p["candidates"][0];t=transport(p);u=urlsplit(c["base_url"]);host=u.hostname+":"+str(u.port)
    # Panel must not be able to bypass the reviewed TLS relay to native HTTP.
    values=ns_probe(pids["panel"][0],["tcp-denied",p["roles"]["panel"]["ip"],c["role"]["ip"],
                                    str(t["native_port"]),c["role"]["ip"]+":"+str(t["native_port"])],remaining)
    h.check(values==[{"blocked":True}],"relay_panel_bypass")
    args=[u.hostname,str(u.port),host,c["upstream_tls_name"],c["upstream_leaf_sha256"],str(cafile)]
    values=ns_probe(pids["authelia"][0],["relay-denied",p["roles"]["authelia"]["ip"],*args],remaining)
    h.check(len(values)==1 and values[0].get("status")==403 and _noauth(values[0]),"relay_unauthorized_peer")
    if t["egress"] is not None:
        values=ns_probe(pids["app"][0],["relay-isolated",t["egress"]["ip"],*args],remaining)
        h.check(len(values)==1 and (values[0]=={"blocked":True} or
              (values[0].get("status")==403 and _noauth(values[0]))),"relay_egress_bypass")
