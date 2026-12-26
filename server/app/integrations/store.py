"""SQLite-backed service instances, isolated credentials and access policies."""
from __future__ import annotations
import asyncio, base64, hashlib, hmac, json, logging, re, sqlite3, time, uuid
from bisect import bisect_right
from collections import deque
from contextlib import closing
from pathlib import Path
from typing import Any
from cryptography.fernet import Fernet, InvalidToken
from .. import config
from ..credential_epoch_schema import validate_credential_epochs
from . import music_grants
from .adapter_settings import canonical_group_settings, validate_settings
from .detector import normalize_service_url
from .download_sample import Baseline
from .registry import get_manifest

_STORE_SCHEMA_VERSION = 5

# Service form IDs are local, bundled icons; no supplied HTML, URL or asset loading.
_SERVICE_ICONS = frozenset("box film music image folder shield activity download globe layers database terminal "
                           "server cpu harddrive play radio clock grid cloud star heart volume list gamepad tv".split())
_VISIBILITIES = {"admin", "members", "groups"}
_CREDENTIAL_MODES = {"per-user", "shared"}
HEALTH_STATES = frozenset({"healthy", "unhealthy", "auth_required", "redirect", "unknown"})
_COLLECTION_STATUS: dict[tuple[str, str], dict[str, Any]] = {}
_COLLECTION_STATUS_LIMIT = 256
_DOWNLOAD_OBSERVATIONS: dict[tuple[str, str], tuple[int, dict[str, float]]] = {}
# Enough to cover even the compact id/status samples allowed by the transport.
# Independent global limits prevent hundreds of large accounts multiplying RAM.
_DOWNLOAD_IDS_LIMIT = 32768
_DOWNLOAD_POOL_IDS = 65536
_DOWNLOAD_WINDOW_TTL = 1800
_MEDIA_OBSERVATIONS: dict[tuple[str, str], tuple[int, str, str, bool]] = {}
_COLLECTION_EVENTS: deque[dict[str, Any]] = deque(maxlen=512)
_COLLECTION_PENDING: deque[dict[str, Any]] = deque(maxlen=512)
_COLLECTION_RETENTION = 7 * 86400
_COLLECTION_PRUNE_AT: int | None = None
_COLLECTION_STATES = frozenset("healthy unhealthy unknown auth_required redirect unreachable unavailable invalid_config "
    "invalid_response invalid_credentials credentials_required http_credentials_blocked partial empty "
    "personal_account_required restricted stale".split())
log = logging.getLogger(__name__)
_CLEAR_HEALTH = """health_state='unknown', health_status_code=NULL, health_checked_at=NULL,
                   health_last_success_at=NULL, health_error=NULL"""

class ServiceChanged(ValueError):
    """The service configuration/credentials changed since the caller read it."""

class CredentialResetRequired(ValueError):
    """Changing the target or account mode requires explicit consent."""

class CredentialUnreadable(ValueError):
    """An existing credential record could not be decoded with the active key."""

def _connect() -> sqlite3.Connection:
    db = sqlite3.connect(str(config.AUTH_DB_PATH), timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=10000")
    return db

def initialize_store() -> None:
    path: Path = config.AUTH_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(_connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        # The auth tables use the same database but have an independent schema.
        # Keep this marker scoped to the service-store component.
        db.execute("""
            CREATE TABLE IF NOT EXISTS nas_service_schema (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                version INTEGER NOT NULL CHECK (version > 0)
            )
        """)
        row = db.execute("SELECT version FROM nas_service_schema WHERE id = 1").fetchone()
        if row is not None and row["version"] not in (1, 2, 3, 4, _STORE_SCHEMA_VERSION):
            raise RuntimeError(
                "Unsupported NAS Panel service-store schema version; use a compatible application version"
            )
        db.execute("""
            CREATE TABLE IF NOT EXISTS services (
                id TEXT PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                icon TEXT NOT NULL, adapter_id TEXT NOT NULL, base_url TEXT NOT NULL,
                public_url TEXT NOT NULL DEFAULT '', visibility TEXT NOT NULL DEFAULT 'admin',
                allowed_groups_json TEXT NOT NULL DEFAULT '[]', settings_json TEXT NOT NULL DEFAULT '{}',
                credentials_ciphertext TEXT, shared_credentials_ciphertext TEXT,
                credential_mode TEXT NOT NULL DEFAULT 'per-user',
                health_state TEXT NOT NULL DEFAULT 'unknown', health_status_code INTEGER,
                health_checked_at INTEGER, health_last_success_at INTEGER, health_error TEXT, created_by TEXT NOT NULL,
                created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
            )
        """)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(services)").fetchall()}
        if "credential_mode" not in columns:
            db.execute("ALTER TABLE services ADD COLUMN credential_mode TEXT NOT NULL DEFAULT 'per-user'")
        if "shared_credentials_ciphertext" not in columns:
            db.execute("ALTER TABLE services ADD COLUMN shared_credentials_ciphertext TEXT")
        if "revision" not in columns:
            db.execute("ALTER TABLE services ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
        # Seed the independent login generation from exactly the last globally
        # reviewed revision, never 1 or a hash of the current target. Reverting
        # a changed target must not resurrect a previous authorization.
        from ..sso_revision_schema import validate_sso_revision
        if row is None or row["version"] < 4:
            if "sso_revision" not in columns:
                db.execute("ALTER TABLE services ADD COLUMN sso_revision INTEGER NOT NULL DEFAULT 1")
            db.execute("UPDATE services SET sso_revision=revision")
        # Seed existing grants and history from exactly their prior generation.
        if row is None or row["version"] < 5:
            if "download_revision" not in columns:
                db.execute("ALTER TABLE services ADD COLUMN download_revision INTEGER NOT NULL DEFAULT 1")
            db.execute("UPDATE services SET download_revision=revision")
        from ..shared_download_schema import validate_download_revision
        try:
            validate_sso_revision(db)
            validate_download_revision(db)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        if "health_last_success_at" not in columns:
            db.execute("ALTER TABLE services ADD COLUMN health_last_success_at INTEGER")
            # Old checks did not reliably track configuration changes. Do not backfill them.
            db.execute(f"UPDATE services SET {_CLEAR_HEALTH}")
        # Migrate old prototype-wide credentials explicitly as shared; never copy them to every user.
        db.execute("""
            UPDATE services SET credential_mode='shared',
                shared_credentials_ciphertext=credentials_ciphertext,
                credentials_ciphertext=NULL
            WHERE credentials_ciphertext IS NOT NULL AND shared_credentials_ciphertext IS NULL
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS service_user_credentials (
                service_id TEXT NOT NULL, user_id TEXT NOT NULL,
                credentials_ciphertext TEXT NOT NULL, created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL, PRIMARY KEY (service_id, user_id),
                FOREIGN KEY (service_id) REFERENCES services(id) ON DELETE CASCADE
            )
        """)
        try:
            validate_credential_epochs(db, required=row is not None and row["version"] >= 2)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        # Credential generations survive clearing, re-binding and account-mode
        # changes. Removing a generation on deletion would resurrect old tickets.
        db.execute("""CREATE TABLE IF NOT EXISTS service_credential_epochs (
            service_id TEXT NOT NULL, user_id TEXT NOT NULL, epoch INTEGER NOT NULL CHECK(epoch > 0),
            PRIMARY KEY(service_id,user_id),
            FOREIGN KEY(service_id) REFERENCES services(id) ON DELETE CASCADE
        ) WITHOUT ROWID""")
        db.execute("CREATE INDEX IF NOT EXISTS service_epoch_max ON service_credential_epochs(service_id,epoch)")
        # Browser login credentials use a separate encrypted purpose/row;
        # never reuse read-only collection or MCP credentials implicitly.
        db.execute("""
            CREATE TABLE IF NOT EXISTS browser_service_bindings (
                service_id TEXT NOT NULL, user_id TEXT NOT NULL,
                target_hash TEXT NOT NULL, revision INTEGER NOT NULL,
                ciphertext TEXT NOT NULL, account_hash TEXT,
                PRIMARY KEY (service_id, user_id),
                FOREIGN KEY (service_id) REFERENCES services(id) ON DELETE CASCADE
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS browser_binding_owner_revision ON browser_service_bindings(user_id,revision)")
        browser_columns = {row["name"] for row in db.execute("PRAGMA table_info(browser_service_bindings)")}
        if "account_hash" not in browser_columns:
            # Only a previous non-released broker candidate could have this
            # table. Do not migrate old unverifiable records into active bindings.
            db.execute("ALTER TABLE browser_service_bindings ADD COLUMN account_hash TEXT")
            db.execute("DELETE FROM browser_service_bindings")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS browser_binding_one_account
                      ON browser_service_bindings(service_id,account_hash) WHERE account_hash IS NOT NULL""")
        db.execute("""
            CREATE TABLE IF NOT EXISTS service_favorites (
                user_id TEXT NOT NULL, service_id TEXT NOT NULL,
                PRIMARY KEY (user_id, service_id),
                FOREIGN KEY (service_id) REFERENCES services(id) ON DELETE CASCADE
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS panel_game_favorites (
                service_id TEXT NOT NULL, user_id TEXT NOT NULL, library TEXT NOT NULL, game_id TEXT NOT NULL,
                PRIMARY KEY (service_id, user_id, library, game_id)
            ) WITHOUT ROWID
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS panel_collection_events (
                id TEXT PRIMARY KEY, service_id TEXT NOT NULL, user_id TEXT NOT NULL,
                revision INTEGER NOT NULL, previous_state TEXT, state TEXT NOT NULL,
                status_code INTEGER, at INTEGER NOT NULL
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS panel_collection_events_at ON panel_collection_events(at)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS service_audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id TEXT NOT NULL,
                action TEXT NOT NULL, service_id TEXT,
                details_json TEXT NOT NULL DEFAULT '{}', created_at INTEGER NOT NULL
            )
        """)
        from .import_hints import initialize as initialize_import_hints
        initialize_import_hints(db)
        from ..shared_download_schema import schema as shared_schema
        shared_schema(db, initialize=True,required=row is not None and row["version"]>=3)
        db.execute("INSERT INTO nas_service_schema(id,version) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version", (_STORE_SCHEMA_VERSION,))
    try: path.chmod(0o600)
    except OSError: pass

def _box(scope: str) -> Fernet:
    secret = config.SERVICE_ENCRYPTION_KEY.encode("utf-8")
    if len(secret) < 32: raise ValueError("SERVICE_ENCRYPTION_KEY 未配置或长度不足 32 字节")
    key = hmac.new(secret, scope.encode("utf-8"), hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(key))

def _clean_credentials(credentials: Any) -> dict[str, str]:
    if not isinstance(credentials, dict) or len(credentials) > 40:
        raise ValueError("credentials 必须是最多 40 项的 JSON 对象")
    clean: dict[str, str] = {}
    for key, value in credentials.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", key):
            raise ValueError("凭据字段名格式无效")
        if not isinstance(value, str) or len(value) > 8192:
            raise ValueError("凭据值必须是长度不超过 8192 的字符串")
        if value: clean[key] = value
    raw = json.dumps(clean, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(raw) > 65536: raise ValueError("凭据总长度超限")
    return clean

def _validate_credential_combination(adapter_id: str, clean: dict[str, str], manifest: dict[str, Any],
                                     *, verify: bool) -> None:
    if not verify and not clean:
        return  # Clearing credentials never requires an account mode.
    fields = manifest.get("credential_fields", [])
    if adapter_id in {"dockcg", "metax"} and not verify:
        raise ValueError("当前集成不保存账号或 Token")
    if fields and not set(clean).issubset({field["key"] for field in fields}):
        raise ValueError("凭据字段不属于该适配器声明的字段")

    combinations = manifest.get("credential_combinations")
    if combinations is None:
        if verify:
            raise ValueError("当前集成未提供账号验证能力")
        return  # Keep legacy direct-save behavior for integrations with no contract.

    if not any(clean.keys() == set(alternative) for alternative in combinations):
        raise ValueError("请填写一种完整账号凭据组合，避免同时提供多个 Token 或账号模式")
    if adapter_id in {"aria2", "webmusic"} and not clean["token"].strip():
        raise ValueError("请填写有效的 Token")
    if adapter_id == "webmusic":
        if clean["token"].strip().startswith("ypm_api_"):
            raise ValueError("不能将原生 API Token 用作 MCP 凭据")
        if any(not re.fullmatch(r"ypm_api_[A-Za-z0-9_-]{43}", clean[key])
               for key in music_grants.TOKEN_KEYS if key in clean):
            raise ValueError("原生 Token 格式不正确；不能使用 MCP 凭据")
        if "native_scoped_token" in clean and not music_grants.scopes(clean.get("native_scopes")):
            raise ValueError("请选择有效的原生权限；本地收藏需要本地曲库。")
    if adapter_id == "aria2" and clean["token"].startswith("token:"):
        raise ValueError("RPC Secret 不应包含 token: 前缀")


def validate_draft_credentials(adapter_id: str, credentials: Any) -> dict[str, str]:
    """Validate a complete draft before contacting its upstream."""
    clean = _clean_credentials(credentials)
    _validate_credential_combination(adapter_id, clean, get_manifest(adapter_id) or {}, verify=True)
    return clean


def _encrypt_credentials(credentials: Any, service_id: str, scope: str) -> str:
    clean = _clean_credentials(credentials)
    raw = json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _box("service:" + service_id + ":" + scope).encrypt(raw).decode("ascii")

def _safe_settings(settings: Any) -> dict[str, Any]:
    if settings is None: return {}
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
            for nested in value: inspect(nested)
    inspect(settings)
    try: raw = json.dumps(settings, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError): raise ValueError("settings 必须是有效的 JSON 数据") from None
    if len(raw.encode("utf-8")) > 32768: raise ValueError("settings 总长度超限")
    return settings

def _service_base_url(adapter_id: str, value: Any) -> str:
    if adapter_id == "es-de" and value in (None, "", "esde://local"):
        return "esde://local"
    if adapter_id == "docker":
        if value in ("docker://local", "docker://default"):
            return "docker://local"
        raise ValueError("Docker 集成使用本地部署配置的数据源，base_url 必须为 docker://local")
    return normalize_service_url(value)


def _slug(name: str, identifier: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48]
    return value or "service-" + identifier[:8]

def _audit(db: sqlite3.Connection, actor_id: str, action: str, service_id: str | None,
           details: dict[str, Any] | None = None) -> None:
    db.execute("INSERT INTO service_audit_events(actor_id, action, service_id, details_json, created_at) VALUES (?, ?, ?, ?, ?)",
               (actor_id, action, service_id, json.dumps(details or {}, ensure_ascii=False), int(time.time())))

def record_audit_event(actor_id: str, action: str, service_id: str | None = None,
                       details: dict[str, Any] | None = None) -> None:
    """Record a bounded administrative action without exposing secret values."""
    if not isinstance(actor_id, str) or not actor_id or not isinstance(action, str) or not action:
        raise ValueError("invalid audit actor or action")
    with _connect() as db:
        _audit(db, actor_id, action, service_id, details)


def record_collection_status(service_id: str, revision: int, result: dict[str, Any], *, user_id: str) -> None:
    """Record account-scoped state, never another user’s credential or playback status."""
    if not user_id:
        return
    key = (service_id, user_id)
    state = result.get("state") or result.get("account_state") or "unknown"
    if isinstance(state, str) and state in {"ready", "healthy"}:
        state = "healthy"
    elif not isinstance(state, str) or state not in _COLLECTION_STATES:
        state = "unknown"
    status = result.get("status_code")
    if type(status) is not int or not 100 <= status <= 599:
        status = None
    now = int(time.time())
    previous = _COLLECTION_STATUS.get(key)
    if previous and previous.get("revision") != revision:
        previous = None
    last_success = now if state == "healthy" else (previous or {}).get("last_success_at")
    if (previous is None or previous.get("revision") != revision or previous.get("state") != state):
        event = {
            "id": "collection-" + uuid.uuid4().hex,
            "service_id": service_id,
            "user_id": user_id,
            "revision": revision,
            "previous_state": previous.get("state") if previous else None,
            "state": state,
            "status_code": status,
            "at": now,
        }
        _COLLECTION_EVENTS.append(event)
        _COLLECTION_PENDING.append(event)
    _COLLECTION_STATUS[key] = {
        "revision": revision, "state": state, "status_code": status,
        "checked_at": now, "last_success_at": last_success,
        "error": None if state == "healthy" else state,
    }
    while len(_COLLECTION_STATUS) > _COLLECTION_STATUS_LIMIT:
        _COLLECTION_STATUS.pop(next(iter(_COLLECTION_STATUS)))



def _read_collection_events(now: int):
    uri = f"{config.AUTH_DB_PATH.absolute().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=.25)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM panel_collection_events WHERE at BETWEEN ? AND ? ORDER BY at DESC,rowid DESC LIMIT 512",
                          (now - _COLLECTION_RETENTION, now)).fetchall()
        stale = db.execute("SELECT 1 FROM panel_collection_events WHERE at < ? OR at > ? LIMIT 1",
                           (now - _COLLECTION_RETENTION, now)).fetchone() is not None
    return list(reversed([dict(r) for r in rows])), stale


async def restore_collection_events(now: int) -> None:
    """Only hydrate bounded history at process startup; never restore current health."""
    global _COLLECTION_PRUNE_AT
    _COLLECTION_STATUS.clear()
    _DOWNLOAD_OBSERVATIONS.clear()
    _MEDIA_OBSERVATIONS.clear()
    _COLLECTION_EVENTS.clear()
    _COLLECTION_PENDING.clear()
    _COLLECTION_PRUNE_AT = None
    try:
        rows, stale = await asyncio.to_thread(_read_collection_events, now)
    except (OSError, sqlite3.Error):
        log.warning("Collection history unavailable; keeping in-memory activity")
        return
    _COLLECTION_EVENTS.extend(rows)
    _COLLECTION_PRUNE_AT = now if stale else (rows[0]["at"] + _COLLECTION_RETENTION + 1 if rows else None)


def _write_collection_events(now: int, batch: list[dict[str, Any]]) -> int | None:
    with closing(sqlite3.connect(str(config.AUTH_DB_PATH), timeout=.25)) as db, db:
        db.executemany("""INSERT OR IGNORE INTO panel_collection_events
            (id,service_id,user_id,revision,previous_state,state,status_code,at)
            SELECT :id,:service_id,:user_id,:revision,:previous_state,:state,:status_code,:at
            WHERE EXISTS (SELECT 1 FROM services WHERE services.id=:service_id AND MAX(CASE WHEN services.adapter_id IN ('qbittorrent','aria2') THEN services.download_revision ELSE services.revision END, COALESCE(
                (SELECT epoch FROM service_credential_epochs WHERE service_id=:service_id AND user_id=:user_id),0))=:revision)""", batch)
        db.execute("DELETE FROM panel_collection_events WHERE at < ? OR at > ?", (now - _COLLECTION_RETENTION, now))
        db.execute("""DELETE FROM panel_collection_events WHERE rowid IN
            (SELECT rowid FROM panel_collection_events ORDER BY at DESC,rowid DESC LIMIT -1 OFFSET 512)""")
        first = db.execute("SELECT MIN(at) FROM panel_collection_events").fetchone()[0]
    return first + _COLLECTION_RETENTION + 1 if first is not None else None


async def flush_collection_events(now: int) -> None:
    """Batch writes on the existing metric maintenance tick; no DB write per poll."""
    global _COLLECTION_PRUNE_AT
    # The metric flush can await I/O before this callback; do not classify
    # transitions recorded in that interval as future-dated and drop them.
    now = max(now, int(time.time()))
    if not _COLLECTION_PENDING and (_COLLECTION_PRUNE_AT is None or _COLLECTION_PRUNE_AT > now):
        return
    batch = list(_COLLECTION_PENDING)
    try:
        _COLLECTION_PRUNE_AT = await asyncio.to_thread(_write_collection_events, now, batch)
    except (OSError, sqlite3.Error):
        log.warning("Collection history could not be saved; retaining bounded in-memory activity")
        return
    flushed = {e["id"] for e in batch}
    remaining = [e for e in _COLLECTION_PENDING if e["id"] not in flushed]
    _COLLECTION_PENDING.clear()
    _COLLECTION_PENDING.extend(remaining)


def download_transition(prior, sample):
    now = time.monotonic()
    lower = now - _DOWNLOAD_WINDOW_TTL
    previous_crossings = getattr(prior,"crossed",frozenset())
    prior = {k:v for k,v in prior.items() if lower <= v <= now}
    current = {k: v for k, v in sample.items() if isinstance(k, str) and 0 < len(k) <= 64 and (v is None or type(v) is bool)}
    crossed = getattr(sample,"crossed",set())
    complete = any(v is True and (k in prior or k in crossed and k not in previous_crossings)
                   for k,v in current.items())
    # Missing from a full snapshot = continuity broken. Missing from a bounded
    # Aria2 window = unknown; retain old evidence (without renewing its TTL).
    unseen = Baseline()
    if getattr(sample, "partial", False):
        unseen.update((k,v) for k,v in prior.items() if k not in current and k not in sample.forgotten)
    keys = [k for k,v in current.items() if v is False or (v is None and k in prior)]
    if len(keys) > _DOWNLOAD_IDS_LIMIT:
        keys.sort()
        start = bisect_right(keys, next(reversed(prior), "")) % len(keys)
        keys = keys[start:start + _DOWNLOAD_IDS_LIMIT] + keys[:max(0, start + _DOWNLOAD_IDS_LIMIT - len(keys))]
    room = _DOWNLOAD_IDS_LIMIT - len(keys)
    if len(unseen) > room:
        unseen = Baseline(sorted(unseen.items(),key=lambda kv:kv[1],reverse=True)[:room])
    unseen.update(dict.fromkeys(keys,now))
    # At most two compact stopped banks (8 preview + 120 supplemental).
    unseen.crossed = frozenset(crossed)
    return unseen, complete


def trim_download_pool(pool, *, personal):
    size = lambda value: len(value[1] if personal else value)
    count = sum(size(value) for value in pool.values())
    while len(pool) > _COLLECTION_STATUS_LIMIT or count > _DOWNLOAD_POOL_IDS:
        count -= size(pool.pop(next(iter(pool))))


def record_download_observation(service_id: str, revision: int, user_id: str, sample: dict[str, bool | None] | None) -> None:
    """Observe only same-ID transitions between consecutive successful samples.

    The bounded task IDs never leave memory. No event for first sample, removed
    rows, error/partial status, account changes, or newly discovered completed tasks.
    """
    if not user_id:
        return
    key = (service_id, user_id)
    if sample is None:
        _DOWNLOAD_OBSERVATIONS.pop(key, None)
        return
    previous = _DOWNLOAD_OBSERVATIONS.pop(key, None)
    prior = previous[1] if previous is not None and previous[0] == revision else {}
    unfinished, completed = download_transition(prior, sample)
    _DOWNLOAD_OBSERVATIONS[key] = (revision, unfinished)
    trim_download_pool(_DOWNLOAD_OBSERVATIONS,personal=True)
    # A first sample of *already* complete rows never emits; a proven change
    # between two ordered RPC reads in one poll is a genuine observation.
    if not completed:
        return
    event = {"id": "collection-" + uuid.uuid4().hex, "service_id": service_id, "user_id": user_id,
             "revision": revision, "previous_state": None, "state": "download_completed", "status_code": None,
             "at": int(time.time())}
    _COLLECTION_EVENTS.append(event)
    _COLLECTION_PENDING.append(event)


def record_media_observation(service_id: str, revision: int, user_id: str, kind: str,
                             sample: tuple[str, bool] | None) -> None:
    """Only observed positive changes; never infer playback completion or user identity."""
    if not user_id or kind not in {"jellyfin", "es-de", "webmusic"}:
        return
    key = (service_id, user_id)
    previous = _MEDIA_OBSERVATIONS.pop(key, None)
    if sample is None:
        return
    marker, active = sample
    if not isinstance(marker, str) or not 0 < len(marker) <= 128 or type(active) is not bool:
        return
    _MEDIA_OBSERVATIONS[key] = (revision, kind, marker, active)
    while len(_MEDIA_OBSERVATIONS) > _COLLECTION_STATUS_LIMIT:
        _MEDIA_OBSERVATIONS.pop(next(iter(_MEDIA_OBSERVATIONS)))
    if previous is None or previous[:2] != (revision, kind):
        return
    if kind == "webmusic":
        changed = active and (not previous[3] or marker != previous[2])
        state = "music_playback_observed"
    else:
        changed = active and marker > previous[2]
        state = "watched_record_updated" if kind == "jellyfin" else "shared_game_record_updated"
    if not changed:
        return
    event = {"id": "collection-" + uuid.uuid4().hex, "service_id": service_id, "user_id": user_id,
             "revision": revision, "previous_state": None, "state": state, "status_code": None,
             "at": int(time.time())}
    _COLLECTION_EVENTS.append(event)
    _COLLECTION_PENDING.append(event)


def collection_activity(user: dict[str, Any], *, limit: int = 8,
                       visible_services: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Return bounded, ACL-filtered collection state transitions for the activity card.

    Collection events are bounded recent history, not an audit or business event log. Only services already visible to the caller are projected.
    """
    if type(limit) is not int or limit < 1:
        return []
    visible = visible_services if visible_services is not None else list_services(user)
    names = {str(item.get("id")): (str(item.get("name") or "服务"), item.get("activity_revision", item.get("revision")))
             for item in visible if isinstance(item, dict) and item.get("id")}
    result = []
    now = int(time.time())
    for event in reversed(_COLLECTION_EVENTS):
        if not now - _COLLECTION_RETENTION <= event.get("at", 0) <= now:
            continue
        service_id = str(event.get("service_id") or "")
        service = names.get(service_id)
        if not service or event.get("user_id") != user.get("id") or event.get("revision") != service[1]:
            continue
        name = service[0]
        state = event.get("state")
        previous = event.get("previous_state")
        if state == "download_completed":
            tone = "ok"
            title = f"{name} 下载完成"
            meta = "观察到已有任务由未完成转为完成（仅已采集任务）"
        elif state == "music_playback_observed":
            tone = "info"
            title = f"{name} 播放状态变化"
            meta = "当前账号的曲目开始播放或切换，非播放完成记录"
        elif state == "watched_record_updated":
            tone = "info"
            title = f"{name} 已看记录更新"
            meta = "观察到上游账号的已看记录变新，非主动播放操作"
        elif state == "shared_game_record_updated":
            tone = "info"
            title = f"{name} 最近游玩更新"
            meta = "共享 ES-DE 游戏库记录，不代表当前面板账号启动了游戏"
        elif state == "healthy":
            tone = "ok"
            title = f"{name} 已恢复" if previous and previous != "healthy" else f"{name} 采集正常"
            meta = "服务数据已更新"
        elif state in {"unreachable", "unavailable", "unhealthy", "invalid_config", "invalid_response"}:
            tone = "warn"
            title = f"{name} 采集异常"
            meta = "请检查服务连接或配置"
        else:
            tone = "info"
            title = f"{name} 采集状态：{state or '未知'}"
            meta = "服务状态已变化"
        stamp = event.get("at")
        try:
            shown_time = time.strftime("%m-%d %H:%M", time.localtime(int(stamp)))
        except (TypeError, ValueError, OverflowError):
            shown_time = "刚刚"
        result.append((stamp, {"id": event["id"], "tone": tone, "title": title,
                       "time": shown_time, "at": stamp, "meta": meta}))
        if len(result) >= limit:
            break
    from ..shared_downloads import shared_events
    result.extend(shared_events(user,visible,now,limit))
    return [row for _,row in sorted(result,key=lambda record:record[0],reverse=True)[:limit]]


def _collection_view(service_id: str, revision: int, user_id: str) -> dict[str, Any] | None:
    value = _COLLECTION_STATUS.get((service_id, user_id))
    if not value or value.get("revision") != revision:
        return None
    return dict(value)


def _health_view(row: sqlite3.Row) -> dict[str, Any]:
    state = row["health_state"] if row["health_state"] in HEALTH_STATES else "unknown"
    status = row["health_status_code"]
    error = None if state in {"healthy", "unknown"} else state
    if state == "unhealthy" and row["health_error"] == "service_unreachable":
        error = "service_unreachable"
    probe = {"state": state, "status_code": status if type(status) is int and 100 <= status <= 599 else None,
             "checked_at": row["health_checked_at"], "last_success_at": row["health_last_success_at"],
             "error": error}
    return probe


def _row(row: sqlite3.Row) -> dict[str, Any]:
    mode = row["credential_mode"] if "credential_mode" in row.keys() else "per-user"
    personal = row["personal_epoch"] if "personal_epoch" in row.keys() else 0
    observed = row["download_revision"] if row["adapter_id"] in {"qbittorrent","aria2"} else row["revision"]
    return {
        "id": row["id"], "slug": row["slug"], "name": row["name"], "icon": row["icon"],
        "adapter_id": row["adapter_id"], "base_url": row["base_url"],
        "public_url": row["public_url"] or None, "url": "" if row["adapter_id"] in {"metax","ziwei"} else row["public_url"] or ("" if row["adapter_id"] in {"docker", "es-de", "aria2"} else row["base_url"]),
        "visibility": row["visibility"], "allowed_groups": json.loads(row["allowed_groups_json"]),
        "settings": json.loads(row["settings_json"]), "credential_mode": mode,
        "credentials_configured": bool(row["shared_credentials_ciphertext"]) if mode == "shared" and "shared_credentials_ciphertext" in row.keys() else False,
        "health": _health_view(row),
        "created_by": row["created_by"], "created_at": row["created_at"], "updated_at": row["updated_at"],
        "config_revision": row["revision"],
        "sso_revision": row["sso_revision"],
        "download_revision": row["download_revision"],
        "activity_revision": max(observed, personal),
        "revision": max(row["revision"], personal),
    }

def can_access(service: dict[str, Any], user: dict[str, Any]) -> bool:
    if user.get("role") == "admin": return True
    if service.get("adapter_id") in {"docker", "dockcg", "metax"}: return False
    visibility = service.get("visibility", "admin")
    if visibility == "members": return user.get("role") == "member"
    if visibility == "groups":
        return bool(set(user.get("groups") or []).intersection(service.get("allowed_groups") or []))
    return False

def _has_credentials(service_id: str, service: dict[str, Any], user_id: str) -> bool:
    with _connect() as db:
        if service.get("credential_mode") == "shared":
            row = db.execute("SELECT shared_credentials_ciphertext FROM services WHERE id=?", (service_id,)).fetchone()
            return bool(row and row["shared_credentials_ciphertext"])
        row = db.execute("SELECT 1 FROM service_user_credentials WHERE service_id=? AND user_id=?",
                         (service_id, user_id)).fetchone()
        return bool(row)

def for_user(service: dict[str, Any], user: dict[str, Any], *,
             credentials_configured: bool | None = None) -> dict[str, Any]:
    result = dict(service)
    # Internal rows contain only shared probe health. Collection status is scoped to this account.
    collection = _collection_view(service["id"], service.get("activity_revision",service["revision"]), str(user.get("id") or ""))
    if collection:
        probe = dict(service.get("health") or {})
        result["health"] = {**probe, "last_probe": probe, "last_collection": collection}
    # list_services supplies this bit in one batch query. Keep the fallback for
    # single-service callers so the public helper remains backwards compatible.
    result["credentials_configured"] = (
        _has_credentials(service["id"], service, str(user.get("id") or ""))
        if credentials_configured is None else bool(credentials_configured)
    )
    mapping = (service.get("settings") or {}).get("import_mapping")
    if service.get("adapter_id") in {"qbittorrent","aria2"} and isinstance(mapping,dict) and mapping.get("background") is True:
        result["background_import_enabled"] = True  # never expose roots/other service details
    if user.get("role") != "admin":
        result.pop("base_url", None)
        result.pop("settings", None)
        result.pop("created_by", None)
        result.pop("allowed_groups", None)
        # Never expose an internal service hostname to ordinary users.
        result["url"] = "" if service.get("adapter_id")=="ziwei" else service.get("public_url") or ""
    from .bridge_activation import launch_path
    path = launch_path(service,user)
    if path:
        result["browser_bridge"] = True
        result["url"] = path
    return result

def _validate_import_target(adapter_id: str, settings: dict[str, Any]) -> None:
    if adapter_id not in {"qbittorrent", "aria2"} or not settings.get("import_mapping"):
        return
    target = get_service(settings["import_mapping"]["jellyfin_id"])
    if not target or target["adapter_id"] != "jellyfin" or target["credential_mode"] != "per-user":
        raise ValueError("入库关联必须选择已注册且使用个人账号模式的 Jellyfin 服务")


def create_service(data: dict[str, Any], actor_id: str) -> dict[str, Any]:
    if "credentials" in data:
        raise ValueError("服务账号凭据必须通过独立的 credentials API 保存")
    name = str(data.get("name") or "").strip()
    if not name or len(name) > 100: raise ValueError("name 必须为 1 至 100 个字符")
    icon = data.get("icon", "box")
    if not isinstance(icon, str) or icon not in _SERVICE_ICONS: raise ValueError("请选择内置服务图标")
    adapter_id = str(data.get("adapter_id") or "generic-http").strip()
    manifest = get_manifest(adapter_id)
    if manifest is None: raise ValueError("未知的 integration adapter")
    base_url = _service_base_url(adapter_id, data.get("base_url"))
    public_url = normalize_service_url(data["public_url"]) if data.get("public_url") else ""
    visibility = str(data.get("visibility") or "admin")
    if visibility not in _VISIBILITIES: raise ValueError("visibility 只能是 admin、members 或 groups")
    if adapter_id in {"docker", "dockcg"} and visibility != "admin":
        raise ValueError("Docker Engine 与 Dockcg 管理入口仅允许管理员访问")
    if adapter_id=="ziwei" and (public_url or not base_url.startswith("https://")):
        raise ValueError("紫微个人资料服务必须使用 HTTPS 内部地址，不提供公开浏览器地址")
    if adapter_id == "metax" and (visibility != "admin" or public_url):
        raise ValueError("metaX 仅允许管理员监测，不提供浏览器打开地址")
    if adapter_id not in {"es-de","ziwei"} and visibility != "admin" and not public_url:
        raise ValueError("向成员或用户组开放服务时，必须设置浏览器可访问的 public_url")
    credential_mode = str(data.get("credential_mode") or manifest.get("default_credential_mode") or "per-user")
    allowed_modes = manifest.get("credential_modes", ["per-user", "shared"])
    if credential_mode not in _CREDENTIAL_MODES or credential_mode not in allowed_modes:
        raise ValueError("该集成不支持此账号隔离模式")
    groups = data.get("allowed_groups") or []
    if not isinstance(groups, list) or len(groups) > 64 or any(not isinstance(x, str) or not x.strip() or len(x) > 128 for x in groups):
        raise ValueError("allowed_groups 必须是最多 64 个非空组名")
    groups = sorted(set(x.strip() for x in groups))
    if visibility == "groups" and not groups: raise ValueError("visibility=groups 时必须配置 allowed_groups")
    settings = validate_settings(adapter_id, _safe_settings(data.get("settings")))
    _validate_import_target(adapter_id, settings)
    identifier = uuid.uuid4().hex; slug = _slug(name, identifier); now = int(time.time())
    with _connect() as db:
        if db.execute("SELECT 1 FROM services WHERE slug=?", (slug,)).fetchone(): slug += "-" + identifier[:6]
        db.execute("""
            INSERT INTO services (id, slug, name, icon, adapter_id, base_url, public_url, visibility,
                allowed_groups_json, settings_json, credential_mode, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (identifier, slug, name, icon, adapter_id, base_url, public_url, visibility,
              json.dumps(groups), json.dumps(settings, ensure_ascii=False), credential_mode, actor_id, now, now))
        _audit(db, actor_id, "service.create", identifier,
               {"adapter_id": adapter_id, "visibility": visibility, "credential_mode": credential_mode})
        row = db.execute("SELECT * FROM services WHERE id=?", (identifier,)).fetchone()
    return _row(row)

def list_ziwei_provider_records(user:dict) -> list[dict]:
    """Internal scoped API-only registry view; no credentials or raw client projection."""
    with _connect() as db:
        return [service for row in db.execute("SELECT * FROM services WHERE adapter_id='ziwei' ORDER BY name COLLATE NOCASE LIMIT 128")
                if can_access(service:=_row(row),user)]


def list_public_routes() -> list[dict[str, Any]]:
    """Read only candidate route declarations; no credentials or settings."""
    with _connect() as db:
        return [dict(row) for row in db.execute(
            "SELECT id, public_url FROM services WHERE public_url <> ''"
        )]


def provisioning_snapshot(service_ids: list[str]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Read selected service configurations and the domain index from one snapshot."""
    if not service_ids:
        return {}, []
    with closing(_connect()) as db, db:
        db.execute("BEGIN")
        placeholders = ",".join("?" for _ in service_ids)
        selected = {row["id"]: _row(row) for row in db.execute(
            f"SELECT * FROM services WHERE id IN ({placeholders})", service_ids
        )}
        public_routes = [dict(row) for row in db.execute(
            "SELECT id, public_url FROM services WHERE public_url <> ''"
        )]
    return selected, public_routes


def list_services(user: dict[str, Any]) -> list[dict[str, Any]]:
    with _connect() as db:
        db.execute("BEGIN")
        rows = db.execute(_SCOPED_SERVICES + " ORDER BY name COLLATE NOCASE, created_at", (user["id"],)).fetchall()
        favorites = {row["service_id"] for row in db.execute(
            "SELECT service_id FROM service_favorites WHERE user_id=?", (user["id"],))}
        # Avoid opening one SQLite connection per visible service just to check
        # per-user credentials. Shared credentials are already present on the
        # service row; all per-user records can be loaded in one bounded query.
        per_user_ids = [row["id"] for row in rows if row["credential_mode"] != "shared"]
        credentialed: set[str] = set()
        if per_user_ids:
            placeholders = ",".join("?" for _ in per_user_ids)
            credentialed = {
                row["service_id"] for row in db.execute(
                    f"SELECT service_id FROM service_user_credentials "
                    f"WHERE user_id=? AND service_id IN ({placeholders})",
                    (user["id"], *per_user_ids),
                )
            }
    result = []
    for row in rows:
        item = _row(row)
        if not can_access(item, user):
            continue
        configured = (
            bool(row["shared_credentials_ciphertext"])
            if row["credential_mode"] == "shared"
            else item["id"] in credentialed
        )
        result.append({**for_user(item, user, credentials_configured=configured),
                       "favorite": item["id"] in favorites})
    return result

def set_favorite(service_id: str, user: dict[str, Any], favorite: bool) -> bool:
    with _connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
        if not row or not can_access(_row(row), user):
            return False
        if favorite:
            db.execute("INSERT OR IGNORE INTO service_favorites(user_id, service_id) VALUES (?,?)",
                       (user["id"], service_id))
        else:
            db.execute("DELETE FROM service_favorites WHERE user_id=? AND service_id=?",
                       (user["id"], service_id))
    return True

_GAME_FAVORITE_LIMIT = 1024


def game_favorites(service_id, user_id, scope):
    with closing(_connect()) as db:
        return frozenset(r["game_id"] for r in db.execute(
            "SELECT game_id FROM panel_game_favorites WHERE service_id=? AND user_id=? AND library=? LIMIT ?",
            (service_id, user_id, scope, _GAME_FAVORITE_LIMIT)))


def set_game_favorite(service, user, token, scope, game_id, favorite):
    """Only a panel preference: never open an ES-DE file for writing."""
    from .. import auth
    args = (service["id"], user["id"], scope)
    with closing(_connect()) as db, db:
        db.execute("PRAGMA busy_timeout=200")
        db.execute("BEGIN IMMEDIATE")
        if auth.session_user(token, read_only=True) != user:
            return "unauthorized"
        row = db.execute("SELECT * FROM services WHERE id=?", (service["id"],)).fetchone()
        if not row or _user_revision(db,row,user["id"]) != service["revision"] or row["adapter_id"] != "es-de" or not can_access(_row(row), user):
            return "service_changed"
        if favorite:
            # Bound a user's preferences per service, including any previously selected libraries.
            # Returning to a library restores its favorites; nothing is inherited by a new root.
            n = db.execute("SELECT count(*) FROM panel_game_favorites WHERE service_id=? AND user_id=? AND NOT (library=? AND game_id=?)",
                           (*args, game_id)).fetchone()[0]
            if n >= _GAME_FAVORITE_LIMIT:
                return "game_favorite_limit"
            db.execute("INSERT OR IGNORE INTO panel_game_favorites VALUES (?,?,?,?)", (*args, game_id))
        else:
            db.execute("DELETE FROM panel_game_favorites WHERE service_id=? AND user_id=? AND library=? AND game_id=?",
                       (*args, game_id))
    return "ok"


# Unscoped reads are configuration-only. Scope every credential-bearing
# business read/write to one principal and a single SQLite snapshot.
_SCOPED_SERVICES = """SELECT services.*, COALESCE(epochs.epoch,0) AS personal_epoch
    FROM services LEFT JOIN service_credential_epochs AS epochs
    ON epochs.service_id=services.id AND epochs.user_id=?"""

def _user_revision(db, service, user_id):
    epoch = db.execute("SELECT epoch FROM service_credential_epochs WHERE service_id=? AND user_id=?",
                       (service["id"],user_id)).fetchone()
    return max(service["revision"], epoch[0] if epoch else 0)

def _next_revision(db, service):
    # Allocate within this service under BEGIN IMMEDIATE, so a config revision
    # can never collide with an earlier personal revision even in older clients.
    highest = db.execute("SELECT MAX(epoch) FROM service_credential_epochs WHERE service_id=?",
                         (service["id"],)).fetchone()[0] or 0
    value = max(service["revision"], highest) + 1
    if value >= 2**53:
        raise ValueError("服务版本号已达上限")
    return value

def get_service(service_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    with _connect() as db:
        row = db.execute(_SCOPED_SERVICES + " WHERE services.id=?", (user_id,service_id)).fetchone()
    return _row(row) if row else None

def get_service_for_user(service_id: str, user: dict[str, Any]) -> dict[str, Any] | None:
    service = get_service(service_id, user["id"])
    if not service or not can_access(service, user): return None
    with _connect() as db:
        favorite = db.execute("SELECT 1 FROM service_favorites WHERE user_id=? AND service_id=?",
                              (user["id"], service_id)).fetchone()
    return {**for_user(service, user), "favorite": bool(favorite)}

def update_service(service_id: str, data: dict[str, Any], actor_id: str) -> dict[str, Any] | None:
    if "credentials" in data: raise ValueError("服务账号凭据必须通过独立的 credentials API 保存")
    current = get_service(service_id)
    if not current: return None
    if "revision" in data and data["revision"] != current["revision"]:
        raise ServiceChanged("服务已变更，请刷新后重试")
    merged = {**current}
    for key in ("name", "icon", "adapter_id", "base_url", "public_url", "visibility",
                "allowed_groups", "settings", "credential_mode"):
        if key in data: merged[key] = data[key]
    name = str(merged["name"]).strip()
    if not name or len(name) > 100: raise ValueError("name 必须为 1 至 100 个字符")
    icon = merged["icon"]
    # An older identifier is inert in the renderer; an unrelated edit must not erase it.
    if icon != current["icon"] and (not isinstance(icon, str) or icon not in _SERVICE_ICONS):
        raise ValueError("请选择内置服务图标")
    manifest = get_manifest(str(merged["adapter_id"]))
    if manifest is None: raise ValueError("未知的 integration adapter")
    base_url = _service_base_url(str(merged["adapter_id"]), merged["base_url"])
    public_url = normalize_service_url(merged["public_url"]) if merged["public_url"] else ""
    visibility = str(merged["visibility"])
    if visibility not in _VISIBILITIES: raise ValueError("visibility 只能是 admin、members 或 groups")
    if merged["adapter_id"] in {"docker", "dockcg"} and visibility != "admin":
        raise ValueError("Docker Engine 与 Dockcg 管理入口仅允许管理员访问")
    if merged["adapter_id"]=="ziwei" and (public_url or not base_url.startswith("https://")):
        raise ValueError("紫微个人资料服务必须使用 HTTPS 内部地址，不提供公开浏览器地址")
    if merged["adapter_id"] == "metax" and (visibility != "admin" or public_url):
        raise ValueError("metaX 仅允许管理员监测，不提供浏览器打开地址")
    if merged["adapter_id"] not in {"es-de","ziwei"} and visibility != "admin" and not public_url:
        raise ValueError("向成员或用户组开放服务时，必须设置浏览器可访问的 public_url")
    credential_mode = str(merged["credential_mode"])
    if credential_mode not in _CREDENTIAL_MODES or credential_mode not in manifest.get("credential_modes", ["per-user", "shared"]):
        raise ValueError("该集成不支持此账号隔离模式")
    groups = merged["allowed_groups"]
    if not isinstance(groups, list) or len(groups) > 64 or any(not isinstance(x, str) or not x.strip() or len(x) > 128 for x in groups):
        raise ValueError("allowed_groups 格式无效")
    groups = sorted(set(x.strip() for x in groups))
    if visibility == "groups" and not groups: raise ValueError("visibility=groups 时必须配置 allowed_groups")
    settings = _safe_settings(merged["settings"])
    # A metadata-only edit should not force older settings through a new schema.
    if "settings" in data or merged["adapter_id"] != current["adapter_id"]:
        settings = validate_settings(str(merged["adapter_id"]), settings)
        if (merged["adapter_id"] != current["adapter_id"]
                or settings.get("import_mapping") != (current.get("settings") or {}).get("import_mapping")):
            _validate_import_target(str(merged["adapter_id"]), settings)
    now = int(time.time())
    reset = (base_url != current["base_url"] or merged["adapter_id"] != current["adapter_id"]
             or credential_mode != current["credential_mode"])
    if merged["adapter_id"] == current["adapter_id"] == "rest-http":
        previous = current.get("settings") or {}
        reset |= (settings.get("access_mode","public") != previous.get("access_mode","public")
                  or (settings.get("access_mode","public") != "public" and settings.get("path","/") != previous.get("path","/")))
    if reset and data.get("confirm_credentials_reset") is not True:
        raise CredentialResetRequired("更换上游地址、适配器、认证模式或受保护 REST 路径将清除全部旧凭据，请确认")
    with _connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
        if not row or row["revision"] != current["revision"]:
            raise ServiceChanged("服务已变更，请刷新后重试")
        # An identical normalized form is still subject to the same CAS, but
        # must not purge collector grants, tickets, audit history or health.
        old_settings = current["settings"]
        # The consent, SSO and no-op comparisons must agree about the same
        # set-valued setting, including records written by older bundles.
        # No schema rewrite/migration is needed, and no other array is
        # silently reinterpreted as a set.
        old_policy = canonical_group_settings(old_settings)
        new_policy = canonical_group_settings(settings)
        same_settings = json.dumps(old_policy, sort_keys=True) == json.dumps(new_policy, sort_keys=True)
        if (not reset and public_url == (current["public_url"] or "") and name == current["name"]
                and icon == current["icon"] and visibility == current["visibility"]
                and groups == sorted(set(current["allowed_groups"])) and same_settings):
            return _row(db.execute(_SCOPED_SERVICES + " WHERE services.id=?", (actor_id,service_id)).fetchone())
        revision = _next_revision(db, row)
        target_changed = reset or public_url != (current["public_url"] or "")
        # Match all inputs to the proxy's reviewed identity and access policy;
        # names, icons and ordinary collector parameters are not part of it.
        authorization_changed = (target_changed or visibility != current["visibility"]
                                 or groups != sorted(set(current["allowed_groups"]))
                                 or json.dumps(new_policy.get("authelia_groups"), sort_keys=True)
                                    != json.dumps(old_policy.get("authelia_groups"), sort_keys=True))
        # Media import is a separate, account-scoped read contract. Changing
        # its mapping must not revoke consent to read the download status bank.
        # Unknown future adapter settings conservatively invalidate the grant.
        def monitoring_policy(value):
            return json.dumps({k:v for k,v in value.items() if k != "import_mapping"},sort_keys=True)
        monitoring_changed = authorization_changed or monitoring_policy(new_policy) != monitoring_policy(old_policy)
        if monitoring_changed:
            _purge_shared_observation(db,service_id)
        if target_changed:
            db.execute("DELETE FROM browser_service_bindings WHERE service_id=?", (service_id,))
        if reset:
            db.execute("DELETE FROM service_user_credentials WHERE service_id=?", (service_id,))
            db.execute("""UPDATE services SET shared_credentials_ciphertext=NULL, credentials_ciphertext=NULL
                          WHERE id=?""", (service_id,))
        db.execute(f"""
            UPDATE services SET name=?, icon=?, adapter_id=?, base_url=?, public_url=?, visibility=?,
                allowed_groups_json=?, settings_json=?, credential_mode=?, updated_at=?, revision=?, sso_revision=?, download_revision=?,
                {_CLEAR_HEALTH} WHERE id=?
        """, (name, icon, merged["adapter_id"], base_url, public_url, visibility,
              json.dumps(groups), json.dumps(settings, ensure_ascii=False), credential_mode, now, revision,
              revision if authorization_changed else row["sso_revision"],
              revision if monitoring_changed else row["download_revision"], service_id))
        _audit(db, actor_id, "service.update", service_id, {"visibility": visibility,
               "credential_mode": credential_mode, "credentials_reset": reset})
        row = db.execute(_SCOPED_SERVICES + " WHERE services.id=?", (actor_id,service_id)).fetchone()
    return _row(row)


def _credential_slot(db: sqlite3.Connection, service: sqlite3.Row, user_id: str) -> tuple[str | None, str]:
    if service["credential_mode"] == "shared":
        return service["shared_credentials_ciphertext"], "shared"
    row = db.execute("SELECT credentials_ciphertext FROM service_user_credentials WHERE service_id=? AND user_id=?",
                     (service["id"], user_id)).fetchone()
    return (row["credentials_ciphertext"] if row else None), "user:" + user_id


def _decode_credentials(ciphertext: str, service_id: str, scope: str) -> dict[str, str]:
    try:
        raw = _box("service:" + service_id + ":" + scope).decrypt(ciphertext.encode("ascii"))
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("invalid stored credential shape")
    except (InvalidToken, ValueError, AttributeError):
        raise CredentialUnreadable("服务凭据无法解密；请检查 SERVICE_ENCRYPTION_KEY") from None
    return value


def save_credentials(service_id: str, user_id: str, credentials: Any, actor_id: str,
                     *, expected_revision: int | None = None) -> int | bool:
    clean = _clean_credentials(credentials); now = int(time.time())
    with closing(_connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        service = db.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
        if not service: return False
        if expected_revision is not None and _user_revision(db, service, user_id) != expected_revision:
            raise ServiceChanged("服务已变更，请刷新后重新填写凭据")
        adapter_id = service["adapter_id"]
        _validate_credential_combination(adapter_id, clean, get_manifest(adapter_id) or {}, verify=False)
        if adapter_id == "jellyfin" and "resume_token" in clean and service["credential_mode"] != "per-user":
            raise ValueError("续播授权只允许个人账号")
        if adapter_id == "webmusic" and service["credential_mode"] != "per-user" and any(k in clean for k in music_grants.TOKEN_KEYS):
            raise ValueError("原生播放授权只允许个人账号")
        existing, scope = _credential_slot(db, service, user_id)
        if existing is not None:
            # Check only the target slot, before replacing or clearing it in this write transaction.
            _decode_credentials(existing, service_id, scope)
        if service["credential_mode"] == "shared":
            encrypted = _encrypt_credentials(clean, service_id, scope) if clean else None
            db.execute("UPDATE services SET shared_credentials_ciphertext=? WHERE id=?", (encrypted, service_id))
            _audit(db, actor_id, "service.credentials.shared", service_id)
        else:
            if clean:
                encrypted = _encrypt_credentials(clean, service_id, scope)
                db.execute("""
                    INSERT INTO service_user_credentials(service_id,user_id,credentials_ciphertext,created_at,updated_at)
                    VALUES (?,?,?,?,?) ON CONFLICT(service_id,user_id) DO UPDATE SET
                    credentials_ciphertext=excluded.credentials_ciphertext, updated_at=excluded.updated_at
                """, (service_id, user_id, encrypted, now, now))
            else:
                db.execute("DELETE FROM service_user_credentials WHERE service_id=? AND user_id=?", (service_id, user_id))
            _audit(db, actor_id, "service.credentials.user", service_id, {"user_id": user_id})
        new_rev = _next_revision(db, service)
        if service["credential_mode"] == "shared":
            _purge_shared_observation(db,service_id)
            db.execute(f"UPDATE services SET revision=?, download_revision=?, updated_at=?, {_CLEAR_HEALTH} WHERE id=?", (new_rev, new_rev, now, service_id))
        else:
            db.execute("""INSERT INTO service_credential_epochs(service_id,user_id,epoch) VALUES(?,?,?)
                          ON CONFLICT(service_id,user_id) DO UPDATE SET epoch=excluded.epoch""", (service_id,user_id,new_rev))
    return new_rev


def delete_credentials(service_id: str, user_id: str, actor_id: str,
                       *, expected_revision: int | None = None) -> bool:
    return bool(save_credentials(service_id, user_id, {}, actor_id, expected_revision=expected_revision))


def _load_service_slot(service_id: str, user_id: str | None,
                       expected_revision: int | None, *, native: bool = False, jellyfin_resume: bool = False) -> dict[str, str]:
    # Same transaction snapshot for revision, mode and ciphertext.
    with closing(_connect()) as db, db:
        db.execute("BEGIN")
        service = db.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
        if not service: return {}
        if expected_revision is not None and _user_revision(db, service, user_id) != expected_revision:
            raise ServiceChanged("服务已变更，请重新采集")
        if jellyfin_resume and (service["adapter_id"] != "jellyfin" or service["credential_mode"] != "per-user"): return {}
        if native and (service["adapter_id"] != "webmusic" or service["credential_mode"] != "per-user"): return {}
        if service["credential_mode"] != "shared" and not user_id: return {}
        ciphertext, scope = _credential_slot(db, service, user_id or "")
    values = {} if ciphertext is None else _decode_credentials(ciphertext, service_id, scope)
    if service["adapter_id"] == "jellyfin":
        granted = values.pop("resume_token", None)
        if jellyfin_resume: return {"token": granted} if granted else {}
        if granted and service["credential_mode"] == "per-user": values["token"] = granted
    if service["adapter_id"] == "webmusic":
        native_values = {key: values.pop(key) for key in music_grants.PRIVATE_KEYS if key in values}
        if native: return native_values
    return values

def load_credentials(service_id: str, user_id: str | None = None,
                     *, expected_revision: int | None = None) -> dict[str, str]:
    return _load_service_slot(service_id, user_id, expected_revision)


def load_jellyfin_resume_token(service_id: str, user_id: str, *, expected_revision: int) -> str | None:
    return _load_service_slot(service_id, user_id, expected_revision, jellyfin_resume=True).get("token")


def load_music_access(service_id: str, user_id: str, *, expected_revision: int):
    return music_grants.access(_load_service_slot(service_id, user_id, expected_revision, native=True))


def load_music_native_token(service_id: str, user_id: str, *, expected_revision: int) -> str | None:
    return load_music_access(service_id,user_id,expected_revision=expected_revision)[0]


def _music_scope_token(service_id, user_id, revision, capability):
    token, granted = load_music_access(service_id,user_id,expected_revision=revision)
    return token if capability in granted else None


def load_music_library_token(service_id: str, user_id: str, *, expected_revision: int) -> str | None:
    return _music_scope_token(service_id,user_id,expected_revision,"library")


def load_music_favorite_token(service_id: str, user_id: str, *, expected_revision: int) -> str | None:
    return _music_scope_token(service_id,user_id,expected_revision,"favorite")


def load_music_plugin_token(service_id: str, user_id: str, *, expected_revision: int) -> str | None:
    return _music_scope_token(service_id,user_id,expected_revision,"plugin")


def _purge_shared_observation(db,service_id):
    db.execute("DELETE FROM panel_shared_download_grants WHERE service_id=?", (service_id,))
    db.execute("DELETE FROM panel_shared_download_events WHERE service_id=?", (service_id,))


def delete_service(service_id: str, actor_id: str) -> bool:
    with _connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM services WHERE id=?", (service_id,)).fetchone(): return False
        _purge_shared_observation(db,service_id)
        db.execute("DELETE FROM panel_game_favorites WHERE service_id=?", (service_id,))
        db.execute("DELETE FROM panel_collection_events WHERE service_id=?", (service_id,))
        db.execute("DELETE FROM service_credential_epochs WHERE service_id=?", (service_id,))
        db.execute("DELETE FROM service_favorites WHERE service_id=?", (service_id,))
        db.execute("DELETE FROM services WHERE id=?", (service_id,))
        db.execute("DELETE FROM service_user_credentials WHERE service_id=?", (service_id,))
        db.execute("DELETE FROM browser_service_bindings WHERE service_id=?", (service_id,))
        _audit(db, actor_id, "service.delete", service_id)
    return True

def record_health(service_id: str, result: dict[str, Any], *, expected_revision: int) -> dict[str, Any] | None:
    now = int(time.time())
    state = result["health_state"]
    reachable = result["reachable"]
    status = result.get("status_code")
    if type(status) is not int or not 100 <= status <= 599:
        status = None
    error = None if state in {"healthy", "unknown"} else state
    if state == "unhealthy" and not reachable:
        error = "service_unreachable"
    with _connect() as db:
        cursor = db.execute("""UPDATE services SET health_state=?, health_status_code=?, health_checked_at=?,
            health_last_success_at=CASE WHEN ? THEN ? ELSE health_last_success_at END, health_error=?, updated_at=?
            WHERE id=? AND revision=?""",
            (state, status, now, state == "healthy", now, error, now, service_id, expected_revision))
        if cursor.rowcount != 1:
            return None
        # Read our update inside the same transaction; never return a new revision's metadata.
        row = db.execute("""SELECT health_state, health_status_code, health_checked_at, health_last_success_at,
                         health_error FROM services WHERE id=?""", (service_id,)).fetchone()
        return _health_view(row)
