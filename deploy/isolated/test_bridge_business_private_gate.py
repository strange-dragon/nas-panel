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
