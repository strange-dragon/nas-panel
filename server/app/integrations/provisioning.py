"""Deterministic, review-only HAProxy and Authelia provisioning previews.

No live configuration is modified here. Authelia manages OIDC clients from its
static configuration file; the generated fragments must be reviewed and merged
by an administrator. The module deliberately never invents callback URLs or
client-secret hashes.
"""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from .detector import normalize_service_url

_AUTH_MODES = {"oidc", "trusted_proxy", "forward_auth", "local"}


def _host_label(url: str) -> tuple[str, str]:
    normalized = normalize_service_url(url)
    parsed = urlsplit(normalized)
    if parsed.path not in ("", "/"):
        raise ValueError("反向代理公开地址暂不支持路径前缀，请使用独立子域名")
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port
    site = host if port in (None, 443 if parsed.scheme == "https" else 80) else f"{host}:{port}"
    return site, host


def build_preview(service: dict[str, Any], auth_mode: str = "forward_auth") -> dict[str, Any]:
    if auth_mode not in _AUTH_MODES:
        raise ValueError("auth_mode 必须是 oidc、trusted_proxy、forward_auth 或 local")
    if service.get("adapter_id") == "docker":
        raise ValueError("Docker Socket 集成本身不是 HTTP 服务，不能生成反向代理路由")
    public_url = str(service.get("public_url") or "").strip()
    if not public_url:
        raise ValueError("生成代理配置前必须先设置 public_url")
    upstream = normalize_service_url(service.get("base_url"))
    if urlsplit(upstream).path not in ("", "/"):
        raise ValueError("当前模板要求服务端地址不带路径前缀")
    site, host = _host_label(public_url)
    slug = str(service.get("slug") or service.get("id") or "service")
    slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in slug).strip("-") or "service"
    backend_name = "be_" + slug.replace("-", "_")
    host_acl = "host_" + slug.replace("-", "_")
    protected_acl = "protected_" + slug.replace("-", "_")
    frontend_lines = [
        f"    acl {host_acl} hdr(Host) -i {site}",
    ]
    if auth_mode in {"trusted_proxy", "forward_auth", "local"}:
        frontend_lines.extend([
            f"    acl {protected_acl} hdr(Host) -i {site}",
            f"    http-request lua.auth-intercept be_authelia /api/authz/forward-auth HEAD * remote-user,remote-groups,remote-name,remote-email - if {protected_acl}",
            f"    http-request deny if {protected_acl} !{{ var(txn.auth_response_successful) -m bool }} {{ var(txn.auth_response_code) -m int 403 }}",
            f"    http-request redirect location %[var(txn.auth_response_location)] if {protected_acl} !{{ var(txn.auth_response_successful) -m bool }}",
        ])
    frontend_lines.append(f"    use_backend {backend_name} if {host_acl}")
    backend_lines = [
        f"backend {backend_name}",
        "    mode http",
        f"    server {slug.replace('-', '_')} {urlsplit(upstream).netloc} check" + (" ssl verify required ca-file /etc/ssl/certs/ca-certificates.crt" if urlsplit(upstream).scheme == "https" else ""),
    ]
    warnings: list[str] = [
        "此为单个服务的 HAProxy 片段；共享 frontend 中的 Lua/ForwardAuth 公共配置和 be_authelia 后端只需配置一次。"
    ]
    if auth_mode == "forward_auth":
        warnings.append("Forward Auth 只保护代理入口；应用自身可能仍要求登录。")
    elif auth_mode == "local":
        warnings.append("统一认证后仍保留应用原生账号登录，可能出现二次登录。")
    elif auth_mode == "trusted_proxy":
        warnings.append("应用必须只信任来自 HAProxy 的身份头，并禁止绕过代理直接访问上游端口。")
    else:
        warnings.append("OIDC Client 片段含回调地址和 Secret Hash 占位符，必须按应用文档填写后再合并。")

    settings = service.get("settings") if isinstance(service.get("settings"), dict) else {}
    if service.get("visibility") == "admin":
        groups = ["nas-admins"]
    elif service.get("visibility") == "groups":
        groups = [item for item in (service.get("allowed_groups") or []) if isinstance(item, str)]
    else:
        raw_groups = settings.get("authelia_groups") or []
        groups = [item for item in raw_groups if isinstance(item, str)] if isinstance(raw_groups, list) else []
    access_fragment = ""
    if auth_mode == "oidc":
        warnings.append("OIDC 原生登录只生成 MFA Client 模板；Authelia access_control 不会自动约束 OIDC Client，应用必须自行按 groups Claim 实施成员/用户组授权。")
    elif groups:
        quoted = ", ".join(json.dumps("group:" + str(group), ensure_ascii=False) for group in groups)
        access_fragment = (
            "access_control:\n"
            "  rules:\n"
            f"    - domain: {host}\n"
            "      policy: two_factor\n"
            f"      subject: [{quoted}]\n"
        )
    elif auth_mode != "oidc":
        warnings.append("NAS Panel 的成员 ACL 尚未映射到 Authelia 用户组；请配置 settings.authelia_groups 后再应用访问规则。")

    oidc_fragment = ""
    if auth_mode == "oidc":
        slug = str(service.get("slug") or "service")
        client_id = "nas-panel-" + slug
        oidc_fragment = (
            "identity_providers:\n"
            "  oidc:\n"
            "    clients:\n"
            f"      - client_id: {client_id}\n"
            f"        client_name: {json.dumps(str(service.get('name') or 'NAS Service'), ensure_ascii=False)}\n"
            "        client_secret: '$pbkdf2-sha512$REPLACE_WITH_AUTHELIA_CLI_HASH'\n"
            "        public: false\n"
            "        authorization_policy: two_factor\n"
            "        require_pkce: true\n"
            "        redirect_uris:\n"
            "          - 'REPLACE_WITH_APPLICATION_CALLBACK_URI'\n"
            "        scopes: [openid, profile, email, groups]\n"
            "        grant_types: [authorization_code]\n"
            "        response_types: [code]\n"
            "        token_endpoint_auth_method: client_secret_basic\n"
        )
    return {
        "service_id": str(service.get("id") or ""),
        "auth_mode": auth_mode,
        "haproxy_global": "global\n    lua-prepend-path /usr/local/etc/haproxy/?/http.lua\n    lua-load /usr/local/etc/haproxy/auth-request.lua\n",
        "haproxy_common": "\\n".join([
            "    # Strip client-supplied forwarding headers unless a trusted upstream proxy is explicitly configured.",
            "    http-request del-header X-Forwarded-For",
            "    acl hdr-xff_exists req.hdr(X-Forwarded-For) -m found",
            "    http-request set-header X-Forwarded-For %[src] if !hdr-xff_exists",
            "    option forwardfor",
            "    http-request set-header X-Forwarded-Method %[method]",
            "    http-request set-var(req.scheme) str(https) if { ssl_fc }",
            "    http-request set-var(req.scheme) str(http) if !{ ssl_fc }",
            "    http-request set-header X-Forwarded-Proto %[var(req.scheme)]",
            "    http-request set-header X-Forwarded-Host %[req.hdr(Host)]",
            "    http-request set-var(req.questionmark) str(?) if { query -m found }",
            "    http-request set-header X-Forwarded-URI %[path]%[var(req.questionmark)]%[query]",
        ]) + "\\n",
        "haproxy_frontend": "\n".join(frontend_lines) + "\n",
        "haproxy_backend": "\n".join(backend_lines) + "\n",
        "haproxy_authelia_backend": "backend be_authelia\n    mode http\n    server authelia authelia:9091 check\n",
        "authelia_access_control": access_fragment,
        "authelia_oidc_client": oidc_fragment,
        "requires_manual_merge": True,
        "applied": False,
        "warnings": warnings,
    }
