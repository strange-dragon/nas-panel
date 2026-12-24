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
                  oidc_client_auth_method: str | None = None,
                  reviewed_qbit_version: str | None = None, _deployment=config) -> dict[str, Any]:
    if auth_mode == "session_bridge":
        if oidc_client_auth_method is not None:
            raise ValueError("会话中间层不使用应用 OIDC 客户端")
        return _bridge_preview(service,registered_services=registered_services,reviewed_qbit_version=reviewed_qbit_version, _deployment=_deployment)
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
            _safe_hostname(_deployment.PANEL_PUBLIC_ORIGIN),
            _safe_hostname(_deployment.OIDC_ISSUER_URL),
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
        domain = _deployment.AUTHELIA_COOKIE_DOMAIN
        issuer_host = _safe_hostname(_deployment.OIDC_ISSUER_URL)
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
        groups = list(_deployment.OIDC_ADMIN_GROUPS)
    elif service.get("visibility") == "groups":
        groups = [item for item in (service.get("allowed_groups") or []) if isinstance(item, str)]
        if not groups:
            raise ValueError("指定组权限缺少组映射")
        groups += list(_deployment.OIDC_ADMIN_GROUPS)
    elif service.get("visibility") == "members":
        raw_groups = settings.get("authelia_groups") or []
        if auth_mode != "oidc" and (not isinstance(raw_groups, list) or not raw_groups):
            raise ValueError("成员权限缺少 Authelia 用户组映射，拒绝生成可访问路由")
        groups = (raw_groups if isinstance(raw_groups, list) else []) + list(_deployment.OIDC_ADMIN_GROUPS)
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


def _bridge_preview(service: dict[str, Any], *, registered_services: Iterable[dict[str, Any]],
                    reviewed_qbit_version: str | None, _deployment=config) -> dict[str, Any]:
    """Formal single-instance preview. Never grants activation or writes files.

    The shared Panel gateway is deliberately a separate fragment from the app
    rules. The old managed-bundle writer cannot validate this new trust boundary.
    """
    from .bridge_proxy_plan import build_preview as proxy_plan
    from .browser_session import BrowserSessionError, qbit_stable_version, qbit_native_basic_supported
    adapter=service.get("adapter_id")
    if adapter not in {"webmusic","qbittorrent"}:
        raise ValueError("此服务没有受支持的 WebUI 会话适配")
    if not _deployment.SESSION_COOKIE_SECURE:
        raise ValueError("中间层必须使用安全 HTTPS Panel 会话")
    from .bridge_lease import login_revision
    revision=login_revision(service)
    if type(revision) is not int or not 0<revision<2**53:
        raise ValueError("必须确认当前服务配置版本")
    if adapter=="qbittorrent":
        if service.get("visibility")!="admin":
            raise ValueError("qBittorrent 共享 WebUI 必须限制为管理员")
        if not qbit_stable_version(reviewed_qbit_version):
            raise ValueError("请在配置向导重新验证账号与 qBittorrent 稳定版本")
    elif reviewed_qbit_version is not None:
        raise ValueError("版本证据只适用于 qBittorrent")
    # Reuse exact host, upstream, duplicate-domain and group validation.
    base=build_preview(service,"local",registered_services=registered_services,_deployment=_deployment)
    _, panel_host=_host_label(_deployment.PANEL_PUBLIC_ORIGIN)
    _, app_host=_host_label(service["public_url"])
    domain=_deployment.AUTHELIA_COOKIE_DOMAIN
    if not domain or not panel_host.endswith("."+domain):
        raise ValueError("Panel 与服务必须使用同一受信 Authelia Cookie 域")
    backend="be_nasp_"+str(service["id"])
    try:
        plan=proxy_plan(service,_deployment.PANEL_PUBLIC_ORIGIN,authelia_backend="be_authelia",
                        broker_backend="be_nasp_broker",app_backend=backend)
    except BrowserSessionError:
        raise ValueError("中间层需要独立且相同父域的 HTTPS 子域名") from None
    from .upstream import credentials_blocked
    normalized_upstream=normalize_service_url(service["base_url"])
    if credentials_blocked(normalized_upstream):
        raise ValueError("中间层传输凭据，必须使用 HTTPS 或已明确配置的受信 HTTP 网段")
    upstream=urlsplit(normalized_upstream)
    if upstream.hostname in {panel_host,app_host,_safe_hostname(_deployment.OIDC_ISSUER_URL)}:
        raise ValueError("中间层上游必须是独立内部应用地址，不能回到公开代理")
    endpoint=f"[{upstream.hostname}]" if ":" in (upstream.hostname or "") else upstream.hostname
    endpoint+=":"+str(upstream.port or (443 if upstream.scheme=="https" else 80))
    tls=""
    if upstream.scheme=="https":
        tls=f" ssl verify required ca-file /etc/ssl/certs/ca-certificates.crt verifyhost {upstream.hostname}"
        if ":" not in (upstream.hostname or ""):
            tls+=f" sni str({upstream.hostname}) check-sni {upstream.hostname}"
    runtime=base["required_runtime"]
    runtime["haproxy"]["minimum_version"]="3.0"
    runtime["reload"]={
        "manual_only":True,
        "validate":"haproxy -c -f <haproxy-config>; authelia config validate --config <authelia-config>",
        "reload":"restart Authelia if its configuration changed; gracefully reload HAProxy after validation",
        "note":"仅部署操作员执行。保留原始文件并在失败时回滚；Panel 不执行外部命令。",
    }
    runtime["bridge"]={
        "activation":"deployment_operator_only",
        "shared_gateway_once":True,
        "requires_native_validation":True,
        "service_revision":revision,
        "strategy":("webmusic_personal_session" if adapter=="webmusic" else
                    "qbittorrent_native_basic" if qbit_native_basic_supported(reviewed_qbit_version) else "qbittorrent_legacy_session"),
        "panel_environment": {
            "NASP_BRIDGE_ENABLED":"1",
            "NASP_BRIDGE_GATEWAY_SECRET":"<deployment-owned independent secret, at least 32 ASCII characters>",
            "NASP_BRIDGE_TRUSTED_PEERS":"<exact HAProxy peer IP /32 or /128>",
            "NASP_BRIDGE_REVIEWED_REVISIONS":json.dumps({service["id"]:revision}),
            **({"NASP_BRIDGE_QBIT_VERSIONS":json.dumps({service["id"]:reviewed_qbit_version})} if adapter=="qbittorrent" else {}),
        },
        "haproxy_environment":{"NASP_BRIDGE_GATEWAY_SECRET":"<same deployment-owned secret>"},
        "private_backend":"backend be_nasp_broker\n    mode http\n    server nas_panel nas-panel:8788 check\n",
        "panel_access_rule":(
            f"    - domain: {panel_host}\n"
            "      resources: ['^/api/browser-bridge/(bind|start|unbind|status/[a-f0-9]{32})$']\n"
            "      policy: two_factor\n"
        ),
        "note":"共享 Panel 控制路由/访问规则/私有 backend 只配置一次；服务版本 JSON 合并后由部署操作员审核。"
    }
    if adapter=="qbittorrent":
        runtime["bridge"]["qbit_webui_requirements"]={
            "server_domains":[upstream.hostname,app_host],
            "host_validation":True,"csrf_protection":True,"authentication_bypass":False,
            "note":"必须明确允许内部服务器名与公开业务子域。不要关闭 Host/CSRF 或启用本机/网段免认证。"
        }
    base.update({
        "auth_mode":"session_bridge",
        "haproxy_common":base["haproxy_common"]+"\n    # Shared bridge gateway: once, before generic Panel backend selection.\n"+
            "\n".join("    "+line for line in plan["panel_gateway_rules"])+"\n",
        "haproxy_frontend":"\n".join("    "+line for line in plan["app_frontend_rules"])+"\n",
        "haproxy_backend":"\n".join([f"backend {backend}","    mode http",
            *["    "+line for line in plan["business_backend_response_rules"]],
            f"    server application {endpoint} check"+tls])+"\n",
        "warnings":[
            "此为经过原生组件测试的中间层配置预览，尚未应用；需要完整代理配置校验和真实浏览器验收。",
            "每个服务独立子域；在通用 Panel 路由前插入共享 gateway 一次，将业务域加入默认拒绝的允许列表。"
            "请删除同一实例旧的代理路由，避免规则重叠。",
            "Authelia 中为共享 Panel 控制路径添加一次专用规则，并合并业务域规则；不能覆盖现有 OIDC 或其他规则。",
            "请隔离上游网络、仅信任准确 HAProxy 对端 IP，秘密仅注入部署环境。不要将私有授权端点直接暴露。",
            "目前此模式只支持独立审查预览，不允许旧版批量写入器直接应用。"
        ],
    })
    return base


def combine_bridge_previews(previews: list[dict[str,Any]]) -> dict[str,Any] | None:
    """Deduplicate the real shared gateway and retain per-app policy.

    This is a staged review bundle, never a live configuration overwrite.
    Ordinary OIDC/header previews are kept separate.
    """
    bridge=sorted((p for p in previews if p["auth_mode"]=="session_bridge"),key=lambda x:x["service_id"])
    if not bridge:
        return None
    first=bridge[0]
    runtime=first["required_runtime"]["bridge"]
    versions={}
    revisions={}
    rules=[]
    for preview in bridge:
        item=preview["required_runtime"]["bridge"]
        if (preview["haproxy_common"]!=first["haproxy_common"]
            or preview["haproxy_authelia_backend"]!=first["haproxy_authelia_backend"]
            or item["private_backend"]!=runtime["private_backend"]
            or item["panel_access_rule"]!=runtime["panel_access_rule"]
            or preview["service_id"] in revisions):
            raise ValueError("共享网关不一致，请重新生成全部服务预览")
        revisions[preview["service_id"]]=item["service_revision"]
        if "NASP_BRIDGE_QBIT_VERSIONS" in item["panel_environment"]:
            versions.update(json.loads(item["panel_environment"]["NASP_BRIDGE_QBIT_VERSIONS"]))
        _,marker,body=preview["authelia_access_control"].partition("  rules:\n")
        if not marker or not body:
            raise ValueError("缺少独立服务访问控制规则")
        rules.append(body)
    env={**runtime["panel_environment"],"NASP_BRIDGE_REVIEWED_REVISIONS":json.dumps(revisions,sort_keys=True)}
    env.pop("NASP_BRIDGE_QBIT_VERSIONS",None)
    if versions: env["NASP_BRIDGE_QBIT_VERSIONS"]=json.dumps(versions,sort_keys=True)
    return {
        "applied":False,"requires_manual_merge":True,"service_revisions":revisions,
        "haproxy_global":first["haproxy_global"],
        "haproxy_frontend":first["haproxy_common"]+"\n"+"\n".join(p["haproxy_frontend"] for p in bridge),
        "haproxy_backends":first["haproxy_authelia_backend"]+"\n"+runtime["private_backend"]+"\n"+"\n".join(p["haproxy_backend"] for p in bridge),
        "authelia_access_control":"access_control:\n  default_policy: deny\n  rules:\n"+runtime["panel_access_rule"]+"".join(rules),
        "panel_environment":env,"haproxy_environment":runtime["haproxy_environment"],
    }
