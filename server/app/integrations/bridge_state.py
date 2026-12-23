"""Internal bounded launch-ticket / browser-bridge state machine (PoC).

No HTTP routes or live credentials are configured here. A caller must obtain
the scope from authoritative current Panel session, service ACL/revision,
explicit browser credential binding and trusted provider identity, never from
client-supplied fields. Re-read scope after login and before every authorization.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from collections import deque
import hashlib
import secrets
from threading import Lock
import time
from urllib.parse import urlsplit

from .bridge_lease import Grant
from .browser_session import BrowserSession, BrowserSessionError

_TICKET_TTL = 45
_PENDING_TTL = 30
_SESSION_TTL = 15 * 60
_ABSOLUTE_TTL = 12 * 60 * 60
_RETIRED_LIMIT = 64
_CAPACITY = 256
_PER_USER = 24
_PER_SERVICE_USER = 6


@dataclass(frozen=True, slots=True)
class BridgeScope:
    user_id: str
    provider_username: str = field(repr=False)
    panel_session_digest: str = field(repr=False)
    service_id: str
    service_revision: int
    credential_revision: int
    public_origin: str
    adapter_id: str
    upstream_account_id: str = field(repr=False)
    shared_instance_confirmed: bool = False
    upstream_origin: str = field(default="",repr=False)
    grant: Grant | None = field(default=None,repr=False)


def _validate_scope(scope: BridgeScope) -> bool:
    try:
        parsed = urlsplit(scope.public_origin)
        upstream = urlsplit(scope.upstream_origin)
        return (upstream.scheme in ("http","https") and bool(upstream.hostname)
                and upstream.username is None and upstream.password is None
                and upstream.path in ("","/") and not upstream.query and not upstream.fragment and upstream.port != 0
                and parsed.scheme == "https" and bool(parsed.hostname)
                and not parsed.username and not parsed.password and parsed.path in ("", "/")
                and not parsed.query and not parsed.fragment and parsed.port != 0
                and bool(scope.user_id and scope.provider_username and scope.panel_session_digest and scope.service_id)
                and scope.service_revision > 0 and scope.credential_revision > 0
                and ((scope.adapter_id == "webmusic" and bool(scope.upstream_account_id)
                      and not scope.shared_instance_confirmed)
                     or (scope.adapter_id == "qbittorrent" and scope.shared_instance_confirmed
                         and not scope.upstream_account_id)))
    except (ValueError, TypeError):
        return False


def _digest(token: str) -> str:
    if not isinstance(token, str) or len(token) != 43 or not token.isascii():
        raise BrowserSessionError("bridge_denied")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class _Pending:
    scope: BridgeScope
    expires: float


@dataclass(frozen=True, slots=True)
class _Active:
    scope: BridgeScope
    expires: float
    upstream: BrowserSession = field(repr=False)
    absolute_expires: float


class BridgeState:
    """Opaque one-time ticket and session records. Never persist upstream cookies."""
    def __init__(self, *, clock=time.monotonic, capacity: int = _CAPACITY):
        if not 1 <= capacity <= _CAPACITY:
            raise ValueError("invalid bridge capacity")
        self.clock = clock
        self.capacity = capacity
        self._lock = Lock()
        self._tickets: dict[str, _Pending] = {}
        self._pending: dict[str, _Pending] = {}
        self._active: dict[str, _Active] = {}
        self._retired: deque[_Active] = deque(maxlen=_RETIRED_LIMIT)
        # In-memory only. Prevent even an anomalously reused native qBit SID
        # from becoming a second bridge while a logout is in flight.
        self._qbit_retiring: set[tuple[str,str,str]] = set()

    @staticmethod
    def _qbit_key(origin: str, upstream: BrowserSession) -> tuple[str,str,str]:
        return origin,upstream.cookie_name,upstream.cookie_value

    def _qbit_live(self, key):
        return any(active.upstream.adapter_id=="qbittorrent" and
                   self._qbit_key(active.scope.upstream_origin,active.upstream)==key
                   for active in self._active.values())

    def native_cookie_guarded(self, origin: str, upstream: BrowserSession) -> bool:
        if upstream.adapter_id!="qbittorrent":
            return False
        with self._lock:
            self._prune()
            key=self._qbit_key(origin,upstream)
            return key in self._qbit_retiring or self._qbit_live(key)

    def reserve_qbit_retirement(self, origin: str, upstream: BrowserSession) -> bool:
        if upstream.adapter_id!="qbittorrent":
            return True
        with self._lock:
            self._prune()
            key=self._qbit_key(origin,upstream)
            if key in self._qbit_retiring or self._qbit_live(key) or len(self._qbit_retiring)>=self.capacity:
                return False
            self._qbit_retiring.add(key)
            return True

    def release_qbit_retirement(self, origin: str, upstream: BrowserSession) -> None:
        if upstream.adapter_id=="qbittorrent":
            with self._lock:
                self._qbit_retiring.discard(self._qbit_key(origin,upstream))

    def _prune(self):
        now = self.clock()
        for records in (self._tickets, self._pending, self._active):
            for key in list(records):
                if records[key].expires <= now:
                    record=records.pop(key)
                    if isinstance(record,_Active):
                        self._retired.append(record)

    def _room(self):
        return sum(map(len, (self._tickets, self._pending, self._active))) < self.capacity

    @staticmethod
    def _require(scope: BridgeScope, provider_username: str | None = None):
        if not _validate_scope(scope) or (provider_username is not None and provider_username != scope.provider_username):
            raise BrowserSessionError("bridge_denied")

    def issue(self, scope: BridgeScope) -> str:
        self._require(scope)
        with self._lock:
            self._prune()
            records = (*self._tickets.values(), *self._pending.values(), *self._active.values())
            if (not self._room()
                    or sum(r.scope.user_id == scope.user_id for r in records) >= _PER_USER
                    or sum(r.scope.user_id == scope.user_id and r.scope.service_id == scope.service_id
                           for r in records) >= _PER_SERVICE_USER):
                raise BrowserSessionError("bridge_busy")
            token = secrets.token_urlsafe(32)
            self._tickets[_digest(token)] = _Pending(scope, self.clock() + _TICKET_TTL)
            return token

    def consume(self, ticket: str, current: BridgeScope, *, provider_username: str) -> str:
        self._require(current, provider_username)
        with self._lock:
            self._prune()
            # Only the expected current identity and immutable service/credential
            # scope may atomically take the launch capability.
            key = _digest(ticket)
            record = self._tickets.get(key)
            if record is None or record.scope != current:
                raise BrowserSessionError("bridge_denied")
            del self._tickets[key]
            attempt = secrets.token_urlsafe(32)
            self._pending[_digest(attempt)] = _Pending(current, self.clock() + _PENDING_TTL)
            return attempt

    def finish(self, attempt: str, current: BridgeScope, *, provider_username: str,
               upstream: BrowserSession) -> str:
        self._require(current, provider_username)
        with self._lock:
            self._prune()
            record = self._pending.pop(_digest(attempt), None)
            if record is None or record.scope != current:
                raise BrowserSessionError("bridge_denied")
            if (upstream.adapter_id != current.adapter_id
                    or (current.adapter_id == "webmusic" and
                        (upstream.account_scope != "per-user" or upstream.account_id != current.upstream_account_id))
                    or (current.adapter_id == "qbittorrent" and
                        (upstream.account_scope != "shared-instance" or upstream.account_id))):
                raise BrowserSessionError("bridge_denied")
            if upstream.adapter_id=="qbittorrent":
                key=self._qbit_key(current.upstream_origin,upstream)
                if key in self._qbit_retiring or self._qbit_live(key):
                    raise BrowserSessionError("session_unverified")
            browser_cookie = secrets.token_urlsafe(32)
            now=self.clock()
            self._active[_digest(browser_cookie)] = _Active(current,now+_SESSION_TTL,upstream,now+_ABSOLUTE_TTL)
            return browser_cookie

    def authorize(self, cookie: str, current: BridgeScope, *, provider_username: str) -> BrowserSession:
        self._require(current, provider_username)
        with self._lock:
            self._prune()
            key=_digest(cookie)
            record = self._active.get(key)
            if record is None or record.scope != current:
                raise BrowserSessionError("bridge_denied")
            # Active browsing should not be interrupted by an arbitrary 15min
            # absolute deadline. Idle TTL extends within a strict absolute cap.
            self._active[key]=replace(record,expires=min(self.clock()+_SESSION_TTL,record.absolute_expires))
            return record.upstream  # Trusted server caller only; never return to browser.

    def scope_for(self, capability: str, *, launch: bool) -> BridgeScope:
        """Internal only: untrusted caller cannot see the scope or credentials."""
        with self._lock:
            self._prune()
            records = self._tickets if launch else self._active
            record = records.get(_digest(capability))
            if record is None:
                raise BrowserSessionError("bridge_denied")
            return record.scope

    def discard(self, cookie: str, current: BridgeScope) -> None:
        """Remove the individual bridge session after its scope was authenticated."""
        with self._lock:
            self._prune()
            key = _digest(cookie)
            record = self._active.get(key)
            if record is None or record.scope != current:
                raise BrowserSessionError("bridge_denied")
            del self._active[key]

    def revoke(self, *, user_id: str, service_id: str | None = None,
               panel_session_digest: str | None = None) -> None:
        with self._lock:
            for records in (self._tickets, self._pending, self._active):
                for key, record in list(records.items()):
                    scope = record.scope
                    if (scope.user_id == user_id and (service_id is None or scope.service_id == service_id)
                            and (panel_session_digest is None or scope.panel_session_digest == panel_session_digest)):
                        removed=records.pop(key)
                        if isinstance(removed,_Active):
                            self._retired.append(removed)

    def take_retired(self,limit:int=4) -> list[tuple[BridgeScope,BrowserSession]]:
        """Bounded cleanup work for existing maintenance; never inside auth hot path."""
        if not 1<=limit<=4:
            raise ValueError("invalid cleanup limit")
        with self._lock:
            self._prune()
            result=[]
            while self._retired and len(result)<limit:
                old=self._retired.popleft()
                if self.clock()-old.expires>3600:
                    continue
                # A provider could reuse a session id. Do not revoke a cookie
                # that is currently serving another valid bridge.
                if old.upstream.adapter_id=="qbittorrent":
                    key=self._qbit_key(old.scope.upstream_origin,old.upstream)
                    if key in self._qbit_retiring or self._qbit_live(key):
                        continue
                elif any(active.scope.upstream_origin==old.scope.upstream_origin and
                         active.upstream==old.upstream for active in self._active.values()):
                    continue
                result.append((old.scope,old.upstream))
            return result
