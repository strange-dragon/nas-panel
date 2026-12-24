"""Docker 容器采集：通过 unix socket 调 Docker Engine API。"""
from __future__ import annotations

from typing import Any
import ipaddress
import json
import re
import time
from urllib.parse import urlsplit
import httpx
from .. import config, runtime_settings
from . import docker_hints, docker_snapshot

MB = 1024 * 1024
TIMEOUT = 1.5
MAX_LISTING_BYTES = 4 * MB
MAX_STATS_BYTES = 256 * 1024
MAX_CONTAINERS = 200
STATS_CONTAINERS = 24

def _snapshot_file() -> str:
    """Return the effective snapshot path without ever enabling the Socket."""
    path = runtime_settings.get_text("DOCKER_SNAPSHOT_FILE", config.DOCKER_SNAPSHOT_FILE).strip()
    if not path:
        return ""
    enabled = runtime_settings.get_bool("DOCKER_SNAPSHOT_ENABLE", bool(path))
    # Preserve the legacy env contract: an absent toggle defaults to the path.
    if (not runtime_settings.has_override("DOCKER_SNAPSHOT_ENABLE")
            and not getattr(config, "DOCKER_SNAPSHOT_ENABLE_EXPLICIT", False)):
        enabled = bool(path)
    return path if enabled else ""


def _client() -> httpx.Client | None:
    if _snapshot_file() or not config.DOCKER_SOCK:
        return None
    try:
        transport = httpx.HTTPTransport(uds=config.DOCKER_SOCK)
        return httpx.Client(transport=transport, timeout=TIMEOUT)
    except Exception:
        return None

def _bounded_json(client: httpx.Client, url: str, *, params: dict[str, Any] | None = None,
                  timeout: float = TIMEOUT, limit: int = MAX_LISTING_BYTES,
                  deadline: float | None = None) -> Any | None:
    """Read one Docker response with a byte and wall-clock bound."""
    try:
        with client.stream("GET", url, params=params, timeout=timeout) as response:
            response.raise_for_status()
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > limit:
                return None
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=64 * 1024):
                if deadline is not None and time.monotonic() >= deadline:
                    return None
                if len(body) + len(chunk) > limit:
                    return None
                body.extend(chunk)
            return json.loads(body)
    except (httpx.HTTPError, OSError, ValueError, TypeError, RecursionError):
        return None


def ping_docker() -> bool:
    if _snapshot_file():
        return docker_snapshot.read(_snapshot_file())[0] == "ready"
    client = _client()
    if client is None:
        return False
    try:
        with client:
            response = client.get("http://docker/_ping")
            return response.status_code == 200 and response.text.strip() == "OK"
    except (httpx.HTTPError, OSError):
        return False

def _compose_summary(listing: list[dict[str, Any]]) -> dict[str, Any]:
    """Count actual local Docker containers; not a remote Dockcg stack inventory."""
    projects: dict[str, dict[str, Any]] = {}
    running = unmanaged = 0
    for row in listing:
        if not isinstance(row, dict):
            raise ValueError("invalid container row")
        active = row.get("State") == "running"
        running += int(active)
        labels = row.get("Labels")
        project = labels.get("com.docker.compose.project") if isinstance(labels, dict) else None
        if not isinstance(project, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", project):
            unmanaged += 1
            continue
        record = projects.setdefault(project, {"name": project, "total": 0, "running": 0})
        record["total"] += 1
        record["running"] += int(active)
    return {"counts": {"containers_total": len(listing), "running_containers": running,
                       "compose_projects": len(projects), "unmanaged_containers": unmanaged},
            "compose_projects": sorted(projects.values(), key=lambda p: p["name"])[:24]}


def read_docker_result(*, full: bool = False) -> dict[str, Any]:
    if _snapshot_file():
        return docker_snapshot.summary(_snapshot_file(), full=full)
    if not config.DOCKER_SOCK:
        return {"state": "disabled", "containers": []}
    client = _client()
    if client is None:
        return {"state": "unreachable", "containers": []}
    rows: list[dict[str, Any]] = []
    try:
        # Keep listing and stats inside one short wall-clock budget. A slow
        # daemon may leave metrics unknown, but never blocks basic container rows.
        with client:
            deadline = time.monotonic() + TIMEOUT
            listing = _bounded_json(
                client, "http://docker/containers/json",
                params={"all": 1, "limit": MAX_CONTAINERS + 1},
                timeout=TIMEOUT, limit=MAX_LISTING_BYTES, deadline=deadline,
            )
            if not isinstance(listing, list):
                return {"state": "unreachable", "containers": []}
            truncated = len(listing) > MAX_CONTAINERS
            listing = listing[:MAX_CONTAINERS]
            summary = _compose_summary(listing)
            for index, container in enumerate(listing if full else listing[:STATS_CONTAINERS]):
                container_id = str(container.get("Id") or "")[:12]
                names = container.get("Names") or [""]
                name = str(names[0]).lstrip("/") if names else ""
                ports = container.get("Ports") or []
                port = None
                if ports:
                    port = ports[0].get("PublicPort") or ports[0].get("PrivatePort")
                cpu = mem = None
                if container.get("State") == "running" and index < STATS_CONTAINERS:
                    remaining = deadline - time.monotonic()
                    if remaining > 0.05:
                        stats = _bounded_json(
                            client, f"http://docker/containers/{container_id}/stats",
                            params={"stream": "false", "one-shot": "true"},
                            timeout=max(0.05, remaining), limit=MAX_STATS_BYTES, deadline=deadline,
                        )
                    else:
                        stats = None
                    if isinstance(stats, dict):
                        try:
                            cpu_stats = stats.get("cpu_stats") or {}
                            previous = stats.get("precpu_stats") or {}
                            cpu_delta = ((cpu_stats.get("cpu_usage") or {}).get("total_usage", 0)
                                         - (previous.get("cpu_usage") or {}).get("total_usage", 0))
                            system_delta = cpu_stats.get("system_cpu_usage", 0) - previous.get("system_cpu_usage", 0)
                            cores = cpu_stats.get("online_cpus") or len((cpu_stats.get("cpu_usage") or {}).get("percpu_usage") or []) or 1
                            if system_delta > 0 and cpu_delta > 0:
                                cpu = round(cpu_delta / system_delta * cores * 100, 1)
                            memory_usage = (stats.get("memory_stats") or {}).get("usage")
                            if memory_usage:
                                mem = round(memory_usage / MB)
                        except (ValueError, TypeError, OverflowError):
                            pass
                rows.append({"id": container_id, "name": name, "port": port, "cpu": cpu, "mem": mem,
                             "state": "running" if container.get("State") == "running" else "stopped"})
    except (httpx.HTTPError, ValueError, TypeError, OSError):
        return {"state": "unreachable", "containers": []}
    result = {"state": "partial" if truncated else "healthy", "containers": rows}
    stopped = [
        {"id": str(c.get("Id") or "")[:12],
         "name": str((c.get("Names") or [""])[0]).lstrip("/"), "state": "stopped"}
        for c in listing if c.get("State") != "running"
    ]
    if len(listing) > STATS_CONTAINERS and stopped:
        result["stopped"] = stopped
    if not truncated:
        result.update(summary)
    return result


def read_docker() -> list[dict[str, Any]]:
    return read_docker_result()["containers"]



def _safe_label_url(value: Any) -> str | None:
    """Validate an operator-supplied browser URL without contacting it."""
    if (not isinstance(value, str) or not value or len(value) > 2048
            or "\\" in value or "#" in value
            or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.netloc
                or parsed.username or parsed.password or parsed.fragment
                or not parsed.hostname):
            return None
        # Accessing .port rejects malformed/out-of-range explicit ports.
        _ = parsed.port
    except ValueError:
        return None
    return parsed.geturl()


def _published_tcp_mappings(container: dict[str, Any], internal_port: int) -> list[tuple[int, Any]]:
    """Return host ports and bind addresses for the labelled container port."""
    mappings = container.get("Ports")
    if not isinstance(mappings, list):
        return []
    published = []
    for item in mappings:
        if not isinstance(item, dict) or item.get("Type") != "tcp":
            continue
        public_port = item.get("PublicPort")
        if type(public_port) is int and 1 <= public_port <= 65535 and item.get("PrivatePort") == internal_port:
            published.append((public_port, item.get("IP")))
    return published


def _webui_host_port(mappings: list[tuple[int, Any]], host: str) -> int | None:
    """Use a unique mapping for the configured NAS host; never assume a bind is reachable."""
    try:
        address = ipaddress.ip_address(host.strip("[]"))
        address = getattr(address, "ipv4_mapped", None) or address
    except ValueError:
        address = None

    ports: set[int] = set()
    for public_port, bind in mappings:
        if not isinstance(bind, str) or "%" in bind:
            continue
        try:
            bound = ipaddress.ip_address(bind)
            bound = getattr(bound, "ipv4_mapped", None) or bound
        except ValueError:
            continue
        if bound.is_loopback:
            continue
        if bound == address or (bound.is_unspecified and (address is None or bound.version == address.version)):
            ports.add(public_port)
    return next(iter(ports)) if len(ports) == 1 else None


def _docker_public_url(labels: dict[str, Any]) -> str | None:
    """Read an optional explicit browser URL from trusted opt-in labels."""
    if "nas-panel.url" in labels:
        return _safe_label_url(labels.get("nas-panel.url"))
    host = labels.get("nas-panel.host")
    if not isinstance(host, str) or not host or host != host.strip() or any(
            char in host for char in "/?#@\\"):
        return None
    scheme = labels.get("nas-panel.scheme", "http")
    path = labels.get("nas-panel.path", "/")
    if not isinstance(scheme, str) or scheme.lower() not in ("http", "https"):
        return None
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    return _safe_label_url(f"{scheme.lower()}://{host}{path}")


def _suggested_candidate(name, project, service, hint):
    # The selection key changes when the inferred endpoint changes so a stale
    # confirmation cannot register a different host port after a service rebuild.
    if not hint or not isinstance(name, str) or not docker_snapshot.NAME.fullmatch(name):
        return None
    project = project if isinstance(project, str) and docker_snapshot.NAME.fullmatch(project) else None
    service = service if project and isinstance(service, str) and docker_snapshot.NAME.fullmatch(service) else None
    adapter = hint["adapter"]
    defaults = _docker_webui_defaults()
    host_port = docker_hints.address_port(hint, defaults["host"]) if defaults else None
    base = f"{defaults['scheme']}://{defaults['host']}:{host_port}" if host_port else ""
    return {"container_id": docker_hints.confirmation_id(project, service, name, base, hint),
            "name": name, "adapter_id": adapter,
            **({} if hint.get("needs_address") else {"port": hint.get("declared_port", docker_hints.PORTS[adapter])}),
            **{k: hint[k] for k in ("service_id_digest", "service_id_invalid") if k in hint},
            "base_url": base, "public_url": None, "published": True,
            "compose_project": project, "compose_service": service, "source": "docker-image",
            "network_note": ("识别到 qBittorrent，但无法确定 WebUI 端口。请填写 Panel 可达的 WebUI 地址，不要填写 BT 端口。"
                             if hint.get("needs_address") else
                             "根据已知镜像和已发布的应用 TCP 端口建议；尚未测试连通性。" if base else
                             "已识别应用，无法生成唯一可达地址。请填写 Panel 可达的服务端地址；不会使用容器 IP。")}


def _docker_service_candidate(container: dict[str, Any]) -> dict[str, Any] | None:
    """Prefer explicit labels; for unlabelled services expose only high-confidence hints."""
    labels = container.get("Labels") or {}
    if not isinstance(labels, dict):
        return None
    if "nas-panel.enable" not in labels:
        names = container.get("Names")
        name = names[0].removeprefix("/") if isinstance(names, list) and names and isinstance(names[0], str) else None
        return _suggested_candidate(name, labels.get("com.docker.compose.project"),
                                    labels.get("com.docker.compose.service"), docker_hints.infer_hint(container))
    if str(labels.get("nas-panel.enable", "")).lower() not in ("1", "true", "yes"):
        return None
    try:
        port = int(str(labels.get("nas-panel.port", "")))
    except (TypeError, ValueError):
        return None
    if not 1 <= port <= 65535 or container.get("State") != "running":
        return None
    # NetworkSettings is intentionally not required. A container can use
    # host networking or expose a valid NAS address via labels/defaults; never
    # infer or publish its internal container IP.
    networks = ((container.get("NetworkSettings") or {}).get("Networks") or {})
    if not isinstance(networks, dict):
        networks = {}
    names = container.get("Names") or []
    name = str(labels.get("nas-panel.name") or (names[0].lstrip("/") if names else container.get("Id", "")[:12]))[:100]
    adapter_id = str(labels.get("nas-panel.adapter", "generic-http"))
    bad_adapter = not re.fullmatch(r"[a-z0-9-]{1,40}", adapter_id)
    if bad_adapter:
        adapter_id = "generic-http"
    public_url = _docker_public_url(labels)
    mappings = _published_tcp_mappings(container, port)
    # Use the explicit URL verbatim. Otherwise use a suitable host-side port
    # with the configured host/scheme, never a container IP or private port.
    explicit_url = _safe_label_url(labels.get("nas-panel.base_url"))
    defaults = _docker_webui_defaults() if mappings and not explicit_url else None
    host_port = _webui_host_port(mappings, defaults["host"]) if defaults else None
    base_url = explicit_url
    if defaults and host_port is not None:
        base_url = f"{defaults['scheme']}://{defaults['host']}:{host_port}"
    container_id = str(container.get("Id") or "")[:12]
    service_id = str(labels.get("nas-panel.service-id") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{32}", service_id):
        service_id = ""
    compose_project = str(labels.get("com.docker.compose.project") or "")[:128]
    compose_service = str(labels.get("com.docker.compose.service") or "")[:128]
    return {
        "container_id": container_id,
        "service_id": service_id or None,
        **({"adapter_id_invalid": True} if bad_adapter else {}),
        **({"service_id_invalid": True} if "nas-panel.service-id" in labels and not service_id else {}),
        "name": name,
        "adapter_id": adapter_id,
        "base_url": base_url or "",
        "public_url": public_url,
        "port": port,
        "published": bool(mappings),
        "image": str(container.get("Image") or "")[:160],
        "networks": sorted(str(key)[:80] for key in networks.keys()),
        "compose_project": compose_project or None,
        "compose_service": compose_service or None,
        "source": "docker-label",
        "network_note": (
            "已读取明确的 nas-panel.base_url 标签；请确认地址后再注册。"
            if explicit_url else
            "已使用部署时配置的 NAS 主机和已发布的宿主端口；请确认地址后再注册。"
            if base_url else
            "没有与 NAS 主机对应的唯一宿主端口；请填写服务地址。"
            if defaults else
            "未生成可达服务地址；请在预览中填写 NAS 可达的地址，不能直接使用容器 IP。"
        ),
    }


def discover_web_services() -> dict[str, Any]:
    """Return admin-reviewable candidates without probing or creating services."""
    snapshot_path = _snapshot_file()
    if snapshot_path:
        state, doc = docker_snapshot.read(snapshot_path)
        if not doc:
            return {"available": False, "services": [], "message":
                    "Docker 只读清单已过期。" if state == "stale" else "无法读取 Docker 只读清单。"}
        if doc["schema_version"] == 1:
            return {"available": False, "services": [], "message":
                    "当前只读采集器不提供关联建议。可升级至 v2，或在 Docker 项目与端口中手动关联。"}
        services = []
        for row in doc["containers"]:
            if row["state"] == "running":
                candidate = _suggested_candidate(row["name"], row["project"], row["service"], row["hint"])
                if candidate:
                    services.append(candidate)
        return {"available": True, "services": services, "truncated": doc["truncated"]}
    if not config.DOCKER_SOCK:
        return {"available": False, "services": [], "message": "Docker 状态采集未启用"}
    client = _client()
    if client is None:
        return {"available": False, "services": [], "message": "Docker Socket 未配置或不可用"}
    try:
        with client:
            rows = _bounded_json(
                client, "http://docker/containers/json",
                params={"all": 0, "limit": MAX_CONTAINERS + 1},
                timeout=TIMEOUT, limit=MAX_LISTING_BYTES,
                deadline=time.monotonic() + TIMEOUT,
            )
            if not isinstance(rows, list):
                return {"available": False, "services": [], "message": "无法读取 Docker 容器清单"}
            truncated = len(rows) > MAX_CONTAINERS
            services = []
            for row in rows[:MAX_CONTAINERS]:
                if isinstance(row, dict):
                    candidate = _docker_service_candidate(row)
                    if candidate:
                        services.append(candidate)
            result = {"available": True, "services": services}
            if truncated:
                result.update({"truncated": True, "message": "Docker 容器清单已截断；仅展示前 200 个容器"})
            return result
    except (httpx.HTTPError, ValueError, TypeError, OSError):
        return {"available": False, "services": [], "message": "无法读取 Docker 容器清单"}


def _docker_webui_defaults() -> dict[str, str] | None:
    """Return a validated, non-secret WebUI form template, if configured."""
    host = str(getattr(config, "DOCKER_WEBUI_HOST", "") or "").strip()
    scheme = str(getattr(config, "DOCKER_WEBUI_SCHEME", "") or "").strip().lower()
    if not host or scheme not in ("http", "https"):
        return None
    candidate = _safe_label_url(f"{scheme}://{host}")
    if not candidate:
        return None
    try:
        parsed = urlsplit(candidate)
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment or parsed.port is not None:
            return None
        normalized = parsed.hostname or ""
    except ValueError:
        return None
    if not normalized:
        return None
    # Keep the bracket form expected by the browser URL builder for IPv6.
    display_host = f"[{normalized}]" if ":" in normalized else normalized
    return {"host": display_host, "scheme": parsed.scheme}


def read_docker_inventory() -> dict[str, Any]:
    """One bounded listing for admin setup; never contact a published service."""
    import json

    def empty(state: str) -> dict[str, Any]:
        result: dict[str, Any] = {"state": state, "containers": [], "truncated": False}
        defaults = _docker_webui_defaults()
        if defaults:
            result["webui_defaults"] = defaults
        return result

    if _snapshot_file():
        result = docker_snapshot.inventory(_snapshot_file())
        defaults = _docker_webui_defaults()
        if defaults and isinstance(result, dict):
            result["webui_defaults"] = defaults
        return result
    if not config.DOCKER_SOCK:
        return empty("disabled")
    client = _client()
    if client is None:
        return empty("unreachable")
    try:
        body = bytearray()
        with client, client.stream("GET", "http://docker/containers/json", params={"all": 0}) as response:
            response.raise_for_status()
            for part in response.iter_bytes(chunk_size=65536):
                if len(body) + len(part) > 4 * MB:
                    return empty("unreachable")
                body.extend(part)
        rows = json.loads(body)
        if not isinstance(rows, list):
            return empty("unreachable")
    except (httpx.HTTPError, ValueError, OSError):
        return empty("unreachable")

    def safe_name(value: Any) -> str | None:
        return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", value) else None

    result = empty("ready")
    result["truncated"] = len(rows) > 200
    for row in rows[:200]:
        if not isinstance(row, dict) or row.get("State") != "running":
            continue
        names = row.get("Names")
        first = names[0] if isinstance(names, list) and names else None
        name = safe_name(first.lstrip("/")) if isinstance(first, str) else None
        if not name:
            continue
        labels = row.get("Labels")
        if not isinstance(labels, dict):
            labels = {}
        project = safe_name(labels.get("com.docker.compose.project"))
        service = safe_name(labels.get("com.docker.compose.service")) if project else None
        mappings = row.get("Ports")
        ports = set()
        if isinstance(mappings, list):
            # Limit published mappings, not raw Engine rows (dual-stack or expose-only).
            for item in mappings:
                if not isinstance(item, dict) or item.get("Type") != "tcp":
                    continue
                host, internal = item.get("PublicPort"), item.get("PrivatePort")
                if any(type(port) is not int or not 1 <= port <= 65535 for port in (host, internal)):
                    continue
                bind = item.get("IP")
                if not isinstance(bind, str) or not bind or len(bind) > 64 or "%" in bind:
                    continue
                try:
                    address = ipaddress.ip_address(bind)
                except ValueError:
                    continue
                if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
                    address = address.ipv4_mapped
                scope = "any" if address.is_unspecified else "loopback" if address.is_loopback else "specific"
                key = (host, internal, scope)
                if len(ports) == 128 and key not in ports:
                    result["truncated"] = True
                    break
                ports.add(key)
        if project or ports:
            result["containers"].append({
                "name": name, "project": project, "service": service,
                "ports": [{"host_port": h, "container_port": i, "protocol": "tcp", "binding": b}
                          for h, i, b in sorted(ports)],
            })
    result["containers"].sort(key=lambda row: (row["project"] or "", row["service"] or "", row["name"]))
    return result
