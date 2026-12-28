import base64
import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from cryptography.x509.oid import NameOID

from app import integrated_bootstrap as boot

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "deploy/authelia/configuration.example.yml"


def tls_pem(hosts=("auth.home.test", "panel.home.test"), expired=False):
    key = rsa.generate_private_key(public_exponent=65537,key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hosts[0])])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-dt.timedelta(days=2))
            .not_valid_after(now+dt.timedelta(days=-1 if expired else 2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(h) for h in hosts]),critical=False)
            .sign(key,hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


class IntegratedBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.auth,self.panel,self.proxy=(root/n for n in ("auth","panel","proxy"))
        for p in (self.auth,self.panel,self.proxy): p.mkdir()
        self.cert = root/"hosts.pem"
        self.cert.write_bytes(tls_pem())
        self.own = patch.object(boot,"_own")
        self.own.start()
        self.addCleanup(self.own.stop)

    def run_init(self,auth="auth.home.test",panel="panel.home.test",password="Fixture-random-password-673!",email="admin@example.test"):
        return boot.initialize(self.auth,self.panel,self.proxy,self.cert,TEMPLATE,auth,panel,password,email)

    def test_digest_matches_authelia_reference_fixture(self):
        salt=base64.b64decode("c8p78n7pUMln0jzvd4aK4Q==")
        self.assertEqual(boot.client_digest("insecure_secret",salt),
            "$pbkdf2-sha512$310000$c8p78n7pUMln0jzvd4aK4Q$JNRBzwAo0ek5qKn50cFzzvE9RXV88h1wJn5KGiHrD0YKtZaR/nCb2CJPOsKaPK0hjf.9yHxzQGZziziccp6Yng")

    def test_first_start_uses_distinct_secrets_and_hashed_password(self):
        self.assertTrue(self.run_init())
        users=json.loads((self.auth/"users_database.yml").read_text())["users"]
        Argon2id.verify_phc_encoded(b"Fixture-random-password-673!",users["admin"]["password"])
        p=json.loads((self.panel/"panel.json").read_text())
        self.assertEqual(p["OIDC_ISSUER_URL"],"https://auth.home.test:8788")
        self.assertEqual(p["OIDC_REDIRECT_URI"],"https://panel.home.test:8788/api/auth/callback")
        self.assertEqual(len({p[k] for k in ("OIDC_CLIENT_SECRET","SESSION_SECRET","SERVICE_ENCRYPTION_KEY")}),3)
        client_hash=(self.auth/"secrets/nas_panel_client_secret.hash").read_text()
        salt=client_hash.split("$")[3].replace(".","+")
        self.assertEqual(client_hash,boot.client_digest(p["OIDC_CLIENT_SECRET"],base64.b64decode(salt+"="*((-len(salt))%4))))
        for d in (self.auth,self.panel,self.proxy):
            for f in d.rglob("*"):
                self.assertEqual(f.stat().st_mode & 0o777,0o700 if f.is_dir() else 0o600)
                if f.is_file():
                    self.assertNotIn(b"Fixture-random-password-673!",f.read_bytes())
        self.assertNotIn(p["OIDC_CLIENT_SECRET"],(self.auth/"configuration.yml").read_text())
        cfg=(self.proxy/"haproxy.cfg").read_text()
        self.assertIn("bind :8788 ssl", cfg)
        self.assertIn("acl host_auth hdr(host) -i auth.home.test:8788\n", cfg)
        self.assertIn("acl host_panel hdr(host) -i panel.home.test:8788\n", cfg)
        self.assertIn("http-request deny unless host_auth or host_panel",cfg)
        self.assertIn("http-request del-header Remote-User",cfg)
        self.assertNotIn("default_backend",cfg)

    def test_restart_keeps_identity_and_rotates_only_pem(self):
        self.run_init()
        old={str(p):p.read_bytes() for d in (self.auth,self.panel,self.proxy) for p in d.rglob("*") if p.is_file()}
        self.cert.write_bytes(tls_pem())
        self.assertFalse(self.run_init(password="",email=""))
        for name,content in old.items():
            if name.endswith("/proxy/hosts.pem"):
                self.assertNotEqual(Path(name).read_bytes(),content)
            else:
                self.assertEqual(Path(name).read_bytes(),content)

    def test_reject_domain_changes(self):
        self.run_init()
        self.cert.write_bytes(tls_pem(("other.home.test","panel.home.test")))
        with self.assertRaises(boot.SetupError): self.run_init(auth="other.home.test")

    def test_reject_partial_identity(self):
        (self.auth/"users_database.yml").write_text("existing")
        with self.assertRaises(boot.SetupError): self.run_init()
        self.assertEqual((self.auth/"users_database.yml").read_text(),"existing")
        self.assertEqual(list(self.panel.iterdir()),[])

    def test_reject_missing_volume_after_success(self):
        self.run_init()
        (self.auth/"users_database.yml").unlink()
        with self.assertRaises(boot.SetupError): self.run_init()
        self.assertFalse((self.auth/"users_database.yml").exists())

    def test_invalid_inputs_fail_before_writes(self):
        for kwargs in ({"auth":"auth.home.test\nbackend injected"},
                       {"auth":"panel.home.test"},
                       {"password":""}, {"password":"short"}, {"email":"bad-address"}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(boot.SetupError): self.run_init(**kwargs)
                self.assertFalse(any(list(d.iterdir()) for d in (self.auth,self.panel,self.proxy)))

    def test_invalid_certificates(self):
        first=Path(self.cert).read_bytes()
        for bad in (tls_pem(("auth.home.test",)),tls_pem(expired=True),first.split(b"-----BEGIN PRIVATE KEY-----")[0]):
            self.cert.write_bytes(bad)
            with self.assertRaises(boot.SetupError): self.run_init()
        self.cert.write_bytes(tls_pem(("*.home.test",)))
        self.assertTrue(self.run_init())

    def test_distinct_installations(self):
        self.run_init()
        old=json.loads((self.panel/"panel.json").read_text())
        for d in (self.auth,self.panel,self.proxy):
            import shutil
            shutil.rmtree(d);d.mkdir()
        self.run_init()
        new=json.loads((self.panel/"panel.json").read_text())
        for k in ("SESSION_SECRET","SERVICE_ENCRYPTION_KEY","OIDC_CLIENT_SECRET"):
            self.assertNotEqual(old[k],new[k])

if __name__=="__main__":unittest.main()
