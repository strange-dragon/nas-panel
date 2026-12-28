"""Opt-in browser smoke for the disposable R09 stack; no real user input."""
import base64
from contextlib import contextmanager
import hashlib
import hmac
import ipaddress
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from smoke_user import FIXTURES


AUTH = "https://auth.r09.test"
PANEL = "https://panel.r09.test"
ME = PANEL + "/api/auth/me"
READY = PANEL + "/api/ready"
DISCOVERY = AUTH + "/.well-known/openid-configuration"
FLOW = PANEL + "/api/auth/login?next=/api/auth/me"
KEY = "element-6066-11e4-a52e-4f735466cecf"


class SmokeError(Exception):
    """A synthetic smoke stage failed; never use external error text as the message."""


class SmokeProgress:
    def __init__(self):
        self.stage = "synthetic credentials"
        self.last = "none"

    def start(self, stage):
        self.stage = stage

    def passed(self):
        self.last = self.stage


def private_read(path):
    if path.is_symlink() or path.stat().st_mode & 0o777 != 0o600:
        raise SmokeError("fixture permissions")
    with path.open(encoding="utf-8") as stream:
        data = stream.read(8193)
    path.unlink()
    if len(data) > 8192:
        raise SmokeError("fixture length")
    return data


def totp_config(result):
    # The official command returns the new TOTP URI; do not print it.
    uris = re.findall(r"'(otpauth://[^'\n]+)'", result)
    if len(uris) != 1:
        raise SmokeError("TOTP provisioning output")
    uri = urlsplit(uris[0])
    params = parse_qs(uri.query, strict_parsing=True)
    secret, = params.get("secret", [])
    algorithm, = params.get("algorithm", ["SHA1"])
    digits, = params.get("digits", ["6"])
    period, = params.get("period", ["30"])
    if (uri.scheme, uri.netloc, uri.fragment, algorithm, digits, period) != (
        "otpauth", "totp", "", "SHA1", "6", "30"
    ) or not re.fullmatch(r"[A-Z2-7]{20,128}", secret):
        raise SmokeError("unexpected temporary TOTP configuration")
    return base64.b32decode(secret + "=" * (-len(secret) % 8))


def totp_code(key, seconds):
    # Standard RFC 6238 evaluation for a generated fixture enrolled above.
    mac = hmac.digest(key, (seconds // 30).to_bytes(8, "big"), hashlib.sha1)
    offset = mac[-1] & 15
    return f"{(int.from_bytes(mac[offset:offset + 4], 'big') & 0x7fffffff) % 1000000:06}"


def webdriver_args(root, proxy, *, business=False, dual=False):
    if dual and not business:
        raise SmokeError("invalid disposable loopback endpoint")
    local = bool(re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{3,4}", proxy)) and (
        1024 <= int(proxy.rsplit(":", 1)[1]) <= 65535)
    internal = False
    if business and proxy.endswith(":443"):
        try:
            ip = ipaddress.IPv4Address(proxy[:-4])
            internal = any(ip in ipaddress.IPv4Network(cidr) for cidr in
                           ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"))
        except ValueError:
            pass
    if not (local or internal):
        raise SmokeError("invalid disposable loopback endpoint")
    # URL, Host, SNI and cookie scope remain on the two fixed HTTPS origins.
    rules = f"MAP auth.r09.test {proxy},MAP panel.r09.test {proxy}"
    if business:
        rules += f",MAP music.r09.test {proxy}"
    if dual:
        rules += f",MAP qb.r09.test {proxy}"
    return {
        "acceptInsecureCerts": False,
        "browserName": "chrome",
        "pageLoadStrategy": "eager",
        "timeouts": {"pageLoad": 40000 if business else 20000, "script": 38000 if business else 10000, "implicit": 0},
        "goog:chromeOptions": {"args": [
            "--headless",
            "--remote-debugging-pipe",
            "--disable-background-networking",
            "--no-proxy-server",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={root / 'profile'}",
            f"--host-resolver-rules={rules},MAP * ^NOTFOUND",
        ]},
    }


def setup_trust(root, ca, *, process_as=None):
    env = {**os.environ, "HOME": str(root), "XDG_CONFIG_HOME": str(root / "config"),
           "XDG_CACHE_HOME": str(root / "cache"), "XDG_DATA_HOME": str(root / ".local/share")}
    for name in ("CHROME_LOG_FILE", "SSLKEYLOGFILE"):
        env.pop(name, None)
    nss = root / ".local/share/pki/nssdb"
    nss.mkdir(parents=True, mode=0o700)
    process_options = {}
    if process_as is not None:
        uid, gid = process_as
        if (os.geteuid()!=0 or type(uid) is not int or uid<=0 or type(gid) is not int or gid<=0):
            raise SmokeError("invalid disposable browser identity")
        for p in (root,root/".local",root/".local/share",root/".local/share/pki",nss):
            os.chown(p,uid,gid)
        process_options = {"user":uid,"group":gid,"extra_groups":[]}
    for args in (["-N", "--empty-password"], ["-A", "-n", "R09 temporary CA", "-t", "C,,", "-i", str(ca)]):
        result = subprocess.run(
            ["certutil", "-d", f"sql:{nss}", *args], env=env, timeout=5,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **process_options,
        )
        if result.returncode:
            raise SmokeError("temporary Chromium trust store")
    return env


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None



def driver_operation(method, path):
    if path == "/session":
        return "session startup"
    if method == "DELETE":
        return "session cleanup"
    for suffix, name in (
        ("/execute/async", "asynchronous script"),
        ("/execute/sync", "synchronous script"),
        ("/url", "navigation"),
        ("/click", "button click"),
        ("/value", "text entry"),
        ("/element", "element selection"),
        ("/elements", "element selection"),
    ):
        if path.endswith(suffix):
            return name
    return "command"


_DRIVER_REJECTIONS = {
    "script timeout": "script deadline",
    "timeout": "command deadline",
    "javascript error": "script rejected",
    "no such window": "browser window unavailable",
    "invalid session id": "browser session unavailable",
    "session not created": "browser session not created",
    "no such element": "expected element unavailable",
}


# Fixed Chromium navigation errors, not raw WebDriver messages or URLs.
_NAVIGATION_REJECTIONS = {
    "ERR_NAME_NOT_RESOLVED": "name resolution failed",
    "ERR_CONNECTION_REFUSED": "connection refused",
    "ERR_CONNECTION_RESET": "connection reset",
    "ERR_CONNECTION_CLOSED": "connection closed",
    "ERR_CONNECTION_TIMED_OUT": "connection timed out",
    "ERR_TIMED_OUT": "navigation timed out",
    "ERR_ADDRESS_UNREACHABLE": "address unreachable",
    "ERR_CERT_AUTHORITY_INVALID": "untrusted certificate authority",
    "ERR_CERT_COMMON_NAME_INVALID": "certificate hostname mismatch",
    "ERR_CERT_DATE_INVALID": "certificate date invalid",
    "ERR_CERT_INVALID": "invalid certificate",
    "ERR_CERT_WEAK_SIGNATURE_ALGORITHM": "weak certificate signature",
    "ERR_SSL_PROTOCOL_ERROR": "TLS protocol error",
    "ERR_SSL_VERSION_OR_CIPHER_MISMATCH": "TLS version or cipher mismatch",
    "ERR_BLOCKED_BY_CLIENT": "navigation blocked by client",
    "ERR_BLOCKED_BY_ADMINISTRATOR": "navigation blocked by browser policy",
    "ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS": "local network policy blocked",
    "ERR_PROXY_CONNECTION_FAILED": "proxy connection failed",
    "ERR_TUNNEL_CONNECTION_FAILED": "proxy tunnel failed",
    "ERR_INTERNET_DISCONNECTED": "network disconnected",
    "ERR_FAILED": "network request failed",
    "ERR_ABORTED": "navigation aborted",
}


def driver_rejection(response):
    # Some W3C errors include the current URL, stack and entered values. Read
    # only a bounded reply and map its standardized code to a fixed label.
    try:
        data = response.read(8193)
        if len(data) <= 8192:
            value = json.loads(data)["value"]
            code = value["error"]
            if isinstance(code, str):
                if code == "unknown error":
                    message = value.get("message", "")
                    if isinstance(message, str):
                        net_error = re.search(r"\bnet::(ERR_[A-Z0-9_]+)\b", message)
                        if net_error:
                            return _NAVIGATION_REJECTIONS.get(net_error[1], "network error")
                return _DRIVER_REJECTIONS.get(code, "command rejected")
    except (OSError, HTTPException, ValueError, TypeError, KeyError):
        pass
    return "command rejected"


class Driver:
    def __init__(self, port, *, business=False):
        self.timeout = 45 if business else 25
        self.base = f"http://127.0.0.1:{port}"
        self.opener = build_opener(ProxyHandler({}), NoRedirects())
        self.session = None

    def request(self, method, path, data=None):
        operation = driver_operation(method, path)
        body = None if data is None else json.dumps(data).encode()
        try:
            with self.opener.open(Request(self.base + path, body, {"Content-Type": "application/json"},
                                          method=method), timeout=max(self.timeout, 45) if path == "/session" else self.timeout) as response:
                return json.load(response)["value"]
        except HTTPError as exc:
            with exc:
                cause = driver_rejection(exc)
        except TimeoutError:
            cause = "transport timeout"
        except URLError as exc:
            cause = "transport timeout" if isinstance(exc.reason, TimeoutError) else "transport unavailable"
        except OSError:
            cause = "transport unavailable"
        except (HTTPException, ValueError, TypeError, KeyError):
            cause = "unexpected transport response"
        raise SmokeError(f"ChromeDriver {operation}: {cause}") from None

    def command(self, method, path, data=None):
        return self.request(method, f"/session/{self.session}{path}", data)

    def go(self, url):
        self.command("POST", "/url", {"url": url})

    def script(self, js, args=(), *, asynchronous=False):
        path = "/execute/async" if asynchronous else "/execute/sync"
        return self.command("POST", path, {"script": js, "args": list(args)})

    def send(self, selector, value=None):
        element = self.command("POST", "/element", {"using": "css selector", "value": selector})
        self.send_element(element, value)

    def send_element(self, reference, value):
        element = reference[KEY]
        if not isinstance(element, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", element):
            raise SmokeError("unexpected ChromeDriver element reference")
        if value is None:
            self.command("POST", f"/element/{element}/click", {})
        else:
            self.command("POST", f"/element/{element}/value", {"text": value})

    def enter_otp(self, code):
        selector = "#otp-input input:not([aria-hidden='true'])"
        slots = self.command("POST", "/elements", {"using": "css selector", "value": selector})
        if len(slots) != len(code):
            raise SmokeError("expected the Authelia TOTP slots")
        for slot, char in zip(slots, code, strict=True):
            self.send_element(slot, char)


def driver_port(process):
    # Read only the local driver's startup banner; never print any driver output.
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        deadline = time.monotonic() + 8
        buffer = b""
        while (remaining := deadline - time.monotonic()) > 0:
            if not selector.select(remaining):
                break
            chunk = os.read(process.stdout.fileno(), 1024)
            if not chunk:
                break
            buffer += chunk
            match = re.search(rb"ChromeDriver was started successfully on port ([1-9]\d{3,4})\.", buffer)
            if match and 1024 <= int(match[1]) <= 65535:
                return int(match[1])
            if len(buffer) > 8192:
                break
    raise SmokeError("local ChromeDriver startup")


@contextmanager
def browser(root, proxy, ca, *, business=False, process_as=None, dual=False):
    options = webdriver_args(root, proxy, business=business, dual=dual)
    if process_as is not None and not business:
        raise SmokeError("invalid disposable browser identity")
    env = setup_trust(root, ca, process_as=process_as)
    process_options = ({"user":process_as[0],"group":process_as[1],"extra_groups":[]}
                       if process_as is not None else {})
    driver = None
    with subprocess.Popen(
        # ChromeDriver binds loopback by default. Passing --allowed-ips would
        # enable its remote-listener mode even with a loopback-only allowlist.
        ["chromedriver", "--port=0"], env=env, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **process_options,
    ) as process:
        try:
            driver = Driver(driver_port(process), business=business)
            new = driver.request("POST", "/session", {"capabilities": {"alwaysMatch": options}})
            session = new["sessionId"]
            if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", session):
                raise SmokeError("unexpected ChromeDriver session reference")
            driver.session = session
            if new["capabilities"].get("acceptInsecureCerts") is not False:
                raise SmokeError("expected browser certificate verification")
            yield driver
        finally:
            if driver and driver.session:
                try:
                    driver.command("DELETE", "")
                except Exception:
                    pass  # Stop the isolated driver's process group even if the session failed.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()


def wait_for(driver, js, args, phase, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = driver.script(js, args)
        if result:
            return result
        time.sleep(0.2)
    raise SmokeError(phase)


# No raw current URL, DOM, cookies or network logs leave the temporary runner.
JSON_IS = """
if (location.origin !== arguments[0] || location.pathname !== arguments[1]) return false;
try {
    return JSON.parse(document.querySelector("pre")?.textContent ?? document.body.innerText)[arguments[2]] === arguments[3];
} catch (_) { return false; }
"""
ELEMENT_IS = """
if (location.origin !== arguments[0]) return false;
return arguments[1].every(s => {
    const e = document.querySelector(s);
    return e && !e.disabled && e.getClientRects().length > 0;
});
"""
PANEL_IDENTITY = """
if (location.origin !== arguments[0] || location.pathname !== '/api/auth/me') return false;
try {
    const a = JSON.parse(document.querySelector("pre")?.textContent ?? document.body.innerText);
    return a.configured === true && a.authenticated === true && a.provider === 'oidc'
        && a.user?.username === arguments[1] && a.user?.role === arguments[2]
        && Array.isArray(a.user?.groups) && a.user.groups.includes(arguments[3])
        && a.user.groups.includes('nas-admins') === (arguments[2] === 'admin');
} catch (_) { return false; }
"""
CONSENT_OR_COMPLETED = """
if (location.origin === arguments[0]) {
    const b = document.querySelector('#openid-consent-accept');
    if (b && !b.disabled && b.getClientRects().length) return 'consent';
}
return location.origin === arguments[1] && location.pathname === arguments[2] ? 'complete' : false;
"""


START_MEMBER_SSE = r"""
if (location.origin !== arguments[0] || location.pathname !== '/api/auth/me'
    || globalThis._r09SseProbe) return false;
const state = globalThis._r09SseProbe = {stage: 'opening', logoutRequested: false};
const controller = new AbortController();
(async () => {
    const res = await fetch('/api/stream', {
        headers: {Accept: 'text/event-stream'}, credentials: 'same-origin',
        redirect: 'error', cache: 'no-store', signal: controller.signal,
    });
    if (res.status !== 200 || !res.body
        || !/^text\/event-stream(?:;|$)/i.test(res.headers.get('content-type') ?? '')) {
        state.stage = 'bad-response';
        controller.abort();
        return;
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let pending = '';
    // The existing app emits generatedAt last in each complete snapshot.
    // Inspect that one public field; do not collect or return any stream body.
    while (true) {
        const {done, value} = await reader.read();
        if (done) {
            state.stage = state.stage === 'first' && state.logoutRequested ? 'eof' : 'early-eof';
            return;
        }
        if (state.stage === 'first') continue;
        pending = (pending + decoder.decode(value, {stream: true})).replace(/\r\n/g, '\n');
        let end;
        while ((end = pending.indexOf('\n\n')) !== -1) {
            const frame = pending.slice(0, end);
            pending = pending.slice(end + 2);
            if (!frame.startsWith('event: generatedAt\n')) continue;
            const prefix = 'event: generatedAt\ndata: ';
            const stamp = frame.startsWith(prefix) ? JSON.parse(frame.slice(prefix.length)) : null;
            if (typeof stamp !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(stamp)) {
                state.stage = 'bad-frame';
                controller.abort();
                return;
            }
            state.stage = 'first';
            pending = '';
            break;
        }
        if (pending.length > 65536) {
            state.stage = 'bad-frame';
            controller.abort();
            return;
        }
    }
})().catch(() => {
    state.stage = 'stream-error';
    controller.abort();
});
return true;
"""
MEMBER_SSE_STATE = """
return location.origin === arguments[0] && location.pathname === '/api/auth/me'
    ? globalThis._r09SseProbe?.stage : null;
"""
SSE_AFTER_LOGOUT = """
const [origin, done] = arguments;
if (location.origin !== origin || location.pathname !== '/api/auth/me') {
    done(false); return;
}
(async () => {
    const r = await fetch('/api/stream', {
        headers: {Accept: 'text/event-stream'}, credentials: 'same-origin',
        redirect: 'error', cache: 'no-store',
    });
    if (r.status !== 401) {
        if (r.body) void r.body.cancel().catch(() => {});
        return false;
    }
    return (await r.json()).error === 'unauthorized';
})().then(done, () => done(false));
"""


def wait_for_member_sse(driver, expected, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        state = driver.script(MEMBER_SSE_STATE, [PANEL])
        if state == expected:
            return
        if state == "early-eof":
            raise SmokeError("member SSE ended before Panel logout")
        if state not in ("opening", "first"):
            raise SmokeError("member SSE response or stream failed")
        time.sleep(0.1)
    raise SmokeError("member SSE first frame not received" if expected == "first" else
                     "member SSE did not finish after Panel logout")


def start_member_sse(driver, *, progress=None):
    progress = progress or SmokeProgress()
    progress.start("member SSE request")
    if driver.script(START_MEMBER_SSE, [PANEL]) is not True:
        raise SmokeError("member SSE did not start on Panel origin")
    progress.passed()
    progress.start("member SSE first frame")
    wait_for_member_sse(driver, "first", 6)
    progress.passed()


def finish_member_sse(driver, *, progress=None):
    progress = progress or SmokeProgress()
    progress.start("member SSE EOF")
    wait_for_member_sse(driver, "eof", 8)
    progress.passed()
    progress.start("new member SSE request after logout")
    if driver.script(SSE_AFTER_LOGOUT, [PANEL], asynchronous=True) is not True:
        raise SmokeError("new member SSE request was not unauthorized after logout")
    progress.passed()


PANEL_LOGOUT = """
const [origin, role, done] = arguments;
if (location.origin !== origin || location.pathname !== '/api/auth/me') {
    done('origin'); return;
}
const request = (path, method = 'GET') => fetch(path, {
    method, credentials: 'same-origin', redirect: 'error', cache: 'no-store',
});
(async () => {
    const audit = '/api/admin/audit?limit=1';
    const before = await request(audit);
    if (role === 'admin') {
        if (before.status !== 200 || !Array.isArray((await before.json()).events)) return 'admin';
    } else if (before.status !== 403 || (await before.json()).error !== 'admin_required') {
        return 'member';
    }
    if (role === 'member') {
        const stream = globalThis._r09SseProbe;
        // Mark the ordinary logout request immediately before sending it.
        // An EOF observed before this point is never a successful logout.
        if (stream?.stage !== 'first') return 'stream_not_open';
        stream.logoutRequested = true;
    }
    const logout = await request('/api/auth/logout', 'POST');
    if (logout.status !== 200 || (await logout.json()).ok !== true) return 'logout';
    const me = await request('/api/auth/me');
    if (me.status !== 200 || (await me.json()).authenticated !== false) return 'session';
    const after = await request(audit);
    if (after.status !== 401 || (await after.json()).error !== 'unauthorized') return 'protected';
    return 'ok';
})().then(done, () => done('request'));
"""
LOGOUT_FAILURES = {
    "origin": "Panel logout origin",
    "admin": "administrator audit access",
    "member": "member audit restriction",
    "stream_not_open": "member SSE was not open when Panel logout started",
    "logout": "Panel logout response",
    "session": "logged-out Panel identity",
    "protected": "logged-out protected endpoint",
}


def verify_logout(driver, role):
    # Follow only the local Panel contract. The response's optional IdP URL
    # includes a sensitive hint; never return, follow, or log that URL.
    step = driver.script(PANEL_LOGOUT, [PANEL, role], asynchronous=True)
    if step != "ok":
        raise SmokeError(LOGOUT_FAILURES.get(step, "Panel logout request"))


def verify_login(driver, password, key, role, *, progress=None, fixture_identity=None, first_login=False):
    progress = progress or SmokeProgress()
    username, group = fixture_identity if fixture_identity is not None else FIXTURES[role]
    # Test both exact origins with full browser TLS verification before secrets.
    progress.start("Panel TLS preflight")
    driver.go(READY)
    wait_for(driver, JSON_IS, [PANEL, "/api/ready", "ok", True], "browser Panel TLS")
    progress.passed()
    progress.start("Authelia TLS preflight")
    driver.go(DISCOVERY)
    wait_for(driver, JSON_IS, [AUTH, "/.well-known/openid-configuration", "issuer", AUTH], "browser Auth TLS")
    progress.passed()
    progress.start("fresh Panel browser")
    driver.go(ME)
    wait_for(driver, JSON_IS, [PANEL, "/api/auth/me", "authenticated", False], "expected fresh browser")
    progress.passed()
    progress.start("Authelia password")
    driver.go(FLOW)
    wait_for(driver, ELEMENT_IS, [AUTH, ["#username-textfield", "#password-textfield", "#sign-in-button"]],
             "Authelia password prompt")
    driver.send("#username-textfield", username)
    driver.send("#password-textfield", password)
    driver.send("#sign-in-button")
    wait_for(driver, ELEMENT_IS, [AUTH, ["#otp-input input:not([aria-hidden='true'])"]], "Authelia TOTP prompt")
    progress.passed()
    progress.start("Authelia TOTP and consent")
    # The common input component takes one character in each field. WebDriver
    # sends keys to the focused input and the widget advances focus itself.
    now = time.time()
    if now % 30 > 27:
        time.sleep(30 - now % 30 + 0.25)
    driver.enter_otp(totp_code(key, int(time.time())))
    target = "/api/auth/callback" if first_login else "/api/auth/me"
    step = wait_for(driver, CONSENT_OR_COMPLETED, [AUTH, PANEL, target], "Authelia consent or callback", 15)
    if step == "consent":
        driver.send("#openid-consent-accept")
    progress.passed()
    if first_login:
        progress.start("Initial login without a Panel session")
        wait_for(driver, ELEMENT_IS, [PANEL, ['input[name="password"]', 'input[name="confirm"]']], "initial password form", 15)
        if driver.script("""
            const done = arguments[arguments.length-1];
            fetch('/api/auth/me', {cache:'no-store'}).then(r=>r.json()).then(me=>done(me.authenticated===false)).catch(()=>done(false));
        """, asynchronous=True) is not True:
            raise SmokeError("unexpected Panel session before password replacement")
        progress.passed()
        return
    progress.start("OIDC callback identity")
    wait_for(driver, PANEL_IDENTITY, [PANEL, username, role, group], "OIDC callback and Panel identity", 15)
    progress.passed()


# The runner may log only these fixed labels, even if a future call mistakenly
# wraps raw browser, server, or fixture data in SmokeError.
_SAFE_SMOKE_CAUSES = frozenset({
    "fixture permissions", "fixture length", "TOTP provisioning output",
    "invalid disposable browser identity",
    "unexpected temporary TOTP configuration", "invalid disposable loopback endpoint",
    "temporary Chromium trust store", "unexpected ChromeDriver element reference",
    "expected the Authelia TOTP slots", "local ChromeDriver startup",
    "unexpected ChromeDriver session reference", "expected browser certificate verification",
    "member SSE ended before Panel logout", "member SSE response or stream failed",
    "member SSE first frame not received", "member SSE did not finish after Panel logout",
    "member SSE did not start on Panel origin", "new member SSE request was not unauthorized after logout",
    "invalid disposable password", "browser Panel TLS", "browser Auth TLS",
    "expected fresh browser", "Authelia password prompt", "Authelia TOTP prompt",
    "Authelia consent or callback", "OIDC callback and Panel identity", "Panel logout request",
    *LOGOUT_FAILURES.values(),
}) | frozenset(
    f"ChromeDriver {operation}: {cause}"
    for operation in (
        "session startup", "session cleanup", "asynchronous script", "synchronous script",
        "navigation", "button click", "text entry", "element selection", "command",
    )
    for cause in (
        *_DRIVER_REJECTIONS.values(), *_NAVIGATION_REJECTIONS.values(), "network error",
        "command rejected", "transport timeout",
        "transport unavailable", "unexpected transport response",
    )
)


def public_smoke_cause(error):
    if len(error.args) == 1 and type(error.args[0]) is str and error.args[0] in _SAFE_SMOKE_CAUSES:
        return error.args[0]
    return "unexpected smoke failure"


def main(root, proxy, ca):
    for role in FIXTURES:
        progress = SmokeProgress()
        try:
            password = private_read(root / f"browser-password-{role}")
            if not re.fullmatch(r"[!-~]{16,256}", password):
                raise SmokeError("invalid disposable password")
            key = totp_config(private_read(root / f"browser-totp-{role}"))
            progress.passed()
            progress.start("local browser startup")
            profile_root = root / f"browser-home-{role}"
            profile_root.mkdir(mode=0o700)
            with browser(profile_root, proxy, ca) as driver:
                progress.passed()
                verify_login(driver, password, key, role, progress=progress)
                if role == "member":
                    start_member_sse(driver, progress=progress)
                progress.start("Panel audit and logout")
                verify_logout(driver, role)
                progress.passed()
                if role == "member":
                    finish_member_sse(driver, progress=progress)
                    print("R09 member SSE passed: authenticated frame, server EOF and new GET 401.")
                progress.start("local browser cleanup")
            progress.passed()
        except (SmokeError, OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
            if isinstance(exc, SmokeError):
                cause = public_smoke_cause(exc)
            elif isinstance(exc, subprocess.TimeoutExpired):
                cause = "local helper deadline"
            elif isinstance(exc, OSError):
                cause = "local I/O or process failure"
            else:
                cause = "unexpected local result"
            print(f"R09 browser smoke failed ({role}): stage={progress.stage}; "
                  f"last completed={progress.last}; cause={cause}.", file=sys.stderr)
            return 1
        print(f"R09 browser smoke passed ({role}): TLS, MFA, OIDC, audit role and local logout.")
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) != 4:
        sys.exit("Expected the disposable fixture directory, loopback endpoint and fixture CA.")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("R09 browser smoke timed out."))
    # Avoid uncaught tracebacks carrying configuration, URIs or commands.
    try:
        sys.exit(main(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]).resolve()))
    except Exception:
        sys.exit("R09 browser smoke failed.")
