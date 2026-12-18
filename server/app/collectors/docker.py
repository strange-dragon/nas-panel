"""Docker 容器采集：通过 unix socket 调 Docker Engine API。"""
from __future__ import annotations

import base64
import json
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
    try:
        with client:
            r = client.get("http://docker/containers/json", params={"all": 1})
            r.raise_for_status()
            listing = r.json()
    except Exception:
        return []
    if not isinstance(listing, list):
        return []

    rows: list[dict[str, Any]] = []
    for c in listing[:24]:
        cid = (c.get("Id") or "")[:12]
        name = (c.get("Names") or [""])[0].lstrip("/") if c.get("Names") else ""
        ports = c.get("Ports") or []
        port = None
        if ports:
            p = ports[0]
            port = p.get("PublicPort") or p.get("PrivatePort")
        cpu = mem = None
        if c.get("State") == "running":
            try:
                with client:
                    r = client.get(
                        f"http://docker/containers/{cid}/stats",
                        params={"stream": "false", "one-shot": "true"},
                    )
                    r.raise_for_status()
                    st = r.json()
                cd = st.get("cpu_stats") or {}
                pd = st.get("precpu_stats") or {}
                cpu_delta = (
                    (cd.get("cpu_usage") or {}).get("total_usage", 0)
                    - (pd.get("cpu_usage") or {}).get("total_usage", 0)
                )
                sys_delta = cd.get("system_cpu_usage", 0) - pd.get("system_cpu_usage", 0)
                cores = cd.get("online_cpus") or len((cd.get("cpu_usage") or {}).get("percpu_usage") or []) or 1
                if sys_delta > 0 and cpu_delta > 0:
                    cpu = round(cpu_delta / sys_delta * cores * 100, 1)
                usage = (st.get("memory_stats") or {}).get("usage")
                if usage:
                    mem = round(usage / MB)
            except Exception:
                pass
        rows.append({
            "id": cid,
            "name": name,
            "port": port,
            "cpu": cpu,
            "mem": mem,
            "state": "running" if c.get("State") == "running" else "stopped",
        })
    return rows
