"""Fixed direct native TLS and cross-link denial probes, executed by root.

No passwords, redirects, arbitrary HTTP paths or raw responses exported.
"""
import errno
import hashlib
import http.client
import ipaddress
import json
import os
import socket
import ssl
import sys

DENIED={errno.ETIMEDOUT,errno.ECONNREFUSED,errno.EHOSTUNREACH,errno.ENETUNREACH,errno.EACCES,errno.EPERM}


def check(ok):
    if not ok:raise ValueError("dual_native_probe_failed")


def ip(value):
    v=ipaddress.IPv4Address(value)
    check(str(v)==value)
    return value


def pairs(items):
    obj=dict(items);check(len(obj)==len(items));return obj


def response(sock,host,path,*,version=False):
    check(path in ("/api/me","/api/version","/api/v2/app/version"))
    sock.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode("ascii"))
    with http.client.HTTPResponse(sock) as res:
        res.begin();headers=res.getheaders()
        check(sum(len(k)+len(v)+4 for k,v in headers)<=8192)
        keys={k.lower() for k,_ in headers}
        out={"status":res.status,"cookie":"set-cookie" in keys,
             "identity":bool(keys&{"remote-user","remote-groups","remote-email","x-nasp-upstream-cookie",
                                   "x-nasp-gateway-secret","x-nasp-gateway-idp-cookie"})}
        if version and res.status==200:
            raw=res.read(8193);check(0<len(raw)<=8192)
            check((res.getheader("Content-Type") or "").split(";",1)[0].lower()=="application/json")
            data=json.loads(raw.decode("utf-8"),object_pairs_hook=pairs)
            for k in ("version","server","repo"):
                v=data.get(k);check(isinstance(v,str) and 0<len(v)<=128 and v.isascii());out[k]=v
        return out


def connect(src,dst,port,*,blocked=False):
    s=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    try:
        s.settimeout(1.5 if blocked else 2)
        s.bind((src,0));check(s.getsockname()[0]==src)
        try:s.connect((dst,port))
        except OSError as exc:
            if blocked and (isinstance(exc,TimeoutError) or exc.errno in DENIED):
                s.close();return None
            raise
        check(s.getsockname()[0]==src)
        return s
    except BaseException:
        s.close();raise


def tls(src,dst,port,name,leaf,ca,path,version=False):
    with connect(src,dst,port) as raw:
        ctx=ssl.create_default_context(cafile=ca)
        if hasattr(ctx,"hostname_checks_common_name"):ctx.hostname_checks_common_name=False
        with ctx.wrap_socket(raw,server_hostname=name) as t:
            check(hashlib.sha256(t.getpeercert(binary_form=True)).hexdigest()==leaf)
            sans=t.getpeercert().get("subjectAltName",())
            if name==dst:check(any(k=="IP Address" and str(ipaddress.ip_address(v))==dst for k,v in sans))
            else:check(any(k=="DNS" and v.lower()==name for k,v in sans))
            host=dst+(f":{port}" if port!=443 else "")
            return response(t,host,path,version=version)


def main():
    mode,src,dst,port,*args=sys.argv[1:]
    src=ip(src);dst=ip(dst);port=int(port);check(1<=port<=65535)
    if mode in ("tcp-denied","tcp-reachable"):
        check(not args)
        sock=connect(src,dst,port,blocked=mode=="tcp-denied")
        if sock is not None:sock.close()
        out=[{"blocked":sock is None}]
    else:
        check(mode=="native-tls" and len(args)==4)
        name,leaf,ca,product=args
        check(product in ("webmusic","qbittorrent"))
        path="/api/v2/app/version" if product=="qbittorrent" else "/api/me"
        out=[tls(src,dst,port,dst,leaf,ca,"/api/version" if product=="webmusic" else path,product=="webmusic"),
             tls(src,dst,port,name,leaf,ca,path)]
    print(json.dumps({"namespace":os.stat("/proc/self/ns/net").st_ino,"responses":out},separators=(",",":")))


if __name__=="__main__":
    try:main()
    except Exception:sys.exit(1)
