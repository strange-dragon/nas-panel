"""Local structural checks, not Docker, MFA, or business acceptance."""
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import ssl
import socket
import threading
import tempfile
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import bridge_business_setup as s
from run_bridge_business import extract_release, safe_setup_failure

class SetupTests(unittest.TestCase):
    def test_compose_has_no_published_port_and_separated_authorities(self):
        root=Path("/run/nasp-biz-fictitious")
        ips={name:"172.26.34."+str(i) for i,name in enumerate(("panel","haproxy","authelia","webmusic","witness"),10)}
        ips["webmusic"]=ips["witness"]
        env={"NASP_FIXTURE_DEPLOYMENT":"1"*32,"OIDC_CLIENT_SECRET":"synthetic","NASP_BRIDGE_GATEWAY_SECRET":"s"*96}
        c=s.compose_spec(root,root/"source","naspbiz1234","network",ips,"exact-main","derived-edge",
             "/usr/local/lib/python3.12/site-packages/certifi/cacert.pem",root/"cfg",env,root/"tls",SimpleNamespace(root=root/"runtime"))
        for name,svc in c["services"].items():
            self.assertNotIn("ports",svc);self.assertNotIn("privileged",svc);self.assertEqual(svc["pull_policy"],"never")
            if name=="webmusic":
                self.assertEqual(svc["network_mode"],"service:witness")
                self.assertNotIn("networks",svc)
                self.assertEqual(svc["environment"]["YPM_HOST"],ips["witness"])
            else:self.assertEqual(svc["networks"],{"fixture":{"ipv4_address":ips[name]}})
            for mount in svc["volumes"]:self.assertNotIn("docker.sock",mount["target"])
        panel=c["services"]["panel"]
        self.assertEqual(panel["user"],"10001:10001")
        mounts={m["target"]:m for m in panel["volumes"]}
        self.assertEqual(mounts["/run/nas-panel-active"]["source"],str(s.ACTIVE))
        self.assertTrue(mounts["/run/nas-panel-active"]["read_only"])
        self.assertEqual(mounts["/run/nas-panel-enrollment"]["source"],str(s.CATALOG))
        self.assertEqual(mounts["/run/nas-panel-enrollment-inbox"]["source"],str(s.INBOX))
        self.assertNotIn(str(s.STATE),[m["source"] for m in panel["volumes"]])
        self.assertNotIn(str(s.PRIVATE),[m["source"] for m in panel["volumes"]])
        rw={m["target"] for m in panel["volumes"] if not m["read_only"]}
        self.assertEqual(rw,{"/app/server/data","/run/nas-panel-enrollment-inbox"})
        self.assertEqual(panel["environment"]["NASP_BRIDGE_TRUSTED_PEERS"],ips["haproxy"]+"/32")
        self.assertEqual(panel["environment"]["UPSTREAM_ALLOWED_CIDRS"],ips["witness"]+"/32")
        self.assertEqual(c["services"]["webmusic"]["image"],s.NATIVE)
        self.assertEqual(c["services"]["witness"]["environment"]["NASP_FIXTURE_NATIVE_IP"],ips["witness"])
        self.assertEqual(sum("networks" in service for service in c["services"].values()),4)
        self.assertEqual(len(c["services"]),5)
        self.assertEqual(c["services"]["witness"]["entrypoint"],["python","/fixture/witness.py","--disposable-peer"])
        self.assertEqual(c["services"]["haproxy"]["command"][-1],"/run/nas-managed/current/haproxy.cfg")
        self.assertEqual(c["services"]["authelia"]["command"][-1],"/run/nas-managed/current/configuration.json")
        self.assertNotIn("OIDC_CLIENT_SECRET",c["services"]["haproxy"]["environment"])

    def test_fixed_paths_require_fresh_and_do_not_remove_collision(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            s.require_fresh_paths((root/"unused",root/"also-unused"))
            existing=root/"existing";existing.mkdir()
            data=existing/"private";data.write_text("synthetic")
            with self.assertRaises(RuntimeError):
                s.require_fresh_paths((root/"unused",existing))
            self.assertEqual(data.read_text(),"synthetic")
            dangling=root/"dangling";dangling.symlink_to(root/"missing")
            with self.assertRaises(RuntimeError):s.require_fresh_paths((dangling,))
            self.assertTrue(dangling.is_symlink())

    def test_fixture_certificates_real_openssl_and_readback(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);inputs=root/"inputs";inputs.mkdir();browser=root/"browser";browser.mkdir()
            with patch.dict(os.environ,{}), patch.object(s,"ensure",side_effect=lambda path:path.mkdir(mode=0o700)):
                tls=s.certificates(root,"172.26.34.14",inputs,browser)
                for name in ("edge.pem","edge.key","witness.key","ca.key"):
                    self.assertEqual((tls/name).stat().st_mode&0o777,0o600)
                # Test the two separate identity checks against the exact same
                # CA-issued witness leaf, without resolving its DNS identity.
                def verify(cert, identity_flag, identity, ca=tls/"ca.pem", *, expected=True):
                    result=subprocess.run(["/usr/bin/openssl","verify","-CAfile",str(ca),
                                           identity_flag,identity,str(tls/cert)],
                                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10)
                    self.assertEqual(result.returncode==0,expected)
                    if expected:self.assertIn(b"OK",result.stdout)
                verify("edge.crt","-verify_hostname","music.r09.test")
                verify("witness.crt","-verify_ip","172.26.34.14")
                verify("witness.crt","-verify_hostname",s.WITNESS_TLS_NAME)
                verify("witness.crt","-verify_hostname","wrong.r09.test",expected=False)
                # Numeric endpoint / CN fallback must not substitute for the
                # exact distinct DNS SAN. Public app name is not the TLS peer name.
                verify("witness.crt","-verify_hostname","witness",expected=False)
                verify("witness.crt","-verify_hostname","music.r09.test",expected=False)
                verify("witness.crt","-verify_ip","172.26.34.15",expected=False)
                s.cmd(["/usr/bin/openssl","req","-x509","-newkey","rsa:2048","-noenc","-days","1",
                       "-subj","/CN=Independent wrong fixture CA","-addext","basicConstraints=critical,CA:TRUE",
                       "-addext","keyUsage=critical,keyCertSign,cRLSign",
                       "-keyout",tls/"wrong-ca.key","-out",tls/"wrong-ca.pem"],timeout=30)
                for flag,identity in (("-verify_ip","172.26.34.14"),("-verify_hostname",s.WITNESS_TLS_NAME)):
                    verify("witness.crt",flag,identity,tls/"wrong-ca.pem",expected=False)
                self.assertEqual((inputs/"upstream-ca.pem").read_bytes(),(browser/"ca.pem").read_bytes())
                self.assertNotIn(b"PRIVATE KEY",(root/"panel-ca.pem").read_bytes())

    def test_real_tls_handshakes_pin_one_leaf_for_both_identities(self):
        # Local transport only: actual fixture cert generator, two distinct TLS
        # server_hostname values, same numeric dial, no DNS lookup/redirect.
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);inputs=root/"inputs";inputs.mkdir();browser=root/"browser";browser.mkdir()
            with patch.dict(os.environ,{}),patch.object(s,"ensure",side_effect=lambda path:path.mkdir(mode=0o700)):
                tls=s.certificates(root,"127.0.0.1",inputs,browser)
                wrong=root/"wrong";wrong.mkdir();wrong_inputs=wrong/"inputs";wrong_inputs.mkdir()
                wrong_browser=wrong/"browser";wrong_browser.mkdir()
                wrong_tls=s.certificates(wrong,"127.0.0.1",wrong_inputs,wrong_browser)
                srv=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                srv.load_cert_chain(tls/"witness.crt",tls/"witness.key")
                sni=[]
                srv.set_servername_callback(lambda _sock,name,_ctx:sni.append(name))
                cases=[("127.0.0.1",tls/"ca.pem",True),(s.WITNESS_TLS_NAME,tls/"ca.pem",True),
                       ("127.0.0.2",tls/"ca.pem",False),("wrong.r09.test",tls/"ca.pem",False),
                       (s.WITNESS_TLS_NAME,wrong_tls/"ca.pem",False),("127.0.0.1",wrong_tls/"ca.pem",False)]
                with socket.socket() as listener:
                    listener.settimeout(5);listener.bind(("127.0.0.1",0));listener.listen()
                    addr=listener.getsockname()
                    outcomes=[]
                    def accept_cases():
                        for _ in cases:
                            try:
                                sock,_=listener.accept()
                                with sock:
                                    sock.settimeout(3)
                                    with srv.wrap_socket(sock,server_side=True):
                                        outcomes.append(True)
                            except (ssl.SSLError,OSError):
                                outcomes.append(False)
                    worker=threading.Thread(target=accept_cases,daemon=True);worker.start()
                    leaves=[]
                    try:
                        for name,ca,ok in cases:
                            ctx=ssl.create_default_context(cafile=str(ca))
                            with socket.create_connection(addr,timeout=3) as channel:
                                if ok:
                                    with ctx.wrap_socket(channel,server_hostname=name) as conn:
                                        leaves.append(hashlib.sha256(conn.getpeercert(binary_form=True)).hexdigest())
                                else:
                                    with self.assertRaises(ssl.SSLCertVerificationError):
                                        ctx.wrap_socket(channel,server_hostname=name)
                    finally:worker.join(8)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(outcomes,[True,True,False,False,False,False])
                    self.assertEqual(len(set(leaves)),1)
                    self.assertEqual(sni[:2],[None,s.WITNESS_TLS_NAME])

    def test_public_setup_failure_does_not_reflect_foreign_message_or_type(self):
        raw="https://private.invalid/token?password=synthetic"
        Foreign=type("secret_cid_and_ip", (Exception,), {})
        cases=[(Foreign(raw),"setup_unclassified"),(OSError(raw),"setup_io"),
               (ValueError(raw),"setup_validation"),(RuntimeError(raw),"setup_operation_refused"),
               (subprocess.TimeoutExpired(["private_command",raw],1),"setup_timeout")]
        for exc,expected in cases:
            self.assertEqual(safe_setup_failure(exc),expected)
            self.assertNotIn(raw,safe_setup_failure(exc))

    def test_real_source_archive_has_trusted_modes_under_private_umask(self):
        # Real Git archive + GNU tar; root's preserving behavior was the
        # defect. Use a hostile mutable local tar.umask and a private parent
        # exactly as the disposable fixture does, without mocking extraction.
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);repo=root/"repo";repo.mkdir()
            def git(*args):
                return subprocess.check_output(["/usr/bin/git","-C",str(repo),*args],stderr=subprocess.DEVNULL).strip()
            git("init","-q")
            git("config","tar.umask","0002")
            entries={"server/enrollment_admin.py":b"print('trusted')\n",
                     "server/app/__init__.py":b"# fixture\n",
                     "web/index.html":b"<html></html>\n",
                     "deploy/isolated/Dockerfile":b"FROM scratch\n",
                     "deploy/isolated/test.sh":b"#!/bin/sh\n"}
            for rel,raw in entries.items():
                p=repo/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(raw)
            (repo/"deploy/isolated/test.sh").chmod(0o755)
            git("add","-A")
            git("-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture")
            head=git("rev-parse","HEAD").decode()
            source=root/"source";source.mkdir(0o700)
            old_umask=os.umask(0o077)
            try:
                extract_release(repo,source,head)
                # Test helper must not change parent umask or source-root mode.
                self.assertEqual(os.umask(0o077),0o077)
            finally:
                os.umask(old_umask)
            self.assertEqual(source.stat().st_mode&0o777,0o700)
            for rel,raw in entries.items():
                p=source/rel
                self.assertEqual(p.read_bytes(),raw)
                self.assertEqual(p.stat().st_uid,os.geteuid())
                self.assertEqual(p.stat().st_mode&0o777,0o755 if rel.endswith(".sh") else 0o644)
                for parent in p.parents:
                    if parent==source:
                        break
                    self.assertEqual(parent.stat().st_mode&0o777,0o755)
            # Exact source checkout is still mandatory.
            wrong=root/"wrong";wrong.mkdir()
            with self.assertRaises(RuntimeError):
                extract_release(repo,wrong,"0"*40)
            self.assertEqual(list(wrong.iterdir()),[])

    def test_source_urls_locked_and_distinct(self):
        for url,sha in s.LUA.values():
            self.assertRegex(url,r"/[a-f0-9]{40}/")
            self.assertRegex(sha,r"^[a-f0-9]{64}$")
        self.assertRegex(s.LPEG,r"^[a-f0-9]{64}$")
        self.assertRegex(s.NATIVE,r"@sha256:[a-f0-9]{64}$")
        self.assertEqual(s.IDP,"authelia/authelia:4.39.28")

if __name__=="__main__":unittest.main()
