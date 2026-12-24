"""OIDC relying-party client and opaque server-side browser sessions."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken

from . import config

SESSION_COOKIE = "nas_panel_session"
FLOW_COOKIE = "nas_panel_oidc_flow"
FLOW_TTL = 300
_METADATA: dict[str, Any] | None = None
_METADATA_AT = 0.0
_JWKS: dict[str, Any] | None = None
_JWKS_AT = 0.0


class AuthError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def configuration_error() -> str | None:
    values = {
        "OIDC_ISSUER_URL": config.OIDC_ISSUER_URL,
        "OIDC_CLIENT_ID": config.OIDC_CLIENT_ID,
        "OIDC_CLIENT_SECRET": config.OIDC_CLIENT_SECRET,
        "OIDC_REDIRECT_URI": config.OIDC_REDIRECT_URI,
        "SESSION_SECRET": config.SESSION_SECRET,
    }
    missing = [key for key, value in values.items() if not value]
    if missing:
        return "缺少配置项：" + ", ".join(missing)
    if len(config.SESSION_SECRET.encode()) < 32:
        return "SESSION_SECRET 至少需要 32 字节随机值"
    try:
        issuer, redirect, public = map(urlsplit, (
            config.OIDC_ISSUER_URL, config.OIDC_REDIRECT_URI, config.PANEL_PUBLIC_ORIGIN
        ))
    except ValueError:
        return "OIDC 或面板公开地址不是有效 URL"
    if not issuer.scheme or not issuer.netloc or not redirect.scheme or not redirect.netloc or not public.scheme or not public.netloc:
        return "OIDC 与面板地址必须是有效的绝对 URL"
    if any(parsed.username or parsed.password or parsed.query or parsed.fragment for parsed in (issuer, redirect, public)):
        return "OIDC Issuer、回调及面板地址不允许包含凭据、查询参数或 URL 片段"
    if redirect.path != "/api/auth/callback":
        return "OIDC_REDIRECT_URI 必须精确指向 /api/auth/callback"
    if public.path not in ("", "/"):
        return "PANEL_PUBLIC_ORIGIN 只能填写面板域名根地址，不能包含路径"
    if (redirect.scheme, redirect.netloc) != (public.scheme, public.netloc):
        return "OIDC_REDIRECT_URI 必须与 PANEL_PUBLIC_ORIGIN 使用相同协议和主机"
    if "openid" not in config.OIDC_SCOPES:
        return "OIDC_SCOPES 必须包含 openid"
    if config.OIDC_GROUPS_CLAIM and config.OIDC_GROUPS_CLAIM not in config.OIDC_SCOPES:
        return f"OIDC_SCOPES 必须包含用户组 Scope：{config.OIDC_GROUPS_CLAIM}"
    if not config.OIDC_ADMIN_GROUPS:
        return "缺少 OIDC_ADMIN_GROUPS：请明确配置身份提供商中的 NAS Panel 管理员组"
    if config.OIDC_TOKEN_AUTH_METHOD not in ("client_secret_basic", "client_secret_post"):
        return "OIDC_TOKEN_AUTH_METHOD 仅支持 client_secret_basic 或 client_secret_post"
    local = {"localhost", "127.0.0.1", "::1"}
    for parsed in (issuer, redirect, public):
        if parsed.scheme != "https" and not (config.OIDC_ALLOW_INSECURE_HTTP and parsed.hostname in local):
            return "生产环境必须使用 HTTPS；仅本机开发可显式允许 HTTP"
    if public.scheme == "https" and not config.SESSION_COOKIE_SECURE:
        return "HTTPS 部署必须启用 SESSION_COOKIE_SECURE"
    if config.OIDC_POST_LOGOUT_REDIRECT_URI:
        try:
            post_logout = urlsplit(config.OIDC_POST_LOGOUT_REDIRECT_URI)
        except ValueError:
            return "OIDC_POST_LOGOUT_REDIRECT_URI 不是有效 URL"
        if (post_logout.scheme, post_logout.netloc) != (public.scheme, public.netloc):
            return "OIDC_POST_LOGOUT_REDIRECT_URI 必须与面板使用相同协议和主机"
        if post_logout.username or post_logout.password or post_logout.fragment:
            return "OIDC_POST_LOGOUT_REDIRECT_URI 不允许包含凭据或片段"
        if post_logout.scheme != "https" and not (config.OIDC_ALLOW_INSECURE_HTTP and post_logout.hostname in local):
            return "OIDC_POST_LOGOUT_REDIRECT_URI 必须使用 HTTPS"
    return None


def is_configured() -> bool:
    return configuration_error() is None


def origin_allowed(origin: str | None) -> bool:
    expected = config.PANEL_PUBLIC_ORIGIN.rstrip("/")
    return bool(origin and expected and hmac.compare_digest(origin.rstrip("/"), expected))


def _hash(value: str) -> str:
    # A server-side pepper means a database-only leak is insufficient to replay a session.
    return hmac.new(config.SESSION_SECRET.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


def _token_cipher() -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(config.SESSION_SECRET.encode("utf-8")).digest())
    return Fernet(key)


@contextmanager
def _db(*, read_only: bool = False):
    if read_only:
        uri = f"{config.AUTH_DB_PATH.absolute().as_uri()}?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=0.075)
    else:
        db = sqlite3.connect(str(config.AUTH_DB_PATH), timeout=10)
    db.row_factory = sqlite3.Row
    try:
        yield db
        if not read_only:
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def initialize_store() -> None:
    path: Path = config.AUTH_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    with _db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS auth_sessions (token_hash TEXT PRIMARY KEY, user_json TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, id_token_ciphertext TEXT)")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(auth_sessions)").fetchall()}
        if "id_token_ciphertext" not in columns:
            db.execute("ALTER TABLE auth_sessions ADD COLUMN id_token_ciphertext TEXT")
        if "bridge_identity_ciphertext" not in columns:
            db.execute("ALTER TABLE auth_sessions ADD COLUMN bridge_identity_ciphertext TEXT")
        db.execute("CREATE TABLE IF NOT EXISTS oidc_flows (state_hash TEXT PRIMARY KEY, nonce TEXT NOT NULL, verifier TEXT NOT NULL, next_path TEXT NOT NULL, created_at INTEGER NOT NULL)")
        db.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (int(time.time()),))
        db.execute("DELETE FROM oidc_flows WHERE created_at <= ?", (int(time.time()) - FLOW_TTL,))
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _bridge_identity_cipher() -> Fernet:
    key = hmac.new(config.SESSION_SECRET.encode("utf-8"), b"panel-bridge-identity-v1",
                   hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def bridge_identity_from_verified_claims(claims: dict[str, Any]) -> dict[str, str] | None:
    """No fallback from email, name, group, or subject to a proxy username."""
    issuer, subject, username = (claims.get(k) for k in ("iss", "sub", "preferred_username"))
    if (not isinstance(issuer, str) or not issuer or issuer != config.OIDC_ISSUER_URL
            or not isinstance(subject, str) or not subject or len(subject) > 1024
            or not isinstance(username, str) or not username or len(username) > 160
            or any(ord(c) < 33 or ord(c) == 127 for c in username)):
        return None
    return {"issuer": issuer, "subject": subject, "preferred_username": username}


def create_session(user: dict[str, Any], id_token: str, *,
                   verified_bridge_identity: dict[str, str] | None = None) -> str:
    token = secrets.token_urlsafe(48)
    now = int(time.time())
    encrypted_id_token = _token_cipher().encrypt(id_token.encode("utf-8")).decode("ascii")
    digest = _hash(token)
    encrypted_identity = None
    if verified_bridge_identity is not None:
        identity = bridge_identity_from_verified_claims({
            "iss": verified_bridge_identity.get("issuer"), "sub": verified_bridge_identity.get("subject"),
            "preferred_username": verified_bridge_identity.get("preferred_username")
        })
        if identity is not None:
            uid = hashlib.sha256((identity["issuer"] + "\x00" + identity["subject"]).encode()).hexdigest()
            if uid == user.get("id") and identity["preferred_username"] == user.get("username"):
                encrypted_identity = _bridge_identity_cipher().encrypt(
                    json.dumps({**identity,"session":digest}).encode("utf-8")).decode("ascii")
    with _db() as db:
        db.execute(
            """INSERT INTO auth_sessions
               (token_hash, user_json, created_at, expires_at, id_token_ciphertext, bridge_identity_ciphertext)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (digest, json.dumps(user, ensure_ascii=False), now, now + config.SESSION_TTL_SECONDS,
             encrypted_id_token, encrypted_identity),
        )
    return token


def session_bridge_identity_by_digest(digest: str) -> dict[str, str] | None:
    """Internal only: encrypted OIDC subject evidence for a current session.

    Existing/legacy sessions or OIDC providers with no exact verified username
    do not have a bridge identity. They continue to work normally in Panel.
    """
    user = session_user_by_digest(digest)
    if user is None:
        return None
    with _db(read_only=True) as db:
        row = db.execute("""SELECT bridge_identity_ciphertext,expires_at FROM auth_sessions
                            WHERE token_hash=?""", (digest,)).fetchone()
    if not row or not row["bridge_identity_ciphertext"] or row["expires_at"] <= int(time.time()):
        return None
    try:
        raw = json.loads(_bridge_identity_cipher().decrypt(row["bridge_identity_ciphertext"].encode("ascii")))
        if not isinstance(raw, dict) or raw.get("session") != digest:
            return None
        identity = bridge_identity_from_verified_claims({"iss":raw.get("issuer"),"sub":raw.get("subject"),
                        "preferred_username":raw.get("preferred_username")})
        if identity is None:
            return None
        uid = hashlib.sha256((identity["issuer"] + "\x00" + identity["subject"]).encode()).hexdigest()
        return identity if uid == user.get("id") and identity["preferred_username"] == user.get("username") else None
    except (InvalidToken, ValueError, TypeError, AttributeError):
        return None


def session_logout_hint(token: str | None) -> str | None:
    if not token or len(token) > 256:
        return None
    with _db() as db:
        row = db.execute(
            "SELECT id_token_ciphertext, expires_at FROM auth_sessions WHERE token_hash = ?",
            (_hash(token),),
        ).fetchone()
    if not row or not row["id_token_ciphertext"] or int(row["expires_at"]) <= int(time.time()):
        return None
    try:
        return _token_cipher().decrypt(row["id_token_ciphertext"].encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError, ValueError):
        return None


async def end_session_url(token: str | None) -> str | None:
    id_token = session_logout_hint(token)
    if not id_token:
        return None
    meta = await metadata()
    endpoint = meta.get("end_session_endpoint")
    if not endpoint:
        return None
    if not _https_url(endpoint):
        raise AuthError("oidc_logout_endpoint_invalid", "OIDC 登出端点不是安全的 HTTPS 地址", 502)
    redirect_uri = config.OIDC_POST_LOGOUT_REDIRECT_URI or config.PANEL_PUBLIC_ORIGIN
    return endpoint + "?" + urlencode({
        "id_token_hint": id_token,
        "client_id": config.OIDC_CLIENT_ID,
        "post_logout_redirect_uri": redirect_uri,
    })


def session_user(token: str | None, *, read_only: bool = False) -> dict[str, Any] | None:
    if not token or len(token) > 256:
        return None
    return session_user_by_digest(_hash(token), read_only=read_only)


def session_user_by_digest(digest: str, *, read_only: bool = True) -> dict[str, Any] | None:
    """Internal lookup for an already authenticated, opaque server-side capability.

    The peppered database digest is not accepted by any browser API. No token,
    identity proof or secret should be returned to an untrusted caller.
    """
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        return None
    now = int(time.time())
    with _db(read_only=read_only) as db:
        row = db.execute("SELECT user_json, expires_at FROM auth_sessions WHERE token_hash=?", (digest,)).fetchone()
        if not row:
            return None
        if int(row["expires_at"]) <= now:
            if not read_only:
                db.execute("DELETE FROM auth_sessions WHERE token_hash=?", (digest,))
            return None
    try:
        user = json.loads(row["user_json"])
    except (TypeError, json.JSONDecodeError):
        return None
    return user if isinstance(user, dict) and user.get("id") else None


ACTIVITY_USER_PAGE = 16


def activity_observer_sessions(after: str = "", include_after: bool = False) -> list[tuple[str, dict]]:
    """Page distinct live principals, not the newest N browser sessions."""
    with _db(read_only=True) as db:
        rows = db.execute("""
            WITH live AS (
                SELECT token_hash,user_json,created_at,
                       CASE WHEN json_valid(user_json) THEN json_extract(user_json,'$.id') END AS uid
                FROM auth_sessions WHERE expires_at > ?
            ), ranked AS (
                SELECT token_hash,user_json,uid,ROW_NUMBER() OVER (
                    PARTITION BY uid ORDER BY created_at DESC,token_hash
                ) AS rank FROM live
                WHERE typeof(uid)='text' AND uid<>'' AND (uid>? OR (? AND uid=?))
            ) SELECT token_hash,user_json FROM ranked WHERE rank=1 ORDER BY uid LIMIT ?
        """, (int(time.time()), after, include_after, after, ACTIVITY_USER_PAGE)).fetchall()
    return [(str(row["token_hash"]), json.loads(row["user_json"])) for row in rows]


def activity_observer_session_valid(digest:str,user:dict) -> bool:
    with _db(read_only=True) as db:
        row=db.execute("SELECT user_json,expires_at FROM auth_sessions WHERE token_hash=?",(digest,)).fetchone()
    if not row or int(row["expires_at"])<=int(time.time()):return False
    try:return json.loads(row["user_json"])==user
    except (TypeError,json.JSONDecodeError):return False


def revoke_session(token: str | None) -> None:
    if token and len(token) <= 256:
        with _db() as db:
            db.execute("DELETE FROM auth_sessions WHERE token_hash=?", (_hash(token),))


def _save_flow(state: str, nonce: str, verifier: str, next_path: str) -> None:
    now = int(time.time())
    with _db() as db:
        db.execute("DELETE FROM oidc_flows WHERE created_at <= ?", (now - FLOW_TTL,))
        db.execute("INSERT INTO oidc_flows VALUES (?, ?, ?, ?, ?)", (_hash(state), nonce, verifier, next_path, now))


def _consume_flow(state: str) -> dict[str, Any] | None:
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT nonce, verifier, next_path, created_at FROM oidc_flows WHERE state_hash=?", (_hash(state),)).fetchone()
        if row:
            db.execute("DELETE FROM oidc_flows WHERE state_hash=?", (_hash(state),))
    if not row or int(row["created_at"]) < int(time.time()) - FLOW_TTL:
        return None
    return dict(row)


def _https_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    local = {"localhost", "127.0.0.1", "::1"}
    if parsed.username or parsed.password or parsed.fragment:
        return False
    return bool(parsed.netloc and (
        parsed.scheme == "https"
        or (config.OIDC_ALLOW_INSECURE_HTTP and parsed.scheme == "http" and parsed.hostname in local)
    ))


async def metadata(force: bool = False) -> dict[str, Any]:
    global _METADATA, _METADATA_AT
    if _METADATA and not force and time.monotonic() - _METADATA_AT < 600:
        return _METADATA
    discovery = config.OIDC_DISCOVERY_URL or config.OIDC_ISSUER_URL.rstrip("/") + "/.well-known/openid-configuration"
    if not _https_url(discovery):
        raise AuthError("oidc_discovery_invalid", "OIDC Discovery 地址必须使用 HTTPS", 503)
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            response = await client.get(discovery, headers={"Accept": "application/json"})
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError):
        raise AuthError("oidc_provider_unavailable", "无法读取身份提供商的 OIDC Discovery 文档", 502)
    if not isinstance(data, dict) or data.get("issuer") != config.OIDC_ISSUER_URL:
        raise AuthError("oidc_issuer_mismatch", "OIDC Discovery 返回的 issuer 与配置不一致", 502)
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not _https_url(data.get(key)):
            raise AuthError("oidc_metadata_invalid", f"OIDC Discovery 缺少有效的 {key}", 502)
    if data.get("end_session_endpoint") and not _https_url(data["end_session_endpoint"]):
        raise AuthError("oidc_metadata_invalid", "OIDC end_session_endpoint 不是安全的 HTTPS 地址", 502)
    if data.get("userinfo_endpoint") and not _https_url(data["userinfo_endpoint"]):
        raise AuthError("oidc_metadata_invalid", "OIDC userinfo_endpoint 不是安全的 HTTPS 地址", 502)
    _METADATA, _METADATA_AT = data, time.monotonic()
    return data


async def jwks(meta: dict[str, Any], force: bool = False) -> dict[str, Any]:
    global _JWKS, _JWKS_AT
    if _JWKS and not force and time.monotonic() - _JWKS_AT < 600:
        return _JWKS
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            response = await client.get(meta["jwks_uri"], headers={"Accept": "application/json"})
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError):
        raise AuthError("oidc_jwks_unavailable", "无法读取身份提供商的签名公钥", 502)
    if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
        raise AuthError("oidc_jwks_invalid", "身份提供商返回的 JWKS 格式无效", 502)
    _JWKS, _JWKS_AT = data, time.monotonic()
    return data


def build_user(claims: dict[str, Any]) -> dict[str, Any]:
    issuer, subject = str(claims.get("iss") or ""), str(claims.get("sub") or "")
    if not issuer or not subject:
        raise AuthError("oidc_subject_missing", "身份提供商没有返回有效的用户标识", 401)
    raw_groups = claims.get(config.OIDC_GROUPS_CLAIM, [])
    if isinstance(raw_groups, str):
        raw_groups = [raw_groups]
    groups = [str(item) for item in raw_groups[:100] if isinstance(item, (str, int))] if isinstance(raw_groups, list) else []
    role = "admin" if set(groups).intersection(config.OIDC_ADMIN_GROUPS) else "member"
    username = claims.get("preferred_username") or claims.get("name") or claims.get("email") or subject
    email = claims.get("email") if claims.get("email_verified") is True else None
    return {
        "id": hashlib.sha256((issuer + "\x00" + subject).encode()).hexdigest(),
        "username": str(username)[:160],
        "name": str(claims.get("name") or username)[:160],
        "email": str(email)[:254] if email else None,
        "groups": groups,
        "role": role,
    }


async def validate_id_token(token: str, nonce: str, meta: dict[str, Any]) -> dict[str, Any]:
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise AuthError("oidc_id_token_invalid", "ID Token 格式无效", 401)
    alg = header.get("alg")
    allowed = set(config.OIDC_ALLOWED_ALGORITHMS).intersection(meta.get("id_token_signing_alg_values_supported") or config.OIDC_ALLOWED_ALGORITHMS)
    if not alg or alg == "none" or alg not in allowed:
        raise AuthError("oidc_algorithm_rejected", "ID Token 签名算法不在允许列表内", 401)
    keys = await jwks(meta)
    kid = header.get("kid")
    candidates = [item for item in keys["keys"] if (not kid or item.get("kid") == kid) and item.get("use", "sig") == "sig" and (not item.get("alg") or item.get("alg") == alg)]
    if len(candidates) != 1:
        keys = await jwks(meta, force=True)
        candidates = [item for item in keys["keys"] if (not kid or item.get("kid") == kid) and item.get("use", "sig") == "sig" and (not item.get("alg") or item.get("alg") == alg)]
    if len(candidates) != 1:
        raise AuthError("oidc_key_missing", "找不到匹配的 OIDC 签名公钥", 401)
    try:
        key = jwt.PyJWK.from_dict(candidates[0], algorithm=alg).key
        claims = jwt.decode(
            token, key, algorithms=[alg], audience=config.OIDC_CLIENT_ID,
            issuer=config.OIDC_ISSUER_URL, leeway=60,
            options={"require":["exp","iat","iss","sub","aud"],"verify_signature":True,"verify_exp":True,"verify_iat":True,"verify_iss":True,"verify_aud":True},
        )
    except jwt.PyJWTError:
        raise AuthError("oidc_id_token_invalid", "ID Token 签名或标准声明验证失败", 401)
    if not hmac.compare_digest(str(claims.get("nonce") or ""), nonce):
        raise AuthError("oidc_nonce_mismatch", "OIDC nonce 校验失败", 401)
    if claims.get("azp") and claims["azp"] != config.OIDC_CLIENT_ID:
        raise AuthError("oidc_client_mismatch", "ID Token 授权方与客户端不匹配", 401)
    audiences = claims.get("aud")
    if isinstance(audiences, list) and len(audiences) > 1 and claims.get("azp") != config.OIDC_CLIENT_ID:
        raise AuthError("oidc_client_mismatch", "多受众 ID Token 必须包含匹配的 azp", 401)
    return claims


async def fetch_userinfo(meta: dict[str, Any], access_token: str) -> dict[str, Any]:
    endpoint = meta.get("userinfo_endpoint")
    if not _https_url(endpoint):
        raise AuthError("oidc_userinfo_endpoint_missing", "OIDC Discovery 没有提供安全的 UserInfo 端点", 502)
    if not isinstance(access_token, str) or not access_token or len(access_token) > 16384 or any(char.isspace() for char in access_token):
        raise AuthError("oidc_access_token_invalid", "身份提供商没有返回有效的 Access Token", 401)
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            response = await client.get(
                endpoint,
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError):
        raise AuthError("oidc_userinfo_unavailable", "无法从身份提供商读取用户资料与用户组", 502)
    if not isinstance(data, dict) or not isinstance(data.get("sub"), str):
        raise AuthError("oidc_userinfo_invalid", "身份提供商返回的 UserInfo 格式无效", 502)
    return data


def merge_userinfo_claims(id_claims: dict[str, Any], userinfo: dict[str, Any]) -> dict[str, Any]:
    # OIDC requires UserInfo.sub to match the validated ID Token sub. Keep issuer,
    # subject, audience, and other protocol claims anchored to the verified ID Token.
    if not hmac.compare_digest(str(id_claims.get("sub") or ""), str(userinfo.get("sub") or "")):
        raise AuthError("oidc_userinfo_subject_mismatch", "UserInfo 与 ID Token 的用户标识不一致", 401)
    merged = dict(id_claims)
    protected = {"iss", "sub", "aud", "azp", "nonce", "exp", "iat", "nbf", "auth_time",
                 "at_hash", "c_hash", "sid", "acr", "amr", "jti"}
    allowed = {"name", "preferred_username", "email", "email_verified", "picture", config.OIDC_GROUPS_CLAIM}
    merged.update({key: value for key, value in userinfo.items() if key in allowed - protected})
    # Never combine a changed email with verification of a different address.
    if "email" in userinfo and "email_verified" not in userinfo:
        merged["email_verified"] = False
    elif "email" not in userinfo:
        if "email_verified" in id_claims:
            merged["email_verified"] = id_claims["email_verified"]
        else:
            merged.pop("email_verified", None)
    return merged


async def begin_login(next_path: str = "/") -> tuple[str, str]:
    error = configuration_error()
    if error:
        raise AuthError("oidc_not_configured", error, 503)
    meta = await metadata()
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    if not next_path.startswith("/") or next_path.startswith("//") or "\\" in next_path:
        next_path = "/"
    _save_flow(state, nonce, verifier, next_path)
    params = {
        "client_id": config.OIDC_CLIENT_ID, "response_type": "code",
        "redirect_uri": config.OIDC_REDIRECT_URI, "scope": " ".join(config.OIDC_SCOPES),
        "state": state, "nonce": nonce, "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return meta["authorization_endpoint"] + "?" + urlencode(params), state


async def finish_login(code: str, state: str, state_cookie: str | None) -> tuple[dict[str, Any], str, str, dict[str, str] | None]:
    if not code or not state or not state_cookie or not hmac.compare_digest(state, state_cookie):
        raise AuthError("oidc_state_invalid", "登录状态校验失败，请重新登录", 400)
    flow = _consume_flow(state)
    if not flow:
        raise AuthError("oidc_state_expired", "登录流程已过期或已使用，请重新登录", 400)
    meta = await metadata()
    form = {"grant_type":"authorization_code","code":code,"redirect_uri":config.OIDC_REDIRECT_URI,"code_verifier":flow["verifier"]}
    auth = None
    if config.OIDC_TOKEN_AUTH_METHOD == "client_secret_basic":
        auth = (config.OIDC_CLIENT_ID, config.OIDC_CLIENT_SECRET)
    elif config.OIDC_TOKEN_AUTH_METHOD == "client_secret_post":
        form.update({"client_id":config.OIDC_CLIENT_ID,"client_secret":config.OIDC_CLIENT_SECRET})
    else:
        raise AuthError("oidc_auth_method_invalid", "仅支持 client_secret_basic 或 client_secret_post", 503)
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.post(meta["token_endpoint"], data=form, auth=auth, headers={"Accept":"application/json"})
            response.raise_for_status()
            tokens = response.json()
    except (httpx.HTTPError, ValueError):
        raise AuthError("oidc_token_exchange_failed", "与身份提供商交换登录凭据失败", 502)
    id_token = tokens.get("id_token") if isinstance(tokens, dict) else None
    if not isinstance(id_token, str) or not id_token:
        raise AuthError("oidc_id_token_missing", "身份提供商没有返回 ID Token", 401)
    claims = await validate_id_token(id_token, flow["nonce"], meta)
    if meta.get("userinfo_endpoint"):
        access_token = tokens.get("access_token") if isinstance(tokens, dict) else None
        userinfo = await fetch_userinfo(meta, access_token)
        claims = merge_userinfo_claims(claims, userinfo)
    return build_user(claims), flow["next_path"], id_token, bridge_identity_from_verified_claims(claims)


def cookie_options() -> dict[str, Any]:
    return {"httponly":True,"secure":config.SESSION_COOKIE_SECURE,"samesite":"lax","path":"/"}


def set_session_cookie(response: Any, token: str) -> None:
    response.set_cookie(SESSION_COOKIE, token, max_age=config.SESSION_TTL_SECONDS, **cookie_options())


def set_flow_cookie(response: Any, state: str) -> None:
    response.set_cookie(FLOW_COOKIE, state, max_age=FLOW_TTL, **cookie_options())


def clear_cookies(response: Any) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=config.SESSION_COOKIE_SECURE, httponly=True, samesite="lax")
    response.delete_cookie(FLOW_COOKIE, path="/", secure=config.SESSION_COOKIE_SECURE, httponly=True, samesite="lax")
