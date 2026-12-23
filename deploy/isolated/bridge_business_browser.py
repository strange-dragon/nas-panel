"""Opt-in managed-edge business verification for the disposable Linux CI stack.

Called by the fixture owner, NOT from production enrollment/lease publication.
No synthetic identity headers, direct broker auth, injected cookies or fake IdP.
A test result is not a lease authorization or production activation receipt.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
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
    hits: Callable[[str], tuple[int, ...]]


class Failure(Exception):
    """Contains only fixed test-stage labels."""


def require(ok, label):
    if not ok:
        raise Failure(label)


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
if(s?.querySelector('[role=alert]')) return 'rejected';
return [...(s?.querySelectorAll('[role=status]')??[])].some(e=>e.textContent==='已绑定应用账号。')
    ? 'confirmed' : false;
"""
ORIGIN_PATH = "return location.origin===arguments[0] && location.pathname===arguments[1];"
REGISTRY = """
const [origin,sid,revision,allowed,done]=arguments;
if(location.origin!==origin){done(false);return;}
(async()=>{
    const r=await fetch('/api/services/'+sid,{credentials:'same-origin',cache:'no-store',redirect:'error'});
    if (!allowed && [403,404].includes(r.status)) return true;
    if (r.status!==200) return false;
    const s=(await r.json()).service;
    if (!s||s.id!==sid||s.config_revision!==revision) return false;
    return allowed ? s.browser_bridge===true&&s.url==='/bridge-launch/'+sid :
        !s.browser_bridge;
})().then(done,()=>done(false));
"""
ME_PROBE = """
const [origin,marker,account,id,expect,done]=arguments;
if(location.origin!==origin){done(false);return;}
(async()=>{
    const r=await fetch('/api/me?nas_probe='+marker, {credentials:'same-origin',
        redirect:'error',cache:'no-store'});
    if(r.status!==expect || r.headers.has('x-nasp-upstream-cookie'))return false;
    if(expect!==200)return true;
    const j=await r.json();
    return j.user?.name===account && j.user?.id===id;
})().then(done,()=>done(false));
"""
LOGOUT = """
const [origin,done]=arguments;
if(location.origin!==origin){done(false);return;}
(async()=>{
    const r=await fetch('/api/logout',{method:'POST',credentials:'same-origin',redirect:'error',cache:'no-store'});
    if(r.status!==200)return false;
    const j=await r.json();
    return j.ok===true&&j.upstream_logout_confirmed===true;
})().then(done,()=>done(false));
"""
OUTSIDE = """
return location.origin===arguments[0] && location.pathname===arguments[1] &&
    [...document.querySelectorAll('[role=alert]')].some(e=>e.getClientRects().length);
"""


def click(driver, label):
    chrome.wait_for(driver, BUTTON, [label, PANEL], "binding button", 12)
    require(driver.script(BUTTON_CLICK, [label, PANEL]) is True, "binding button action")


def expect_registry(driver, sid, revision, allowed):
    require(driver.script(REGISTRY, [PANEL, sid, revision, allowed], asynchronous=True) is True,
            "Panel service visibility and launch status")


def bind(driver, sid, who, account):
    launch = "/bridge-launch/" + sid
    driver.go(PANEL + launch)
    chrome.wait_for(driver, FORM_READY, [PANEL, launch], "native binding form", 15)
    driver.send('section[aria-label="自动登录"] input:not([type=password])', SUBJECTS[who][0])
    driver.send('section[aria-label="自动登录"] input[type=password]', account.native_password)
    click(driver, "验证并绑定")
    require(chrome.wait_for(driver, BIND_DONE, [PANEL], "native binding", 35) == "confirmed",
            "native verification logout")


def open_bound(driver):
    click(driver, "自动登录打开")
    chrome.wait_for(driver, ORIGIN_PATH, [APP, "/"], "native launch", 35)


def probe(driver, harness, who, account, *, denied=False):
    # A unique query is generated only after bootstrap. Natural same-origin
    # fetch carries browser cookies and Sec-Fetch-Site, never manually set.
    marker = secrets.token_hex(16)
    require(harness.hits(marker) == (), "fresh upstream witness marker")
    expected = 403 if denied else 200
    require(driver.script(ME_PROBE, [APP, marker, SUBJECTS[who][0], account.native_id, expected],
                          asynchronous=True) is True, "native identity or denial")
    # The upstream has completed the successful response before the browser
    # fetch resolves. The fixture witness records each forwarded request before
    # writing to its browser-facing client (including failed responses).
    require(harness.hits(marker) == (() if denied else (200,)),
            "independent native upstream witness")


def run(root: Path, proxy: str, ca: Path, sid: str, revision: int, marker: str,
        binding_sha256: str, accounts: dict[str, Account], harness: Harness, *, process_as=None):
    """Execute against the fixture owner's already selected, exact target.

    Initial target gate must be closed with no active grant. Starts three
    independent real Chromium profiles; the host-open/renew callbacks can
    release temporary fixture leases only after independent runtime readback.
    On any exception close_fixture MUST be fail-closed and cleanup must run.
    """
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
    try:
        fence.check(gate=False, active=False)
        with ExitStack() as browsers:
            drivers = {}
            for who in SUBJECTS:
                # Before any release, attest real MFA/OIDC and exact group in
                # the independent browser. No IdP cookie/session injection.
                profile = root / ("business-" + who)
                profile.mkdir(mode=0o700)
                driver = browsers.enter_context(chrome.browser(profile, proxy, ca, business=True, process_as=process_as))
                account = accounts[who]
                chrome.verify_login(driver, account.password, account.totp, "member",
                                    fixture_identity=SUBJECTS[who])
                drivers[who] = driver
            fence.check(gate=False, active=False)
            harness.open_fixture()
            for who in ("a", "b"):
                fence.check(gate=True, active=True, renew=True)
                expect_registry(drivers[who], sid, revision, True)
                bind(drivers[who], sid, who, accounts[who])
                fence.check(gate=True, active=True, renew=True)
                open_bound(drivers[who])
                fence.check(gate=True, active=True, renew=True)
                probe(drivers[who], harness, who, accounts[who])
            # Check A after B's distinct native login, both profiles still live.
            probe(drivers["a"], harness, "a", accounts["a"])
            print("PASS disposable Chromium: three MFA/OIDC subjects, separate native A/B identities.", flush=True)

            outside = drivers["outside"]
            fence.check(gate=True, active=True, renew=True)
            expect_registry(outside, sid, revision, False)
            root_marker = secrets.token_hex(16)
            require(harness.hits(root_marker)==(), "fresh root witness")
            outside.go(APP + "/?nas_probe="+root_marker)
            chrome.wait_for(outside, OUTSIDE, [PANEL, "/bridge-launch/"+sid], "outside launch refusal", 20)
            require(harness.hits(root_marker)==(), "outside root reached upstream")
            # Land on a denied same-origin document (no identity injection) so
            # next fetch is genuinely same-origin, not merely rejected CORS.
            outside.go(APP + "/api/me")
            chrome.wait_for(outside, ORIGIN_PATH, [APP, "/api/me"], "outside origin")
            probe(outside, harness, "outside", accounts["outside"], denied=True)
            print("PASS disposable Chromium: excluded group denied on launch and /api/me, no upstream hit.", flush=True)

            fence.check(gate=True, active=True, renew=True)
            alice, bob = drivers["a"], drivers["b"]
            require(alice.script(LOGOUT, [APP], asynchronous=True) is True,
                    "native logout was not confirmed")
            probe(alice, harness, "a", accounts["a"], denied=True)
            probe(bob, harness, "b", accounts["b"])
            # Existing valid OIDC subject and own binding must auto-enter
            # again, without supplying any native password or a second login.
            alice.go(PANEL+"/bridge-launch/"+sid)
            chrome.wait_for(alice, ORIGIN_PATH, [APP, "/"], "bound account auto-entry", 35)
            fence.check(gate=True, active=True, renew=True)
            probe(alice, harness, "a", accounts["a"])
            print("PASS disposable Chromium: native A logout, B retained, bound A auto-entry.", flush=True)

            # Deliberately withdraw ONLY the temporary read-side grant first:
            # the old browser capabilities must fail in a still-open test gate.
            harness.withdraw_fixture()
            fence.check(gate=True, active=False)
            probe(alice, harness, "a", accounts["a"], denied=True)
            probe(bob, harness, "b", accounts["b"], denied=True)
            # Then close the real managed runtime, not a second config.
            harness.close_fixture()
            fence.check(gate=False, active=False)
            print("PASS disposable Chromium: withdrawn lease denied both old capabilities; gate closed.", flush=True)
    finally:
        harness.close_fixture()  # idempotent even after failure; never re-open
    # Log deliberately lacks any machine-consumable activation proof or secret.
    print("Disposable business acceptance complete; NOT production activation.", flush=True)
