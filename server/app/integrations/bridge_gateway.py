"""Server-only gateway facade, intentionally not reachable by production routes.

The gateway authorization stage must validate Authelia on the current request
and pass its exact authenticated cookie and user. Never build this context from
untrusted browser fields. In particular a Remote-User header is not proof.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from .. import auth
from . import browser_binding, browser_session, store
from .bridge_authority import BridgeAuthority
from .bridge_coordinator import BridgeCoordinator, VerifiedPrincipal
from .browser_session import BrowserSession, BrowserSessionError


@dataclass(frozen=True, slots=True)
class AuthenticatedGateway:
    """Result of an authorized, independently authenticated gateway request."""
    idp_cookie: str = field(repr=False)
    remote_user: str = field(repr=False)
    public_origin: str


class BridgeGateway:
    def __init__(self, authority: BridgeAuthority | None = None, coordinator: BridgeCoordinator | None = None):
        self.authority = authority if authority is not None else BridgeAuthority()
        self.coordinator = coordinator if coordinator is not None else BridgeCoordinator()

    def _panel_principal(self, session_token: str, authenticated: AuthenticatedGateway) -> VerifiedPrincipal:
        if not isinstance(session_token,str) or not session_token or len(session_token)>256:
            raise BrowserSessionError("bridge_denied")
        if not auth.origin_allowed(authenticated.public_origin):
            raise BrowserSessionError("bridge_denied")
        identity=auth.session_bridge_identity_by_digest(auth._hash(session_token))
        if identity is None:
            raise BrowserSessionError("reauthentication_required")
        principal=VerifiedPrincipal(**identity)
        self.authority.capture_verified_callback(session_token,principal,authenticated.idp_cookie,
                                                validated_remote_user=authenticated.remote_user)
        return principal

    async def verify_and_bind(self,session_token: str,authenticated: AuthenticatedGateway,service_id: str,
                              *, service_revision: int,binding_revision: int|None,username: str,
                              password: str,shared_instance_confirmed: bool=False) -> tuple[int,bool]:
        """Explicit one-time user binding; does not reuse collector credentials."""
        principal=self._panel_principal(session_token,authenticated)
        digest=auth._hash(session_token)
        user,service=self.coordinator._current(digest,principal,service_id)
        if service["sso_revision"]!=service_revision:
            raise BrowserSessionError("binding_changed")
        # Refuse qBit shared-resource grants for members; validate registered
        # HTTPS public origin before any upstream authentication attempt.
        existing=browser_binding.binding_revision(service_id,user,expected_service_revision=service_revision)
        if existing!=binding_revision or (service["adapter_id"]=="qbittorrent" and not shared_instance_confirmed):
            raise BrowserSessionError("binding_changed")
        self.coordinator.admit_login(user["id"],service_id)
        upstream=await self.coordinator.native_login(service,username,password,user)
        try:
            current,latest=self.coordinator._current(digest,principal,service_id)
            self.authority.for_authenticated_request(digest,authenticated.idp_cookie,
                                                     validated_remote_user=authenticated.remote_user)
            if latest["sso_revision"]!=service_revision or latest.get("_bridge_grant") != service.get("_bridge_grant"):
                raise BrowserSessionError("binding_changed")
            if self.coordinator.state.native_cookie_guarded(service["base_url"],upstream):
                raise BrowserSessionError("session_unverified")
            revision=browser_binding.save_verified_binding(service_id,current,
                         expected_service_revision=service_revision,expected_binding_revision=binding_revision,
                         username=username,password=password,verified=upstream,
                         shared_instance_confirmed=shared_instance_confirmed,
                         before_commit=lambda row:self.coordinator.check_grant(row,service.get("_bridge_grant"),current))
            self.coordinator.state.revoke(user_id=current["id"],service_id=service_id)
        finally:
            # Only the original pinned adapter and registered target, never
            # a different destination after a config change.
            cleaned=await self.coordinator.retire_native(service["base_url"],upstream,login=True)
        return revision,cleaned

    def start_from_panel(self, session_token: str, service_id: str,
                         authenticated: AuthenticatedGateway, *,
                         expected_service_revision: int|None=None) -> tuple[str,str]:
        """Future same-origin, CSRF-checked launch after trusted ForwardAuth."""
        principal=self._panel_principal(session_token,authenticated)
        return self.coordinator.issue(session_token,principal,service_id,expected_service_revision=expected_service_revision)

    def _principal(self,capability: str, authenticated: AuthenticatedGateway, *, launch: bool) -> VerifiedPrincipal:
        scope=self.coordinator.state.scope_for(capability,launch=launch)
        return self.authority.for_authenticated_request(scope.panel_session_digest,authenticated.idp_cookie,
                                                       validated_remote_user=authenticated.remote_user)

    async def redeem(self,ticket: str,authenticated: AuthenticatedGateway) -> str:
        principal=self._principal(ticket,authenticated,launch=True)
        return await self.coordinator.redeem(ticket,principal,authenticated.public_origin)

    def authorize(self,cookie: str,authenticated: AuthenticatedGateway) -> BrowserSession:
        principal=self._principal(cookie,authenticated,launch=False)
        return self.coordinator.authorize(cookie,principal,authenticated.public_origin)

    async def logout(self,cookie: str,authenticated: AuthenticatedGateway) -> bool:
        principal=self._principal(cookie,authenticated,launch=False)
        scope=self.coordinator.state.scope_for(cookie,launch=False)
        _,service=self.coordinator._recheck(scope,principal,authenticated.public_origin)
        upstream=self.coordinator.authorize(cookie,principal,authenticated.public_origin)
        self.coordinator.end_local(cookie,principal,authenticated.public_origin)
        return await self.coordinator.retire_native(service["base_url"],upstream)

    async def maintenance(self)->tuple[int,int]:
        return await self.coordinator.maintenance()

    def revoke_panel_session(self,session_token:str)->None:
        """Call before revoking the existing Panel auth session on logout."""
        user=auth.session_user(session_token)
        if user is not None:
            self.coordinator.state.revoke(user_id=user["id"],panel_session_digest=auth._hash(session_token))
        self.authority.revoke(session_token)
