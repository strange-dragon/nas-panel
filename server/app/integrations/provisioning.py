"""Deterministic, review-only HAProxy and Authelia provisioning previews.

No live configuration is modified here. Authelia manages OIDC clients from its
static configuration file; the generated fragments must be reviewed and merged
by an administrator. The module deliberately never invents callback URLs or
client-secret hashes.
"""
from __future__ import annotations

from collections.abc import Iterable
import json
import re
from .. import config
from .registry import get_manifest
from typing import Any
from urllib.parse import urlsplit

from .detector import normalize_service_url

_AUTH_MODES = {"oidc", "trusted_proxy", "forward_auth", "local"}


def _safe_hostname(value: str) -> str:
    try:
        return (urlsplit(str(value or "")).hostname or "").lower()
    except ValueError:
        # Configuration errors must become a rejected preview, not a 500.
        return ""


def _host_label(url: str) -> tuple[str, str]:
    normalized = normalize_service_url(url)
    parsed = urlsplit(normalized)
    if parsed.path not in ("", "/"):
        raise ValueError("反向代理公开地址暂不支持路径前缀，请使用独立子域名")
    host = parsed.hostname or ""
    if parsed.scheme != "https" or parsed.port not in (None, 443) or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host) or host.split(".")[-1].isdigit():
        raise ValueError("认证代理公开地址必须为标准 HTTPS 域名（443）")
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port
    site = host if port in (None, 443 if parsed.scheme == "https" else 80) else f"{host}:{port}"
    return site, host


def _required_runtime(auth_mode: str) -> dict[str, Any]:
    """Describe deployment-owned runtime dependencies without applying them.

    The preview is intentionally a manifest, not a provisioning command. In
    particular, NAS Panel does not create Lua files, edit Authelia/HAProxy
    files, execute reloads, or claim that an external identity provider is
    configured.
    """
    needs_forward_auth = auth_mode in {"trusted_proxy", "forward_auth", "local"}
    required_files: list[dict[str, Any]] = []
    mounts: list[dict[str, Any]] = []
    if needs_forward_auth:
        required_files = [
            {
                "path": "<deployment>/haproxy-lua/http.lua",
                "kind": "external_dependency",
                "required": True,
                "repository_owned": False,
                "purpose": "HAProxy Lua runtime helper referenced by the reviewed auth-intercept integration",
            },
            {
                "path": "<deployment>/haproxy-lua/auth-request.lua",
                "kind": "external_dependency",
                "required": True,
                "repository_owned": False,
                "purpose": "Authelia ForwardAuth integration used by the reviewed auth-intercept route",
            },
        ]
        mounts = [
            {
                "source": "<deployment>/haproxy-lua",
                "target": "<haproxy-lua-dir>",
                "read_only": True,
                "owner_action": "Provide and mount these deployment-owned files; NAS Panel does not create or download them.",
            }
        ]
    return {
        "applied": False,
        "managed_by": "deployment_operator",
        "required_files": required_files,
        "mounts": mounts,
        "haproxy": {
            "minimum_version": "2.2",
            "required_features": ["http"] + (
                ["lua", "auth-request integration"] if needs_forward_auth else []
            ),
        },
        "authelia": {
            "required": True,
            "forward_auth_endpoint": "/api/authz/forward-auth" if needs_forward_auth else None,
            "config_managed_externally": True,
        },
        "reload": {
            "manual_only": True,
            "validate": "haproxy -c -f <haproxy-config>",
            "reload": "systemctl reload haproxy",
            "note": "Commands are review hints for the deployment operator; NAS Panel never executes external commands.",
        },
    }


def build_preview(service: dict[str, Any], auth_mode: str = "forward_auth", *,
                  registered_services: Iterable[dict[str, Any]] = (),
                  oidc_client_auth_method: str | None = None) -> dict[str, Any]:
    if auth_mode not in _AUTH_MODES:
        raise ValueError("auth_mode 必须是 oidc、trusted_proxy、forward_auth 或 local")
    if oidc_client_auth_method is not None and (
        auth_mode != "oidc" or oidc_client_auth_method not in {"client_secret_basic", "client_secret_post"}
    ):
        raise ValueError("仅 OIDC 模式可选择客户端认证方式：client_secret_basic 或 client_secret_post")
    if service.get("adapter_id") == "docker":
        raise ValueError("Docker Socket 集成本身不是 HTTP 服务，不能生成反向代理路由")
    manifest = get_manifest(str(service.get("adapter_id") or ""))
    if not manifest or auth_mode not in manifest.get("auth", {}).get("modes", []):
        raise ValueError("所选适配器未声明支持该认证方式")
    public_url = str(service.get("public_url") or "").strip()
    if not public_url:
        raise ValueError("生成代理配置前必须先设置 public_url")
    upstream = normalize_service_url(service.get("base_url"))
    if urlsplit(upstream).path not in ("", "/"):
        raise ValueError("当前模板要求服务端地址不带路径前缀")
    site, host = _host_label(public_url)
    protected_hosts = {
        parsed_host for parsed_host in (
            _safe_hostname(config.PANEL_PUBLIC_ORIGIN),
            _safe_hostname(config.OIDC_ISSUER_URL),
        ) if parsed_host
    }
    if host in protected_hosts:
        raise ValueError("不能为 NAS Panel 或 Authelia 认证域生成服务代理路由，避免认证循环")
    for other in registered_services:
        if other.get("id") == service.get("id"):
            continue
        try:
            _, other_host = _host_label(str(other.get("public_url") or "").strip())
        except ValueError:
            # Addresses outside this renderer's supported route space do not
            # describe an independent HTTPS host ACL.
            continue
        if other_host == host:
            raise ValueError("其他已注册服务使用相同的代理公开域名，请先为服务分配独立域名")
    if auth_mode != "oidc":
        domain = config.AUTHELIA_COOKIE_DOMAIN
        issuer_host = _safe_hostname(config.OIDC_ISSUER_URL)
        if not domain or not issuer_host or not all(h == domain or h.endswith("." + domain) for h in (host, issuer_host)):
            raise ValueError("请先配置与 Authelia 及服务域名匹配的 AUTHELIA_COOKIE_DOMAIN")
    slug = str(service.get("slug") or service.get("id") or "service")
    slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in slug).strip("-") or "service"
    backend_name = "be_" + slug.replace("-", "_")
    host_acl = "host_" + slug.replace("-", "_")
    protected_acl = "protected_" + slug.replace("-", "_")
    frontend_lines = [
        f"    acl {host_acl} hdr(Host) -i {site} {site}:443",
    ]
    if auth_mode in {"trusted_proxy", "forward_auth", "local"}:
        frontend_lines.extend([
            f"    acl {protected_acl} hdr(Host) -i {site} {site}:443",
            f"    http-request lua.auth-intercept be_authelia /api/authz/forward-auth HEAD * remote-user,remote-groups,remote-name,remote-email - if {protected_acl}",
            f"    http-request deny if {protected_acl} !{{ var(txn.auth_response_successful) -m bool }} {{ var(txn.auth_response_code) -m int 403 }}",
            f"    http-request redirect location %[var(txn.auth_response_location)] if {protected_acl} !{{ var(txn.auth_response_successful) -m bool }} {{ var(txn.auth_response_code) -m int 401 302 }} {{ var(txn.auth_response_location) -m found }}",
            f"    http-request deny if {protected_acl} !{{ var(txn.auth_response_successful) -m bool }}",
        ])
    frontend_lines.append(f"    use_backend {backend_name} if {host_acl}")
    parsed_upstream = urlsplit(upstream)
    upstream_host = parsed_upstream.hostname or ""
    endpoint = f"[{upstream_host}]" if ":" in upstream_host else upstream_host
    endpoint += ":" + str(parsed_upstream.port or (443 if parsed_upstream.scheme == "https" else 80))
    tls = ""
    if parsed_upstream.scheme == "https":
        # HAProxy verifyhost checks the certificate against the intended upstream.
        tls = f" ssl verify required ca-file /etc/ssl/certs/ca-certificates.crt verifyhost {upstream_host}"
        if ":" not in upstream_host:
            tls += f" sni str({upstream_host}) check-sni {upstream_host}"
    backend_lines = [f"backend {backend_name}", "    mode http"]
    if auth_mode != "oidc":
        backend_lines.extend([
            "    acl auth_cookie var(req.auth_response_header.set_cookie) -m found",
            "    http-response add-header Set-Cookie %[var(req.auth_response_header.set_cookie)] if auth_cookie",
        ])
    if auth_mode != "trusted_proxy":
        backend_lines.extend("    http-request del-header " + h for h in ("Remote-User", "Remote-Groups", "Remote-Name", "Remote-Email"))
    backend_lines.append(f"    server {slug.replace('-', '_')} {endpoint} check" + tls)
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
        groups = list(config.OIDC_ADMIN_GROUPS)
    elif service.get("visibility") == "groups":
        groups = [item for item in (service.get("allowed_groups") or []) if isinstance(item, str)]
        if not groups:
            raise ValueError("指定组权限缺少组映射")
        groups += list(config.OIDC_ADMIN_GROUPS)
    elif service.get("visibility") == "members":
        raw_groups = settings.get("authelia_groups") or []
        if auth_mode != "oidc" and (not isinstance(raw_groups, list) or not raw_groups):
            raise ValueError("成员权限缺少 Authelia 用户组映射，拒绝生成可访问路由")
        groups = (raw_groups if isinstance(raw_groups, list) else []) + list(config.OIDC_ADMIN_GROUPS)
    else:
        raise ValueError("未知的服务权限")
    if any(not isinstance(group, str) or not group.strip() or len(group) > 128 or any(ord(c) < 32 for c in group) for group in groups):
        raise ValueError("Authelia 用户组格式无效")
    groups = sorted(set(groups))
    access_fragment = ""
    if auth_mode == "oidc":
        warnings.append("OIDC 原生登录只生成 MFA Client 模板；Authelia access_control 不会自动约束 OIDC Client，应用必须自行按 groups Claim 实施成员/用户组授权。")
    elif groups:
        quoted = ", ".join(json.dumps("group:" + str(group), ensure_ascii=False) for group in groups)
        access_fragment = (
            "access_control:\n"
            "  default_policy: deny\n"
            "  rules:\n"
            f"    - domain: {host}\n"
            "      policy: two_factor\n"
            f"      subject: [{quoted}]\n"
            f"    - domain: {host}\n"
            "      policy: deny\n"
        )
    elif auth_mode != "oidc":
        raise ValueError("没有有效的 Authelia 用户组映射，拒绝生成路由")

    oidc_fragment = ""
    if auth_mode == "oidc":
        if service.get("adapter_id") == "jellyfin":
            warnings.append("Jellyfin 需另行选择兼容的应用端 SSO 插件并绑定账号；不会自动安装。"
                            "请按所选插件核对回调地址、客户端认证方式和组映射；不同客户端不一定支持相同登录流程。")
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
            "        pkce_challenge_method: S256\n"
            "        redirect_uris:\n"
            "          - 'REPLACE_WITH_APPLICATION_CALLBACK_URI'\n"
            "        scopes: [openid, profile, email, groups]\n"
            "        grant_types: [authorization_code]\n"
            "        response_types: [code]\n"
            f"        token_endpoint_auth_method: {oidc_client_auth_method or 'client_secret_basic'}\n"
        )
    required_runtime = _required_runtime(auth_mode)
    if auth_mode in {"trusted_proxy", "forward_auth", "local"}:
        haproxy_global = (
            "global\n"
            "    # REVIEW ONLY: provide and mount deployment-owned Lua files first.\n"
            "    # lua-prepend-path <haproxy-lua-dir>/?/http.lua\n"
            "    # lua-load <haproxy-lua-dir>/auth-request.lua\n"
        )
        warnings.append("Lua 文件不在 NAS Panel 仓库中，且不会由预览创建；请先按 required_runtime 提供并挂载，再审查并合并 HAProxy 配置。")
    else:
        haproxy_global = (
            "global\n"
            "    # No Lua file is bundled or created by NAS Panel for this mode.\n"
        )
    return {
        "service_id": str(service.get("id") or ""),
        "auth_mode": auth_mode,
        **({"oidc_client_auth_method": oidc_client_auth_method or "client_secret_basic"} if auth_mode == "oidc" else {}),
        "haproxy_global": haproxy_global,
        "haproxy_common": "\n".join([
            "    # Strip client-supplied forwarding headers unless a trusted upstream proxy is explicitly configured.",
            "    http-request del-header X-Forwarded-For",
            "    http-request del-header Forwarded",
            *("    http-request del-header " + h for h in ("Remote-User", "Remote-Groups", "Remote-Name", "Remote-Email")),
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
        ]) + "\n",
        "haproxy_frontend": "\n".join(frontend_lines) + "\n",
        "haproxy_backend": "\n".join(backend_lines) + "\n",
        "haproxy_authelia_backend": "backend be_authelia\n    mode http\n    server authelia authelia:9091 check\n",
        "authelia_access_control": access_fragment,
        "authelia_oidc_client": oidc_fragment,
        "requires_manual_merge": True,
        "applied": False,
        "required_runtime": required_runtime,
        "warnings": warnings,
    }
