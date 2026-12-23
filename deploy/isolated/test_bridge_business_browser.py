"""Fixture-harness invariants; not evidence of a real managed-browser pass."""
from dataclasses import replace
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock,patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPConnection

import bridge_business_browser as b
import bridge_business_tls_witness as w
import smoke_browser


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.marker="nasp-"+"a"*64
        self.binding="b"*64
        self.closed=b.Observation("c"*64,self.marker,1,None,None,0,False)
        self.live=replace(self.closed,lease_generation=2,grant_epoch=2,binding_sha256=self.binding,expires_at=int(time.time())+56,gate_open=True)
        self.state=self.closed
        self.h=b.Harness(lambda:self.state,lambda:None,lambda:None,lambda:None,lambda:None,lambda _:())
        self.f=b.Fence(self.h,self.marker,self.binding)

    def test_gate_revoke_again_and_reopen_rejected(self):
        self.f.check(gate=False,active=False)
        self.state=self.live
        self.f.check(gate=True,active=True)
        self.state=replace(self.live,lease_generation=3,grant_epoch=None,binding_sha256=None)
        self.f.check(gate=True,active=False)
        self.state=replace(self.state,gate_open=False)
        self.f.check(gate=False,active=False)
        self.state=replace(self.live,lease_generation=4,grant_epoch=4)
        with self.assertRaises(b.Failure):
            self.f.check(gate=True,active=True)

    def test_worker_binding_generation_and_expiry_cannot_be_substituted(self):
        for change in ({"runtime_pin":"d"*64},{"generation_marker":"nasp-"+"f"*64},
                       {"binding_sha256":"f"*64},{"expires_at":int(time.time())-1},
                       {"grant_epoch":3},{"lease_generation":0},{"gate_open":False}):
            with self.subTest(change=change):
                self.f=b.Fence(self.h,self.marker,self.binding)
                self.state=self.closed
                self.f.check(gate=False,active=False)
                self.state=replace(self.live,**change)
                with self.assertRaises(b.Failure):
                    self.f.check(gate=True,active=True)

    def test_renewal_requires_new_generation_same_grant(self):
        self.f.check(gate=False,active=False)
        near=replace(self.live,expires_at=int(time.time())+20)
        self.state=near
        def renew():
            self.state=replace(near,lease_generation=3,expires_at=int(time.time())+58)
        self.f.harness=replace(self.h,renew_fixture=renew)
        self.f.check(gate=True,active=True,renew=True)
        self.assertEqual((self.f.generation,self.f.epoch),(3,2))

    def test_production_regrant_requires_strictly_new_epoch_same_runtime(self):
        withdrawn=replace(self.closed,lease_generation=8)
        self.state=replace(self.live,lease_generation=9,grant_epoch=9)
        renewed=b.regrant_fence(self.h,self.marker,self.binding,withdrawn)
        self.assertEqual(renewed.epoch,9)
        for changes in ({"grant_epoch":8},{"lease_generation":8,"grant_epoch":8},{"runtime_pin":"d"*64}):
            self.state=replace(self.live,lease_generation=9,grant_epoch=9)
            self.state=replace(self.state,**changes)
            with self.assertRaisesRegex(b.Failure,"production regrant epoch"):
                b.regrant_fence(self.h,self.marker,self.binding,withdrawn)

    def test_closed_gate_requires_503_and_no_native_hit(self):
        driver=Mock();driver.script.return_value="ok"
        account=b.Account("synthetic-passphrase",b"synthetic-key",1,"native-passphrase")
        hits=Mock(side_effect=[(),()])
        harness=replace(self.h,hits=hits)
        b.probe(driver,harness,"a",account,closed=True)
        self.assertEqual(driver.script.call_args.args[1][-1],503)
        with self.assertRaisesRegex(b.Failure,"independent native upstream witness"):
            b.probe(driver,replace(self.h,hits=Mock(side_effect=[(),(200,)])),"a",account,closed=True)

    def test_fixture_observer_cannot_send_gate_mutations(self):
        from bridge_business_authority import ProductionFixtureAuthority
        from app import enrollment_runtime as rt
        a=ProductionFixtureAuthority.__new__(ProductionFixtureAuthority)
        for cmd in ("reload","@!2 set map "+rt.MAP+" release open","@!2 set map "+rt.MAP+" release closed"):
            with self.assertRaisesRegex(ValueError,"fixture_master_command"):
                a._command(cmd)

    def test_production_cli_reason_is_fixed_and_not_raw_stderr(self):
        from bridge_business_authority import cli_rejection
        def message(code):
            return ("Enrollment operation refused ("+code+"). Check operator policy, directory ownership, capacity and container pins.\n").encode()
        for code in ("ValueError","lineage/no_active_reservation/gate_uncertain","lineage/lease_gap_or_clock/closed",
                     "anonymous_live/native_anonymous/closed"):
            self.assertEqual(cli_rejection(message(code)),code)
        self.assertEqual(cli_rejection(b"untrusted release\n"),"startup_untrusted_release")
        guard=b"run with a root-owned Python interpreter: python -IB /opt/nas-panel/server/enrollment_admin.py\n"
        self.assertEqual(cli_rejection(guard),"startup_root_interpreter_required")
        for raw in (message("lineage/secret_token/closed"),message("secret_token"),b"Bearer secret-token",message("ValueError")+b"secret-token",
                    b"untrusted release\nsecret-token",guard+b"secret-token"):
            self.assertEqual(cli_rejection(raw),"unclassified")

    def test_business_private_443_only(self):
        for endpoint in ("10.131.5.3:443","172.27.2.8:443","192.168.91.4:443"):
            smoke_browser.webdriver_args(Path("/tmp/fixture"),endpoint,business=True)
            with self.assertRaises(smoke_browser.SmokeError):
                smoke_browser.webdriver_args(Path("/tmp/fixture"),endpoint)
        for endpoint in ("172.32.1.8:443","10.1.1.1:444","127.0.0.1:443","169.254.169.254:443","8.8.8.8:443","music.r09.test:443"):
            with self.assertRaises(smoke_browser.SmokeError):
                smoke_browser.webdriver_args(Path("/tmp/fixture"),endpoint,business=True)

    def test_business_browser_fixed_network_only(self):
        args=smoke_browser.webdriver_args(Path("/tmp/fixture"),"127.0.0.1:49123",business=True)
        self.assertFalse(args["acceptInsecureCerts"])
        rules=[v for v in args["goog:chromeOptions"]["args"] if v.startswith("--host-resolver-rules=")]
        self.assertEqual(rules,["--host-resolver-rules=MAP auth.r09.test 127.0.0.1:49123,MAP panel.r09.test 127.0.0.1:49123,MAP music.r09.test 127.0.0.1:49123,MAP * ^NOTFOUND"])


class DiagnosticTests(unittest.TestCase):
    def test_failure_output_is_finite_and_unknown_secret_is_never_echoed(self):
        secret="https://private.invalid/?cookie=SECRET"
        pairs=(
            (b.Failure("live fixture grant"),"assertion:live fixture grant"),
            (b.Failure("registry:launch-unavailable"),"registry:launch-unavailable"),
            (b.Failure("bind:rejected-native-login"),"bind:rejected-native-login"),
            (b.Failure("native-me:http-502"),"native-me:http-502"),
            (b.Failure(secret),"assertion:unclassified"),
            (b.Failure("native-me:"+secret),"assertion:unclassified"),
            (ValueError("fixture_runtime_pin_changed"),"runtime:fixture_runtime_pin_changed"),
            (ValueError(secret),"invalid-runtime-observation"),
            (smoke_browser.SmokeError("native binding"),"browser:native binding"),
            (smoke_browser.SmokeError(secret),"browser:unexpected smoke failure"),
            (OSError(secret),"local-io"),
            (RuntimeError(secret),"unexpected-disposable-failure"),
        )
        for error,expected in pairs:
            with self.subTest(expected=expected):
                self.assertEqual(b.public_failure(error),expected)

    def test_browser_result_requires_explicit_ok_and_fixed_diagnostics_only(self):
        b.result_ok("ok","registry")
        for value,code in ((True,"unexpected-json"),({"ok":True},"unexpected-json"),("private-url","unexpected-json"),
                           ("http-403","http-403"),("wrong-native-identity","wrong-native-identity")):
            with self.assertRaises(b.Failure) as ctx:
                b.result_ok(value,"native-me")
            self.assertEqual(b.public_failure(ctx.exception),"native-me:"+code)

    def test_root_navigation_only_is_not_success(self):
        # A 503 page has the right origin/path. It must fail before any
        # independent root probe, not be counted as a launched business UI.
        driver=Mock()
        driver.script.return_value="http-503"
        harness=Mock();harness.native_counter=None
        with self.assertRaises(b.Failure) as ctx:
            b.check_root(driver,harness)
        self.assertEqual(b.public_failure(ctx.exception),"root-document:http-503")
        harness.hits.assert_not_called()
        driver.script.assert_called_once_with(b.ROOT_DOCUMENT,[b.APP])

    def test_root_proof_requires_real_observer_hit_for_unique_marker(self):
        for hits,accepted in (((200,),True),((),False),((200,200),False),((502,),False)):
            driver=Mock()
            driver.script.side_effect=["ok","ok"]
            harness=Mock();harness.native_counter=None
            harness.hits.side_effect=[(),hits]
            with patch.object(b.secrets,"token_hex",return_value="9"*32):
                if accepted:b.check_root(driver,harness)
                else:
                    with self.assertRaises(b.Failure) as ctx:
                        b.check_root(driver,harness)
                    self.assertEqual(b.public_failure(ctx.exception),"assertion:native root witness")

    def test_stage_logging_is_enum_only(self):
        capture=StringIO()
        with redirect_stdout(capture):
            b.progress(b.Stage.MFA_A)
            b.progress(b.Stage.MFA_A,True)
            b.progress("secret private URL")
        self.assertEqual(capture.getvalue(),"Disposable browser stage mfa-oidc-a: starting\nDisposable browser stage mfa-oidc-a: passed\n")


class ObserverTests(unittest.TestCase):
    def test_sqlite_witness_records_pending_and_exact_order(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"witness.sqlite"
            key="1"*32
            with self.assertRaises(Exception):
                w.hits(path,key)
            w.initialize(path)
            self.assertEqual(w.hits(path,key),())
            row=w.arrival(path,key)
            self.assertEqual(w.hits(path,key),(0,))
            w.completed(path,row,200)
            row=w.arrival(path,key)
            w.completed(path,row,401)
            self.assertEqual(w.hits(path,key),(200,401))
            with self.assertRaises(ValueError):
                w.hits(path,"bad")

    def test_real_http_relay_arrival_and_internal_header_fail_closed(self):
        # Ordinary fixture-only local socket test of witness wiring, not the
        # native application/browser/Authelia managed-stack acceptance.
        seen=[]
        class Native(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_GET(self):
                seen.append((self.path,self.headers.get("cookie")))
                self.send_response(200)
                self.send_header("Content-Length","2")
                self.end_headers()
                self.wfile.write(b"ok")
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"witness.sqlite"
            w.initialize(path)
            with ThreadingHTTPServer(("127.0.0.1",0),Native) as native, w.SilentServer(("127.0.0.1",0),w.Relay) as relay:
                relay.native_ip="127.0.0.1"
                relay.witness=path
                threads=[threading.Thread(target=x.serve_forever,daemon=True) for x in (native,relay)]
                for t in threads:t.start()
                # Test-only dial redirection. Production witness script fixes
                # the container's numeric private IP and native port 7654.
                with patch.object(w,"HTTPConnection",side_effect=lambda *a,**kw: HTTPConnection("127.0.0.1",native.server_port,timeout=2)):
                    try:
                        for marker,h,status in (("1"*32,{"Cookie":"native-only"},200),("2"*32,{"X-Nasp-Gateway-Secret":"synthetic"},502)):
                            c=HTTPConnection("127.0.0.1",relay.server_port,timeout=2)
                            c.request("GET","/api/me?nas_probe="+marker,headers=h)
                            res=c.getresponse()
                            self.assertEqual(res.status,status)
                            res.read();c.close()
                        self.assertEqual(seen,[("/api/me?nas_probe="+"1"*32,"native-only")])
                        self.assertEqual(w.hits(path,"1"*32),(200,))
                        self.assertEqual(w.hits(path,"2"*32),(0,))
                        summary=w.safe_summary(path)
                        self.assertEqual(summary,{"root":{},"login":{},"me":{"arrived":2,"200":1,"relay-exception":1},"logout":{}})
                        self.assertNotIn("native-only",repr(summary))
                        self.assertNotIn("synthetic",repr(summary))
                    finally:
                        for s in (native,relay):s.shutdown()
                        for t in threads:t.join(2)

if __name__=="__main__":
    unittest.main()
