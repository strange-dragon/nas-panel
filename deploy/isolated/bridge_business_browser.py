"""Opt-in managed-edge business verification for the disposable Linux CI stack.

Called by the fixture owner, NOT from production enrollment/lease publication.
No synthetic identity headers, direct broker auth, injected cookies or fake IdP.
A test result is not a lease authorization or production activation receipt.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import re
import secrets
import time
from typing import Callable

import smoke_browser as chrome

APP = "https://music.r09.test"
PANEL, AUTH = chrome.PANEL, chrome.AUTH
FAMILY = "nasp-fixture-family"
OUTSIDERS = "nasp-fixture-outsiders"
SUBJECTS = {"a": ("nasp-fixture-alice", FAMILY), "b": ("nasp-fixture-bob", FAMILY),
            "outside": ("nasp-fixture-outsider", OUTSIDERS)}
_IMAGE = "sha256:e164ef54af5afa958de8ba5d6c1e4f7c1be88b8c273a4b5a2ab59f4c9b768083"


@dataclass(frozen=True, slots=True)
class Account:
    # IdP credentials and TOTP seed come from actual generated Authelia CLI data.
    password: str = field(repr=False)
    totp: bytes = field(repr=False)
    # Native IDs are read from real released webMusic's create-user reply.
    native_id: int | None = None
    native_password: str = field(repr=False, default="")


@dataclass(frozen=True, slots=True)
class Observation:
    """Redacted LIVE fixture-owner readback, not an accepted proof input file.

    runtime_pin hashes actual worker identity, selected files, pinned CIDs,
    mounts and the observed IdP process. It must be recomputed on every call.
    generation_marker is the renderer's exact target marker, not a self-report
    from the browser. The lease fields derive from the actual root-owned mount.
    """
    runtime_pin: str
    generation_marker: str
    lease_generation: int
    grant_epoch: int | None
    binding_sha256: str | None
    expires_at: int
    gate_open: bool


@dataclass(frozen=True, slots=True)
class Harness:
    # No production path may call these helpers. The owning isolated runner
    # constructs callbacks from exact managed-artifact/docker/readback objects.
    observe: Callable[[], Observation]
    open_fixture: Callable[[], None]
    renew_fixture: Callable[[], None]
    withdraw_fixture: Callable[[], None]
    close_fixture: Callable[[], None]
    # Independent observer at the TLS upstream boundary: actual /api/me
    # request marker/status pairs. Never substitute a proxy response counter.
    hits: Callable[[str], tuple[int, ...]] | None
    expire_fixture: Callable[[], None] | None = None
    # The original HTTP app has no TLS transport witness. In its separate
    # relay mode, use the actual selected HAProxy application server's
    # read-only total and a quiescent browser window. This measures backend
    # traffic, not marker-correlated upstream receipt.
    native_counter: Callable[[], int] | None = None


class Failure(Exception):
    """Contains only fixed test-stage labels."""


class Stage(Enum):
    INPUTS = "fixture-inputs"
    CLOSED = "closed-runtime"
    MFA_A = "mfa-oidc-a"
    MFA_B = "mfa-oidc-b"
    MFA_OUTSIDE = "mfa-oidc-outside"
    CLOSED_AGAIN = "closed-runtime-after-mfa"
    RELEASE = "fixture-release"
    REGISTRY_A = "registry-a"
    REGISTRY_B = "registry-b"
    BIND_A = "native-bind-a"
    BIND_B = "native-bind-b"
    OPEN_A = "browser-launch-a"
    OPEN_B = "browser-launch-b"
    ME_A = "native-me-a"
    ME_B = "native-me-b"
    A_AFTER_B = "native-a-after-b"
    OUTSIDE = "excluded-group"
    LOGOUT = "native-logout-isolation"
    REOPEN = "bound-a-reentry"
    WITHDRAW = "lease-withdrawal"
    CLOSED_END = "final-closed-runtime"
    PRODUCTION_RENEW = "production-renew-live-browser"
    PRODUCTION_REGRANT = "production-fresh-epoch"
    PRODUCTION_OLD = "production-old-browser-denied"
    PRODUCTION_EXPIRY = "production-real-lease-expiry"


def progress(stage, completed=False):
    if type(stage) is Stage:
        print("Disposable browser stage "+stage.value+(": passed" if completed else ": starting"),flush=True)


_RESULTS = frozenset({
    "not-origin", "http-200", "http-401", "http-403", "http-404", "http-409",
    "http-421", "http-429", "http-500", "http-502", "http-503", "http-504", "http-other",
    "unexpected-json", "network-or-redirect", "service-mismatch", "launch-unavailable",
    "unexpected-launch", "wrong-native-identity", "internal-header-exposed", "result-unconfirmed",
    "unexpected-root-document", "root-status-unavailable",
    "rejected-reauthentication", "rejected-binding-changed", "rejected-binding-conflict",
    "rejected-native-login", "rejected-rate-limited", "rejected-unavailable", "rejected-other",
})
_OPERATIONS = frozenset({"registry","bind","root-document","root-probe","native-me","native-logout"})
_ASSERTIONS = frozenset({
    "fixture plan","runtime lineage","runtime changed","live fixture grant","unexpected fixture grant",
    "withdrawal not fresh","fixture renewal not fresh","binding button action","native verification logout",
    "Panel service visibility and launch status","fresh upstream witness marker","native identity or denial",
    "independent native upstream witness","fixture service identity","fixture IdP credentials","fixture native accounts",
    "separate test identities","fresh root witness","outside root reached upstream","native logout was not confirmed",
    "production renewal epoch","production regrant epoch","production real lease expiry","production expiry handler required",
    "native root witness", "native quiet window", "native backend counter",
    "native observation option",
})
_WAIT_STEPS = frozenset({"binding button","native binding form","native binding","native launch",
                         "outside launch refusal","outside origin","bound account auto-entry"})
# Only literal, reviewed fixture-authority assertion categories. Never print a
# ValueError message from HTTPX, subprocess, JSON parsing, user input, or OS.
_AUTHORITY_ASSERTIONS = frozenset({
    "actual_host_driver_required","fixture_paths_only","private_fixture_root","fixture_artifact_root",
    "fixture_project","fixture_origins","selected_plan","fresh_private_lease_required",
    "fixture_must_start_closed","fixture_mount_shape","fixture_active_dir","fixture_lease_bind",
    "overlapping_lease_mount","fixture_panel_no_root_controls","actual_witness_mount","fixture_tmpfs_required",
    "fixture_master_command","fixture_master_socket","fixture_master_peer","fixture_master_reply",
    "fixture_single_worker","fixture_worker_generation","fixture_map_shape","actual_webmusic_digest",
    "actual_webmusic_container","actual_witness_target","fixture_witness_source_mount","fixture_witness_process",
    "actual_witness_tls_leaf","actual_generation_selection","actual_panel_nonroot","actual_panel_binding",
    "fixture_runtime_changed","fixture_runtime_pin_changed","fixture_head_bytes_changed","actual_panel_lease_read",
    "fixture_gate_not_observed","fixture_open_once","fixture_renew_continuity","worker_pid_incarnation",
    "native_shared_namespace","actual_production_head","production_negative_accepted","production_activate_refused",
    "production_renew_refused","production_withdraw_refused","production_gate_not_closed","production_publication_readback",
    "runtime_bytes_changed","role_identity_changed","master_socket_unsafe","master_peer_changed",
    "worker_not_drained","worker_generation_changed","tls_gate_unproved","idp_policy_mismatch",
    "actual_native_separate_namespace","actual_native_listener","actual_relay_mount","actual_relay_tls_leaf","fixture_backend_counter",
})


def public_failure(exc):
    # Type and exact finite sets, not arbitrary exception strings/class names.
    label=exc.args[0] if len(exc.args)==1 and type(exc.args[0]) is str else None
    if type(exc) is Failure:
        if label in _ASSERTIONS:
            return "assertion:"+label
        if label and ":" in label:
            op,result=label.split(":",1)
            if op in _OPERATIONS and result in _RESULTS:
                return op+":"+result
        return "assertion:unclassified"
    if type(exc) is chrome.SmokeError:
        if label in _WAIT_STEPS:
            return "browser:"+label
        return "browser:"+chrome.public_smoke_cause(exc)
    if type(exc) is ValueError and label in _AUTHORITY_ASSERTIONS:
        return "runtime:"+label
    if isinstance(exc,OSError):
        return "local-io"
    if type(exc) is ValueError:
        return "invalid-runtime-observation"
    return "unexpected-disposable-failure"


def require(ok, label):
    if not ok:
        raise Failure(label)


def result_ok(result, op):
    if result != "ok":
        code=result if type(result) is str and result in _RESULTS else "unexpected-json"
        raise Failure(op+":"+code)


class Fence:
    def __init__(self, harness, marker, binding):
        require(re.fullmatch(r"nasp-[a-f0-9]{64}", marker) and
                re.fullmatch("[a-f0-9]{64}", binding), "fixture plan")
        self.harness, self.marker, self.binding = harness, marker, binding
        self.pin, self.epoch = None, None
        self.generation = 0
        self.withdrawn = False

    def check(self, *, gate, active, renew=False):
        obs = self.harness.observe()
        require(type(obs) is Observation and re.fullmatch("[a-f0-9]{64}", obs.runtime_pin) and
                obs.generation_marker == self.marker and obs.gate_open is gate and
                type(obs.lease_generation) is int and obs.lease_generation >= self.generation,
                "runtime lineage")
        if self.pin is None:
            self.pin = obs.runtime_pin
        require(obs.runtime_pin == self.pin, "runtime changed")
        if active:
            require(not self.withdrawn and obs.binding_sha256 == self.binding and
                    type(obs.grant_epoch) is int and 0 < obs.grant_epoch <= obs.lease_generation and
                    self.epoch in (None, obs.grant_epoch) and
                    time.time() < obs.expires_at <= time.time() + 60,
                    "live fixture grant")
            self.epoch = obs.grant_epoch
        else:
            require(obs.grant_epoch is None and obs.binding_sha256 is None, "unexpected fixture grant")
            if self.epoch is not None and not self.withdrawn:
                require(obs.lease_generation > self.generation, "withdrawal not fresh")
                self.withdrawn = True
        self.generation = obs.lease_generation
        if active and renew and obs.expires_at - time.time() < 45:
            self.harness.renew_fixture()
            old = obs.lease_generation
            obs = self.check(gate=True, active=True)
            require(obs.lease_generation > old and obs.expires_at-time.time() >= 45,
                    "fixture renewal not fresh")
        return obs


def regrant_fence(harness,marker,binding,withdrawn):
    # A fresh fence is permissible only after explicit production regrant;
    # an existing withdrawn fence must never accept a new positive lease.
    fresh=Fence(harness,marker,binding)
    obs=fresh.check(gate=True,active=True)
    require(obs.runtime_pin==withdrawn.runtime_pin and obs.grant_epoch>withdrawn.lease_generation
            and obs.lease_generation>withdrawn.lease_generation,"production regrant epoch")
    return fresh


BUTTON = """
const e=[...document.querySelectorAll('section[aria-label="自动登录"] button')]
            .find(n=>n.textContent.trim()===arguments[0]&&!n.disabled&&n.getClientRects().length);
return location.origin===arguments[1]&&Boolean(e);
"""
BUTTON_CLICK = """
if (location.origin!==arguments[1]) return false;
const e=[...document.querySelectorAll('section[aria-label="自动登录"] button')]
            .find(n=>n.textContent.trim()===arguments[0]&&!n.disabled&&n.getClientRects().length);
if (!e) return false;
e.click(); return true;
"""
FORM_READY = """
if (location.origin!==arguments[0]||location.pathname!==arguments[1]) return false;
return [...document.querySelectorAll('section[aria-label="自动登录"] input')]
    .filter(e=>!e.disabled&&e.getClientRects().length).length===2;
"""
BIND_DONE = """
if(location.origin!==arguments[0]) return false;
const s=document.querySelector('section[aria-label="自动登录"]');
const e=s?.querySelector('[role=alert]');
if(e) {
    const categories={
        '需要先重新登录面板以确认当前身份。':'rejected-reauthentication',
        '服务或账号已变更，请刷新后重试。':'rejected-binding-changed',
        '此应用账号已存在绑定，不能用于独立账号自动登录。':'rejected-binding-conflict',
        '应用未接受这组登录凭据，请检查用户名和密码。':'rejected-native-login',
        '登录尝试过多，请稍后再试。':'rejected-rate-limited',
        '自动登录暂不可用，请检查服务绑定和代理配置。':'rejected-unavailable',
    };
    const key=e.textContent.trim();
    return Object.hasOwn(categories,key)?categories[key]:'rejected-other';
}
return [...(s?.querySelectorAll('[role=status]')??[])].some(e=>e.textContent==='已绑定应用账号。')
    ? 'confirmed' : false;
"""
BIND_HTTP = """
if(location.origin!==arguments[0])return 'not-origin';
const entry=performance.getEntriesByName(location.origin+'/api/browser-bridge/bind').at(-1);
const status=entry?.responseStatus;
return [200,401,403,404,409,421,429,500,502,503,504].includes(status)?'http-'+status:'http-other';
"""
ORIGIN_PATH = "return location.origin===arguments[0] && location.pathname===arguments[1];"
ROOT_DOCUMENT = """
const [origin]=arguments;
if(location.origin!==origin||location.pathname!=='/')return 'not-origin';
const n=performance.getEntriesByType('navigation').at(-1);
if(!n||typeof n.responseStatus!=='number'||!n.responseStatus)return 'root-status-unavailable';
if(n.responseStatus!==200)return [401,403,404,409,421,429,500,502,503,504].includes(n.responseStatus)
    ?'http-'+n.responseStatus:'http-other';
return document.contentType==='text/html'&&Boolean(document.documentElement&&document.body)
    ?'ok':'unexpected-root-document';
"""
ROOT_PROBE = r"""
const [origin,marker,done]=arguments;
if(location.origin!==origin){done('not-origin');return;}
(async()=>{
    const r=await fetch('/?nas_probe='+marker,{credentials:'same-origin',cache:'no-store',redirect:'error'});
    if(r.status!==200)return [401,403,404,409,421,429,500,502,503,504].includes(r.status)?'http-'+r.status:'http-other';
    if(!/^text\/html(?:;|$)/i.test(r.headers.get('content-type')??''))return 'unexpected-root-document';
    if(r.headers.has('x-nasp-upstream-cookie'))return 'internal-header-exposed';
    // The small root HTML document is checked without returning its text.
    // Drain it so the independent observer can complete its actual relay.
    const rbody=r.body;
    if(!rbody)return 'unexpected-root-document';
    const reader=rbody.getReader();
    let n=0;
    try {
        while(true){
            const {done,value}=await reader.read();if(done)break;
            n+=value.length;
            if(n>524288){await reader.cancel();return 'unexpected-root-document';}
        }
    } finally {reader.releaseLock();}
    return n>0?'ok':'unexpected-root-document';
})().then(done,()=>done('network-or-redirect'));
"""
REGISTRY = """
const [origin,sid,revision,allowed,done]=arguments;
if(location.origin!==origin){done('not-origin');return;}
const status=r=>[200,401,403,404,409,421,429,500,502,503,504].includes(r.status)?'http-'+r.status:'http-other';
(async()=>{
    const r=await fetch('/api/services/'+sid,{credentials:'same-origin',cache:'no-store',redirect:'error'});
    if (!allowed && [403,404].includes(r.status)) return 'ok';
    if (r.status!==200) return status(r);
    const j=await r.json().catch(()=>null);
    if(!j||typeof j!=='object')return 'unexpected-json';
    const s=j.service;
    if (!s||s.id!==sid||s.config_revision!==revision) return 'service-mismatch';
    if(allowed)return s.browser_bridge===true&&s.url==='/bridge-launch/'+sid?'ok':'launch-unavailable';
    return !s.browser_bridge?'ok':'unexpected-launch';
})().then(done,()=>done('network-or-redirect'));
"""
ME_PROBE = """
const [origin,marker,account,id,expect,done]=arguments;
if(location.origin!==origin){done('not-origin');return;}
const status=r=>[200,401,403,404,409,421,429,500,502,503,504].includes(r.status)?'http-'+r.status:'http-other';
(async()=>{
    const r=await fetch('/api/me?nas_probe='+marker, {credentials:'same-origin',
        redirect:'error',cache:'no-store'});
    if(r.status!==expect)return status(r);
    if(r.headers.has('x-nasp-upstream-cookie'))return 'internal-header-exposed';
    if(expect!==200)return 'ok';
    const j=await r.json().catch(()=>null);
    if(!j||typeof j!=='object')return 'unexpected-json';
    return j.user?.name===account && j.user?.id===id?'ok':'wrong-native-identity';
})().then(done,()=>done('network-or-redirect'));
"""
LOGOUT = """
const [origin,done]=arguments;
if(location.origin!==origin){done('not-origin');return;}
const status=r=>[200,401,403,404,409,421,429,500,502,503,504].includes(r.status)?'http-'+r.status:'http-other';
(async()=>{
    const r=await fetch('/api/logout',{method:'POST',credentials:'same-origin',redirect:'error',cache:'no-store'});
    if(r.status!==200)return status(r);
    const j=await r.json().catch(()=>null);
    if(!j||typeof j!=='object')return 'unexpected-json';
    return j.ok===true&&j.upstream_logout_confirmed===true?'ok':'result-unconfirmed';
})().then(done,()=>done('network-or-redirect'));
"""
OUTSIDE = """
return location.origin===arguments[0] && location.pathname===arguments[1] &&
    [...document.querySelectorAll('[role=alert]')].some(e=>e.getClientRects().length);
"""


def click(driver, label):
    chrome.wait_for(driver, BUTTON, [label, PANEL], "binding button", 12)
    require(driver.script(BUTTON_CLICK, [label, PANEL]) is True, "binding button action")


def expect_registry(driver, sid, revision, allowed):
    result_ok(driver.script(REGISTRY, [PANEL, sid, revision, allowed], asynchronous=True),"registry")


def bind(driver, sid, who, account):
    launch = "/bridge-launch/" + sid
    driver.go(PANEL + launch)
    chrome.wait_for(driver, FORM_READY, [PANEL, launch], "native binding form", 15)
    driver.send('section[aria-label="自动登录"] input:not([type=password])', SUBJECTS[who][0])
    driver.send('section[aria-label="自动登录"] input[type=password]', account.native_password)
    click(driver, "验证并绑定")
    try:
        result=chrome.wait_for(driver, BIND_DONE, [PANEL], "native binding", 35)
        result_ok("ok" if result=="confirmed" else result,"bind")
    except Exception:
        # Browser's read-only resource timing entry, not its response body.
        # If unavailable, do not conceal the original failure.
        try:
            status=driver.script(BIND_HTTP,[PANEL])
            if type(status) is str and status in _RESULTS:
                print("Disposable native bind HTTP classification: "+status,flush=True)
        except Exception:
            pass
        raise


def native_begin(harness, marker, *, quiet=True):
    require((harness.hits is None)!=(harness.native_counter is None),"native observation option")
    if harness.native_counter is None:
        require(harness.hits(marker)==(),"fresh upstream witness marker")
        return None
    current=harness.native_counter()
    require(type(current) is int and current>=0,"native backend counter")
    if not quiet:
        return current
    # Root document loads can provoke asynchronous app assets. No negative
    # probe is allowed to run until the actual selected backend is quiescent.
    # A failure to obtain a stable observation fails acceptance, never pass.
    consecutive=0
    end=time.monotonic()+4
    while time.monotonic()<end:
        time.sleep(0.2)
        value=harness.native_counter()
        require(type(value) is int and value>=current,"native backend counter")
        consecutive=consecutive+1 if value==current else 0
        current=value
        if consecutive>=3:return current
    raise Failure("native quiet window")


def native_end(harness, marker, before, *, expect_hit):
    if harness.native_counter is None:
        require(harness.hits(marker)==((200,) if expect_hit else ()),"independent native upstream witness")
        return
    after=harness.native_counter()
    require(type(after) is int and type(before) is int and after>=before and
            (after>before if expect_hit else after==before),"native backend counter")


def check_root(driver,harness):
    # An expected URL alone is not proof of a successful application launch.
    result_ok(driver.script(ROOT_DOCUMENT,[APP]),"root-document")
    marker=secrets.token_hex(16)
    if harness.native_counter is None:
        require(harness.hits(marker)==(),"fresh root witness")
    else:
        before=native_begin(harness,marker,quiet=False)
    result_ok(driver.script(ROOT_PROBE,[APP,marker],asynchronous=True),"root-probe")
    if harness.native_counter is None:
        require(harness.hits(marker)==(200,),"native root witness")
    else:
        native_end(harness,marker,before,expect_hit=True)
    if harness.native_counter is not None:
        # Leave the account on a same-origin native JSON document after real
        # HTML launch. The original browser cookies remain untouched, while
        # the SPA's background requests stop before another user's negative
        # traffic measurement. Relay counters never claim marker identity.
        driver.go(APP+"/api/me")
        chrome.wait_for(driver, ORIGIN_PATH,[APP,"/api/me"],"native launch",15)


def open_bound(driver,harness):
    click(driver, "自动登录打开")
    chrome.wait_for(driver, ORIGIN_PATH, [APP, "/"], "native launch", 35)
    check_root(driver,harness)


def probe(driver, harness, who, account, *, denied=False, closed=False):
    # A unique query is generated only after bootstrap. Natural same-origin
    # fetch carries browser cookies and Sec-Fetch-Site, never manually set.
    marker = secrets.token_hex(16)
    before=native_begin(harness,marker)
    expected = 503 if closed else 403 if denied else 200
    result_ok(driver.script(ME_PROBE, [APP, marker, SUBJECTS[who][0], account.native_id, expected],
                          asynchronous=True),"native-me")
    # The upstream has completed the successful response before the browser
    # fetch resolves. The fixture witness records each forwarded request before
    # writing to its browser-facing client (including failed responses).
    native_end(harness,marker,before,expect_hit=(expected==200))


def run(root: Path, proxy: str, ca: Path, sid: str, revision: int, marker: str,
        binding_sha256: str, accounts: dict[str, Account], harness: Harness, *, process_as=None, production=False):
    """Execute against the fixture owner's already selected, exact target.

    Initial target gate must be closed with no active grant. Starts three
    independent real Chromium profiles; the host-open/renew callbacks can
    release temporary fixture leases only after independent runtime readback.
    On any exception close_fixture MUST be fail-closed and cleanup must run.
    """
    progress(Stage.INPUTS)
    if production:
        require(harness.expire_fixture is not None,"production expiry handler required")
    require(re.fullmatch(r"[a-f0-9]{32}", sid) and type(revision) is int and revision > 0 and
            set(accounts) == set(SUBJECTS), "fixture service identity")
    for who, account in accounts.items():
        require(type(account) is Account and 16 <= len(account.password) <= 256 and
                10 <= len(account.totp) <= 80, "fixture IdP credentials")
        require((type(account.native_id) is int and account.native_id > 0 and
                 16 <= len(account.native_password) <= 256) if who != "outside" else
                (account.native_id is None and account.native_password == ""), "fixture native accounts")
    require(accounts["a"].native_id != accounts["b"].native_id and
            len({a.password for a in accounts.values()}) == 3 and
            len({a.totp for a in accounts.values()}) == 3 and
            accounts["a"].native_password != accounts["b"].native_password, "separate test identities")
    fence = Fence(harness, marker, binding_sha256)
    progress(Stage.INPUTS,True)
    try:
        progress(Stage.CLOSED)
        fence.check(gate=False, active=False)
        progress(Stage.CLOSED,True)
        with ExitStack() as browsers:
            drivers = {}
            for who in SUBJECTS:
                # Before any release, attest real MFA/OIDC and exact group in
                # the independent browser. No IdP cookie/session injection.
                stage={"a":Stage.MFA_A,"b":Stage.MFA_B,"outside":Stage.MFA_OUTSIDE}[who]
                progress(stage)
                profile = root / ("business-" + who)
                profile.mkdir(mode=0o700)
                driver = browsers.enter_context(chrome.browser(profile, proxy, ca, business=True, process_as=process_as))
                account = accounts[who]
                chrome.verify_login(driver, account.password, account.totp, "member",
                                    fixture_identity=SUBJECTS[who])
                drivers[who] = driver
                progress(stage,True)
            progress(Stage.CLOSED_AGAIN)
            fence.check(gate=False, active=False)
            progress(Stage.CLOSED_AGAIN,True)
            progress(Stage.RELEASE)
            harness.open_fixture()
            progress(Stage.RELEASE,True)
            for who in ("a", "b"):
                registry,bind_step,launch,me=(
                    (Stage.REGISTRY_A,Stage.BIND_A,Stage.OPEN_A,Stage.ME_A) if who=="a" else
                    (Stage.REGISTRY_B,Stage.BIND_B,Stage.OPEN_B,Stage.ME_B))
                progress(registry)
                fence.check(gate=True, active=True, renew=True)
                expect_registry(drivers[who], sid, revision, True)
                progress(registry,True)
                progress(bind_step)
                bind(drivers[who], sid, who, accounts[who])
                progress(bind_step,True)
                progress(launch)
                fence.check(gate=True, active=True, renew=True)
                open_bound(drivers[who],harness)
                progress(launch,True)
                progress(me)
                fence.check(gate=True, active=True, renew=True)
                probe(drivers[who], harness, who, accounts[who])
                progress(me,True)
                if production and who=="a":
                    # Prove actual renewal while A's issued browser capability
                    # remains usable. No new native credentials or rebind.
                    progress(Stage.PRODUCTION_RENEW)
                    before=fence.check(gate=True,active=True)
                    harness.renew_fixture()
                    after=fence.check(gate=True,active=True)
                    require(after.grant_epoch==before.grant_epoch and after.lease_generation>before.lease_generation,
                            "production renewal epoch")
                    probe(drivers["a"],harness,"a",accounts["a"])
                    progress(Stage.PRODUCTION_RENEW,True)
            # Check A after B's distinct native login, both profiles still live.
            progress(Stage.A_AFTER_B)
            probe(drivers["a"], harness, "a", accounts["a"])
            progress(Stage.A_AFTER_B,True)
            print("PASS disposable Chromium: three MFA/OIDC subjects, separate native A/B identities.", flush=True)

            progress(Stage.OUTSIDE)
            outside = drivers["outside"]
            fence.check(gate=True, active=True, renew=True)
            expect_registry(outside, sid, revision, False)
            root_marker = secrets.token_hex(16)
            before=native_begin(harness,root_marker)
            outside.go(APP + "/?nas_probe="+root_marker)
            chrome.wait_for(outside, OUTSIDE, [PANEL, "/bridge-launch/"+sid], "outside launch refusal", 20)
            native_end(harness,root_marker,before,expect_hit=False)
            # Land on a denied same-origin document (no identity injection) so
            # next fetch is genuinely same-origin, not merely rejected CORS.
            outside.go(APP + "/api/me")
            chrome.wait_for(outside, ORIGIN_PATH, [APP, "/api/me"], "outside origin")
            probe(outside, harness, "outside", accounts["outside"], denied=True)
            progress(Stage.OUTSIDE,True)
            print(("PASS disposable Chromium: excluded group denied on launch and /api/me, no application server counter advance."
                   if harness.native_counter is not None else
                   "PASS disposable Chromium: excluded group denied on launch and /api/me, no upstream hit."), flush=True)

            progress(Stage.LOGOUT)
            fence.check(gate=True, active=True, renew=True)
            alice, bob = drivers["a"], drivers["b"]
            result_ok(alice.script(LOGOUT, [APP], asynchronous=True),"native-logout")
            probe(alice, harness, "a", accounts["a"], denied=True)
            probe(bob, harness, "b", accounts["b"])
            progress(Stage.LOGOUT,True)
            progress(Stage.REOPEN)
            # Existing valid OIDC subject and own binding must auto-enter
            # again, without supplying any native password or a second login.
            alice.go(PANEL+"/bridge-launch/"+sid)
            chrome.wait_for(alice, ORIGIN_PATH, [APP, "/"], "bound account auto-entry", 35)
            check_root(alice,harness)
            fence.check(gate=True, active=True, renew=True)
            probe(alice, harness, "a", accounts["a"])
            progress(Stage.REOPEN,True)
            print("PASS disposable Chromium: native A logout, B retained, bound A auto-entry.", flush=True)

            progress(Stage.WITHDRAW)
            harness.withdraw_fixture()
            if production:
                # The production command revokes AND closes the actual gate;
                # do not force it open to reproduce a test-only assertion.
                withdrawn=fence.check(gate=False,active=False)
                probe(alice,harness,"a",accounts["a"],closed=True)
                probe(bob,harness,"b",accounts["b"],closed=True)
                progress(Stage.WITHDRAW,True)

                progress(Stage.PRODUCTION_REGRANT)
                harness.open_fixture()
                next_fence=regrant_fence(harness,marker,binding_sha256,withdrawn)
                progress(Stage.PRODUCTION_REGRANT,True)
                progress(Stage.PRODUCTION_OLD)
                # Both original browser profiles are left untouched. No
                # manually injected cookie/ticket or second bind can mask denial.
                probe(alice,harness,"a",accounts["a"],denied=True)
                probe(bob,harness,"b",accounts["b"],denied=True)
                progress(Stage.PRODUCTION_OLD,True)

                # Establish one fresh valid session under the new grant, then
                # let its actual lease expire without calling renew or changing
                # any host clock/file. While the worker remains open, the
                # Panel's real lease reader must deny the formerly valid session.
                progress(Stage.PRODUCTION_EXPIRY)
                bob.go(PANEL+"/bridge-launch/"+sid)
                chrome.wait_for(bob,ORIGIN_PATH,[APP,"/"],"bound account auto-entry",35)
                check_root(bob,harness)
                next_fence.check(gate=True,active=True,renew=True)
                probe(bob,harness,"b",accounts["b"])
                expiry=next_fence.check(gate=True,active=True,renew=True)
                delay=expiry.expires_at-time.time()+0.5
                require(0<delay<=61,"production real lease expiry")
                time.sleep(delay)
                actual=harness.observe()
                require(actual.runtime_pin==expiry.runtime_pin and actual.gate_open
                        and actual.lease_generation==expiry.lease_generation and actual.grant_epoch==expiry.grant_epoch
                        and actual.expires_at==expiry.expires_at and time.time()>=actual.expires_at,
                        "production real lease expiry")
                probe(bob,harness,"b",accounts["b"],denied=True)
                harness.expire_fixture()
                next_fence.check(gate=False,active=False)
                progress(Stage.PRODUCTION_EXPIRY,True)
                fence=next_fence
            else:
                # Historical fixture-only check: revoke while its explicitly
                # temporary test gate is still open, then close separately.
                fence.check(gate=True, active=False)
                probe(alice, harness, "a", accounts["a"], denied=True)
                probe(bob, harness, "b", accounts["b"], denied=True)
                progress(Stage.WITHDRAW,True)
            progress(Stage.CLOSED_END)
            harness.close_fixture()
            fence.check(gate=False, active=False)
            progress(Stage.CLOSED_END,True)
            print("PASS disposable Chromium: withdrawn lease denied both old capabilities; gate closed.", flush=True)
    except Exception as exc:
        print("Disposable browser check failed: "+public_failure(exc),flush=True)
        raise
    finally:
        harness.close_fixture()  # idempotent even after failure; never re-open
    # Log deliberately lacks any machine-consumable activation proof or secret.
    print("Disposable business acceptance complete; NOT activation of a real user deployment.", flush=True)
