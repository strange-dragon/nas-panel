"""Anonymous probe/parsing/kernel evidence regressions.

Local servers are deliberately synthetic; these tests do NOT count as actual
production relay/authentication acceptance. Isolated Docker uses actual native
webMusic, exact role namespaces and actual installed renderer.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import hashlib
import ipaddress
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import unittest

from app.enrollment_relay_runtime import listener,listener_rows,native_route,refused,version_ok
from app.enrollment_relay_probe import request

VERSION="3.1.1-web"
REPO="https://github.com/strange-dragon/webMusic"


def word(ip):return f"{struct.unpack('=I',ipaddress.IPv4Address(ip).packed)[0]:08X}"


class KernelRoute(unittest.TestCase):
    def test_exact_listener_rows_and_no_ipv6_alias(self):
        raw="sl local_address rem_address st tx_queue tr tm->when retrnsmt uid timeout inode\n"
        raw+=f" 0: {word('172.27.19.3')}:1DE6 00000000:0000 0A 0:0 0:0 0 0 0 123\n"
        self.assertEqual(listener_rows(raw,7654),[("172.27.19.3",123)])
        self.assertEqual(listener_rows(raw,7654,ipv6=True),[("ipv6",123)])
        self.assertEqual(listener_rows(raw,7655),[])
        wildcard=raw.replace(word("172.27.19.3"),"00000000")
        self.assertEqual(listener_rows(wildcard,7654),[("0.0.0.0",123)])

    def test_exact_egress_default_route_and_same_connected_iface(self):
        native={"egress":{"ip":"172.28.19.3","gateway_ip":"172.28.19.1"}}
        header="Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
        conn=f"eth1 {word('172.28.19.0')} 00000000 0001 0 0 0 {word('255.255.255.0')} 0 0 0\n"
        route=f"eth1 00000000 {word('172.28.19.1')} 0003 0 0 0 00000000 0 0 0\n"
        expected=["eth1","172.28.19.1",("172.28.19.0","255.255.255.0")]
        self.assertEqual(native_route(header+conn+route,native),expected)
        for raw in (header+conn,header+conn+route+route,header+route,
                    header+conn+route.replace("eth1","eth0"),header+conn+route.replace(word("172.28.19.1"),word("172.27.19.1"))):
            with self.assertRaises(ValueError):native_route(raw,native)
        self.assertIsNone(native_route(header+conn,{"egress":None}))
        with self.assertRaises(ValueError):native_route(header+conn+route,{"egress":None})

    def test_actual_nonprivileged_listener_inode_and_wrong_expected_ip(self):
        if not shutil.which("setpriv"):self.skipTest("setpriv unavailable")
        # Only the temporary child owns this literal loopback test listener.
        # If the port is already occupied, do not connect to someone else's data.
        code="import socket,sys;s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',7654));s.listen();print('ready',flush=True);sys.stdin.read()"
        cmd=["setpriv","--no-new-privs"]
        if os.geteuid()==0:cmd+=["--bounding-set=-all","--inh-caps=-all","--ambient-caps=-all"]
        child=subprocess.Popen([*cmd,"--",sys.executable,"-B","-c",code],stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        try:
            if child.stdout.readline().strip()!="ready":self.skipTest("temporary listener unavailable")
            pin=listener(child.pid,"127.0.0.1",7654)
            self.assertEqual(pin[:2],["127.0.0.1",7654]);self.assertEqual(pin[3][0][0],child.pid)
            with self.assertRaises(ValueError):listener(child.pid,"127.0.0.2",7654)
        finally:
            child.stdin.close()
            child.wait(timeout=5)
            child.stdout.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        if self.path=="/api/version":
            payload=json.dumps({"version":VERSION,"server":VERSION,"repo":REPO}).encode()
            self.send_response(200);self.send_header("Content-Type","application/json")
        elif self.path=="/api/me":
            payload=b"{}";self.send_response(401)
        else:
            payload=b"{}";self.send_response(403)
        self.send_header("Content-Length",str(len(payload)));self.end_headers();self.wfile.write(payload)


class QuietServer(ThreadingHTTPServer):
    def handle_error(self,request,client_address):
        # Deliberately rejecting a TLS leaf can close during server read.
        if not isinstance(sys.exc_info()[1],OSError):super().handle_error(request,client_address)


class ActualAnonymousHTTP(unittest.TestCase):
    def server(self,port,ctx=None):
        try:server=QuietServer(("127.0.0.1",port),Handler)
        except OSError:self.skipTest("temporary loopback port unavailable")
        if ctx:server.socket=ctx.wrap_socket(server.socket,server_side=True)
        t=Thread(target=server.serve_forever,daemon=True);t.start()
        self.addCleanup(server.server_close);self.addCleanup(t.join,2);self.addCleanup(server.shutdown)
        return server

    def test_real_local_http_version_and_anonymous_refusal(self):
        self.server(7654)
        result=request("127.0.0.1","127.0.0.1",7654,"127.0.0.1:7654","/api/version",version=True)
        self.assertTrue(version_ok(result,VERSION));self.assertFalse(version_ok(result,"different"))
        anon=request("127.0.0.1","127.0.0.1",7654,"127.0.0.1:7654","/api/me")
        self.assertTrue(refused(anon))
        # Source bind failure must not be interpreted as successful isolation.
        with self.assertRaises(OSError):
            request("192.0.2.1","127.0.0.1",7654,"127.0.0.1:7654","/api/me",blocked=True,tcp_only=True)
        self.assertEqual(request("127.0.0.1","127.0.0.1",7654,"127.0.0.1:7654","/api/me",blocked=True,tcp_only=True),
                         {"blocked":False})

    def test_real_tls_separate_sni_numeric_host_and_leaf_pin(self):
        if not shutil.which("openssl"):self.skipTest("openssl unavailable")
        d=Path(self.enterContext(TemporaryDirectory()));cert=d/"leaf.pem";key=d/"key.pem"
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                         "-subj","/CN=relay.example.test","-addext","subjectAltName=IP:127.0.0.1,DNS:relay.example.test",
                         "-keyout",str(key),"-out",str(cert)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(cert,key);self.server(19765,ctx)
        leaf=hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
        common={"leaf":leaf,"cafile":str(cert)}
        a=request("127.0.0.1","127.0.0.1",19765,"127.0.0.1:19765","/api/version",name="127.0.0.1",version=True,**common)
        b=request("127.0.0.1","127.0.0.1",19765,"127.0.0.1:19765","/api/me",name="relay.example.test",**common)
        self.assertTrue(version_ok(a,VERSION));self.assertTrue(refused(b))
        with self.assertRaises(ValueError):
            request("127.0.0.1","127.0.0.1",19765,"127.0.0.1:19765","/api/me",name="relay.example.test",**(common|{"leaf":"0"*64}))
        with self.assertRaises(ssl.SSLError):
            request("127.0.0.1","127.0.0.1",19765,"127.0.0.1:19765","/api/me",name="wrong.example.test",**common)
