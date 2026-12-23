"""Fixed anonymous HTTP/TLS readback used in reviewed role network namespaces.

Standalone stdlib program; no credentials, environment discovery, arbitrary
commands, or raw response bodies leave the probe. Its caller verifies the
enrolled process and network namespace before and after execution.
"""
import errno
import hashlib
import http.client
import ipaddress
import json
import socket
import ssl
import sys
import os

MAX_BODY=8192
DENIED={errno.ETIMEDOUT,errno.ECONNREFUSED,errno.EHOSTUNREACH,errno.ENETUNREACH,errno.EACCES,errno.EPERM}


def check(ok):
    if not ok:raise ValueError("anonymous_probe_failed")


def ipv4(value):
    ip=ipaddress.IPv4Address(value);check(str(ip)==value)
    return value


def pairs(items):
    data=dict(items);check(len(data)==len(items));return data


def request(src,dst,port,host,path,*,name=None,leaf=None,cafile=None,version=False,
            method="GET",blocked=False,tcp_only=False,timeout=2):
    """Explicit source and destination, no redirects, no auth or cookies."""
    ipv4(src);ipv4(dst)
    check(type(port) is int and port in (7654,19765))
    check(path in ("/api/version","/api/me","/","/api/login") and method in ("GET","POST"))
    check(path!="/api/login" or method=="POST")
    check(timeout>0 and timeout<=3)
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as raw:
        raw.settimeout(timeout)
        # A bad source/interface is not evidence of isolation.
        raw.bind((src,0));check(raw.getsockname()[0]==src)
        try:raw.connect((dst,port))
        except OSError as exc:
            if blocked and (isinstance(exc,TimeoutError) or exc.errno in DENIED):
                return {"blocked":True}
            raise
        check(raw.getsockname()[0]==src)
        if tcp_only:
            return {"blocked":False}
        if name is None:return response(raw,host,method,path,version)
        ctx=ssl.create_default_context(cafile=cafile)
        if hasattr(ctx,"hostname_checks_common_name"):ctx.hostname_checks_common_name=False
        with ctx.wrap_socket(raw,server_hostname=name) as tls:
            check(hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()==leaf)
            sans=tls.getpeercert().get("subjectAltName",())
            try:
                ip=ipaddress.ip_address(name)
            except ValueError:
                check(any(k=="DNS" and value.lower()==name for k,value in sans))
            else:
                check(any(k=="IP Address" and ipaddress.ip_address(value)==ip for k,value in sans))
            return response(tls,host,method,path,version)


def response(sock,host,method,path,version):
    check(isinstance(host,str) and host and not any(ord(c)<33 or ord(c)>126 for c in host))
    text=f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n"
    if method=="POST":text+="Content-Length: 0\r\n"
    sock.sendall((text+"\r\n").encode("ascii"))
    with http.client.HTTPResponse(sock) as res:
        res.begin()
        headers=res.getheaders()
        check(sum(len(k)+len(v)+4 for k,v in headers)<=8192)
        names={k.lower() for k,_ in headers}
        result={"status":res.status,"cookie":"set-cookie" in names,
                "identity":bool(names&{"remote-user","remote-groups","remote-email","x-nasp-upstream-cookie",
                                       "x-nasp-gateway-secret","x-nasp-gateway-idp-cookie"})}
        if version and res.status==200:
            raw=res.read(MAX_BODY+1);check(0<len(raw)<=MAX_BODY)
            check((res.getheader("Content-Type") or "").split(";",1)[0].lower()=="application/json")
            data=json.loads(raw.decode("utf-8"),object_pairs_hook=pairs)
            # The only native payload fields exported are the reviewed product
            # version markers and repository identifier.
            for key in ("version","server","repo"):
                value=data.get(key);check(isinstance(value,str) and 0<len(value)<=128 and value.isascii())
                result[key]=value
        return result


def main():
    mode,src,dst,port,host,*tls=sys.argv[1:]
    port=int(port)
    if mode=="native":
        check(port==7654 and not tls)
        out=[request(src,dst,port,host,"/api/version",version=True),
             request(src,dst,port,host,"/api/me")]
    elif mode=="root-relay":
        check(port==19765 and len(tls)==4 and tls[3] in ("initial","renewal"))
        name,leaf,cafile,phase=tls
        out=[request(src,dst,port,host,"/api/version",name=dst,leaf=leaf,cafile=cafile,version=True),
             request(src,dst,port,host,"/api/me",name=name,leaf=leaf,cafile=cafile)]
        if phase=="initial":
            out += [request(src,dst,port,"wrong.example.test","/api/version",name=name,leaf=leaf,cafile=cafile),
                    request(src,dst,port,host,"/",name=name,leaf=leaf,cafile=cafile),
                    request(src,dst,port,host,"/api/login",method="POST",name=name,leaf=leaf,cafile=cafile)]
    elif mode=="tcp-denied":
        check(port==7654 and not tls)
        out=[request(src,dst,port,host,"/api/me",blocked=True,tcp_only=True,timeout=1.5)]
    else:
        check(mode in ("relay-denied","relay-isolated") and port==19765 and len(tls)==3)
        name,leaf,cafile=tls
        out=[request(src,dst,port,host,"/api/version",name=name,leaf=leaf,cafile=cafile,
                     blocked=mode=="relay-isolated",timeout=1.5)]
    print(json.dumps({"namespace":os.stat("/proc/self/ns/net").st_ino,"responses":out},separators=(",",":")))


if __name__=="__main__":
    try:main()
    except Exception:sys.exit(1)
