import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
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
        runtime = patch.object(boot, "RUNTIME_USERS", self.data.parent / "shm" / "users.yml")
        runtime.start()
        self.addCleanup(runtime.stop)

    def test_local_single_install_and_restart(self):
        paths=stack.prepare(self.data,TEMPLATE,self.ca)
        auth,panel,proxy,pdata=paths
        state=json.loads((self.data / boot.CONFIG).read_text())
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
        self.assertEqual(state["https_port"], 8788)
        self.assertIn("bind :8788 ssl", cfg)
        self.assertNotIn("bind :443 ", cfg)
        self.assertIn("acl host_auth hdr(host) -i auth.home.arpa:8788\n", cfg)
        self.assertIn("acl host_panel hdr(host) -i panel.home.arpa:8788\n", cfg)
        self.assertIn("set-header X-Forwarded-Port 8788", cfg)
        self.assertIn("server nas-panel 127.0.0.1:8789 check",cfg)
        identity = (auth / "configuration.yml").read_text()
        self.assertIn("domain: 'auth.home.arpa'", identity)
        self.assertIn("authelia_url: 'https://auth.home.arpa:8788'", identity)
        self.assertIn("'https://panel.home.arpa:8788/api/auth/callback'", identity)
        settings = json.loads((panel / "panel.json").read_text())
        self.assertEqual(settings["OIDC_ISSUER_URL"], "https://auth.home.arpa:8788")
        self.assertEqual(settings["OIDC_REDIRECT_URI"], "https://panel.home.arpa:8788/api/auth/callback")
        self.assertEqual(settings["AUTHELIA_COOKIE_DOMAIN"], "auth.home.arpa")
        self.assertNotIn("resolvers docker",cfg)
        self.assertIn("http-request deny unless host_auth or host_panel",cfg)
        old={p:p.read_bytes() for p in (panel/"panel.json",self.data/boot.CONFIG,self.data/"ca.pem",self.data/"tls"/"hosts.pem")}
        os.environ["INITIAL_ADMIN_PASSWORD"]=""
        os.environ["INITIAL_ADMIN_EMAIL"]=""
        stack.prepare(self.data,TEMPLATE,self.ca)
        for p,v in old.items():self.assertEqual(p.read_bytes(),v)
        spec=stack.child_spec(paths)
        self.assertEqual({c[0] for c in spec},{10001,10002,10003})
        for _,cmd,env,cwd in spec:self.assertNotIn("INITIAL_ADMIN_PASSWORD",env)
        self.assertIn("127.0.0.1",spec[1][1])
        self.assertEqual(spec[1][1][spec[1][1].index("--port")+1], "8789")
        self.assertEqual(spec[1][2]["SSL_CERT_FILE"],str(panel/"ca-bundle.pem"))

    def test_config_only_first_login_and_restart(self):
        from cryptography.exceptions import InvalidKey
        del os.environ["INITIAL_ADMIN_EMAIL"], os.environ["INITIAL_ADMIN_PASSWORD"]
        auth, panel, *_ = stack.prepare(self.data, TEMPLATE, self.ca)
        config = self.data / "config.json"
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        state = json.loads(config.read_text())
        self.assertIs(state["password_change_required"], True)
        admin = state["users"]["admin"]
        self.assertEqual(admin["email"], "admin@auth.home.arpa")
        Argon2id.verify_phc_encoded(b"admin", admin["password"])
        self.assertIn(str(boot.RUNTIME_USERS), (auth / "configuration.yml").read_text())
        self.assertTrue(stack._runtime_identity(panel))
        self.assertEqual(boot.RUNTIME_USERS.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(boot.RUNTIME_USERS.read_text())["users"], state["users"])
        for path in self.data.rglob("*"):
            if path.is_file() and path != config:
                self.assertFalse(admin["password"].encode() in path.read_bytes(), path.name)
        self.assertFalse((auth / "users_database.yml").exists())
        self.assertFalse((self.data / "initial-admin.txt").exists())
        stack.prepare(self.data, TEMPLATE, self.ca)
        config.write_text(json.dumps(dict(state, password_change_required=False)))
        self.assertTrue(stack._runtime_identity(panel))
        for bad in (b"", b"admin", boot._password_digest("admin").encode()):
            with self.assertRaises(boot.SetupError):
                stack._replace_default(panel, bad)
        self.assertEqual(state, json.loads(config.read_text()))
        password = "Synthetic new password $1"
        digest = boot._password_digest(password).encode()
        with patch.object(boot, "_write", side_effect=OSError("storage unavailable")), self.assertRaises(OSError):
            stack._replace_default(panel, digest)
        self.assertEqual(state, json.loads(config.read_text()))
        stack._replace_default(panel, digest)
        with self.assertRaises(boot.SetupError):
            stack._replace_default(panel, digest)
        updated = config.read_bytes()
        self.assertFalse(password.encode() in updated)
        stack.prepare(self.data, TEMPLATE, self.ca)
        self.assertFalse(stack._runtime_identity(panel))
        self.assertEqual(config.read_bytes(), updated)
        current = json.loads(boot.RUNTIME_USERS.read_text())["users"]["admin"]["password"]
        Argon2id.verify_phc_encoded(password.encode(), current)
        with self.assertRaises(InvalidKey):
            Argon2id.verify_phc_encoded(b"admin", current)

    def test_incomplete_or_linked_config_refused(self):
        config = self.data / "config.json"
        config.write_text("{}")
        with self.assertRaises(boot.SetupError):
            stack.prepare(self.data, TEMPLATE, self.ca)
        self.assertEqual(config.read_text(), "{}")
        config.unlink()
        target = self.data.parent / "absent"
        config.symlink_to(target)
        with self.assertRaises(boot.SetupError):
            stack.prepare(self.data, TEMPLATE, self.ca)
        self.assertFalse(target.exists())

    def test_stale_environment_cannot_change_port_or_skip_first_login(self):
        with patch.dict(os.environ, {"NAS_PANEL_HTTPS_PORT": "443"}):
            auth, panel, proxy, _ = stack.prepare(self.data, TEMPLATE, self.ca)
        self.assertIn("bind :8788 ssl", (proxy / "haproxy.cfg").read_text())
        self.assertIn("https://auth.home.arpa:8788", (auth / "configuration.yml").read_text())
        settings = json.loads((panel / "panel.json").read_text())
        self.assertEqual(settings["OIDC_REDIRECT_URI"], "https://panel.home.arpa:8788/api/auth/callback")
        state = json.loads((self.data / boot.CONFIG).read_text())
        self.assertEqual(state["https_port"], 8788)
        self.assertIs(state["password_change_required"], True)
        self.assertEqual(state["users"]["admin"]["email"], "admin@auth.home.arpa")
        Argon2id.verify_phc_encoded(b"admin", state["users"]["admin"]["password"])

    def test_health_follows_actual_issuer_and_rejects_wrong_port(self):
        import io
        from unittest.mock import MagicMock
        stack.prepare(self.data, TEMPLATE, self.ca)
        opener = MagicMock()
        with patch.object(stack, "build_opener", return_value=opener), patch.object(stack.ssl, "create_default_context"):
            for issuer, expected in (("https://auth.home.arpa:8788", 0), ("https://auth.home.arpa", 1)):
                opener.open.side_effect = [io.BytesIO(b'{"ok":true}'), io.BytesIO(json.dumps({"issuer":issuer}).encode())]
                self.assertEqual(stack.check(self.data), expected)
                self.assertEqual([c.args[0] for c in opener.open.call_args_list[-2:]], [
                    "https://panel.home.arpa:8788/api/ready",
                    "https://auth.home.arpa:8788/.well-known/openid-configuration"])

    def test_missing_or_mismatched_public_port_cannot_redirect_health_or_login(self):
        stack.prepare(self.data, TEMPLATE, self.ca)
        config = self.data / boot.CONFIG
        state = json.loads(config.read_text())
        for invalid in (None, 443, 9091):
            with self.subTest(port=invalid), patch.object(stack, "build_opener") as opener:
                if invalid is None:
                    state.pop("https_port")
                else:
                    state["https_port"] = invalid
                config.write_text(json.dumps(state))
                with self.assertRaises(boot.SetupError):
                    stack.prepare(self.data, TEMPLATE, self.ca)
                self.assertEqual(stack.check(self.data), 1)
                opener.assert_not_called()
                self.assertEqual(state, json.loads(config.read_text()))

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

    def test_inventory_only_retains_the_granted_read_only_directory_group(self):
        from types import SimpleNamespace
        docker = {"DOCKER_SNAPSHOT_FILE": "/run/nas-panel-inventory/inventory.json"}
        host = {"HOST_METRICS_FILE": "/run/nas-panel-inventory/host-metrics.json"}
        directory = SimpleNamespace(st_gid=815, st_mode=0o040750)
        mount = SimpleNamespace(f_flag=os.ST_RDONLY)
        with patch.object(Path, "lstat", return_value=directory) as lookup, \
             patch.object(os, "getgroups", return_value=[0, 815, 916]) as granted, \
             patch.object(os, "statvfs", return_value=mount):
            for env in ({}, {"DOCKER_SNAPSHOT_FILE": "/elsewhere/inventory.json"}):
                self.assertEqual(stack._inventory_groups(env), [])
            lookup.assert_not_called()
            for env in (docker, host, docker | host):
                self.assertEqual(stack._inventory_groups(env), [815])
            for gid in (0, *stack.CHILDREN, 817):
                directory.st_gid = gid
                granted.return_value = [0, *stack.CHILDREN, 815]
                self.assertEqual(stack._inventory_groups(docker), [])
            directory.st_gid = 815
            for mode in (0o120777, 0o100640, 0o040770, 0o040752):
                directory.st_mode = mode
                self.assertEqual(stack._inventory_groups(docker), [])
            directory.st_mode = 0o040750
            mount.f_flag = 0
            self.assertEqual(stack._inventory_groups(docker), [])
            lookup.side_effect = FileNotFoundError
            self.assertEqual(stack._inventory_groups(host), [])

    def test_supervisor_child_failure_exits_nonzero_and_signals_peers(self):
        from unittest.mock import MagicMock
        paths=stack.prepare(self.data,TEMPLATE,self.ca)
        processes=[MagicMock(),MagicMock(),MagicMock()]
        for i,p in enumerate(processes):p.pid=20000+i;p.poll.return_value=0
        with patch.object(stack.subprocess,"Popen",side_effect=processes) as launch, \
             patch.object(stack, "_inventory_groups", return_value=[815]) as groups, \
             patch.object(stack.signal,"signal"), patch.object(stack.os,"killpg") as kill:
            self.assertEqual(stack.supervise(paths),1)
        self.assertEqual({v.kwargs["user"] for v in launch.call_args_list},{10001,10002,10003})
        groups.assert_called_once()
        self.assertEqual({v.kwargs["user"]: v.kwargs["extra_groups"] for v in launch.call_args_list},
                         {boot.PANEL_UID: [815], boot.AUTH_UID: [], boot.PROXY_UID: []})
        self.assertEqual({v.args[0] for v in kill.call_args_list},{20000,20001,20002})



class FirstLoginTest(unittest.IsolatedAsyncioTestCase):
    async def test_verified_login_must_change_before_any_session(self):
        import asyncio
        import re
        import socket
        from fastapi import FastAPI
        import httpx
        from app import auth, config, integrated_first_login, main
        from unittest.mock import AsyncMock

        server, panel = socket.socketpair(type=socket.SOCK_SEQPACKET)
        self.addCleanup(server.close)
        server.settimeout(5)
        user = {"username": "admin", "role": "admin"}
        verified = AsyncMock(return_value=(user, "/", "synthetic", None))
        origin = "https://panel.home.arpa:8788"
        test_app = FastAPI()
        test_app.add_api_route("/api/auth/callback", main.auth_callback)
        with patch.object(main, "app", test_app), patch.dict(os.environ, {"NAS_PANEL_FIRST_LOGIN_FD": str(panel.detach())}):
            app = integrated_first_login.create_app()
        self.addCleanup(app.state.first_login.channel.close)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
            with patch.object(auth, "finish_login", verified), patch.object(auth, "create_session") as issue:
                page = await client.get("/api/auth/callback")
                self.assertEqual(page.status_code, 200)
                issue.assert_not_called()
                self.assertNotIn(auth.SESSION_COOKIE, client.cookies)
                self.assertEqual(page.headers["cache-control"], "no-store")
                token = re.search(r'name="ticket" value="([^"]+)"', page.text)[1]
                verified.return_value = (dict(user, role="member"), "/", "synthetic", None)
                self.assertEqual((await client.get("/api/auth/callback")).status_code, 403)
                issue.assert_not_called()
            password = "New synthetic password $1"
            async def submit(ticket=token, first=password, confirm=password, source=origin):
                return await client.post("/first-login/password", headers={"Origin": source},
                                         data={"ticket": ticket, "password": first, "confirm": confirm})
            with patch.object(config, "PANEL_PUBLIC_ORIGIN", origin):
                self.assertEqual((await submit(source="https://other.example")).status_code, 403)
                self.assertEqual((await submit(ticket="incorrect")).status_code, 403)
                self.assertEqual((await submit(first="admin", confirm="admin")).status_code, 400)
                self.assertEqual((await submit(first="密" * 45, confirm="密" * 45)).status_code, 400)
                self.assertEqual((await submit(confirm="other")).status_code, 400)
                with patch.object(app.state.first_login, "expires", 0):
                    self.assertEqual((await submit()).status_code, 403)
                def accept():
                    digest = server.recv(256)
                    Argon2id.verify_phc_encoded(password.encode(), digest.decode("ascii"))
                    server.send(b"ok")
                response, _ = await asyncio.gather(submit(), asyncio.to_thread(accept))
                self.assertEqual(response.status_code, 200)
                self.assertIn("password-saved", response.text)
                self.assertNotIn(password, response.text)
                self.assertEqual((await submit()).status_code, 403)


if __name__=="__main__":unittest.main()
