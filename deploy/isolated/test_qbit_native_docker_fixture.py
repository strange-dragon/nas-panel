"""Local static/crypto checks. Do not invoke Docker or CI runner here."""
import hashlib
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import qbit_native_docker_fixture as f

class CheckFixture(unittest.TestCase):
    def test_native_config_keeps_validation_and_no_real_torrent(self):
        with tempfile.TemporaryDirectory() as path,patch.object(f,"UID",os.getuid()):
            # test user owns its own temporary files; no production mounts
            root=Path(path)
            f.qbit_config(root/"state","172.29.80.10","fixture-only")
            s=(root/"state"/f.PROFILE_CONFIG).read_text()
            for want in (r"Session\DHTEnabled=false",r"Session\LSDEnabled=false",r"Session\PeXEnabled=false",
                         r"WebUI\HTTPS\Enabled=true",r"WebUI\HTTPS\CertificatePath=/fixture/native-tls/leaf.crt",
                         r"WebUI\HTTPS\KeyPath=/fixture/native-tls/leaf.key",r"WebUI\LocalHostAuth=true",
                         r"WebUI\AuthSubnetWhitelistEnabled=false",r"WebUI\HostHeaderValidation=true",
                         r"WebUI\CSRFProtection=true",r"WebUI\ReverseProxySupportEnabled=false",
                         'WebUI\\ServerDomains="172.29.80.10;qb.r09.test"'):
                self.assertIn(want,s)
            self.assertNotIn("fixture-only",s)
            self.assertEqual((root/"state").stat().st_mode&0o777,0o700)
            self.assertIn("MigrationVersion=8",s)
            self.assertEqual(f.profile_observation(root/"state","172.29.80.10","5.2.4"),dict.fromkeys((
                "config_readable","https_enabled","cert_path_exact","key_path_exact","address_exact","port_exact",
                "password_present","migration_exact"),True))

    def test_safe_diagnostics_never_echo_raw_logs_or_native_values(self):
        secret=b"secret-password-SID-abc.example"
        report=f.log_observation(b"WebUI: HTTPS setup failed, fallback to HTTP\n"
            b"The WebUI administrator password was not set. A temporary password is provided for this session: "+secret
            +b"\nTo control qBittorrent, access the WebUI at: http://example.invalid:8443")
        self.assertTrue(report["http_fallback"])
        self.assertTrue(report["temp_password"])
        self.assertTrue(report["http_announced"])
        self.assertFalse(report["https_setup_ok"])
        self.assertTrue(all(type(v) is bool for v in report.values()))
        self.assertNotIn(secret.decode(),repr(report))

    def test_profile_readback_refuses_symlink_and_oversize(self):
        with tempfile.TemporaryDirectory() as path,patch.object(f,"UID",os.getuid()):
            root=Path(path);state=root/"state";f.qbit_config(state,"172.29.80.10","fixture-only","5.3.0")
            p=state/f.PROFILE_CONFIG
            self.assertTrue(f.profile_observation(state,"172.29.80.10","5.3.0")["migration_exact"])
            p.write_bytes(b"x"*131073)
            self.assertFalse(f.profile_observation(state,"172.29.80.10","5.3.0")["config_readable"])
            p.unlink();outside=root/"outside";outside.write_text("private-data");p.symlink_to(outside)
            self.assertFalse(f.profile_observation(state,"172.29.80.10","5.3.0")["config_readable"])

    def test_tls_failure_fixed_categories_and_no_secret(self):
        exc=ssl.SSLCertVerificationError("sensitive issuer and hostname")
        exc.verify_code=62
        self.assertEqual(f.tls_failure(exc),"hostname_mismatch")
        exc.verify_code=64
        self.assertEqual(f.tls_failure(exc),"ip_mismatch")
        exc.verify_code=20
        self.assertEqual(f.tls_failure(exc),"chain_verification")
        self.assertEqual(f.tls_failure(ConnectionRefusedError("sensitive IP")),"connection_refused")
        self.assertEqual(f.tls_failure(RuntimeError("sensitive body")),"contract_error")

    def test_real_dual_san_certificate_and_wrong_identity(self):
        def local_directory(path,mode=0o700,uid=0,gid=0):
            # Local crypto test does not try to change ownership to host root.
            path.mkdir(mode=mode);path.chmod(mode)
        with tempfile.TemporaryDirectory() as path,patch.object(f,"UID",os.getuid()),patch.object(f.s,"ensure",side_effect=local_directory):
            d,n=f.certs(Path(path),"172.29.80.10")
            def openssl(*args):
                return subprocess.run(["/usr/bin/openssl","verify","-CAfile",str(d/"ca.crt"),*args,str(n/"leaf.crt")],
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode
            self.assertEqual(openssl("-verify_ip","172.29.80.10"),0)
            self.assertEqual(openssl("-verify_hostname",f.TLS_NAME),0)
            self.assertNotEqual(openssl("-verify_hostname","qb.r09.test"),0)
            self.assertNotEqual(openssl("-verify_ip","172.29.80.11"),0)
            self.assertEqual((n/"leaf.key").stat().st_mode&0o777,0o600)

    def test_real_production_canonical_rules_extracted_in_private_fixture(self):
        cfg=f.canonical_cfg("172.29.80.10").decode()
        self.assertIn("bind /fixture/control/raw.sock mode 600",cfg)
        self.assertIn("bind /fixture/control/canonical.sock mode 600",cfg)
        self.assertIn("set-header Host qb.r09.test if nasp_",cfg)
        self.assertIn("set-header X-Forwarded-Host qb.r09.test if nasp_",cfg)
        self.assertIn("server native 172.29.80.10:8443 ssl verify required",cfg)
        self.assertIn("verifyhost qb-native.r09.test sni str(qb-native.r09.test)",cfg)

    def test_pinned_image_resolution_rejects_wrong_source(self):
        repo,digest=f.IMAGES["5.2.4"];expected="sha256:"+"f"*64
        calls=[]
        def fake(*args,**kw):
            calls.append(args)
            if args[0]=="pull":return ""
            return expected+'|linux|amd64|["'+repo+"@"+digest+'"]'
        with patch.object(f,"dk",side_effect=fake):
            self.assertEqual(f.image((repo,digest)),expected)
        self.assertEqual(calls[0],("pull","--platform","linux/amd64",repo+"@"+digest))
        with patch.object(f,"dk",side_effect=["",expected+'|linux|amd64|["unknown@'+digest+'"]']):
            with self.assertRaisesRegex(RuntimeError,"manifest pin mismatch"):f.image((repo,digest))

    def test_nonroot_or_non_hosted_run_refused_before_docker(self):
        with patch.object(f.os,"getresuid",return_value=(1000,1000,1000)),patch.object(f,"dk") as docker:
            with self.assertRaisesRegex(RuntimeError,"trusted hosted main only"):f.guard("a"*40)
            docker.assert_not_called()

    def test_private_container_proof_rejects_public_ports_extra_network_or_foreign_label(self):
        obj=f.Fixture.__new__(f.Fixture);obj.tag="fixture";obj.net="e"*64;obj.daemon="daemon"
        cid="a"*64;pin="sha256:"+"b"*64;ip="172.29.80.10"
        base=[cid,pin,"true","fixture","false","null",obj.net+"="+ip+";"]
        def check(fields):
            with patch.object(f,"dk",side_effect=["daemon","|".join(fields)]):return obj.pinned(cid,pin,ip)
        self.assertTrue(check(base))
        for i,value in ((3,"unknown"),(4,"true"),(5,'{"8443/tcp":[{"HostPort":"8443"}]}'),(6,base[6]+"f"*64+"=172.20.0.2;")):
            bad=base.copy();bad[i]=value
            with self.assertRaisesRegex(RuntimeError,"exact isolated container"):check(bad)

    def test_real_git_archive_uses_safe_modes_and_refuses_links(self):
        def local_directory(path,mode=0o700,uid=0,gid=0):
            path.mkdir(mode=mode);path.chmod(mode)
        with tempfile.TemporaryDirectory() as path,patch.object(f.s,"ensure",side_effect=local_directory):
            t=Path(path);repo=t/"repo";repo.mkdir()
            git=["/usr/bin/git","-C",str(repo)]
            def cmd(*args):
                return subprocess.run(git+list(args),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True).stdout.decode().strip()
            cmd("init","-q")
            app=repo/"server/app";app.mkdir(parents=True);(app/"__init__.py").write_text("x=1\n")
            cmd("add","server")
            cmd("-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture")
            sha=cmd("rev-parse","HEAD")
            target=t/"target";target.mkdir(mode=0o700)
            out=f.archive(target,repo,git,sha)
            self.assertEqual(out.stat().st_mode&0o777,0o700)
            self.assertEqual((out/"server/app").stat().st_mode&0o777,0o755)
            self.assertEqual((out/"server/app/__init__.py").stat().st_mode&0o777,0o644)
            (app/"symlink.py").symlink_to("/etc/passwd")
            cmd("add","server")
            cmd("-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","unsafe")
            target2=t/"target2";target2.mkdir(mode=0o700)
            with self.assertRaisesRegex(RuntimeError,"unsafe"):f.archive(target2,repo,git,cmd("rev-parse","HEAD"))
            self.assertFalse((target2/"source").exists())
