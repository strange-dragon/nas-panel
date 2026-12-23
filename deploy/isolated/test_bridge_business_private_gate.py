"""Local readback/CLI invariants only. Actual gate timing belongs to Docker CI."""
from pathlib import Path
import os
import subprocess
import time
import unittest
from unittest.mock import Mock, patch

import bridge_business_private_gate as g
from app import enrollment_runtime as rt


class PrivateGateTests(unittest.TestCase):
    def header(self,used):
        return f"# table: {rt.RELAY_TABLE}, type: string, size:1, used:{used}"

    def row(self,deadline,expiration=54000):
        return self.header(1)+f"\n0x7f1b: key={rt.RELAY_KEY} use=0 exp={expiration} shard=4 gpt0={deadline} gpc0=1\n"

    def test_native_32_table_shape_and_independent_deadline(self):
        now=int(time.time())
        self.assertIsNone(g.parse_table(self.header(0)+"\n"))
        gate=g.parse_table(self.row(now+rt.RELAY_TTL))
        self.assertTrue(gate.live())
        self.assertEqual(gate.deadline,now+rt.RELAY_TTL)
        self.assertEqual(gate.expires_ms,54000)
        self.assertFalse(g.parse_table(self.row(now,1000)).live())
        self.assertFalse(g.parse_table(self.row(now+50,0)).live())
        for unexpected in ("",self.header(1),self.row(now+45)+"unreviewed",
                           self.row(now+45).replace("key=reviewed","key=wrong"),
                           self.row(now+45).replace("use=0","use=0 gpc0=1"),
                           self.row(now+45).replace("exp=54000","exp=99999")):
            with self.assertRaisesRegex(ValueError,"fixture_private_table_shape"):
                g.parse_table(unexpected)

    def test_observer_cannot_send_any_mutation(self):
        r=g.Readback.__new__(g.Readback)
        for cmd in ("reload",f"@!2 set table {rt.RELAY_TABLE} key {rt.RELAY_KEY} data.gpc0 1",
                    f"@!2 clear table {rt.RELAY_TABLE}",f"@!2 show table other_table",
                    f"@!2 show table {rt.RELAY_TABLE}; reload"):
            with self.assertRaisesRegex(ValueError,"fixture_private_command"):
                r._call(cmd)

    def test_exact_root_cli_and_expected_nonzero_not_argparse(self):
        source=Path("/run/nasp-biz-synthetic/source")
        code=b'{"state":"private_active","expires_at":123}'
        with patch.dict(os.environ,SSL_CERT_FILE="/run/fixture/ca.pem"),patch.object(g.subprocess,"run",
                return_value=subprocess.CompletedProcess([],0,code,b"")) as run:
            self.assertEqual(g.invoke(source,"runtime-private-enable",1,"a"*64,"b"*64,"--enable")["state"],"private_active")
            import sys
            self.assertEqual(run.call_args.args[0],[sys.executable,"-IB",str(source/"server/enrollment_admin.py"),
                "--panel-uid","10001","runtime-private-enable","1","a"*64,"b"*64,"--enable"])
            self.assertNotIn("PYTHONPATH",run.call_args.kwargs["env"])
            run.return_value=subprocess.CompletedProcess([],2,b"",b"private invalid data")
            with self.assertRaisesRegex(RuntimeError,"private CLI expected refusal"):
                g.invoke(source,"runtime-private-renew",rejected=True)

    def test_denial_requires_actual_panel_status_and_no_counter_advance(self):
        r=Mock();r.counter.side_effect=[42,42]
        with patch.object(g,"panel_probe",return_value="gate-closed") as probe:
            g.assert_denied(r)
            self.assertEqual([c.args[1] for c in probe.call_args_list],["/api/version","/api/me","/api/v1/me"])
        r.counter.side_effect=[42,43]
        with patch.object(g,"panel_probe",return_value="gate-closed"):
            with self.assertRaisesRegex(RuntimeError,"private gate denied backend hit"):g.assert_denied(r)
        r.counter.side_effect=[42,42]
        with patch.object(g,"panel_probe",return_value="native-anonymous"):
            with self.assertRaisesRegex(RuntimeError,"private gate Panel denial"):g.assert_denied(r)

    def root_readback(self,counters):
        r=Mock();r.e.p={"candidates":[{"native_transport":{"relay_port":19765,"host_probe_ip":"172.24.41.1"}}],
                         "roles":{"haproxy":{"ip":"172.24.41.10"}}}
        r.gate.return_value=None;r.public_gate.return_value=False;r.counter.side_effect=counters
        return r

    def test_post_restart_waits_for_both_probes_and_independent_counter_then_denials(self):
        r=self.root_readback([10,11,13,13,13])
        with patch("bridge_business_private_relay.request",side_effect=["native-version","http-503",
              "native-version","native-anonymous","http-403","http-403","http-403","http-405"]) as request,\
             patch.object(g.time,"sleep"):
            g.verify_root_bootstrap(r,Path("/run/fixture/tls"),after_restart=True)
        paths=[c.kwargs["path"] for c in request.call_args_list]
        self.assertEqual(paths[:4],["/api/version","/api/me"]*2)
        self.assertEqual(paths[4:],["/api/version?synthetic=1","/api/me","/api/me","/api/login"])
        self.assertTrue(all(c.kwargs["source"]=="172.24.41.1" for c in request.call_args_list))

    def test_post_restart_does_not_retry_bad_version_auth_cookie_or_tls(self):
        for pair,reason in ((["incorrect-native-version","native-anonymous"],"private bootstrap native version mismatch"),
                            (["native-version","http-200"],"private bootstrap native anonymous mismatch"),
                            (["native-version","incorrect-native-anonymous"],"private bootstrap native anonymous mismatch"),
                            (["tls-denied","native-anonymous"],"private bootstrap native version mismatch")):
            r=self.root_readback([10])
            with self.subTest(pair=pair),patch("bridge_business_private_relay.request",side_effect=pair) as request,\
                 self.assertRaisesRegex(RuntimeError,reason):
                g.verify_root_bootstrap(r,Path("/run/fixture/tls"),after_restart=True)
            self.assertEqual(request.call_count,2)

    def test_initial_bootstrap_still_strict_and_restart_has_bounded_deadline(self):
        r=self.root_readback([10])
        with patch("bridge_business_private_relay.request",side_effect=["native-version","http-503"]) as request,\
             self.assertRaisesRegex(RuntimeError,"private bootstrap actual native"):
            g.verify_root_bootstrap(r,Path("/run/fixture/tls"))
        self.assertEqual(request.call_count,2)
        r=self.root_readback([10])
        with patch("bridge_business_private_relay.request",side_effect=["native-version","http-503"]) as request,\
             patch.object(g.time,"monotonic",side_effect=[1,62]),\
             self.assertRaisesRegex(RuntimeError,"private native restart unready"):
            g.verify_root_bootstrap(r,Path("/run/fixture/tls"),after_restart=True)
        self.assertEqual(request.call_count,2)

    def test_bootstrap_counter_catchup_is_read_only_and_insufficiency_refuses(self):
        r=self.root_readback([10,11,12,12,12])
        with patch("bridge_business_private_relay.request",side_effect=["native-version","native-anonymous",
                "http-403","http-403","http-403","http-405"]) as request,patch.object(g.time,"sleep"):
            g.verify_root_bootstrap(r,Path("/run/fixture/tls"))
        self.assertEqual(request.call_count,6)
        r=self.root_readback([10,11])
        with patch("bridge_business_private_relay.request",side_effect=["native-version","native-anonymous"]) as request,\
             patch.object(g.time,"monotonic",side_effect=[1,4]),\
             self.assertRaisesRegex(RuntimeError,"private bootstrap native counter"):
            g.verify_root_bootstrap(r,Path("/run/fixture/tls"))
        self.assertEqual(request.call_count,2)
        r=self.root_readback([10,12,12,13])
        with patch("bridge_business_private_relay.request",side_effect=["native-version","native-anonymous",
                "http-403","http-403","http-403","http-405"]),\
             self.assertRaisesRegex(RuntimeError,"private bootstrap denied backend hit"):
            g.verify_root_bootstrap(r,Path("/run/fixture/tls"))

    def test_native_restart_does_not_enable_before_complete_root_and_panel_proof(self):
        role={"cid":"a"*64};r=Mock();r.e.p={"candidates":[{"role":role}]};r.gate.return_value.live.return_value=True
        r.public_gate.return_value=False
        trace=[]
        def record(label):
            return lambda *args,**kwargs:trace.append(label)
        def docker(*args,**kwargs):
            trace.append(args[0])
            return (role["cid"]+"|false").encode() if args[0]=="inspect" else b""
        with patch("bridge_business_private_relay.ns_pid",return_value=10),\
             patch.object(g,"started",side_effect=[(10,1),(10,2),(10,2)]),patch.object(g.s,"docker",side_effect=docker),\
             patch.object(g,"invoke",side_effect=record("renew-refused")),patch.object(g,"wait_refused",side_effect=record("expired")),\
             patch.object(g,"assert_denied",side_effect=record("Panel-denied")),\
             patch.object(g,"verify_root_bootstrap",side_effect=record("both-root")) as bootstrap,\
             patch.object(g,"enable",side_effect=record("enable")):
            g.verify_native_stop("source",r,{},"tls")
        self.assertEqual(trace,["stop","inspect","renew-refused","expired","start",
                                "Panel-denied","both-root","Panel-denied","enable"])
        self.assertEqual(bootstrap.call_args.kwargs,{"after_restart":True})
        with patch("bridge_business_private_relay.ns_pid",return_value=10),\
             patch.object(g,"started",side_effect=[(10,1),(10,2)]),patch.object(g.s,"docker",side_effect=docker),\
             patch.object(g,"invoke"),patch.object(g,"wait_refused"),patch.object(g,"assert_denied"),\
             patch.object(g,"verify_root_bootstrap",side_effect=RuntimeError("private native restart unready")),\
             patch.object(g,"enable") as grant,self.assertRaisesRegex(RuntimeError,"private native restart unready"):
            g.verify_native_stop("source",r,{},"tls")
        grant.assert_not_called()

    def test_bootstrap_safe_diagnostic_prints_no_untrusted_values(self):
        self.assertEqual(g.bootstrap_status("http-503"),"http-503")
        self.assertEqual(g.bootstrap_status("Bearer raw"),"unclassified")
        self.assertEqual(g.public_failure(RuntimeError("private bootstrap native counter")),"private bootstrap native counter")

    def test_production_private_expiry_exact_safe_classification(self):
        from bridge_business_authority import cli_rejection
        label="private_lineage/private_expired/closed"
        raw=("Enrollment operation refused ("+label+"). Check operator policy, directory ownership, capacity and container pins.\n").encode()
        self.assertEqual(cli_rejection(raw),label)
        self.assertEqual(cli_rejection(raw+b"private token"),"unclassified")

    def test_fixed_safe_diagnostic(self):
        self.assertEqual(g.public_failure(RuntimeError("private gate actual expiry")),"private gate actual expiry")
        self.assertEqual(g.public_failure(ValueError("raw-token-identity")),"private_gate_fixture_refused")


if __name__=="__main__":unittest.main()
