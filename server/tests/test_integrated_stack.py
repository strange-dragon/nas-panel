import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cryptography import x509
from app import integrated_bootstrap as boot
from app import integrated_stack as stack

TEMPLATE=Path(__file__).resolve().parents[2]/"deploy/authelia/configuration.example.yml"
HOSTS=("auth.home.arpa","panel.home.arpa")


class StackTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data=Path(self.tmp.name)/"data"
        self.data.mkdir()
        self.ca=Path(self.tmp.name)/"system-ca.pem"
        self.ca.write_bytes(b"synthetic-system-ca")
        self.env=patch.dict(os.environ,{"AUTH_HOST":HOSTS[0],"PANEL_HOST":HOSTS[1],
                       "INITIAL_ADMIN_EMAIL":"admin@example.test","INITIAL_ADMIN_PASSWORD":"Fixture-only-0123456789",
                       "TLS_MODE":"local"},clear=False)
        self.env.start();self.addCleanup(self.env.stop)
        self.owner=patch.object(boot,"_own")
        self.owner.start();self.addCleanup(self.owner.stop)

    def test_local_single_install_and_restart(self):
        paths=stack.prepare(self.data,TEMPLATE,self.ca)
        auth,panel,proxy,pdata=paths
        state=json.loads((panel/boot.STATE).read_text())
        self.assertTrue(state["combined"])
        cert=x509.load_pem_x509_certificate((self.data/"tls"/"hosts.pem").read_bytes())
        ca=x509.load_pem_x509_certificate((self.data/"ca.pem").read_bytes())
        cert.verify_directly_issued_by(ca)
        self.assertEqual(cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier,
                         ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest)
        from cryptography.x509.verification import PolicyBuilder, Store
        verifier=PolicyBuilder().store(Store([ca])).build_server_verifier(x509.DNSName(HOSTS[0]))
        self.assertEqual(verifier.verify(cert,[])[-1],ca)
        self.assertTrue(ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
        self.assertEqual((self.data/"ca.pem").stat().st_mode&0o777,0o644)
        self.assertEqual((self.data/"tls"/"ca.key").stat().st_mode&0o777,0o600)
        self.assertIn((self.data/"ca.pem").read_bytes(),(panel/"ca-bundle.pem").read_bytes())
        self.assertIn(self.ca.read_bytes(),(panel/"ca-bundle.pem").read_bytes())
        self.assertIn("tcp://127.0.0.1:9091/",(auth/"configuration.yml").read_text())
        self.assertIn(str(auth)+"/secrets/",(auth/"configuration.yml").read_text())
        cfg=(proxy/"haproxy.cfg").read_text()
        self.assertIn("server authelia 127.0.0.1:9091 check",cfg)
        self.assertIn("server nas-panel 127.0.0.1:8788 check",cfg)
        self.assertNotIn("resolvers docker",cfg)
        self.assertIn("http-request deny unless host_auth or host_panel",cfg)
        old={p:p.read_bytes() for p in (panel/"panel.json",auth/"users_database.yml",self.data/"ca.pem",self.data/"tls"/"hosts.pem")}
        os.environ["INITIAL_ADMIN_PASSWORD"]=""
        os.environ["INITIAL_ADMIN_EMAIL"]=""
        stack.prepare(self.data,TEMPLATE,self.ca)
        for p,v in old.items():self.assertEqual(p.read_bytes(),v)
        spec=stack.child_spec(paths)
        self.assertEqual({c[0] for c in spec},{10001,10002,10003})
        for _,cmd,env,cwd in spec:self.assertNotIn("INITIAL_ADMIN_PASSWORD",env)
        self.assertIn("127.0.0.1",spec[1][1])
        self.assertEqual(spec[1][2]["SSL_CERT_FILE"],str(panel/"ca-bundle.pem"))

    def test_refuse_domain_change(self):
        stack.prepare(self.data,TEMPLATE,self.ca)
        os.environ["PANEL_HOST"]="different.home.arpa"
        with self.assertRaises(boot.SetupError):stack.prepare(self.data,TEMPLATE,self.ca)

    def test_refuse_missing_local_ca_key(self):
        stack.prepare(self.data,TEMPLATE,self.ca)
        (self.data/"tls"/"ca.key").unlink()
        with self.assertRaises(boot.SetupError):stack.prepare(self.data,TEMPLATE,self.ca)

    def test_refuse_total_local_ca_loss(self):
        stack.prepare(self.data,TEMPLATE,self.ca)
        for f in (self.data/"tls"/"ca.key",self.data/"tls"/"ca.pem",self.data/"ca.pem"):
            f.unlink()
        with self.assertRaises(boot.SetupError):stack.prepare(self.data,TEMPLATE,self.ca)

    def test_external_certificate_mode(self):
        with tempfile.TemporaryDirectory() as d:
            source=Path(d)
            pem,ca=stack.local_certificate(source,HOSTS,initialized=False)
            p=self.data/"certs";p.mkdir()
            (p/"hosts.pem").write_bytes(pem.read_bytes());(p/"ca.pem").write_bytes(ca)
        os.environ["TLS_MODE"]="external"
        auth,panel,proxy,pdata=stack.prepare(self.data,TEMPLATE,self.ca)
        self.assertFalse((self.data/"tls").exists())
        self.assertIn(ca,(panel/"ca-bundle.pem").read_bytes())
        self.assertEqual((proxy/"hosts.pem").read_bytes(),(p/"hosts.pem").read_bytes())

    def test_supervisor_child_failure_exits_nonzero_and_signals_peers(self):
        from unittest.mock import MagicMock
        paths=stack.prepare(self.data,TEMPLATE,self.ca)
        processes=[MagicMock(),MagicMock(),MagicMock()]
        for i,p in enumerate(processes):p.pid=20000+i;p.poll.return_value=0
        with patch.object(stack.subprocess,"Popen",side_effect=processes) as launch, \
             patch.object(stack.signal,"signal"), patch.object(stack.os,"killpg") as kill:
            self.assertEqual(stack.supervise(paths),1)
        self.assertEqual({v.kwargs["user"] for v in launch.call_args_list},{10001,10002,10003})
        self.assertEqual({v.args[0] for v in kill.call_args_list},{20000,20001,20002})


if __name__=="__main__":unittest.main()
