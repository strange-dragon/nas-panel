"""Local structural and actual TLS/HTTP probe checks, not Docker acceptance."""
from dataclasses import replace
from pathlib import Path
import os
import socket
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import bridge_business_browser as b
import bridge_business_private_relay as r
import bridge_business_setup as s


class RelayFixtureTests(unittest.TestCase):
    def networks(self):
        return {"app":{"name":"app","id":"a"*64,"gateway":"172.25.42.1","edge":"172.25.42.10","native":"172.25.42.11"},
                "egress":{"name":"egress","id":"b"*64,"gateway":"172.26.43.1","edge":"172.26.43.10","native":"172.26.43.11"}}

    def test_original_four_roles_three_networks_no_witness_or_published_port(self):
        root=Path("/run/nasp-biz-example");n=self.networks()
        ips={"haproxy":"172.24.41.10","authelia":"172.24.41.11","panel":"172.24.41.12","webmusic":n["app"]["native"]}
        env={"NASP_FIXTURE_DEPLOYMENT":"1"*32,"OIDC_CLIENT_SECRET":"synthetic","NASP_BRIDGE_GATEWAY_SECRET":"s"*96}
        cfg=r.compose_spec(root,root/"source","naspbiz1234","identity",ips,"panel-image","edge-image","/fixture/ca.pem",
                           root/"config",env,root/"tls",SimpleNamespace(root=root/"runtime"),n)
        sv=cfg["services"];self.assertEqual(set(sv),{"haproxy","authelia","panel","webmusic"})
        self.assertEqual({k:set(v["networks"]) for k,v in sv.items()},
            {"haproxy":{"fixture","app"},"authelia":{"fixture"},"panel":{"fixture"},"webmusic":{"app","egress"}})
        for role,doc in sv.items():
            self.assertEqual(doc["security_opt"],["no-new-privileges:true"])
            self.assertEqual(doc["pull_policy"],"never")
            for key in ("network_mode","privileged","ports","cap_add","pid","ipc"):
                self.assertNotIn(key,doc)
            self.assertTrue("ALL" in doc["cap_drop"] or {"NET_RAW","NET_ADMIN"}<=set(doc["cap_drop"]))
            for mount in doc["volumes"]:
                self.assertNotIn("docker.sock",mount["target"])
                self.assertNotIn("witness",mount["target"])
        self.assertEqual(sv["webmusic"]["image"],s.NATIVE)
        self.assertEqual(sv["webmusic"]["environment"]["YPM_HOST"],n["app"]["native"])
        self.assertEqual(sv["webmusic"]["networks"]["egress"],{"ipv4_address":n["egress"]["native"],"gw_priority":1})
        self.assertEqual(sv["panel"]["environment"]["UPSTREAM_ALLOWED_CIDRS"],ips["haproxy"]+"/32")
        pem=[m for m in sv["haproxy"]["volumes"] if m["target"]=="/etc/nas-enrollment/relay.pem"]
        self.assertEqual(len(pem),1);self.assertTrue(pem[0]["read_only"])
        self.assertEqual(r.transport("c"*64,"172.24.41.0/24",n),{
             "mode":"edge_private_tls_to_http","native_port":7654,"relay_port":19765,"identity_network_id":"c"*64,
             "app_network_id":"a"*64,"edge_app_ip":"172.25.42.10","host_probe_ip":"172.24.41.1","native_version":"3.1.1-web",
             "egress":{"network_id":"b"*64,"ip":"172.26.43.11","gateway_ip":"172.26.43.1"}})

    def test_actual_local_relay_tls_and_probe_contract(self):
        # Real OpenSSL, real local TLS handshakes and HTTP request parser.
        # This is intentionally only a transport regression, not native AOT.
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status,body=(200,b'{"version":"3.1.1-web"}') if self.path=="/api/version" else (401,b"{}")
                self.send_response(status);self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
            def log_message(self,*_):pass
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);inputs=root/"inputs";inputs.mkdir();browser=root/"browser";browser.mkdir()
            with patch.dict(os.environ,{}),patch.object(s,"ensure",side_effect=lambda path:path.mkdir(mode=0o700)):
                tls=r.certificates(root,"127.0.0.1",inputs,browser)
                self.assertEqual((tls/"relay.pem").stat().st_mode&0o777,0o600)
                self.assertNotEqual((tls/"edge.crt").read_bytes(),(tls/"relay.crt").read_bytes())
                ssl_ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ssl_ctx.load_cert_chain(tls/"relay.pem")
                with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
                    server.socket=ssl_ctx.wrap_socket(server.socket,server_side=True)
                    th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
                    try:
                        port=server.server_port
                        for identity in (r.DNS,"127.0.0.1"):
                            self.assertEqual(r.request("127.0.0.1",port,ca=tls/"ca.pem",sni=identity,
                                source="127.0.0.1",path="/api/version",kind="version"),"native-version")
                            self.assertEqual(r.request("127.0.0.1",port,ca=tls/"ca.pem",sni=identity,
                                source="127.0.0.1",path="/api/me",kind="anonymous"),"native-anonymous")
                        self.assertEqual(r.request("127.0.0.1",port,ca=tls/"ca.pem",sni="wrong.r09.test"),"tls-denied")
                        self.assertEqual(r.request("127.0.0.1",port,ca="/etc/ssl/certs/ca-certificates.crt",sni=r.DNS),"tls-denied")
                        self.assertEqual(r.listener_addresses(Path("/proc/self/net"),port),["127.0.0.1"])
                    finally:server.shutdown();th.join(5)

    def test_bootstrap_httpresponse_classification_never_echoes_cookie_or_body(self):
        # Execute the actual transport parser against bounded HTTP wire bytes.
        # The fake socket only permits a local read-only structural test.
        from contextlib import redirect_stdout
        from io import BytesIO, StringIO
        import sys
        def parse(kind,status,body=b"{}",header=b""):
            sock=Mock()
            sock.makefile.return_value=BytesIO(b"HTTP/1.1 "+status+b"\r\nContent-Length: "+
                str(len(body)).encode()+b"\r\n"+header+b"\r\n"+body)
            out=StringIO()
            argv=["probe","http","127.0.0.1","12345","127.0.0.1","","","GET","/api/me","localhost",kind]
            with patch.object(sys,"argv",argv),patch.object(socket,"create_connection",return_value=sock),redirect_stdout(out):
                exec(compile(r.PROBE,"bootstrap-probe.py","exec"),{})
            return out.getvalue().strip()
        for kind,status,body,header,expected in (
            ("bootstrap-version",b"200 OK",b'{"version":"3.1.1-web"}',b"","native-version"),
            ("bootstrap-version",b"503 Unavailable",b"startup HTML",b"","http-503"),
            ("bootstrap-version",b"200 OK",b'{"version":"unreviewed"}',b"","incorrect-native-version"),
            ("bootstrap-anonymous",b"401 Unauthorized",b"{}",b"","native-anonymous"),
            ("bootstrap-anonymous",b"503 Unavailable",b"{}",b"","http-503"),
            ("bootstrap-anonymous",b"200 OK",b"{}",b"","http-200"),
            ("bootstrap-anonymous",b"401 Unauthorized",b"{}",b"Set-Cookie: synthetic-private\r\n","incorrect-native-anonymous"),
        ):
            with self.subTest(kind=kind,status=status):self.assertEqual(parse(kind,status,body,header),expected)

    def test_actual_local_synthetic_egress_probe(self):
        with ThreadingHTTPServer(("127.0.0.1",0),r.EgressHandler) as server:
            th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
            try:self.assertEqual(r.request("127.0.0.1",server.server_port,source="127.0.0.1",
                                mode="http",kind="egress",path="/proof"),"egress-ok")
            finally:server.shutdown();th.join(5)

    def test_counter_observer_is_not_marker_witness_and_denial_must_not_advance(self):
        driver=Mock();driver.script.return_value="ok"
        account=b.Account("synthetic-passphrase",b"synthetic-key",1,"native-passphrase")
        noop=lambda:None
        base=b.Harness(noop,noop,noop,noop,noop,None,native_counter=Mock(side_effect=[9,9,9,9,10]))
        with patch.object(b.time,"sleep"):
            b.probe(driver,base,"a",account)
            for before,after,denied,accepted in ((9,9,True,True),(9,10,True,False),(9,9,False,False),(9,8,False,False)):
                h=replace(base,native_counter=Mock(side_effect=[before]*4+[after]))
                if accepted:b.probe(driver,h,"a",account,denied=denied)
                else:
                    with self.assertRaisesRegex(b.Failure,"native backend counter"):b.probe(driver,h,"a",account,denied=denied)
            both=replace(base,hits=lambda _:())
            with self.assertRaisesRegex(b.Failure,"native observation option"):b.probe(driver,both,"a",account)

    def test_unknown_diagnostic_does_not_reflect_raw_secret(self):
        self.assertEqual(r.public_failure(RuntimeError("relay denial:wrong-ca")),"relay denial:wrong-ca")
        self.assertEqual(r.public_failure(RuntimeError("Bearer private cookie")), "relay_setup_refused")

if __name__=="__main__":unittest.main()
