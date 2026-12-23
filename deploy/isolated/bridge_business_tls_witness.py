"""Fixture-only transparent HTTPS endpoint for the real native HTTP image.

The host policy must pin this actual TLS endpoint's CID/IP/cert, AND pin the
separate immutable webMusic container behind it. Never offer this as a
production integration or stand-in for the real native account API. The
observer records only marker arrivals/statuses, never auth data.
"""
from __future__ import annotations

from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
from pathlib import Path
import re
import sqlite3
import ssl
import sys
from urllib.parse import urlsplit

MARKER = re.compile(r"[a-f0-9]{32}\Z")
HOP = frozenset({"connection", "proxy-connection", "keep-alive", "transfer-encoding",
                 "te", "trailer", "upgrade", "proxy-authorization", "proxy-authenticate"})
MAX_REQUEST = 128*1024
MAX_RESPONSE = 64*1024*1024
# A finite schema of diagnostic operation/status counters. No raw paths,
# headers, cookies, payloads, subjects or arbitrary error text.
_OPS = {("GET","/"):"root",("POST","/api/login"):"login",
        ("GET","/api/me"):"me",("POST","/api/logout"):"logout"}
_STATES = {0:"arrived",1:"other-native-response",2:"relay-exception",
           **{i:str(i) for i in (200,204,301,302,303,307,308,400,401,403,404,409,421,429,500,502,503,504)}}


def initialize(path):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS hits(id INTEGER PRIMARY KEY, marker TEXT NOT NULL, status INTEGER NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS hits_marker ON hits(marker)")
        db.execute("CREATE TABLE IF NOT EXISTS diagnostics(op TEXT NOT NULL, code INTEGER NOT NULL, count INTEGER NOT NULL, PRIMARY KEY(op,code))")


def tally(path, operation, code):
    if operation not in _OPS.values():
        return
    if type(code) is not int or code not in _STATES:
        code=1
    with sqlite3.connect(path,timeout=3) as db:
        db.execute("INSERT INTO diagnostics(op,code,count) VALUES (?,?,1) "
                   "ON CONFLICT(op,code) DO UPDATE SET count=MIN(count+1,100000)", (operation,code))


def safe_summary(path):
    """Only fixed operation/status labels and bounded counts leave the fixture."""
    with sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True) as db:
        result={}
        for operation in _OPS.values():
            row={}
            for code,label in _STATES.items():
                count=db.execute("SELECT count FROM diagnostics WHERE op=? AND code=?",(operation,code)).fetchone()
                if count and type(count[0]) is int and 0<count[0]<=100000:
                    row[label]=count[0]
            result[operation]=row
    return result


def arrival(path, marker):
    with sqlite3.connect(path, timeout=3) as db:
        cur = db.execute("INSERT INTO hits(marker,status) VALUES (?,0)", (marker,))
        return cur.lastrowid


def completed(path, row, status):
    with sqlite3.connect(path, timeout=3) as db:
        db.execute("UPDATE hits SET status=? WHERE id=?", (status,row))


def hits(path, marker):
    if not isinstance(marker,str) or not MARKER.fullmatch(marker):
        raise ValueError("invalid observer marker")
    # Root fixture owner uses an exact, private bind source for the DB.
    # Query only; absence of the observer database is an error, not zero hits.
    with sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True) as db:
        rows=db.execute("SELECT status FROM hits WHERE marker=? ORDER BY id LIMIT 3",(marker,)).fetchall()
    return tuple(row[0] for row in rows)


def hop_names(headers):
    return HOP | {part.strip().lower() for k,v in headers if k.lower()=="connection" for part in v.split(",")}


class SilentServer(ThreadingHTTPServer):
    def handle_error(self, *args):
        pass


class Relay(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass  # Never log URL, tokens, account names, password data or errors.

    def setup(self):
        self.request.settimeout(35)
        super().setup()

    def relay(self):
        self.close_connection = True
        row = None
        started = False
        forwarded = None
        operation = None
        try:
            target = urlsplit(self.path)
            if target.scheme or target.netloc or target.fragment or not target.path.startswith("/"):
                raise ValueError
            operation=_OPS.get((self.command,target.path))
            tally(self.server.witness,operation,0)
            if target.path in ("/","/api/me") and target.query.startswith("nas_probe="):
                marker = target.query.removeprefix("nas_probe=")
                if not MARKER.fullmatch(marker):
                    raise ValueError
                row = arrival(self.server.witness,marker)
            headers = list(self.headers.raw_items())
            # Fail the isolated verification if an internal auth/assertion
            # header ever crosses the managed edge. Do NOT sanitize and pass it.
            if any(k.lower().startswith(("x-nasp-", "remote-")) for k,v in headers):
                raise ValueError
            if self.headers.get_all("transfer-encoding") or len(self.headers.get_all("content-length",[]))>1:
                raise ValueError
            length = int(self.headers.get("content-length","0"))
            if not 0 <= length <= MAX_REQUEST:
                raise ValueError
            body = self.rfile.read(length)
            if len(body)!=length:
                raise ValueError
            # Connect only the pinned numeric private address. No redirect,
            # account mutation, synthetic login, arbitrary URL or proxy env.
            forwarded=HTTPConnection(self.server.native_ip,7654,timeout=32)
            filtered=hop_names(headers)
            forwarded.putrequest(self.command,self.path,skip_host=True,skip_accept_encoding=True)
            for k,v in headers:
                if k.lower() not in filtered:
                    forwarded.putheader(k,v)
            forwarded.endheaders(body)
            native=forwarded.getresponse()
            tally(self.server.witness,operation,native.status)
            if row is not None:
                completed(self.server.witness,row,native.status)
            response_headers=native.getheaders()
            filtered=hop_names(response_headers)
            self.send_response_only(native.status)
            for k,v in response_headers:
                if k.lower() not in filtered:
                    self.send_header(k,v)
            self.send_header("Connection","close")
            self.end_headers()
            started=True
            if self.command!="HEAD":
                count=0
                while chunk:=native.read(65536):
                    count+=len(chunk)
                    if count>MAX_RESPONSE:
                        raise ValueError
                    self.wfile.write(chunk)
        except (OSError,ValueError,HTTPException,sqlite3.Error):
            try:tally(self.server.witness,operation,2)
            except sqlite3.Error:pass
            if not started:
                self.send_response_only(502)
                self.send_header("Content-Length","0")
                self.send_header("Connection","close")
                self.end_headers()
        finally:
            if forwarded is not None:
                forwarded.close()

    do_GET=do_HEAD=do_POST=relay


def run(native_ip, cert, key, witness):
    ip=ipaddress.IPv4Address(native_ip)
    if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified or ip.is_multicast:
        raise ValueError("invalid fixture native peer")
    initialize(witness)
    server=SilentServer(("0.0.0.0",443),Relay)
    server.native_ip=str(ip)
    server.witness=witness
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert,key)
    server.socket=ctx.wrap_socket(server.socket,server_side=True)
    server.serve_forever()


if __name__=="__main__":
    # Explicit fixture image command only; no general-purpose proxy flags.
    import os
    if len(sys.argv)!=2 or sys.argv[1]!="--disposable-peer" or os.environ.get("NASP_DISPOSABLE_WITNESS")!="1":
        sys.exit("Disposable peer only")
    try:
        run(os.environ["NASP_FIXTURE_NATIVE_IP"],"/fixture/tls.crt","/fixture/tls.key","/observer/observations.sqlite")
    except Exception:
        sys.exit("Disposable witness failed")
