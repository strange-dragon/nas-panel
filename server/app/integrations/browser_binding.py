"""Internal purpose-isolated storage for explicit browser-session bindings.

Caller must prove current session/CSRF and establish the upstream session via
browser_session before saving; no frontend endpoint or automatic activation.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
import hashlib
import hmac
import sqlite3
import json
import secrets
from urllib.parse import urlsplit

from cryptography.fernet import InvalidToken

from .. import config
from . import store
from .browser_session import BrowserSession, BrowserSessionError


@dataclass(frozen=True, slots=True)
class BrowserBinding:
    revision: int
    username: str = field(repr=False)
    password: str = field(repr=False)
    account_id: str = field(repr=False)
    shared_instance: bool


def _target(service: dict) -> str:
    origin = urlsplit(service.get("public_url") or "")
    upstream = urlsplit(service.get("base_url") or "")
    if (origin.scheme != "https" or not origin.hostname or origin.path not in ("", "/")
            or origin.username is not None or origin.password is not None or origin.query or origin.fragment
            or upstream.path not in ("", "/") or service["adapter_id"] not in {"webmusic", "qbittorrent"}):
        raise BrowserSessionError("binding_denied")
    return hashlib.sha256(json.dumps([service["adapter_id"], service["base_url"], service["public_url"]],
                                      separators=(",", ":")).encode("utf-8")).hexdigest()


def _service_for(db, service_id: str, user: dict, expected_revision: int) -> tuple[dict, str]:
    row = db.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
    uid = user.get("id")
    if not row or not isinstance(uid, str) or not uid or not store.can_access(store._row(row), user):
        raise BrowserSessionError("binding_denied")
    service = store._row(row)
    if service["sso_revision"] != expected_revision:
        raise BrowserSessionError("binding_changed")
    # Single-instance qBittorrent permissions do not constitute multi-user
    # isolation; first release permits bridge for administrators only.
    if service["adapter_id"] == "qbittorrent" and user.get("role") != "admin":
        raise BrowserSessionError("binding_denied")
    return service, _target(service)


def _box(service_id: str, uid: str, target: str):
    return store._box(f"browser:{service_id}:user:{uid}:target:{target}")


def save_verified_binding(service_id: str, user: dict, *, expected_service_revision: int,
                          expected_binding_revision: int | None, username: str, password: str,
                          verified: BrowserSession, shared_instance_confirmed: bool = False,
                          before_commit=None) -> int:
    """Save only after a confirmed successful adapter login. Server-only method."""
    if (not isinstance(username, str) or not username.strip() or len(username) > 256
            or not isinstance(password, str) or not password or len(password) > 4096):
        raise BrowserSessionError("binding_denied")
    with closing(store._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        service, target = _service_for(db, service_id, user, expected_service_revision)
        uid = user["id"]
        if (verified.adapter_id != service["adapter_id"]
                or (verified.adapter_id == "webmusic" and
                    (verified.account_scope != "per-user" or not verified.account_id or shared_instance_confirmed))
                or (verified.adapter_id == "qbittorrent" and
                    (verified.account_scope != "shared-instance" or verified.account_id or not shared_instance_confirmed))):
            raise BrowserSessionError("binding_denied")
        row = db.execute("SELECT revision FROM browser_service_bindings WHERE service_id=? AND user_id=?",
                         (service_id, uid)).fetchone()
        if (row["revision"] if row else None) != expected_binding_revision:
            raise BrowserSessionError("binding_changed")
        revision = secrets.randbits(63) or 1  # Not reused after deletion/rebinding.
        payload = json.dumps({"username":username,"password":password,
                              "account_id":verified.account_id,"shared_instance":shared_instance_confirmed})
        try:
            ciphertext = _box(service_id, uid, target).encrypt(payload.encode("utf-8")).decode("ascii")
        except ValueError:
            raise BrowserSessionError("binding_unavailable") from None
        account_hash = None
        if verified.account_scope == "per-user":
            # Bind a single verified stable upstream account to at most one
            # Panel user for this instance, without storing a readable ID.
            account_hash = hmac.new(config.SERVICE_ENCRYPTION_KEY.encode("utf-8"),
                                    json.dumps(["browser-account", service_id, target, verified.account_id],
                                               separators=(",", ":")).encode("utf-8"),
                                    hashlib.sha256).hexdigest()
        try:
            db.execute("""INSERT INTO browser_service_bindings(service_id,user_id,target_hash,revision,ciphertext,account_hash)
                          VALUES(?,?,?,?,?,?) ON CONFLICT(service_id,user_id) DO UPDATE SET
                          target_hash=excluded.target_hash,revision=excluded.revision,ciphertext=excluded.ciphertext,
                          account_hash=excluded.account_hash""",
                       (service_id, uid, target, revision, ciphertext, account_hash))
        except sqlite3.IntegrityError:
            raise BrowserSessionError("binding_conflict") from None
        store._audit(db, uid, "browser.binding.saved", service_id)
        if before_commit is not None:
            before_commit(service)  # raising here rolls back binding AND audit
        return revision


def read_binding(service_id: str, user: dict, *, expected_service_revision: int) -> BrowserBinding | None:
    """Internal secret access only, scoped to service + current authorized user."""
    with closing(store._connect()) as db, db:
        db.execute("BEGIN")
        _, target = _service_for(db, service_id, user, expected_service_revision)
        uid = user["id"]
        row = db.execute("SELECT * FROM browser_service_bindings WHERE service_id=? AND user_id=?",
                         (service_id, uid)).fetchone()
        if not row:
            return None
        if row["target_hash"] != target:
            raise BrowserSessionError("binding_changed")
        try:
            value = json.loads(_box(service_id, uid, target).decrypt(row["ciphertext"].encode("ascii")))
            if (not isinstance(value, dict) or not all(isinstance(value.get(k), str) for k in
                    ("username","password","account_id")) or type(value.get("shared_instance")) is not bool):
                raise ValueError
        except (InvalidToken, ValueError, TypeError, AttributeError):
            raise BrowserSessionError("binding_unavailable") from None
        return BrowserBinding(row["revision"],value["username"],value["password"],
                              value["account_id"],value["shared_instance"])



def binding_revision(service_id: str, user: dict, *, expected_service_revision: int) -> int | None:
    """Authorization-only lookup: never decrypt a password on ordinary traffic."""
    with closing(store._connect()) as db, db:
        db.execute("BEGIN")
        _, target = _service_for(db, service_id, user, expected_service_revision)
        row = db.execute("SELECT revision,target_hash FROM browser_service_bindings WHERE service_id=? AND user_id=?",
                         (service_id, user["id"])).fetchone()
        if row is None:
            return None
        if row["target_hash"] != target:
            raise BrowserSessionError("binding_changed")
        return row["revision"]

def revoke_binding(service_id: str, user: dict, *, expected_service_revision: int,
                   expected_binding_revision: int) -> None:
    with closing(store._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        # Current owner may revoke their own binding even after service ACL
        # removal; must not look up/reveal others' bindings or use revoked data.
        row = db.execute("SELECT sso_revision FROM services WHERE id=?", (service_id,)).fetchone()
        uid = user.get("id")
        if not uid or not row or row["sso_revision"] != expected_service_revision:
            raise BrowserSessionError("binding_changed")
        changed = db.execute("DELETE FROM browser_service_bindings WHERE service_id=? AND user_id=? AND revision=?",
                             (service_id, uid, expected_binding_revision)).rowcount
        if changed != 1:
            raise BrowserSessionError("binding_changed")
        store._audit(db, uid, "browser.binding.revoked", service_id)
