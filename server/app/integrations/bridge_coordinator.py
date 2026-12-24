"""Internal session broker orchestration with stable identity and live ACL.

No public router. Only a future authenticated private gateway can provide a
VerifiedPrincipal after validating issuer, subject, signature and session.
ForwardAuth's Remote-User alone must never construct this principal.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import asyncio
import hashlib
from urllib.parse import urlsplit

from .. import auth, config
from ..rate_limit import SlidingWindowLimiter
from . import browser_binding, browser_session, store
from .bridge_lease import ActiveLease
from .bridge_state import BridgeScope, BridgeState
from .browser_session import BrowserSession, BrowserSessionError


@dataclass(frozen=True, slots=True)
class VerifiedPrincipal:
    """Server-only result of an independently verified current OIDC identity."""
    issuer: str = field(repr=False)
    subject: str = field(repr=False)
    preferred_username: str = field(repr=False)

    def uid(self) -> str:
        if (not isinstance(self.issuer, str) or self.issuer != config.OIDC_ISSUER_URL
                or not isinstance(self.subject, str) or not self.subject or len(self.subject) > 1024
                or not isinstance(self.preferred_username, str) or not self.preferred_username
                or len(self.preferred_username) > 160
                or any(ord(c) < 33 or ord(c) == 127 for c in self.preferred_username)):
            raise BrowserSessionError("bridge_denied")
        return hashlib.sha256((self.issuer + "\x00" + self.subject).encode()).hexdigest()


def _public_origin(service: dict) -> str:
    try:
        url = urlsplit(service.get("public_url") or "")
        if (url.scheme != "https" or not url.hostname or url.path not in ("", "/")
                or url.username is not None or url.password is not None or url.query or url.fragment
                or url.port == 0):
            raise BrowserSessionError("bridge_denied")
        host=f"[{url.hostname}]" if ":" in url.hostname else url.hostname
        return "https://"+host+(f":{url.port}" if url.port not in (None,443) else "")
    except ValueError:
        raise BrowserSessionError("bridge_denied") from None


class BridgeCoordinator:
    def __init__(self, state: BridgeState | None = None, *, qbit_versions: dict[str,str] | None = None,
                 lease: ActiveLease | None = None):
        self.lease = lease
        self.qbit_versions=dict(qbit_versions or {})
        self.state = state if state is not None else BridgeState()
        self._login_limits = SlidingWindowLimiter(max_keys=1024,window_seconds=60)

    def admit_login(self,user_id: str,service_id: str) -> None:
        # Covers both explicit password verification and subsequent app launches.
        # Prevent a single account or shared service from getting flooded/locked.
        if (not self._login_limits.allow(("user-service",user_id,service_id),6).allowed
                or not self._login_limits.allow(("service",service_id),20).allowed):
            raise BrowserSessionError("rate_limited")

    def _current(self,digest: str, principal: VerifiedPrincipal, service_id: str) -> tuple[dict, dict]:
        # The identity is bound to the OIDC subject, not a mutable display name.
        uid = principal.uid()
        user = auth.session_user_by_digest(digest)
        if user is None or user.get("id") != uid or user.get("username") != principal.preferred_username:
            raise BrowserSessionError("bridge_denied")
        service = store.get_service(service_id)
        if service is None or not store.can_access(service, user):
            raise BrowserSessionError("bridge_denied")
        if self.lease is not None:
            service = {**service, "_bridge_grant": self.lease.require(service,user)}
        if service["adapter_id"]=="qbittorrent" and (user.get("role")!="admin" or not browser_session.qbit_stable_version(self._qbit_version(service))):
            raise BrowserSessionError("bridge_denied")
        return user, service

    def _qbit_version(self, service):
        return service["_bridge_grant"].version if self.lease is not None else self.qbit_versions.get(service["id"])

    def check_grant(self, service, expected,user):
        if self.lease is not None and self.lease.require(service,user) != expected:
            raise BrowserSessionError("bridge_denied")

    async def native_login(self,service:dict,username:str,password:str,user:dict|None=None) -> BrowserSession:
        self.check_grant(service, service.get("_bridge_grant"),user)
        if service["adapter_id"]=="qbittorrent":
            version=self._qbit_version(service)
            if not browser_session.qbit_stable_version(version):
                raise BrowserSessionError("bridge_denied")
            if browser_session.qbit_native_basic_supported(version):
                return await browser_session.establish_qbit_native_basic(service["base_url"],username,password,verified_version=version)
            return await browser_session.establish_browser_session("qbittorrent",service["base_url"],username,password,expected_qbit_version=version)
        return await browser_session.establish_browser_session(service["adapter_id"],service["base_url"],username,password)

    def issue(self, session_token: str, principal: VerifiedPrincipal, service_id: str,
              *, expected_service_revision: int|None=None) -> tuple[str, str]:
        """Panel-origin authenticated/CSRF-checked route calls this in the future."""
        if not isinstance(session_token, str) or not session_token or len(session_token) > 256:
            raise BrowserSessionError("bridge_denied")
        digest = auth._hash(session_token)
        user, service = self._current(digest, principal, service_id)
        if expected_service_revision is not None and service["sso_revision"]!=expected_service_revision:
            raise BrowserSessionError("binding_changed")
        binding = browser_binding.read_binding(service_id, user, expected_service_revision=service["sso_revision"])
        if binding is None:
            raise BrowserSessionError("binding_required")
        scope = BridgeScope(user["id"], principal.preferred_username, digest,
                            service_id, service["sso_revision"], binding.revision, _public_origin(service),
                            service["adapter_id"], binding.account_id, binding.shared_instance,
                            upstream_origin=service["base_url"],grant=service.get("_bridge_grant"))
        self.check_grant(service, scope.grant,user)
        return self.state.issue(scope), scope.public_origin

    def _recheck(self, previous: BridgeScope, principal: VerifiedPrincipal,
                 public_origin: str) -> tuple[dict, dict]:
        user, service = self._current(previous.panel_session_digest, principal, previous.service_id)
        # The verified route origin is supplied by the trusted gateway, never
        # an arbitrary Origin, Host, X-Forwarded-* or URL provided by the browser.
        if (public_origin != previous.public_origin or _public_origin(service) != previous.public_origin
                or service["sso_revision"] != previous.service_revision
                or service["adapter_id"] != previous.adapter_id or service["base_url"] != previous.upstream_origin
                or user["id"] != previous.user_id
                or principal.preferred_username != previous.provider_username):
            raise BrowserSessionError("bridge_denied")
        rev = browser_binding.binding_revision(previous.service_id,user,
                                              expected_service_revision=service["sso_revision"])
        self.check_grant(service, previous.grant,user)
        if rev != previous.credential_revision:
            raise BrowserSessionError("bridge_denied")
        return user, service

    async def retire_native(self, origin: str, upstream: BrowserSession, *, login: bool=False) -> bool:
        # qBit issues independent SID sessions for the *shared* management
        # identity. Retiring one must not revoke a cookie still serving another
        # active bridge, nor allow an anomalously reused SID into a new one.
        if not self.state.reserve_qbit_retirement(origin,upstream):
            return False
        try:
            clean=browser_session.retire_login_session if login else browser_session.revoke_browser_session
            return await clean(origin,upstream)
        finally:
            self.state.release_qbit_retirement(origin,upstream)

    async def redeem(self, ticket: str, principal: VerifiedPrincipal, public_origin: str) -> str:
        scope = self.state.scope_for(ticket, launch=True)
        user, service = self._recheck(scope, principal, public_origin)
        binding = browser_binding.read_binding(scope.service_id, user, expected_service_revision=service["sso_revision"])
        if (binding is None or binding.revision != scope.credential_revision
                or binding.account_id != scope.upstream_account_id
                or binding.shared_instance != scope.shared_instance_confirmed):
            raise BrowserSessionError("bridge_denied")
        self.admit_login(scope.user_id,scope.service_id)
        attempt = self.state.consume(ticket, scope, provider_username=principal.preferred_username)
        # Fixed, current registered upstream target; transport validates/pins it.
        upstream = await self.native_login(service,binding.username,binding.password,user)
        # Changes during awaited network work (logout, revoke, different ACL,
        # route/credentials change) must never create a live bridge session.
        try:
            self._recheck(scope, principal, public_origin)
            return self.state.finish(attempt,scope,provider_username=principal.preferred_username,upstream=upstream)
        except BrowserSessionError:
            await self.retire_native(service["base_url"],upstream,login=True)
            raise

    def authorize(self, cookie: str, principal: VerifiedPrincipal, public_origin: str) -> BrowserSession:
        scope = self.state.scope_for(cookie, launch=False)
        self._recheck(scope, principal, public_origin)
        return self.state.authorize(cookie,scope,provider_username=principal.preferred_username)

    def end_local(self, cookie: str, principal: VerifiedPrincipal, public_origin: str) -> None:
        scope=self.state.scope_for(cookie, launch=False)
        self._recheck(scope,principal,public_origin)
        self.state.discard(cookie,scope)

    async def maintenance(self) -> tuple[int,int]:
        """For the already-existing maintenance tick when bridge is enabled.

        Never contact a new destination after service deletion/target change.
        A failure cannot restore a revoked bridge and is not endlessly retried.
        """
        async def cleanup(scope:BridgeScope,upstream:BrowserSession)->bool:
            service=store.get_service(scope.service_id)
            if (service is None or not scope.upstream_origin or service["base_url"]!=scope.upstream_origin
                    or service["adapter_id"]!=scope.adapter_id):
                return False
            return await self.retire_native(scope.upstream_origin,upstream)
        batch=self.state.take_retired()
        outcomes=await asyncio.gather(*(cleanup(scope,upstream) for scope,upstream in batch),return_exceptions=True)
        return len(batch),sum(result is True for result in outcomes)
