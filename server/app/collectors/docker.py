"""Docker 容器采集：通过 unix socket 调 Docker Engine API。"""
from __future__ import annotations

from typing import Any
import httpx
from .. import config

MB = 1024 * 1024
TIMEOUT = 1.5

def _client() -> httpx.Client | None:
    if not config.DOCKER_SOCK:
        return None
    try:
        transport = httpx.HTTPTransport(uds=config.DOCKER_SOCK)
        return httpx.Client(transport=transport, timeout=TIMEOUT)
    except Exception:
        return None

def read_docker() -> list[dict[str, Any]]:
    client = _client()
    if client is None:
        return []
    rows: list[dict[str, Any]] = []
    try:
        # Keep one client context open across listing and per-container stats calls.
        with client:
            response = client.get("http://docker/containers/json", params={"all": 1})
            response.raise_for_status()
            listing = response.json()
            if not isinstance(listing, list):
                return []
            for container in listing[:24]:
                container_id = str(container.get("Id") or "")[:12]
                names = container.get("Names") or [""]
                name = str(names[0]).lstrip("/") if names else ""
                ports = container.get("Ports") or []
                port = None
                if ports:
                    port = ports[0].get("PublicPort") or ports[0].get("PrivatePort")
                cpu = mem = None
                if container.get("State") == "running":
                    try:
                        stats_response = client.get(
                            f"http://docker/containers/{container_id}/stats",
                            params={"stream": "false", "one-shot": "true"},
                        )
                        stats_response.raise_for_status()
                        stats = stats_response.json()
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
                    except (httpx.HTTPError, ValueError, TypeError):
                        pass
                rows.append({"id": container_id, "name": name, "port": port, "cpu": cpu, "mem": mem,
                             "state": "running" if container.get("State") == "running" else "stopped"})
    except (httpx.HTTPError, ValueError, TypeError):
        return rows
    return rows
