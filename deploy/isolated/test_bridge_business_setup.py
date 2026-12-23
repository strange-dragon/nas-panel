"""Local structural checks, not Docker, MFA, or business acceptance."""
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import ssl
import tempfile
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import bridge_business_setup as s
from run_bridge_business import safe_setup_failure

class SetupTests(unittest.TestCase):
    def test_compose_has_no_published_port_and_separated_authorities(self):
        root=Path("/run/nasp-biz-fictitious")
        ips={name:"172.26.34."+str(i) for i,name in enumerate(("panel","haproxy","authelia","webmusic","witness"),10)}
        env={"NASP_FIXTURE_DEPLOYMENT":"1"*32,"OIDC_CLIENT_SECRET":"synthetic","NASP_BRIDGE_GATEWAY_SECRET":"s"*96}
        c=s.compose_spec(root,root/"source","naspbiz1234","network",ips,"exact-main","derived-edge",
             "/usr/local/lib/python3.12/site-packages/certifi/cacert.pem",root/"cfg",env,root/"tls",SimpleNamespace(root=root/"runtime"))
        for name,svc in c["services"].items():
            self.assertNotIn("ports",svc);self.assertNotIn("privileged",svc);self.assertEqual(svc["pull_policy"],"never")
            self.assertEqual(svc["networks"],{"fixture":{"ipv4_address":ips[name]}})
            for mount in svc["volumes"]:self.assertNotIn("docker.sock",mount["target"])
        panel=c["services"]["panel"]
        self.assertEqual(panel["user"],"10001:10001")
        rw={m["target"] for m in panel["volumes"] if not m["read_only"]}
        self.assertEqual(rw,{"/app/server/data","/run/nas-panel-enrollment-inbox"})
        self.assertEqual(panel["environment"]["NASP_BRIDGE_TRUSTED_PEERS"],ips["haproxy"]+"/32")
        self.assertEqual(panel["environment"]["UPSTREAM_ALLOWED_CIDRS"],ips["witness"]+"/32")
        self.assertEqual(c["services"]["webmusic"]["image"],s.NATIVE)
        self.assertEqual(c["services"]["witness"]["entrypoint"],["python","/fixture/witness.py","--disposable-peer"])
        self.assertEqual(c["services"]["haproxy"]["command"][-1],"/run/nas-managed/current/haproxy.cfg")
        self.assertEqual(c["services"]["authelia"]["command"][-1],"/run/nas-managed/current/configuration.json")
        self.assertNotIn("OIDC_CLIENT_SECRET",c["services"]["haproxy"]["environment"])

    def test_fixture_certificates_real_openssl_and_readback(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);inputs=root/"inputs";inputs.mkdir();browser=root/"browser";browser.mkdir()
            with patch.dict(os.environ,{}), patch.object(s,"ensure",side_effect=lambda path:path.mkdir(mode=0o700)):
                tls=s.certificates(root,"172.26.34.14",inputs,browser)
                for name in ("edge.pem","edge.key","witness.key","ca.key"):
                    self.assertEqual((tls/name).stat().st_mode&0o777,0o600)
                for user,san in (("edge","music.r09.test"),("witness","172.26.34.14")):
                    args=["/usr/bin/openssl","verify","-CAfile",str(tls/"ca.pem")]
                    args+=["-verify_hostname" if user=="edge" else "-verify_ip",san,str(tls/(user+".crt"))]
                    self.assertIn(b"OK",s.cmd(args))
                self.assertEqual((inputs/"upstream-ca.pem").read_bytes(),(browser/"ca.pem").read_bytes())
                self.assertNotIn(b"PRIVATE KEY",(root/"panel-ca.pem").read_bytes())

    def test_public_setup_failure_does_not_reflect_foreign_message_or_type(self):
        raw="https://private.invalid/token?password=synthetic"
        Foreign=type("secret_cid_and_ip", (Exception,), {})
        cases=[(Foreign(raw),"setup_unclassified"),(OSError(raw),"setup_io"),
               (ValueError(raw),"setup_validation"),(RuntimeError(raw),"setup_operation_refused"),
               (subprocess.TimeoutExpired(["private_command",raw],1),"setup_timeout")]
        for exc,expected in cases:
            self.assertEqual(safe_setup_failure(exc),expected)
            self.assertNotIn(raw,safe_setup_failure(exc))

    def test_source_urls_locked_and_distinct(self):
        for url,sha in s.LUA.values():
            self.assertRegex(url,r"/[a-f0-9]{40}/")
            self.assertRegex(sha,r"^[a-f0-9]{64}$")
        self.assertRegex(s.LPEG,r"^[a-f0-9]{64}$")
        self.assertRegex(s.NATIVE,r"@sha256:[a-f0-9]{64}$")
        self.assertEqual(s.IDP,"authelia/authelia:4.39.28")

if __name__=="__main__":unittest.main()
