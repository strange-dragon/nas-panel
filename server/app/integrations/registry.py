"""Built-in integration manifests; runtime adapters are enabled independently."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from .adapter_settings import settings_schema
from .plugin_registry import IntegrationPlugin, PluginRegistry


_MANIFESTS: tuple[dict[str, Any], ...] = (
    {
        "id": "generic-http",
        "name": "通用 Web 服务",
        "version": "1.0.0",
        "category": "general",
        "description": "任何可通过 HTTP(S) 访问的服务。提供连通性、健康状态和打开入口。",
        "implementation": "ready",
        "detection": ["http-title", "http-status"],
        "health_check": {"method": "GET", "path": "/", "expected_status": [200, 204, 301, 302, 401, 403]},
        "capabilities": ["health", "open"],
        "auth": {"modes": ["oidc", "trusted_proxy", "forward_auth", "local", "none"], "sso_guaranteed": False},
        "default_widgets": ["status", "open-link"],
        "default_access_policy": {"visibility": "admin", "allowed_groups": []},
        "credential_modes": ["per-user","shared"],
        "default_credential_mode": "per-user",
        "actions": [],
    },
    {
        "id": "rest-http",
        "name": "通用 REST 服务",
        "version": "1.0.0",
        "category": "general",
        "description": "管理员配置的只读 JSON GET 连接器，支持公开、独立 Bearer 或 Basic 凭据，固定路径和白名单标量映射。",
        "implementation": "ready",
        "detection": ["http-status"],
        "health_check": {"method": "GET", "path": "/", "expected_status": [200, 204, 301, 302, 401, 403]},
        "capabilities": ["health", "open", "rest-summary"],
        "auth": {"modes": ["local", "forward_auth", "none"], "sso_guaranteed": False},
        "default_widgets": ["status", "metrics", "open-link"],
        "default_access_policy": {"visibility": "admin", "allowed_groups": []},
        "credential_modes": ["per-user", "shared"],
        "default_credential_mode": "per-user",
        "actions": [],
    },
    {
        "id": "ziwei",
        "name": "紫微斗数 API",
        "version": "1.0.0",
        "category": "general",
        "description": "登记现有紫微 /api/daily 服务。个人生辰仅在当前用户确认具体实例与版本后发送；不提供浏览器登录入口。",
        "implementation": "ready",
        "detection": [],
        "health_check": {"method": "GET", "path": "/", "expected_status": [200, 204, 404]},
        "capabilities": ["health", "ziwei-daily"],
        "auth": {"modes": [], "sso_guaranteed": False},
        "default_widgets": ["status"],
        "default_access_policy": {"visibility": "admin", "allowed_groups": []},
        "credential_modes": ["per-user"],
        "default_credential_mode": "per-user",
        "actions": [],
    },
    {
        "id": "jellyfin",
        "name": "Jellyfin",
        "version": "1.0.0",
        "category": "media",
        "description": "Jellyfin 媒体服务器。使用每用户 API Token 读取账户与片库摘要；服务端只返回白名单字段。",
        "implementation": "ready",
        "detection": ["GET /System/Info/Public"],
        "health_check": {"method": "GET", "path": "/System/Info/Public", "expected_status": [200]},
        "capabilities": ["health", "open", "media-summary"],
        "auth": {"modes": ["oidc", "forward_auth", "local"], "sso_guaranteed": False},
        "default_widgets": ["status", "open-link", "media-grid", "continue-watching"],
        "default_access_policy": {"visibility": "members", "allowed_groups": []},
        "credential_modes": ["per-user","shared"],
        "default_credential_mode": "per-user",
        "actions": [],
    },
    {
        "id": "qbittorrent",
        "name": "qBittorrent",
        "version": "1.0.0",
        "category": "downloads",
        "description": "qBittorrent WebUI。使用每用户独立登录会话读取下载速度、任务数量与进度，不共享 SID/Cookie。",
        "implementation": "ready",
        "detection": ["GET /api/v2/app/version"],
        "health_check": {"method": "GET", "path": "/api/v2/app/version", "expected_status": [200, 401, 403]},
        "capabilities": ["health", "open", "transfer-jobs"],
        "auth": {"modes": ["local", "forward_auth"], "sso_guaranteed": False},
        "default_widgets": ["status", "transfer-list", "open-link"],
        "default_access_policy": {"visibility": "admin", "allowed_groups": []},
        "credential_modes": ["per-user","shared"],
        "default_credential_mode": "per-user",
        "actions": [],
    },
    {
        "id": "aria2",
        "name": "Aria2",
        "version": "1.0.0",
        "category": "downloads",
        "description": "Aria2 JSON-RPC 只读任务摘要；RPC secret 对整个实例有效，授权成员可见共享下载任务，不提供个人任务隔离。",
        "implementation": "ready",
        "detection": ["POST /jsonrpc aria2.getVersion"],
        "health_check": {"method": "POST", "path": "/jsonrpc", "expected_status": [200]},
        "capabilities": ["health", "open", "transfer-jobs"],
        "auth": {"modes": [], "sso_guaranteed": False},
        "default_widgets": ["status", "transfer-list", "open-link"],
        "default_access_policy": {"visibility": "admin", "allowed_groups": []},
        "credential_modes": ["shared"],
        "default_credential_mode": "shared",
        "actions": [],
    },
    {
        "id": "webmusic",
        "name": "webMusic",
        "version": "1.0.0",
        "category": "music",
        "description": "strange-dragon/webMusic：每用户 MCP Token，读取当前播放、队列、歌词和曲库，不共享 Token。已授权且实际播放器声明支持时，可播放、暂停、定位、切换相邻曲目、设置音量和循环；可选绑定个人原生 API Token，在独立账号队列中选曲及切换随机模式。另行授权后还可搜索并点播服务器已索引的本地歌曲，不含插件曲库。",
        "implementation": "ready",
        "detection": ["GET /api/version"],
        "health_check": {"method": "GET", "path": "/api/version", "expected_status": [200]},
        "capabilities": ["health", "open", "music-summary", "music-queue", "music-lyrics"],
        "auth": {"modes": ["local"], "sso_guaranteed": False},
        "default_widgets": ["status", "now-playing", "open-link"],
        "default_access_policy": {"visibility": "members", "allowed_groups": []},
        "credential_modes": ["per-user"],
        "default_credential_mode": "per-user",
        "actions": [],
    },
    {
        "id": "opensubsonic",
        "name": "OpenSubsonic",
        "version": "1.0.0",
        "category": "music",
        "description": "OpenSubsonic / Navidrome 兼容服务。支持每用户 API Key 或 salted-token 认证，读取最近专辑与正在播放摘要。",
        "implementation": "ready",
        "detection": ["GET /rest/ping.view"],
        "health_check": {"method": "GET", "path": "/rest/ping.view", "expected_status": [200]},
        "capabilities": ["health", "open", "music-summary", "artwork-proxy"],
        "auth": {"modes": ["local", "oidc"], "sso_guaranteed": False},
        "default_widgets": ["status", "album-grid", "open-link"],
        "default_access_policy": {"visibility": "members", "allowed_groups": []},
        "credential_modes": ["per-user","shared"],
        "default_credential_mode": "per-user",
        "actions": [],
    },
    {
        "id": "dockcg",
        "name": "Dockcg",
        "version": "1.0.0",
        "category": "infrastructure",
        "description": "strange-dragon/dockcg Compose 管理界面。仅检测公开 PWA 身份与 Web 可达性；管理员从原界面登录管理，NAS Panel 不保存管理权限凭据。",
        "implementation": "ready",
        "detection": ["GET /manifest.json (Dockcg PWA)"],
        "health_check": {"method": "GET", "path": "/manifest.json", "expected_status": [200]},
        "capabilities": ["health", "open"],
        "auth": {"modes": [], "sso_guaranteed": False},
        "default_widgets": ["status", "open-link"],
        "default_access_policy": {"visibility": "admin", "allowed_groups": []},
        "credential_modes": ["per-user"],
        "default_credential_mode": "per-user",
        "planned_widgets": ["remote-stack-summary"],
        "actions": [],
    },
    {
        "id": "metax",
        "name": "metaX",
        "version": "1.0.0",
        "category": "infrastructure",
        "description": "strange-dragon/metaX 后端。仅管理员查看服务身份、版本及连通性，不触发元数据查询，不提供浏览器入口或代理。",
        "implementation": "ready",
        "detection": ["GET / (metaX identity)"],
        "health_check": {"method": "GET", "path": "/", "expected_status": [200]},
        "capabilities": ["health"],
        "auth": {"modes": [], "sso_guaranteed": False},
        "default_widgets": ["status"],
        "default_access_policy": {"visibility": "admin", "allowed_groups": []},
        "credential_modes": ["per-user"],
        "default_credential_mode": "per-user",
        "actions": [],
    },
    {
        "id": "docker",
        "name": "Docker Engine",
        "version": "1.0.0",
        "category": "infrastructure",
        "description": "Docker Engine 由服务端只读采集器访问，不提供面向浏览器的 Docker Socket 代理。",
        "implementation": "ready",
        "detection": ["docker-engine-api"],
        "health_check": {"method": "socket", "path": "/_ping", "expected_status": [200]},
        "capabilities": ["health", "container-inventory"],
        "auth": {"modes": ["local", "forward_auth"], "sso_guaranteed": False},
        "default_widgets": ["container-list", "compose-stack-list"],
        "default_access_policy": {"visibility": "admin", "allowed_groups": []},
        "credential_modes": ["shared"],
        "default_credential_mode": "shared",
        "actions": [],
    },
    {
        "id": "es-de",
        "name": "ES-DE",
        "version": "1.0.0",
        "category": "games",
        "description": "从 ESDE_ROOT 内管理员指定的本地 gamelist.xml 读取游戏库，并通过受登录与服务 ACL 保护的图片代理提供封面。",
        "implementation": "ready",
        "detection": ["local-gamelist"],
        "health_check": {"method": "filesystem", "path": "gamelists/*/gamelist.xml"},
        "capabilities": ["game-library", "artwork-proxy"],
        "auth": {"modes": ["local"], "sso_guaranteed": False},
        "default_widgets": ["game-library"],
        "default_access_policy": {"visibility": "members", "allowed_groups": []},
        "credential_modes": ["per-user","shared"],
        "default_credential_mode": "per-user",
        "actions": [],
    },
)


_CREDENTIAL_FIELDS = {
    "rest-http": [{"key":"token","label":"Bearer Token（仅 Bearer 模式）","secret":True},
                  {"key":"username","label":"用户名（仅 Basic 模式）","secret":False},
                  {"key":"password","label":"密码（仅 Basic 模式）","secret":True}],
    "jellyfin": [{"key": "token", "label": "用户 API Token", "secret": True},
                 {"key": "api_key", "label": "API Key（替代 Token）", "secret": True},
                 {"key": "resume_token", "label": "个人 Token（读取片库并允许在自己的设备续播；需 HTTPS、Jellyfin 12.1～12.4 普通账号）", "secret": True}],
    "qbittorrent": [{"key": "username", "label": "用户名", "secret": False},
                    {"key": "password", "label": "密码", "secret": True}],
    "aria2": [{"key": "token", "label": "RPC Secret（不含 token: 前缀）", "secret": True}],
    "webmusic": [{"key": "token", "label": "当前 webMusic 账号 MCP Bearer Token", "secret": True},
                 {"key": "native_token", "label": "额外授权：普通账号原生 API Token（账号级）", "secret": True},
                 {"key": "native_library_token", "label": "额外授权：原生队列＋搜索并播放服务器本地曲库（普通账号 API Token）", "secret": True},
                 {"key": "native_local_favorite_token", "label": "额外授权：队列＋本地曲库点播＋本地收藏（普通账号 API Token）", "secret": True},
                 {"key": "native_plugin_token", "label": "额外授权：原生队列＋云音桥在线曲库点播及收藏/歌单读取（普通账号 API Token）", "secret": True},
                 {"key":"native_scoped_token","label":"自选原生权限：普通账号 API Token","secret":True},
                 {"key":"native_scopes","label":"本账号的额外权限","secret":False}],
    "opensubsonic": [{"key": "api_key", "label": "API Key（或使用账号密码）", "secret": True},
                     {"key": "token", "label": "兼容 API Token（替代 API Key）", "secret": True},
                     {"key": "username", "label": "用户名", "secret": False},
                     {"key": "password", "label": "密码", "secret": True}],
}
# Each alternative is the complete set of nonempty fields for one account mode.
_CREDENTIAL_COMBINATIONS = {
    "rest-http": (("token",), ("username","password")),
    "jellyfin": (("token",), ("api_key",), ("resume_token",)),
    "qbittorrent": (("username", "password"),),
    "aria2": (("token",),),
    "webmusic": (("token",), ("token", "native_token"), ("token", "native_library_token"), ("token", "native_local_favorite_token"), ("token", "native_plugin_token"), ("token", "native_scoped_token", "native_scopes")),
    "opensubsonic": (("api_key",), ("token",), ("username", "password")),
}
_DATA_FIELDS = {
    "ziwei": ["state", "status_code", "scope"],
    "generic-http": ["state", "status_code", "title"],
    "rest-http": ["state", "status_code", "data", "title"],
    "jellyfin": ["state", "server", "account_state", "account", "library", "recent", "continue", "last_completed", "played_state"],
    "qbittorrent": ["state", "server", "counts", "recent"],
    "aria2": ["state", "server", "counts", "recent", "scope"],
    "webmusic": ["state", "account_state", "now_state", "counts", "now", "queue_state", "queue", "lyrics_state", "lyrics", "lyrics_total", "lyrics_ref"],
    "opensubsonic": ["state", "counts", "now", "recent_albums", "albums_state", "server"],
    "dockcg": ["state", "status_code", "scope"],
    "metax": ["state", "status_code", "scope", "server"],
    "docker": ["state", "containers", "counts", "compose_projects", "scope"],
    "es-de": ["state", "counts", "systems", "games"],
}


_WIDGET_SCHEMAS: dict[str, dict[str, Any]] = {
    "status": {
        "renderer": "status",
        "data_fields": ["state", "status_code", "title"],
        "allowed_sizes": ["1x1", "2x1"],
        "refresh_policy": "service",
        "states": ["loading", "ready", "empty", "stale", "unauthorized", "credential_required", "error"],
    },
    "open-link": {
        "renderer": "link",
        "data_fields": ["url"],
        "allowed_sizes": ["1x1"],
        "refresh_policy": "none",
        "states": ["ready", "unauthorized", "error"],
    },
    "metrics": {
        "renderer": "metrics",
        "data_fields": ["server", "counts", "data"],
        "allowed_sizes": ["2x1", "4x2"],
        "refresh_policy": "service",
        "states": ["loading", "ready", "empty", "stale", "error"],
    },
    "media-grid": {
        "renderer": "poster-grid",
        "data_fields": ["media", "recent"],
        "allowed_sizes": ["2x2", "4x2"],
        "refresh_policy": "service",
        "states": ["loading", "ready", "empty", "stale", "unauthorized", "credential_required", "error"],
    },
    "continue-watching": {
        "renderer": "poster-grid",
        "data_fields": ["continue"],
        "allowed_sizes": ["2x2", "4x2"],
        "refresh_policy": "service",
        "states": ["loading", "ready", "empty", "stale", "unauthorized", "credential_required", "error"],
    },
    "transfer-list": {
        "renderer": "list",
        "data_fields": ["recent", "counts"],
        "allowed_sizes": ["2x2", "4x2"],
        "refresh_policy": "service",
        "states": ["loading", "ready", "empty", "stale", "unauthorized", "credential_required", "error"],
    },
    "now-playing": {
        "renderer": "status",
        "data_fields": ["now", "now_state", "queue", "queue_state", "lyrics", "lyrics_state", "lyrics_total", "lyrics_ref"],
        "allowed_sizes": ["2x1", "4x2"],
        "refresh_policy": "service",
        "states": ["loading", "ready", "empty", "stale", "unauthorized", "credential_required", "error"],
    },
    "album-grid": {
        "renderer": "album-grid",
        "data_fields": ["recent_albums", "albums_state"],
        "allowed_sizes": ["2x2", "4x2"],
        "refresh_policy": "service",
        "states": ["loading", "ready", "empty", "partial", "stale", "unauthorized", "credential_required", "error"],
    },
    "container-list": {
        "renderer": "list",
        "data_fields": ["containers", "counts"],
        "allowed_sizes": ["2x2", "4x2"],
        "refresh_policy": "service",
        "states": ["loading", "ready", "empty", "stale", "unauthorized", "error"],
    },
    "compose-stack-list": {
        "renderer": "list",
        "data_fields": ["compose_projects", "counts"],
        "allowed_sizes": ["2x2", "4x2"],
        "refresh_policy": "service",
        "states": ["loading", "ready", "empty", "stale", "unauthorized", "error"],
    },
    "game-library": {
        "renderer": "game-grid",
        "data_fields": ["games", "counts"],
        "allowed_sizes": ["2x2", "4x2"],
        "refresh_policy": "service",
        "states": ["loading", "ready", "empty", "partial", "stale", "unauthorized", "credential_required", "error"],
    },
}

_CAPABILITY_WIDGETS: dict[str, tuple[str, ...]] = {
    "health": ("status",),
    "open": ("open-link",),
    "rest-summary": ("metrics",),
    "media-summary": ("media-grid", "continue-watching"),
    "transfer-jobs": ("transfer-list",),
    "music-summary": ("now-playing", "album-grid"),
    "artwork-proxy": ("album-grid",),
    "container-inventory": ("container-list", "compose-stack-list"),
    "game-library": ("game-library",),
}


def _widget_definitions(widget_ids: list[str]) -> list[dict[str, Any]]:
    definitions: list[dict[str, Any]] = []
    for widget_id in widget_ids:
        schema = _WIDGET_SCHEMAS.get(widget_id)
        if schema is None:
            continue
        definitions.append({"id": widget_id, "schema_version": 1, **deepcopy(schema)})
    return definitions


def _public_manifest(item: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(item)
    result["schema_version"] = 1
    result["dashboard_view"] = {"media": "media", "games": "games", "music": "music", "downloads": "media"}.get(item["category"], "home")
    widget_ids = [str(value) for value in result.get("default_widgets", []) if isinstance(value, str)]
    result["widget_schema_version"] = 1
    result["widget_definitions"] = _widget_definitions(widget_ids)
    result["capability_widgets"] = {
        capability: [widget_id for widget_id in _CAPABILITY_WIDGETS.get(capability, ()) if widget_id in widget_ids]
        for capability in result.get("capabilities", [])
    }
    result["credential_fields"] = deepcopy(_CREDENTIAL_FIELDS.get(item["id"], []))
    combinations = _CREDENTIAL_COMBINATIONS.get(item["id"])
    if combinations is not None:
        result["credential_combinations"] = [list(fields) for fields in combinations]
    result["data_fields"] = list(_DATA_FIELDS[item["id"]])
    result["planned_widgets"] = list(result.get("planned_widgets", []))
    schema = settings_schema(item["id"])
    if schema is not None:
        result["settings_schema"] = schema
    return result


_PLUGIN_REGISTRY = PluginRegistry(
    IntegrationPlugin(item["id"], item) for item in _MANIFESTS
)


def plugin_registry() -> PluginRegistry:
    """Return the process registry used by discovery and runtime dispatch."""
    return _PLUGIN_REGISTRY


def list_manifests() -> list[dict[str, Any]]:
    """Return isolated copies so callers cannot mutate the process registry."""
    return [_public_manifest(plugin.manifest) for plugin in _PLUGIN_REGISTRY.plugins()]


def get_manifest(adapter_id: str) -> dict[str, Any] | None:
    plugin = _PLUGIN_REGISTRY.get(adapter_id)
    return _public_manifest(plugin.manifest) if plugin else None


def manifest_ids() -> set[str]:
    return _PLUGIN_REGISTRY.ids()
