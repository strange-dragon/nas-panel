"""Bind stable OIDC identity to the actual validated Authelia browser session.

Internal PoC only. The callback must have completed OIDC validation and a
successful independent ForwardAuth check on the exact cookie for the Panel
origin before capture. The gateway must independently validate the current
Authelia cookie on each request; this module does not authenticate raw headers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import hmac
from threading import Lock
import time

from .. import auth, config
from .bridge_coordinator import VerifiedPrincipal
from .browser_session import BrowserSessionError

_CAPACITY = 256


def _cookie_fingerprint(value: str) -> str:
    if (not isinstance(value, str) or not 16 <= len(value) <= 4096
            or not value.isascii() or any(ord(c) < 33 or ord(c) > 126 or c in ";," for c in value)):
        raise BrowserSessionError("bridge_denied")
    return hmac.new(config.SESSION_SECRET.encode("utf-8"),
                    b"nas-panel-bridge-idp-session\0" + value.encode("ascii"),hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class _Proof:
    principal: VerifiedPrincipal = field(repr=False)
    fingerprint: str = field(repr=False)
    expires: float


class BridgeAuthority:
    """Bounded server-side proof cache; raw IdP cookie never stored or returned."""
    def __init__(self, *, clock=time.monotonic):
        self._records: dict[str, _Proof] = {}
        self._clock = clock
        self._lock = Lock()

    def _prune(self):
        now = self._clock()
        for key in list(self._records):
            if self._records[key].expires <= now:
                del self._records[key]

    @staticmethod
    def _check_session(digest: str, principal: VerifiedPrincipal, remote_user: str):
        user = auth.session_user_by_digest(digest)
        if (user is None or user.get("id") != principal.uid()
                or user.get("username") != principal.preferred_username
                or remote_user != principal.preferred_username):
            raise BrowserSessionError("bridge_denied")

    def capture_verified_callback(self, session_token: str, principal: VerifiedPrincipal,
                                  validated_idp_cookie: str, *, validated_remote_user: str) -> None:
        if not isinstance(session_token,str) or not session_token or len(session_token)>256:
            raise BrowserSessionError("bridge_denied")
        digest=auth._hash(session_token)
        self._check_session(digest,principal,validated_remote_user)
        fp=_cookie_fingerprint(validated_idp_cookie)
        with self._lock:
            self._prune()
            old=self._records.get(digest)
            if old:
                if old.principal != principal or not hmac.compare_digest(old.fingerprint,fp):
                    raise BrowserSessionError("bridge_denied")
                return
            if (len(self._records)>=_CAPACITY
                    or sum(p.principal.uid()==principal.uid() for p in self._records.values())>=8):
                raise BrowserSessionError("bridge_busy")
            # One IdP browser session cannot prove different OIDC subjects.
            if any(hmac.compare_digest(p.fingerprint,fp) and p.principal.uid()!=principal.uid()
                   for p in self._records.values()):
                raise BrowserSessionError("bridge_denied")
            self._records[digest]=_Proof(principal,fp,self._clock()+min(config.SESSION_TTL_SECONDS,43200))

    def for_authenticated_request(self,digest: str,validated_idp_cookie: str, *,
                                  validated_remote_user: str) -> VerifiedPrincipal:
        fp=_cookie_fingerprint(validated_idp_cookie)
        with self._lock:
            self._prune()
            proof=self._records.get(digest)
            if proof is None or not hmac.compare_digest(proof.fingerprint,fp):
                raise BrowserSessionError("bridge_denied")
        self._check_session(digest,proof.principal,validated_remote_user)
        return proof.principal

    def revoke(self, session_token: str) -> None:
        if isinstance(session_token,str) and 0<len(session_token)<=256:
            with self._lock:
                self._records.pop(auth._hash(session_token),None)
