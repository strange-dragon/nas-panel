"""Merge only generated per-service fragments, leaving unselected endpoints intact."""
from __future__ import annotations

import hashlib
import re
import shlex
from urllib.parse import urlsplit

_ROUTE = re.compile(r"# NAS_PANEL_ROUTE ([a-f0-9]{32}) (frontend|backend|rules|clients)")
_END = "# NAS_PANEL_END_ROUTE"
_RULES = "access_control:\n  default_policy: deny\n  rules:"
_CLIENTS = "identity_providers:\n  oidc:\n    clients:"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _parts(block: str) -> dict[tuple[str, str], str]:
    if not block.strip():
        return {}
    header, _, body = block.partition("\n")
    if header.strip() != "# NAS_PANEL_GENERATED " + _hash(body):
        raise ValueError("检测到旧版或手工修改的管理区。请先备份并核对现有路由，面板不会覆盖。")
    parts = {}
    lines = iter(body.splitlines())
    for line in lines:
        match = _ROUTE.fullmatch(line.strip())
        if not match:
            continue
        key = match.groups()
        if key in parts:
            raise ValueError("管理区含重复服务片段")
        chunk = []
        for line in lines:
            if line.strip() == _END:
                break
            chunk.append(line)
        else:
            raise ValueError("管理区服务片段不完整")
        parts[key] = "\n".join(chunk)
    return parts


def _list_items(fragment: str, key: str) -> str:
    if not fragment:
        return ""
    lines = fragment.rstrip().splitlines()
    for i, line in enumerate(lines):
        if line.strip() == key + ":":
            return "\n".join(lines[i+1:])
    raise ValueError("Authelia 片段缺少列表")


def _validated_parts(previous: dict[str, str]) -> dict[tuple[str, str], str]:
    parts = {}
    for block in previous.values():
        parsed = _parts(block)
        if parts.keys() & parsed.keys():
            raise ValueError("多个管理区包含相同片段")
        parts.update(parsed)
    existing = {sid for sid, _ in parts}
    for sid in existing:
        keys = {kind for owner, kind in parts if owner == sid}
        if keys not in ({"frontend", "backend", "rules"}, {"frontend", "backend", "clients"}):
            raise ValueError("原有路由缺少关联的代理或认证配置，请先检查挂载文件")
    return parts


def route_inventory(previous: dict[str, str]) -> dict[str, str]:
    routes = {}
    for (sid, kind), fragment in _validated_parts(previous).items():
        if kind != "frontend":
            continue
        host = re.search(r"hdr\(Host\)\s+-i\s+(\S+)", fragment)
        if not host or not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", host[1]):
            raise ValueError("路由域名无法识别，请检查挂载配置")
        routes[sid] = host[1]
    return routes


def render(previous: dict[str, str], previews: list[dict], *, remove_id: str | None = None) -> tuple[dict[str, str], list[str]]:
    parts = _validated_parts(previous)
    if remove_id is not None:
        if previews or (remove_id, "frontend") not in parts:
            raise ValueError("只能移除本次预检所选的已管理路由")
        parts = {k: v for k, v in parts.items() if k[0] != remove_id}
    retained = {sid for sid, _ in parts}
    for preview in previews:
        sid = preview["service_id"]
        if not re.fullmatch("[a-f0-9]{32}", sid):
            raise ValueError("服务 ID 无效")
        retained.discard(sid)
        parts[sid, "frontend"] = preview["haproxy_frontend"].rstrip()
        parts[sid, "backend"] = preview["haproxy_backend"].rstrip()
        for kind, field in (("rules", "authelia_access_control"), ("clients", "authelia_oidc_client")):
            parts.pop((sid, kind), None)
            content = _list_items(preview[field], kind)
            if content:
                parts[sid, kind] = content

    # A deleted registry row can still have a live route in an older bundle.
    hosts = set()
    backends = set()
    for (sid, kind), content in parts.items():
        if kind != "frontend":
            continue
        host = re.search(r"hdr\(Host\)\s+-i\s+(\S+)", content)
        backend = re.search(r"\buse_backend\s+(\S+)", content)
        if not host or not backend or host[1].lower() in hosts or backend[1] in backends:
            raise ValueError("与已有管理路由的域名或后端重复，请先核对原服务")
        hosts.add(host[1].lower())
        backends.add(backend[1])

    def section(kind: str, prefix: str = "") -> str:
        chunks = [prefix.rstrip()] if prefix else []
        for (sid, key), text in sorted(parts.items()):
            if key == kind:
                chunks.extend([f"# NAS_PANEL_ROUTE {sid} {kind}", text, _END])
        return "\n".join(chunks)

    def seal(body: str) -> str:
        return "# NAS_PANEL_GENERATED " + _hash(body) + "\n" + body if body else ""

    def prefix(kind: str, field: str) -> str:
        if previews:
            return previews[0][field]
        if not parts:
            return ""
        # The whole block has been verified above. Keep its generated shared
        # preamble unchanged, without deriving it from a possibly deleted row.
        _, _, body = previous[kind].partition("\n")
        lines = []
        for line in body.splitlines():
            if _ROUTE.fullmatch(line.strip()):
                break
            lines.append(line)
        return "\n".join(lines)

    auth = []
    blocks = {
        "haproxy_frontend": section("frontend", prefix("haproxy_frontend", "haproxy_common")),
        "haproxy_backends": section("backend", prefix("haproxy_backends", "haproxy_authelia_backend")),
    }
    for kind, heading in (("rules", _RULES), ("clients", _CLIENTS)):
        items = section(kind)
        name = "authelia_" + kind
        if name in previous:
            blocks[name] = items
        elif items:
            auth.extend([heading, items])
        elif kind == "rules" and _RULES in previous["authelia"]:
            # Do not drop the default-deny policy when removing its last rule.
            auth.append(_RULES + " []")
    blocks["authelia"] = "\n".join(auth)
    return {kind: seal(body) for kind, body in blocks.items()}, sorted(retained)


def lua_loaded(configs: list[str]) -> bool:
    """Structural check only. Never interpret comments as active global directives."""
    for text in configs:
        in_global = False
        path_ready = False
        for line in text.splitlines():
            try:
                args = shlex.split(line, comments=True)
            except ValueError:
                continue
            if not args:
                continue
            if args[0] == "global":
                in_global, path_ready = True, False
            elif args[0] in {"defaults", "frontend", "backend", "listen", "peers", "resolvers",
                              "cache", "userlist", "program", "ring", "mailers", "log-forward"}:
                in_global = False
            elif in_global and args[0] == "lua-prepend-path" and len(args) >= 2 and "?" in args[1]:
                path_ready = True
            elif in_global and path_ready and args[0] == "lua-load" and len(args) >= 2:
                if args[1].split("/")[-1] == "auth-request.lua":
                    return True
    return False


def bind_client(preview: dict, public_url: str, callback: str, secret_hash: str) -> None:
    """Substitute only validated, origin-bound fields on the private bundle path."""
    origin = urlsplit(public_url)
    url = urlsplit(callback)
    if (url.scheme != "https" or url.hostname != origin.hostname or url.port not in (None, 443)
            or url.username is not None or url.password is not None or url.query or url.fragment
            or not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::443)?/[A-Za-z0-9._~/-]+", callback)
            or any(part in (".", "..") for part in url.path.split("/"))):
        raise ValueError("OIDC 回调必须是同一公开域名下的 HTTPS 应用回调路径")
    if not re.fullmatch(r"\$pbkdf2-sha512\$[1-9][0-9]{0,8}\$[A-Za-z0-9./+_-]{8,128}={0,2}"
                        r"\$[A-Za-z0-9./+_-]{40,128}={0,2}", secret_hash):
        raise ValueError("请填写 Authelia 生成的 PBKDF2-SHA512 哈希，不能填写明文密钥")
    preview["authelia_oidc_client"] = (
        preview["authelia_oidc_client"]
        .replace("$pbkdf2-sha512$REPLACE_WITH_AUTHELIA_CLI_HASH", secret_hash)
        .replace("REPLACE_WITH_APPLICATION_CALLBACK_URI", callback)
    )
