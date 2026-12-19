"""Offline smoke-harness regression tests; never launch a daemon or use network."""
from pathlib import Path
import tempfile
from contextlib import contextmanager, redirect_stdout
import io
import json
import unittest
from unittest.mock import Mock, patch

import smoke_browser as smoke
import smoke_user


OUTPUT = """Random Password: synthetic-no-runtime-password
Digest: $argon2id$v=19$m=65536,t=3,p=4$YWE=$YmI=
"""
TEST_KEY = b"12345678901234567890"  # Published RFC 6238 Appendix B test vector.


class BrowserHarnessTest(unittest.TestCase):
    def test_port_mapping_does_not_disable_tls(self):
        args = smoke.webdriver_args(Path("/tmp/r09"), "127.0.0.1:32768")
        self.assertIs(args["acceptInsecureCerts"], False)
        chrome = args["goog:chromeOptions"]["args"]
        self.assertIn("--host-resolver-rules=MAP auth.r09.test 127.0.0.1:32768,"
                      "MAP panel.r09.test 127.0.0.1:32768,MAP * ^NOTFOUND", chrome)
        self.assertFalse(any("ignore-cert" in arg or "no-sandbox" in arg for arg in chrome))
        for bad in ("0.0.0.0:32768", "127.0.0.1:443", "127.0.0.1:65536", "172.16.0.1:32768"):
            with self.assertRaises(smoke.SmokeError):
                smoke.webdriver_args(Path("/tmp/r09"), bad)

    def test_totp_known_vector_and_native_output(self):
        uri = ("otpauth://totp/authelia:r09-member?algorithm=SHA1&digits=6&issuer=authelia"
               "&period=30&secret=GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ")
        key = smoke.totp_config(f"Successfully generated configuration with URI '{uri}'")
        self.assertEqual(key, TEST_KEY)
        self.assertEqual(smoke.totp_code(key, 59), "287082")
        self.assertEqual(smoke.totp_code(key, 1111111109), "081804")
        with self.assertRaises(smoke.SmokeError):
            smoke.totp_config(f"'{uri.replace('totp/', 'hotp/')}'")

    def test_seed_modes_and_secret_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = root / "db.yml"
            db.touch(mode=0o600)
            password = root / "password"
            smoke_user.seed(db, OUTPUT)
            baseline = db.read_text()
            self.assertIn('"disabled": true', baseline)
            self.assertNotIn("synthetic-no-runtime-password", baseline)
            self.assertFalse(password.exists())
            smoke_user.seed(db, OUTPUT, password)
            seeded = db.read_text()
            self.assertIn("r09-members", seeded)
            self.assertNotIn("nas-admins", seeded)
            self.assertNotIn("synthetic-no-runtime-password", seeded)
            self.assertEqual(password.stat().st_mode & 0o777, 0o600)
            self.assertEqual(smoke.private_read(password), "synthetic-no-runtime-password")
            self.assertFalse(password.exists())

    def test_member_path_reaches_auth_prompt_otp_consent_and_session(self):
        fake = Mock()
        fake.script.side_effect = [True, True, True, True, True, "consent", True]
        with patch.object(smoke.time, "time", return_value=59 - 4):
            smoke.verify_login(fake, "synthetic-no-runtime-password", TEST_KEY, "member")
        self.assertEqual([call.args[0] for call in fake.go.call_args_list],
                         [smoke.READY, smoke.DISCOVERY, smoke.ME, smoke.FLOW])
        self.assertEqual([call.args[0] for call in fake.send.call_args_list],
                         ["#username-textfield", "#password-textfield", "#sign-in-button",
                          "#openid-consent-accept"])
        fake.enter_otp.assert_called_once_with("287082")
        self.assertEqual(fake.script.call_args.args, (smoke.PANEL_IDENTITY, [smoke.PANEL, "r09-member", "member", "r09-members"]))

    def test_tls_preflight_stops_before_password(self):
        fake = Mock()
        fake.script.side_effect = [True, False]
        with patch.object(smoke.time, "monotonic", side_effect=[0, 1, 0, 1, 11]), \
                patch.object(smoke.time, "sleep"):
            with self.assertRaisesRegex(smoke.SmokeError, "browser Auth TLS"):
                smoke.verify_login(fake, "synthetic-no-runtime-password", TEST_KEY, "member")
        fake.send.assert_not_called()
        fake.enter_otp.assert_not_called()

    def test_only_the_disposable_admin_has_admin_group(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = root / "db.yml"
            db.touch(mode=0o600)
            member_pw = root / "member"
            admin_pw = root / "admin"
            smoke_user.seed(db, OUTPUT, member_pw, "member")
            with self.assertRaises(ValueError):
                smoke_user.seed(db, OUTPUT, admin_pw, "admin")
            self.assertFalse(admin_pw.exists())
            distinct = OUTPUT.replace("synthetic-no-runtime-password", "another-synthetic-no-runtime-password")
            smoke_user.seed(db, distinct.replace("$YmI=", "$dG8="), admin_pw, "admin")
            data = json.loads(db.read_text())
            self.assertEqual(data["users"]["r09-member"]["groups"], ["r09-members"])
            self.assertEqual(data["users"]["r09-admin"]["groups"], ["nas-admins"])
            self.assertEqual(admin_pw.stat().st_mode & 0o777, 0o600)
            self.assertNotEqual(smoke.private_read(member_pw), smoke.private_read(admin_pw))

    def test_admin_login_and_same_origin_logout(self):
        fake = Mock()
        fake.script.side_effect = [True, True, True, True, True, "complete", True, "ok"]
        with patch.object(smoke.time, "time", return_value=55):
            smoke.verify_login(fake, "second-synthetic", TEST_KEY, "admin")
        self.assertEqual(fake.send.call_args_list[0].args, ("#username-textfield", "r09-admin"))
        self.assertEqual(fake.script.call_args.args,
                         (smoke.PANEL_IDENTITY, [smoke.PANEL, "r09-admin", "admin", "nas-admins"]))
        smoke.verify_logout(fake, "admin")
        fake.script.assert_called_with(smoke.PANEL_LOGOUT, [smoke.PANEL, "admin"], asynchronous=True)

    def test_logout_failure_does_not_echo_provider_result(self):
        for stage, error in (("session", "logged-out Panel identity"),
                             ("protected", "logged-out protected endpoint"),
                             ("private-upstream-url", "Panel logout request")):
            fake = Mock()
            fake.script.return_value = stage
            with self.assertRaisesRegex(smoke.SmokeError, error):
                smoke.verify_logout(fake, "member")

    def test_roles_get_distinct_private_browser_homes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            agents = []

            @contextmanager
            def fake_browser(profile, proxy, ca):
                agents.append(profile)
                yield Mock()

            def fixture_read(path):
                return "synthetic-password-123" if "password" in path.name else "synthetic-fixture-uri"

            with patch.object(smoke, "private_read", side_effect=fixture_read), \
                    patch.object(smoke, "totp_config", return_value=TEST_KEY), \
                    patch.object(smoke, "browser", side_effect=fake_browser), \
                    patch.object(smoke, "verify_login") as login, \
                    patch.object(smoke, "verify_logout") as logout, redirect_stdout(io.StringIO()):
                self.assertEqual(smoke.main(root, "127.0.0.1:32768", root / "ca.pem"), 0)
            self.assertEqual([path.name for path in agents], ["browser-home-member", "browser-home-admin"])
            self.assertEqual([call.args[-1] for call in login.call_args_list], ["member", "admin"])
            self.assertEqual([call.args[-1] for call in logout.call_args_list], ["member", "admin"])

    def test_otp_slots_are_real_visible_widget_inputs(self):
        driver = smoke.Driver(12345)
        with patch.object(driver, "command",
                          side_effect=[[{smoke.KEY: f"slot{i}"} for i in range(6)]] + [None] * 6) as cmd:
            driver.enter_otp("123456")
        self.assertIn("aria-hidden", cmd.call_args_list[0].args[2]["value"])
        self.assertEqual([call.args[2]["text"] for call in cmd.call_args_list[1:]], list("123456"))


if __name__ == "__main__":
    unittest.main()
