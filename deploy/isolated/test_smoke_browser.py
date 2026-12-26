"""Offline smoke-harness regression tests; never launch a daemon or use network."""
from pathlib import Path
import tempfile
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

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
                    patch.object(smoke, "verify_logout") as logout, \
                    patch.object(smoke, "start_member_sse") as start, \
                    patch.object(smoke, "finish_member_sse") as finish, redirect_stdout(io.StringIO()):
                self.assertEqual(smoke.main(root, "127.0.0.1:32768", root / "ca.pem"), 0)
            self.assertEqual([path.name for path in agents], ["browser-home-member", "browser-home-admin"])
            self.assertEqual([call.args[-1] for call in login.call_args_list], ["member", "admin"])
            self.assertEqual([call.args[-1] for call in logout.call_args_list], ["member", "admin"])
            self.assertEqual(start.call_args.args, (login.call_args_list[0].args[0],))
            self.assertEqual(finish.call_args.args, (logout.call_args_list[0].args[0],))

    def test_member_sse_requires_first_frame_clean_eof_and_fresh_401(self):
        fake = Mock()
        fake.script.side_effect = [True, "opening", "first", "first", "eof", True]
        with patch.object(smoke.time, "sleep"):
            smoke.start_member_sse(fake)
            smoke.finish_member_sse(fake)
        fake.script.assert_called_with(smoke.SSE_AFTER_LOGOUT, [smoke.PANEL], asynchronous=True)

        fake.script.side_effect = ["eof", False]
        with self.assertRaisesRegex(smoke.SmokeError, "new member SSE request was not unauthorized"):
            smoke.finish_member_sse(fake)

    def test_member_sse_early_eof_and_bad_states_fail_without_waiting(self):
        for state, message in (
            ("early-eof", "ended before Panel logout"),
            ("bad-response", "response or stream failed"),
            ("bad-frame", "response or stream failed"),
            ("stream-error", "response or stream failed"),
        ):
            with self.subTest(state=state):
                fake = Mock()
                fake.script.return_value = state
                with patch.object(smoke.time, "sleep") as sleep, \
                        self.assertRaisesRegex(smoke.SmokeError, message):
                    smoke.wait_for_member_sse(fake, "eof", 8)
                sleep.assert_not_called()

    def test_member_sse_bounds_first_frame_and_eof_differently(self):
        for stage, expected, bound, message in (
            ("opening", "first", 6, "first frame not received"),
            ("first", "eof", 8, "did not finish after Panel logout"),
        ):
            with self.subTest(expected=expected):
                fake = Mock()
                fake.script.return_value = stage
                with patch.object(smoke.time, "monotonic", side_effect=[0, 1, bound]), \
                        patch.object(smoke.time, "sleep"), \
                        self.assertRaisesRegex(smoke.SmokeError, message):
                    smoke.wait_for_member_sse(fake, expected, bound)
                fake.script.assert_called_once()

    def test_webdriver_http_errors_are_classified_without_response_text(self):
        driver = smoke.Driver(12345)
        driver.session = "private-session-fixture"
        data = {"value": {"error": "script timeout", "message": "private-url-fixture",
                          "stacktrace": "private-stack-fixture"}}
        error = HTTPError("private-url-fixture", 500, "private-message-fixture", {},
                          io.BytesIO(json.dumps(data).encode()))
        with patch.object(driver.opener, "open", side_effect=error):
            with self.assertRaises(smoke.SmokeError) as result:
                driver.script("return true;", asynchronous=True)
        self.assertEqual(str(result.exception), "ChromeDriver asynchronous script: script deadline")
        self.assertTrue(error.closed)

        data["value"]["error"] = "private-unknown-error-fixture"
        error = HTTPError("private-url-fixture", 500, "private-message-fixture", {},
                          io.BytesIO(json.dumps(data).encode()))
        with patch.object(driver.opener, "open", side_effect=error):
            with self.assertRaises(smoke.SmokeError) as result:
                driver.go("https://panel.r09.test/api/auth/me")
        self.assertEqual(str(result.exception), "ChromeDriver navigation: command rejected")

    def test_browser_startup_has_bounded_runner_grace(self):
        driver = smoke.Driver(12345)
        response = io.BytesIO(b'{"value": {}}')
        with patch.object(driver.opener, "open", return_value=response) as request:
            self.assertEqual(driver.request("POST", "/session", {}), {})
        self.assertEqual(request.call_args.kwargs["timeout"], 45)
        opts = smoke.webdriver_args(Path("/tmp/r09"), "127.0.0.1:32768")
        self.assertEqual(opts["timeouts"]["pageLoad"], 20000)
        self.assertIs(opts["acceptInsecureCerts"], False)

    def test_navigation_error_details_are_bounded_and_allowlisted(self):
        for raw, expected in (
            ("net::ERR_CONNECTION_REFUSED private-host", "connection refused"),
            ("net::ERR_CERT_AUTHORITY_INVALID private-url", "untrusted certificate authority"),
            ("net::ERR_PRIVATE_SECRET", "network error"),
            ("private raw context without a net error", "command rejected"),
        ):
            data = {"value": {"error": "unknown error", "message": raw}}
            cause = smoke.driver_rejection(io.BytesIO(json.dumps(data).encode()))
            self.assertEqual(cause, expected)
            self.assertEqual(smoke.public_smoke_cause(smoke.SmokeError(
                "ChromeDriver navigation: " + cause)), "ChromeDriver navigation: " + expected)
        self.assertEqual(smoke.driver_rejection(io.BytesIO(b"x" * 8193)), "command rejected")

    def test_transport_timeouts_unavailable_and_malformed_response(self):
        driver = smoke.Driver(12345)
        for exc, message in (
            (TimeoutError("private socket information"), "transport timeout"),
            (URLError(TimeoutError("private socket information")), "transport timeout"),
            (URLError("private socket information"), "transport unavailable"),
            (ConnectionResetError("private socket information"), "transport unavailable"),
        ):
            with self.subTest(message=message), patch.object(driver.opener, "open", side_effect=exc):
                with self.assertRaises(smoke.SmokeError) as result:
                    driver.script("return true;")
                self.assertEqual(str(result.exception), f"ChromeDriver synchronous script: {message}")
        with patch.object(driver.opener, "open", return_value=io.BytesIO(b"private non-JSON data")):
            with self.assertRaises(smoke.SmokeError) as result:
                driver.go("https://panel.r09.test/api/ready")
        self.assertEqual(str(result.exception), "ChromeDriver navigation: unexpected transport response")

    def test_failure_reports_last_good_stage_without_exception_details(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            failing = Mock()
            failing.script.side_effect = smoke.SmokeError("ChromeDriver synchronous script: transport timeout")

            @contextmanager
            def fake_browser(*args):
                yield failing

            def successful_login(*args, progress, **kwargs):
                progress.start("OIDC callback identity")
                progress.passed()

            with patch.object(smoke, "private_read", return_value="disposable-password"), \
                    patch.object(smoke, "totp_config", return_value=TEST_KEY), \
                    patch.object(smoke, "browser", side_effect=fake_browser), \
                    patch.object(smoke, "verify_login", side_effect=successful_login), \
                    redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(smoke.main(root, "127.0.0.1:32768", root / "ca.pem"), 1)
            self.assertEqual(stderr.getvalue(), "R09 browser smoke failed (member): stage=member SSE request; "
                             "last completed=OIDC callback identity; cause=ChromeDriver synchronous script: "
                             "transport timeout.\n")

    def test_unknown_smoke_exception_cannot_log_its_message(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(smoke, "private_read", side_effect=smoke.SmokeError(
                "private URL with raw session data"
            )), redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(smoke.main(root, "127.0.0.1:32768", root / "ca.pem"), 1)
            self.assertEqual(stderr.getvalue(), "R09 browser smoke failed (member): stage=synthetic credentials; "
                             "last completed=none; cause=unexpected smoke failure.\n")

    def test_otp_slots_are_real_visible_widget_inputs(self):
        driver = smoke.Driver(12345)
        with patch.object(driver, "command",
                          side_effect=[[{smoke.KEY: f"slot{i}"} for i in range(6)]] + [None] * 6) as cmd:
            driver.enter_otp("123456")
        self.assertIn("aria-hidden", cmd.call_args_list[0].args[2]["value"])
        self.assertEqual([call.args[2]["text"] for call in cmd.call_args_list[1:]], list("123456"))


if __name__ == "__main__":
    unittest.main()
