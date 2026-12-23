"""Local fixture contract checks; no simulated pass of real auto apply."""
import json
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch
import bridge_auto_business as auto
import bridge_business_setup as setup

class AutoFixtureContract(unittest.TestCase):
    def test_independent_groups_and_typed_inbox_no_host_fields(self):
        self.assertNotEqual(auto.SUBJECTS["a"][1],auto.SUBJECTS["b"][1])
        self.assertNotIn(auto.SUBJECTS["outside"][1],{auto.SUBJECTS["a"][1],auto.SUBJECTS["b"][1]})
        with tempfile.TemporaryDirectory() as tmp:
            inbox=Path(tmp)
            with patch.multiple(setup,INBOX=inbox,PANEL_UID=os.getuid()),patch.object(auto.os,"chown") as chown:
                q=auto.proposal({"candidate_id":"a"*32},"update",1,["nas-admins",auto.SUBJECTS["a"][1]])
                path=inbox/(q+".json")
                self.assertEqual(path.stat().st_mode&0o777,0o600)
                self.assertEqual(json.loads(path.read_bytes()),{"version":1,"request_id":q,"candidate_id":"a"*32,
                   "verb":"update","expected_revision":1,"groups":["nas-admins",auto.SUBJECTS["a"][1]]})
                chown.assert_called_once_with(path,os.getuid(),os.getuid())

    def test_actual_cli_invocation_contract_explicit_root_entry(self):
        import subprocess,sys
        path=Path("/run/nasp-biz-fixture/source")
        base=path.parent/"exact-idp-base.json"
        with patch.dict(os.environ,SSL_CERT_FILE="/private/ca.pem"),patch.object(auto.subprocess,"run",
                  return_value=subprocess.CompletedProcess([],0,b'{"state":"automatic_ready","active":false}',b"")) as run:
            got=auto.invoke(path,"runtime-auto-enable",base,"--maintenance")
            self.assertEqual(got,{"state":"automatic_ready","active":False})
            self.assertEqual(run.call_args.args[0],[sys.executable,"-IB",str(path/"server/enrollment_admin.py"),
                "--panel-uid","10001","runtime-auto-enable",str(base),"--maintenance"])
            self.assertEqual(run.call_args.kwargs["env"]["SSL_CERT_FILE"],"/private/ca.pem")
            self.assertNotIn("PYTHONPATH",run.call_args.kwargs["env"])

if __name__=="__main__":unittest.main()
