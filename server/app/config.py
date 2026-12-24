"""Environment configuration for the NAS Panel backend."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _csv(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


PORT = _int("PORT", 8788)
APP_ENV = os.getenv("APP_ENV", "production").strip().lower()
PANEL_TOKEN = ""  # Deprecated. Static shared Bearer tokens are not user authentication.

OIDC_ISSUER_URL = os.getenv("OIDC_ISSUER_URL", "").strip()
OIDC_DISCOVERY_URL = os.getenv("OIDC_DISCOVERY_URL", "").strip()
OIDC_CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "").strip()
OIDC_CLIENT_SECRET = os.getenv("OIDC_CLIENT_SECRET", "").strip()
OIDC_REDIRECT_URI = os.getenv("OIDC_REDIRECT_URI", "").strip()
try:
    _redirect = urlsplit(OIDC_REDIRECT_URI) if OIDC_REDIRECT_URI else None
except ValueError:
    _redirect = None
_origin_default = f"{_redirect.scheme}://{_redirect.netloc}" if _redirect and _redirect.scheme and _redirect.netloc else ""
PANEL_PUBLIC_ORIGIN = os.getenv("PANEL_PUBLIC_ORIGIN", _origin_default).strip().rstrip("/")
OIDC_POST_LOGOUT_REDIRECT_URI = os.getenv("OIDC_POST_LOGOUT_REDIRECT_URI", PANEL_PUBLIC_ORIGIN).strip()
OIDC_SCOPES = _csv("OIDC_SCOPES", "openid,profile,email,groups")
OIDC_GROUPS_CLAIM = os.getenv("OIDC_GROUPS_CLAIM", "groups").strip() or "groups"
OIDC_ADMIN_GROUPS = _csv("OIDC_ADMIN_GROUPS")
AUTHELIA_COOKIE_DOMAIN = os.getenv("AUTHELIA_COOKIE_DOMAIN", "").strip().lower()
UPSTREAM_ALLOWED_CIDRS = _csv("UPSTREAM_ALLOWED_CIDRS")
UPSTREAM_ALLOW_HTTP_CREDENTIALS = os.getenv("UPSTREAM_ALLOW_HTTP_CREDENTIALS", "0").strip().lower() in ("1", "true", "yes")
OIDC_TOKEN_AUTH_METHOD = os.getenv("OIDC_TOKEN_AUTH_METHOD", "client_secret_basic").strip()
OIDC_ALLOWED_ALGORITHMS = _csv("OIDC_ALLOWED_ALGORITHMS", "RS256,ES256,PS256,EdDSA")
OIDC_ALLOW_INSECURE_HTTP = os.getenv("OIDC_ALLOW_INSECURE_HTTP", "0").strip().lower() in ("1", "true", "yes")

SESSION_SECRET = os.getenv("SESSION_SECRET", "").strip()
SERVICE_ENCRYPTION_KEY = os.getenv("SERVICE_ENCRYPTION_KEY", "").strip()
SESSION_TTL_SECONDS = max(300, min(_int("SESSION_TTL_SECONDS", 43200), 604800))
SESSION_COOKIE_NAME = "nas_panel_session"
_secure_env = os.getenv("SESSION_COOKIE_SECURE", "auto").strip().lower()
SESSION_COOKIE_SECURE = (
    _secure_env in ("1", "true", "yes")
    if _secure_env != "auto"
    else PANEL_PUBLIC_ORIGIN.startswith("https://")
)

HOST_METRICS_FILE = os.getenv("HOST_METRICS_FILE", "").strip()  # deployment-only, never a page-supplied path
DOCKER_SNAPSHOT_FILE = os.getenv("DOCKER_SNAPSHOT_FILE", "").strip()
_snapshot_enable_raw = os.getenv("DOCKER_SNAPSHOT_ENABLE", "").strip().lower()
DOCKER_SNAPSHOT_ENABLE_EXPLICIT = bool(_snapshot_enable_raw)
DOCKER_SNAPSHOT_ENABLE = (
    _snapshot_enable_raw not in ("0", "false", "no")
    if DOCKER_SNAPSHOT_ENABLE_EXPLICIT
    else bool(DOCKER_SNAPSHOT_FILE)
)
_sock = os.getenv("DOCKER_SOCK", "").strip()
DOCKER_SOCK = "" if _sock.lower() in ("", "none", "0") else _sock
# Optional host/protocol template for Docker WebUI association. It only prefills
# the admin form; it never probes or registers a service.
DOCKER_WEBUI_HOST = os.getenv("DOCKER_WEBUI_HOST", "").strip()
_docker_webui_scheme = os.getenv("DOCKER_WEBUI_SCHEME", "").strip().lower()
DOCKER_WEBUI_SCHEME = _docker_webui_scheme if _docker_webui_scheme in ("http", "https") else ""

# Optional, explicit deployment bundle for administrator-triggered SSO apply.
# Empty/disabled by default: previews remain dry-run and never touch external config.
SSO_DEPLOYMENT_ROOT = os.getenv("SSO_DEPLOYMENT_ROOT", "").strip()
SSO_APPLY_ENABLED = os.getenv("SSO_APPLY_ENABLED", "0").strip().lower() in ("1", "true", "yes")

DOWNLOAD_ACTIVITY_BACKGROUND = os.getenv("DOWNLOAD_ACTIVITY_BACKGROUND", "0").strip().lower() in ("1","true","yes")
METRICS_HISTORY_ENABLE = os.getenv("METRICS_HISTORY_ENABLE", "1").strip().lower() not in ("0", "false", "no")
NET_CAP = _float("NET_CAP", 125.0)
NET_INTERFACES = tuple(dict.fromkeys(name.strip() for name in os.getenv("NET_INTERFACES", "").split(",") if name.strip()))
STORAGE_MOUNTS = tuple(dict.fromkeys(
    os.path.normpath(path.strip()) for path in os.getenv("STORAGE_MOUNTS", "").split(",") if path.strip()
))
SOC_TEMP_FILE = os.getenv("SOC_TEMP_FILE", "").strip()
SOC_TEMP_UNIT = os.getenv("SOC_TEMP_UNIT", "auto").strip().lower() or "auto"
RAID_LABEL = os.getenv("RAID_LABEL", "").strip()
CACHE_MS = _int("CACHE_MS", 1200)
SNAPSHOT_INTERVAL = max(1, _int("SNAPSHOT_INTERVAL", 3))
PANEL_COLLECTION_BUDGET = max(0.1, min(_float("PANEL_COLLECTION_BUDGET", 1.5), 15))
UPSTREAM_CONCURRENCY = max(1, min(_int("UPSTREAM_CONCURRENCY", 6), 32))
UPSTREAM_STARTS_PER_SECOND = max(1, min(_int("UPSTREAM_STARTS_PER_SECOND", 12), 100))

ZIWEI_API = os.getenv("ZIWEI_API", "").strip().rstrip("/")
ZIWEI_DATE = os.getenv("ZIWEI_DATE", "").strip()
ZIWEI_HOUR = _int("ZIWEI_HOUR", 7)
ZIWEI_GENDER = os.getenv("ZIWEI_GENDER", "男").strip()
ZIWEI_SIHUA = os.getenv("ZIWEI_SIHUA", "feixing").strip()

WEATHER_LAT = _float("WEATHER_LAT", 22.54)
WEATHER_LON = _float("WEATHER_LON", 114.06)
WEATHER_CITY = os.getenv("WEATHER_CITY", "Shenzhen, CN").strip()
WEATHER_ENABLE = os.getenv("WEATHER_ENABLE", "1").strip().lower() not in ("0", "false", "no")
UPDATES_ENABLE = os.getenv("UPDATES_ENABLE", "1").strip().lower() not in ("0", "false", "no")

ESDE_ROOT = os.getenv("ESDE_ROOT", "").strip()

DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
AUTH_DB_PATH = Path(os.getenv("AUTH_DB_PATH", "").strip() or str(DATA_DIR / "auth.sqlite3")).expanduser()
WEB_DIST = BASE_DIR.parent / "web" / "dist"
