"""Worker for check_local.py --performance; no listener, external I/O, or live configuration."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import os
import socket
from pathlib import Path
from statistics import median
import time
from unittest.mock import patch

ORIGIN = "https://panel-fixture.invalid"


async def measure(mode: str, tabs: int, seconds: float) -> dict:
    import httpx
    import psutil
    from app import auth, config, main, snapshot
    from app.integrations import runtime, store

    hits = Counter()
    bytes_per_message = []
    first_ms = []

    def measure_source(name, data):
        def read():
            hits[name] += 1
            return data(hits[name]) if callable(data) else data
        return read

    async def adapter(*_):
        hits["adapter"] += 1
        return {"adapter": "webmusic", "state": "healthy", "now_state": "healthy",
                "now": [{"title": "Fixture track", "artist": "Fixture artist"}]}

    real_snapshot = main.snapshot

    async def wrap_snapshot(*args, **kwargs):
        hits["snapshots"] += 1
        return await real_snapshot(*args, **kwargs)

    async def poll(client, deadline):
        began = time.monotonic()
        while time.monotonic() < deadline:
            response = await client.get("/api/panel")
            response.raise_for_status()
            if "monitor" not in response.json():
                raise RuntimeError("Unexpected authenticated panel response")
            bytes_per_message.append(len(response.content))
            if began is not None:
                first_ms.append((time.monotonic() - began) * 1000)
                began = None
            await asyncio.sleep(min(config.SNAPSHOT_INTERVAL, max(0, deadline - time.monotonic())))

    async def ws(cookie, deadline):
        began = time.monotonic()
        incoming = asyncio.Queue()
        incoming.put_nowait({"type": "websocket.connect"})

        async def send(message):
            nonlocal began
            if message["type"] == "websocket.close":
                raise RuntimeError("Fixture dashboard rejected or closed WebSocket")
            if message["type"] == "websocket.send":
                bytes_per_message.append(len(message["text"].encode("utf-8")))
                if began is not None and json.loads(message["text"])["key"] == "monitor":
                    first_ms.append((time.monotonic() - began) * 1000)
                    began = None

        scope = {"type": "websocket", "scheme": "wss", "path": "/api/ws", "root_path": "",
                 "query_string": b"", "subprotocols": [],
                 "headers": [(b"cookie", cookie.encode()), (b"origin", ORIGIN.encode())]}
        try:
            async with asyncio.timeout_at(deadline):
                await main.app(scope, incoming.get, send)
        except TimeoutError:
            if began is not None:
                raise RuntimeError("Fixture dashboard sent no monitor on WebSocket")
        else:
            raise RuntimeError("Fixture WebSocket ended before measurement window")

    def blocked_network(*_args, **_kwargs):
        raise AssertionError("The panel fixture cannot access the network")

    db = config.DATA_DIR / f"measure-{mode}-{tabs}.sqlite3"
    with patch.multiple(config, AUTH_DB_PATH=db, SESSION_SECRET="fixture-only-" * 4,
                        OIDC_ISSUER_URL=ORIGIN, OIDC_CLIENT_ID="fixture", OIDC_CLIENT_SECRET="fixture",
                        OIDC_REDIRECT_URI=ORIGIN + "/api/auth/callback", PANEL_PUBLIC_ORIGIN=ORIGIN,
                        OIDC_ADMIN_GROUPS=("fixture-admins",), SERVICE_ENCRYPTION_KEY="fixture-only-" * 4,
                        SESSION_COOKIE_SECURE=True, WEATHER_ENABLE=True, UPDATES_ENABLE=True), \
         patch.object(socket, "getaddrinfo", blocked_network), \
         patch.object(socket.socket, "connect", blocked_network), \
         patch.object(socket.socket, "connect_ex", blocked_network), \
         patch.object(main, "snapshot", wrap_snapshot), \
         patch.object(snapshot, "_fast_host", measure_source("fast", lambda n: {
             "system": {"host": "fixture", "online": True, "cpu": n % 100},
             "monitor": {"cpu": [n % 100], "net": [0]}})), \
         patch.object(snapshot.sysc, "read_storage", measure_source("storage", {"pools": []})), \
         patch.object(snapshot.updc, "read_updates", measure_source("updates", {"total": 0})), \
         patch.object(snapshot.wxc, "read_weather", measure_source("weather", {"temp": 20})), \
         patch.object(runtime, "_collect_uncached", adapter):
        await main.startup()
        user = {"id": "synthetic-panel-admin", "role": "admin", "groups": []}
        cookie = auth.SESSION_COOKIE + "=" + auth.create_session(user, "")
        store.create_service({"name": "Fixture music", "adapter_id": "webmusic", "base_url": ORIGIN,
                              "public_url": ORIGIN, "visibility": "admin"}, user["id"])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url=ORIGIN,
                                     headers={"cookie": cookie}, trust_env=False) as client:
            loop = asyncio.get_running_loop()
            process = psutil.Process()
            # Endpoint RSS only, measured before and after the timed fixture; no sampling overhead.
            rss_before = process.memory_info().rss
            started, cpu_before = loop.time(), time.process_time()
            deadline = started + seconds
            if tabs:
                call, argument = (ws, cookie) if mode == "ws" else (poll, client)
                await asyncio.gather(*(call(argument, deadline) for _ in range(tabs)))
            else:
                await asyncio.sleep(seconds)
            elapsed, cpu = loop.time() - started, time.process_time() - cpu_before
            rss_after = process.memory_info().rss

    if len(first_ms) != tabs or (not tabs and (hits or bytes_per_message)):
        raise RuntimeError("Fixture did not exercise the requested number of clients")
    return {"transport": mode, "clients": tabs, "elapsed_s": round(elapsed, 3),
            "process_cpu_ms": round(cpu * 1000, 2), "rss_start_bytes": rss_before,
            "rss_end_bytes": rss_after, "first_delivery_median_ms": round(median(first_ms), 2) if tabs else None,
            "asgi_messages": len(bytes_per_message), "asgi_payload_bytes": sum(bytes_per_message),
            "work": {key: hits[key] for key in ("snapshots", "fast", "storage", "updates", "weather", "adapter")}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transport", choices=("idle", "ws", "poll"))
    parser.add_argument("clients", type=int, choices=(0, 1, 2, 5))
    parser.add_argument("seconds", type=float, choices=(12,))
    args = parser.parse_args()
    if (args.transport == "idle") != (args.clients == 0):
        parser.error("Only idle uses zero clients")
    root = Path(__file__).resolve().parents[2]
    if (os.environ.get("APP_ENV") != "test" or os.environ.get("HOME") != str(root / "home")
            or not root.name.startswith("nas-panel-check-") or (root / "server" / ".env").read_bytes() != b""):
        parser.error("Use tools/check_local.py --performance, not the worker directly")
    print(json.dumps(asyncio.run(measure(args.transport, args.clients, args.seconds)), sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
