"""SQLite-backed service instances, encrypted credentials and per-service access checks."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .. import config
from .detector import normalize_service_url
from .registry import get_manifest

_VISIBILITIES = {"admin", "members", "groups"}


def _connect() -> sqlite3.Connection:
    db = sqlite3.connect(str(config.AUTH_DB_PATH), timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=10000")
    return db


def initialize_store() -> None:
    path: Path = config.AUTH_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS services (
                id TEXT PRIMARY KEY,
                slug TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                icon TEXT NOT NULL,
                adapter_id TEXT NOT NULL,
                base_url TEXT NOT NULL,
                public_url TEXT NOT NULL DEFAULT '',
                visibility TEXT NOT NULL DEFAULT 'admin',
                allowed_groups_json TEXT NOT NULL DEFAULT '[]',
                settings_json TEXT NOT NULL DEFAULT '{}',
                credentials_ciphertext TEXT,
                health_state TEXT NOT NULL DEFAULT 'unknown',
                health_status_code INTEGER,
                health_checked_at INTEGER,
                health_error TEXT,
                created_by TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS service_audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_id TEXT NOT NULL,
                action TEXT NOT NULL,
                service_id TEXT,
                details_json TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER NOT NULL
            )
        """)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _box() -> Fernet:
    secret = config.SERVICE_ENCRYPTION_KEY.encode("utf-8")
    if len(secret) < 32:
        raise ValueError("SERVICE_ENCRYPTION_KEY 未配置或长度不足 32 字节")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret).digest()))


def _encrypt_credentials(credentials: dict[str, Any] | None) -> str | None:
    if not credentials:
        return None
    if not isinstance(credentials, dict) or len(credentials) > 40:
        raise ValueError("credentials 必须是最多 40 项的 JSON 对象")
    clean: dict[str, str] = {}
    for key, value in credentials.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", key):
            raise ValueError("凭据字段名格式无效")
        if not isinstance(value, str) or len(value) > 8192:
            raise ValueError("凭据值必须是长度不超过 8192 的字符串")
        if value:
            clean[key] = value
    if not clean:
        return None
    raw = json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > 65536:
        raise ValueError("凭据总长度超限")
    return _box().encrypt(raw).decode("ascii")


def load_credentials(service_id: str) -> dict[str, str]:
    with _connect() as db:
        row = db.execute("SELECT credentials_ciphertext FROM services WHERE id=?", (service_id,)).fetchone()
    if not row or not row["credentials_ciphertext"]:
        return {}
    try:
        raw = _box().decrypt(row["credentials_ciphertext"].encode("ascii"))
        value = json.loads(raw.decode("utf-8"))
    except (InvalidToken, ValueError, UnicodeError, json.JSONDecodeError):
        raise ValueError("服务凭据无法解密；请检查 SERVICE_ENCRYPTION_KEY") from None
    return value if isinstance(value, dict) else {}


def _safe_settings(settings: Any) -> dict[str, Any]:
    if settings is None:
        return {}
    if not isinstance(settings, dict) or len(settings) > 80:
        raise ValueError("settings 必须是最多 80 项的 JSON 对象")
    forbidden = ("password", "secret", "token", "cookie", "credential", "api_key", "apikey")

    def inspect(value: Any) -> None:
        if isinstance(value, dict):
            for key, nested in value.items():
                if not isinstance(key, str) or any(term in key.lower() for term in forbidden):
                    raise ValueError("敏感信息必须放在 credentials 字段，不能写入 settings")
                inspect(nested)
        elif isinstance(value, list):
            for nested in value:
                inspect(nested)

    inspect(settings)
    try:
        raw = json.dumps(settings, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError("settings 必须是有效的 JSON 数据") from None
    if len(raw.encode("utf-8")) > 32768:
        raise ValueError("settings 总长度超限")
    return settings


def _slug(name: str, identifier: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48]
    return value or "service-" + identifier[:8]


def _audit(db: sqlite3.Connection, actor_id: str, action: str, service_id: str | None, details: dict[str, Any] | None = None) -> None:
    db.execute(
        "INSERT INTO service_audit_events(actor_id, action, service_id, details_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (actor_id, action, service_id, json.dumps(details or {}, ensure_ascii=False), int(time.time())),
    )


def _row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "icon": row["icon"],
        "adapter_id": row["adapter_id"],
        "base_url": row["base_url"],
        "public_url": row["public_url"] or None,
        "url": row["public_url"] or row["base_url"],
        "visibility": row["visibility"],
        "allowed_groups": json.loads(row["allowed_groups_json"]),
        "settings": json.loads(row["settings_json"]),
        "credentials_configured": bool(row["credentials_ciphertext"]),
        "health": {
            "state": row["health_state"],
            "status_code": row["health_status_code"],
            "checked_at": row["health_checked_at"],
            "error": row["health_error"],
        },
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def can_access(service: dict[str, Any], user: dict[str, Any]) -> bool:
    if user.get("role") == "admin":
        return True
    visibility = service.get("visibility", "admin")
    if visibility == "members":
        return user.get("role") == "member"
    if visibility == "groups":
        groups = set(user.get("groups") or [])
        return bool(groups.intersection(service.get("allowed_groups") or []))
    return False


def create_service(data: dict[str, Any], actor_id: str) -> dict[str, Any]:
    name = str(data.get("name") or "").strip()
    if not name or len(name) > 100:
        raise ValueError("name 必须为 1 至 100 个字符")
    icon = str(data.get("icon") or "box").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", icon):
        raise ValueError("icon 格式无效")
    adapter_id = str(data.get("adapter_id") or "generic-http").strip()
    if get_manifest(adapter_id) is None:
        raise ValueError("未知的 integration adapter")
    base_url = normalize_service_url(data.get("base_url"))
    public_url = normalize_service_url(data["public_url"]) if data.get("public_url") else ""
    visibility = str(data.get("visibility") or "admin")
    if visibility not in _VISIBILITIES:
        raise ValueError("visibility 只能是 admin、members 或 groups")
    groups = data.get("allowed_groups") or []
    if not isinstance(groups, list) or len(groups) > 64 or any(not isinstance(item, str) or not item.strip() or len(item) > 128 for item in groups):
        raise ValueError("allowed_groups 必须是最多 64 个非空组名")
    groups = sorted(set(item.strip() for item in groups))
    if visibility == "groups" and not groups:
        raise ValueError("visibility=groups 时必须配置 allowed_groups")
    settings = _safe_settings(data.get("settings"))
    ciphertext = _encrypt_credentials(data.get("credentials"))
    identifier = uuid.uuid4().hex
    slug = _slug(name, identifier)
    now = int(time.time())
    with _connect() as db:
        if db.execute("SELECT 1 FROM services WHERE slug=?", (slug,)).fetchone():
            slug = slug + "-" + identifier[:6]
        db.execute("""
            INSERT INTO services (
                id, slug, name, icon, adapter_id, base_url, public_url, visibility,
                allowed_groups_json, settings_json, credentials_ciphertext,
                created_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (identifier, slug, name, icon, adapter_id, base_url, public_url, visibility,
              json.dumps(groups), json.dumps(settings, ensure_ascii=False), ciphertext,
              actor_id, now, now))
        _audit(db, actor_id, "service.create", identifier, {"adapter_id": adapter_id, "visibility": visibility})
        row = db.execute("SELECT * FROM services WHERE id=?", (identifier,)).fetchone()
    return _row(row)


def list_services(user: dict[str, Any]) -> list[dict[str, Any]]:
    with _connect() as db:
        rows = db.execute("SELECT * FROM services ORDER BY name COLLATE NOCASE, created_at").fetchall()
    return [item for row in rows if can_access((item := _row(row)), user)]


def get_service(service_id: str) -> dict[str, Any] | None:
    with _connect() as db:
        row = db.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
    return _row(row) if row else None


def update_service(service_id: str, data: dict[str, Any], actor_id: str) -> dict[str, Any] | None:
    current = get_service(service_id)
    if not current:
        return None
    merged = {
        **current,
        "name": data.get("name", current["name"]),
        "icon": data.get("icon", current["icon"]),
        "adapter_id": data.get("adapter_id", current["adapter_id"]),
        "base_url": data.get("base_url", current["base_url"]),
        "public_url": data.get("public_url", current["public_url"]),
        "visibility": data.get("visibility", current["visibility"]),
        "allowed_groups": data.get("allowed_groups", current["allowed_groups"]),
        "settings": data.get("settings", current["settings"]),
    }
    ciphertext = None
    if "credentials" in data:
        ciphertext = _encrypt_credentials(data.get("credentials"))
    # Reuse create-time validation without creating a row by validating the normalized fields here.
    name = str(merged["name"]).strip()
    if not name or len(name) > 100:
        raise ValueError("name 必须为 1 至 100 个字符")
    icon = str(merged["icon"]).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", icon):
        raise ValueError("icon 格式无效")
    if get_manifest(str(merged["adapter_id"])) is None:
        raise ValueError("未知的 integration adapter")
    base_url = normalize_service_url(merged["base_url"])
    public_url = normalize_service_url(merged["public_url"]) if merged["public_url"] else ""
    visibility = str(merged["visibility"])
    if visibility not in _VISIBILITIES:
        raise ValueError("visibility 只能是 admin、members 或 groups")
    groups = merged["allowed_groups"]
    if not isinstance(groups, list) or len(groups) > 64 or any(not isinstance(item, str) or not item.strip() or len(item) > 128 for item in groups):
        raise ValueError("allowed_groups 格式无效")
    groups = sorted(set(item.strip() for item in groups))
    if visibility == "groups" and not groups:
        raise ValueError("visibility=groups 时必须配置 allowed_groups")
    settings = _safe_settings(merged["settings"])
    now = int(time.time())
    with _connect() as db:
        if "credentials" in data:
            db.execute("""
                UPDATE services SET name=?, icon=?, adapter_id=?, base_url=?, public_url=?, visibility=?,
                    allowed_groups_json=?, settings_json=?, credentials_ciphertext=?, updated_at=? WHERE id=?
            """, (name, icon, merged["adapter_id"], base_url, public_url, visibility, json.dumps(groups),
                  json.dumps(settings, ensure_ascii=False), ciphertext, now, service_id))
        else:
            db.execute("""
                UPDATE services SET name=?, icon=?, adapter_id=?, base_url=?, public_url=?, visibility=?,
                    allowed_groups_json=?, settings_json=?, updated_at=? WHERE id=?
            """, (name, icon, merged["adapter_id"], base_url, public_url, visibility, json.dumps(groups),
                  json.dumps(settings, ensure_ascii=False), now, service_id))
        _audit(db, actor_id, "service.update", service_id, {"visibility": visibility})
        row = db.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
    return _row(row)


def delete_service(service_id: str, actor_id: str) -> bool:
    with _connect() as db:
        exists = db.execute("SELECT 1 FROM services WHERE id=?", (service_id,)).fetchone()
        if not exists:
            return False
        db.execute("DELETE FROM services WHERE id=?", (service_id,))
        _audit(db, actor_id, "service.delete", service_id)
    return True


def record_health(service_id: str, result: dict[str, Any]) -> None:
    now = int(time.time())
    state = "healthy" if result.get("reachable") else "unhealthy"
    status = result.get("status_code")
    error = None if result.get("reachable") else str(result.get("error") or "service_unreachable")[:240]
    with _connect() as db:
        db.execute("""
            UPDATE services SET health_state=?, health_status_code=?, health_checked_at=?,
                health_error=?, updated_at=? WHERE id=?
        """, (state, status, now, error, now, service_id))
