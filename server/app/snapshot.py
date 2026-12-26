"""快照聚合：把各采集器结果组装成前端 /api/panel 契约，含缓存与告警派生。"""
from __future__ import annotations

import asyncio
import math
import time
from typing import Any

import psutil

from . import config, runtime_settings
from .sampling import Observation, coordinator
from .collectors import host_file
from .collectors import system as sysc
from .collectors import ziwei as zwc
from .collectors import weather as wxc
from .collectors import updates as updc
from .integrations import store, runtime, registry

# Keep dashboard transfer history useful without exposing unbounded upstream lists.
_MAX_TRANSFER_ROWS = 8

def _build_alerts(pools: list[dict], docker: list[dict], updates: dict | None = None, *, docker_sources: list[dict] | None = None) -> list[dict]:
    """告警只写「要人做什么」，由数据派生，不手写。"""
    out: list[dict] = []
    for p in pools:
        if p.get("measurement_state") not in (None,"fresh"):
            continue
        # Old/custom snapshots may only carry the display-unit pair. A live
        # sample always supplies both byte counts; never mix the two scales.
        used, total = ((p.get("used_bytes"), p.get("total_bytes")) if "total_bytes" in p
                       else (p.get("used"), p.get("total")))
        if type(total) not in (int, float) or type(used) not in (int, float) or not 0 <= used <= total or not total:
            continue
        if 100 * used >= 80 * total:
            pct = f"{100 * used / total:.1f}".removesuffix(".0")
            out.append({
                "id": f"pool-{p['id']}", "tone": "warn", "key": "存储",
                "title": f"{p['name']} 已用 {pct}%，请检查剩余空间", "act": "清理",
            })
    for d in docker:
        if d.get("state") != "running":
            out.append({
                "id": f"ct-{d['id']}", "tone": "warn", "key": "容器",
                "title": f"{d.get('name', d['id'])} 不在运行状态", "act": "看日志",
            })
    # An authorized configured source that could not be fully observed is
    # not proof of no stopped containers. Preserve verified stopped rows,
    # and explicitly show the gap rather than a misleading green empty card.
    coverage=[]
    for source in docker_sources or []:
        status=source.get("data_state")
        if status in ("healthy","empty"):
            continue
        reason={"partial":"容器清单不完整","stale":"容器清单已过期",
                "disabled":"容器状态采集未启用"}.get(status,"容器状态暂无法核实")
        coverage.append({"id":f"docker-source-{source['id']}","tone":"warn","key":"容器采集",
                    "title":f"{source['name']}：{reason}，无法确认全部容器状态","act":"检查采集"})
    # Coverage gaps must remain near the top of the small home preview.
    out=coverage+out
    if updates and updates.get("index_status") == "stale":
        out.append({"id": "sys-updates", "tone": "warn", "key": "系统",
                    "title": "面板环境的本地软件包索引已过期或时间异常，无法判断更新", "act": "检查索引"})
    elif updates and updates.get("total"):
        sec = updates.get("security") or 0
        title = f"面板环境的本地索引：{updates['total']} 个包可升级"
        if sec:
            title += f"（{sec} 个安全更新）"
        out.append({"id": "sys-updates", "tone": "warn" if sec else "info",
                    "key": "系统", "title": title, "act": "升级"})
    return out


def _fast_host() -> dict[str, Any]:
    """Only the single-flight admin sampler updates the incremental history."""
    cpu = sysc.read_cpu()
    mem = sysc.read_mem()
    net = sysc.read_net()
    sysc.push_history(cpu, net)
    return {
        "system": {
            "host": sysc.host_name(), "uptime": sysc.uptime_str(), "online": True,
            "cpu": cpu,
            "cores": psutil.cpu_count(),
            "temp": sysc.read_temp(), "ram": mem,
            "net": net,
            "netCap": config.NET_CAP,
        },
        "monitor": {"cpu": sysc.cpu_history(), "net": sysc.net_history()},
    }


def _public_host() -> dict[str, Any]:
    """Return a deliberately small host summary safe for household members."""
    cpu = sysc.read_cpu()
    memory = sysc.read_mem()
    ram_percent = None
    if memory and memory.get("total"):
        ram_percent = round(memory["used"] * 100 / memory["total"])
    return {
        "system": {
            "host": sysc.host_name(),
            "uptime": sysc.uptime_str(),
            "online": True,
            "cpu": cpu,
            "ram": {"percent": ram_percent},
            "restricted": True,
            "public_summary": True,
        },
        "monitor": {"cpu": [], "net": []},
    }


def _public_storage_summary(observation: Observation) -> dict[str, Any]:
    """Project storage to an aggregate percentage without mount names or paths."""
    if observation.state != "fresh":
        return {"state": observation.state}
    raw = observation.data
    if isinstance(raw, dict) and isinstance(raw.get("used_percent"), (int, float)) \
            and not isinstance(raw.get("used_percent"), bool) and raw["used_percent"] == raw["used_percent"] \
            and 0 <= raw["used_percent"] <= 100:
        return {"state": "ready", "used_percent": round(float(raw["used_percent"]), 1)}
    pools = raw.get("pools") if isinstance(raw, dict) else None
    if not isinstance(pools, list):
        return {"state": "unavailable"}
    total = 0.0
    used = 0.0
    for pool in pools:
        if not isinstance(pool, dict):
            continue
        # Convert each pair to a shared scale before combining mixed legacy and current samples.
        if "total_bytes" in pool:
            pool_total, pool_used = pool.get("total_bytes"), pool.get("used_bytes")
        else:
            pool_total, pool_used = pool.get("total"), pool.get("used")
            if type(pool_total) in (int,float) and type(pool_used) in (int,float):
                pool_total, pool_used = pool_total*1e12, pool_used*1e12
        valid_number = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and value == value
        if not valid_number(pool_total) or not valid_number(pool_used) or pool_total <= 0 or pool_used < 0 or pool_used > pool_total:
            return {"state": "unavailable"}
        total += float(pool_total)
        used += float(pool_used)
    if total <= 0 or used < 0 or used > total:
        return {"state": "unavailable"}
    return {"state": "ready", "used_percent": max(0, min(100, round(used * 100 / total, 1)))}


def _public_network_summary(observation: Observation) -> dict[str, Any]:
    """Project throughput only; never expose interface names, addresses, or counters."""
    if observation.state != "fresh":
        return {"state": observation.state}
    raw = observation.data
    if not isinstance(raw, dict):
        return {"state": "unavailable"}
    values = {"down_mb_s": raw.get("down"), "up_mb_s": raw.get("up")}
    for value in values.values():
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value != value or value < 0:
            return {"state": "unavailable"}
    return {"state": "ready", **{key: round(float(value), 1) for key, value in values.items()}}


async def _host_snapshot(user: dict[str, Any], *, ziwei_available:bool=False) -> dict[str, Any]:
    # Status metadata is projected alongside values, never a shared assembled view.
    state = coordinator()
    async def own_ziwei():
        return await zwc.read_for_user(user,state,registered_available=ziwei_available)

    calls = [state.observe("weather", wxc.read_weather, 600, stale_for=1800, enabled=runtime_settings.get_bool("WEATHER_ENABLE", config.WEATHER_ENABLE)),
             own_ziwei()]
    # Deployment-only optional data plane. Do not collect local disks just to
    # discard them when a verified fresh host snapshot is available. Never mix
    # local and host sources within a status block; missing readings stay absent.
    if config.HOST_METRICS_FILE:
        host = await state.observe("approved-host-metrics", lambda: host_file.read(config.HOST_METRICS_FILE),
                                   5, stale_for=0)
        if host.state == "fresh" and isinstance(host.data, dict) and host_file.validate(host.data,time.time()):
            admin = user.get("role")=="admin"
            system, storage = host_file.project(host.data, admin=admin)
            if admin:
                weather, (zstate,ziwei), updates = await asyncio.gather(*calls,state.observe("admin-updates",
                    updc.read_updates,1800,stale_for=1800,enabled=runtime_settings.get_bool("UPDATES_ENABLE",config.UPDATES_ENABLE)))
            else:
                weather, (zstate,ziwei) = await asyncio.gather(*calls)
                updates = Observation("restricted")
            status = host.metadata() if admin else Observation("restricted").metadata()
            return {"system":system,"storage":storage,"updates":updates.data,"monitor":{"cpu":[],"net":[]},
                    "weather":weather.data,"ziwei":ziwei,"sourceStatus":{"system":status,
                    "storage":(status if not admin or storage["pools"] else Observation("unavailable").metadata()),
                    "network":(status if not admin or system.get("net") is not None else Observation("unavailable").metadata()),
                    "updates":updates.metadata(),"weather":weather.metadata(),"ziwei":Observation(zstate).metadata()}}
    if user.get("role") != "admin":
        weather, (ziwei_state, ziwei), public_host, member_storage, member_network = await asyncio.gather(
            *calls,
            state.observe("member-host", _public_host, 15, stale_for=60),
            state.observe("member-storage-summary", sysc.read_storage_summary, 60, stale_for=300, enabled=not bool(config.HOST_METRICS_FILE)),
            state.observe("member-network-summary", sysc.read_net, 15, stale_for=60))
        restricted = Observation("restricted").metadata()
        public_data = public_host.data or {"system": {"restricted": True}, "monitor": {"cpu": [], "net": []}}
        public_system = dict(public_data.get("system") or {})
        public_system["measurement_scope"] = "panel_runtime"
        if config.HOST_METRICS_FILE: public_system["host_snapshot_unavailable"] = True
        public_system["storage_summary"] = _public_storage_summary(member_storage)
        public_system["network_summary"] = _public_network_summary(member_network)
        public_data = {**public_data, "system": public_system}
        return {**public_data,
                "storage": {"pools": []}, "updates": None, "weather": weather.data, "ziwei": ziwei,
                "sourceStatus": {"system": restricted, "storage": restricted,
                                 "network": restricted, "updates": restricted,
                                 "weather": weather.metadata(), "ziwei": Observation(ziwei_state).metadata()}}

    weather, (ziwei_state, ziwei), fast, storage, updates = await asyncio.gather(
        *calls, state.observe("admin-fast", _fast_host, 3, stale_for=30),
        state.observe("admin-storage", sysc.read_storage, 60, stale_for=300, enabled=not bool(config.HOST_METRICS_FILE)),
        state.observe("admin-updates", updc.read_updates, 1800, stale_for=1800, enabled=runtime_settings.get_bool("UPDATES_ENABLE", config.UPDATES_ENABLE)))
    # Copy top-level values before enriching them; expired measurements never appear as live values.
    fast_data = fast.data or {}
    system = dict(fast_data.get("system") or {})
    system["measurement_scope"] = "panel_runtime"
    if config.HOST_METRICS_FILE: system["host_snapshot_unavailable"] = True
    if storage.data is not None:
        pools = storage.data.get("pools") or []
        total = sum(p["total_bytes"] for p in pools if p.get("total_bytes"))
        if total and all("used_bytes" in p and "total_bytes" in p for p in pools):
            system["storage"] = sysc.storage_fields(sum(p["used_bytes"] for p in pools), total)
        elif pools and all("total_bytes" not in p and "used_bytes" not in p for p in pools):
            # External legacy projections: preserve their existing display pair.
            system["storage"] = {"used": sysc.rounded_tb(sum(p.get("used",0) for p in pools)),
                                 "total": sysc.rounded_tb(sum(p.get("total",0) for p in pools))}
    return {"system": system, "monitor": fast_data.get("monitor") or {"cpu": [], "net": []},
            "storage": storage.data or {"pools": []}, "updates": updates.data,
            "weather": weather.data, "ziwei": ziwei,
            "sourceStatus": {"system": fast.metadata(), "storage": storage.metadata(),
                             "updates": updates.metadata(), "weather": weather.metadata(), "ziwei": Observation(ziwei_state).metadata()}}

async def snapshot(force: bool = False, *, user: dict[str, Any]) -> dict[str, Any]:
    """Build the dashboard from the same service ACL used by the service center.

    Never fall back to deployment-wide credentials or sample business data.
    Do not cache an assembled snapshot across permission changes.
    Explicit refresh revalidates adapters after a short anti-burst floor.
    """
    if not user.get("id"):
        raise ValueError("authenticated user required")
    # Only use permission-filtered registry records. Keep internal configuration server-side.
    entries = store.list_services(user)
    favorites = {item["id"] for item in entries if item.get("favorite")}
    async def collect(entry):
        sid = entry["id"]
        service = store.get_service(sid, user["id"])
        if not service or not store.can_access(service, user):
            return None
        adapter = service["adapter_id"]
        data = {}
        # Dispatch every registered service through the runtime adapter registry.
        # Unknown or manifest-only adapters are handled safely by runtime and never
        # execute arbitrary code. Keeping dispatch here generic lets REST/generic HTTP
        # integrations reach the dashboard without another snapshot allowlist edit.
        try:
            data = await asyncio.wait_for(runtime.collect_service_data(service, user, refresh=force),
                                          config.PANEL_COLLECTION_BUDGET)
        except TimeoutError:
            # The dashboard's soft wait budget is deliberately shorter than the
            # runtime's bounded adapter deadline. It must not turn queued or
            # healthy but still in-flight network collection into a false failure.
            # Keep the same global caps and let the exact accounted flight finish.
            partial = runtime.partial_music_snapshot(service, user)
            pending = adapter in {"jellyfin", "qbittorrent", "aria2"} and coordinator().adapter_pending(
                str(sid), str(user["id"]), service["revision"], adapter)
            data = partial or {"state": "pending" if pending else "unavailable"}
        except Exception:
            # A failed service must not break the dashboard or expose upstream error details.
            data = {"state": "unavailable"}
        return sid, service, data
    result, rows = await asyncio.gather(_host_snapshot(user,ziwei_available=any(e.get("adapter_id")=="ziwei" for e in entries)), asyncio.gather(*(collect(e) for e in entries)))
    collected = [item for item in rows if item is not None]

    # Check every instance after all awaited collection, not just immediately after its own I/O.
    services, docker, clients, games = [], [], [], []
    authorized_activity_entries = []
    stopped: list[dict] = []
    media_instances, music_instances, game_instances, rest_instances = [], [], [], []
    for sid, service, data in collected:
        adapter = service["adapter_id"]
        current = store.get_service(sid, user["id"])
        if (not current or current.get("id") != service.get("id") or
                current.get("revision") != service.get("revision") or
                not store.can_access(current, user)):
            continue
        entry = store.for_user(current, user)
        authorized_activity_entries.append(entry)
        state = data.get("state") or (entry.get("health") or {}).get("state")
        manifest = registry.get_manifest(adapter) or {}
        view = manifest.get("dashboard_view", "home")
        account_state = data.get("account_state")
        # Reachability and account authorization are separate dimensions. A
        # reachable Jellyfin server can still have a missing or invalid token;
        # expose that explicitly instead of presenting the card as usable.
        auth_errors = {"credentials_required", "invalid_credentials", "auth_required"}
        auth_state = account_state in auth_errors or (adapter == "rest-http" and state in auth_errors)
        rest_metrics = {}
        if adapter == "rest-http" and state == "ready":
            settings = current.get("settings") or {}
            mapping = settings.get("mapping", {}) if isinstance(settings, dict) else {}
            values = data.get("data")
            if isinstance(mapping, dict) and isinstance(values, dict):
                for key in list(mapping)[:16]:
                    value = values.get(key)
                    if isinstance(value, str):
                        rest_metrics[key] = value[:160]
                    elif type(value) in (bool, int) or (type(value) is float and math.isfinite(value)):
                        rest_metrics[key] = value
        services.append({
            "id": sid, "name": entry["name"], "icon": entry["icon"],
            "url": entry.get("url") or "", "adapter_id": adapter,
            "group": view if view != "home" else "apps",
            "widgets": manifest.get("default_widgets", []),
            "favorite": sid in favorites,
            "data_state": account_state or state or "unknown",
            **({"scope": "web_only"} if adapter == "dockcg" else {"scope": "identity_only"} if adapter == "metax" else {}),
            **({"metrics": rest_metrics} if adapter == "rest-http" else {}),
            "status": "auth" if auth_state else ("up" if adapter == "rest-http" and state == "ready" else {"healthy": "up", "unhealthy": "down", "unreachable": "down"}.get(state, "unknown")),
        })
        # Instances contain only collector-whitelisted fields; never return registry secrets.
        summary = {"id": sid, "name": entry["name"], "url": entry.get("url") or "",
                   "state": data.get("account_state") or state or "unknown"}
        if adapter == "rest-http":
            rest_instances.append({**summary, "metrics": rest_metrics})
        if adapter == "jellyfin":
            recent = data.get("recent") or []
            media_instances.append({**summary, "recent": recent,
                                    "jellyfin_server_id": (data.get("server") or {}).get("id"),
                                    "last_completed": data.get("last_completed"), "played_state": data.get("played_state"),
                                    "recommendation_revision": service.get("revision"),
                                    "recommendation_scope": service.get("credential_mode"), "continue": data.get("continue"),
                                    "recent_state": data.get("recent_state"),
                                    "continue_state": data.get("continue_state"),
                                    "library": data.get("library")})
        elif adapter in {"opensubsonic", "webmusic"}:
            supports_albums = "album-grid" in manifest.get("default_widgets", [])
            albums = (data.get("recent_albums") or []) if supports_albums else []
            # The main music page consumes the same read-only, per-user data as the
            # service detail page.  Project optional sections only when their collector
            # explicitly reports ready; never replay a stale/error payload as live data.
            # Optional webMusic sections are a strict read-only contract.  A
            # provider may fail one section without invalidating the authenticated
            # service, but only an explicitly ready, list-shaped section is exposed.
            raw_now = data.get("now")
            now_state = data.get("now_state")
            # Older read-only adapters only returned a sanitized now list. Keep
            # that contract compatible, while an explicit non-ready state wins.
            if "now_state" not in data and isinstance(raw_now, list):
                now_state = "ready"
            elif not isinstance(now_state, str) or not now_state:
                now_state = "unavailable"
            if adapter == "webmusic":
                queue_state = data.get("queue_state")
                if not isinstance(queue_state, str) or not queue_state:
                    queue_state = "unavailable"
                lyrics_state = data.get("lyrics_state")
                if not isinstance(lyrics_state, str) or not lyrics_state:
                    lyrics_state = "unavailable"
            else:
                queue_state = lyrics_state = "manifest_only"
            now = raw_now[0] if now_state == "ready" and isinstance(raw_now, list) and raw_now else None
            raw_queue = data.get("queue")
            queue = list(raw_queue) if queue_state == "ready" and isinstance(raw_queue, list) else []
            raw_lyrics = data.get("lyrics")
            lyrics = list(raw_lyrics) if lyrics_state == "ready" and isinstance(raw_lyrics, list) else []
            music_instances.append({**summary, "adapter_id": adapter, "revision": current.get("revision"), "now_state": now_state,
                                    "now": now,
                                    "queue_state": queue_state,
                                    "queue": queue,
                                    **({"queue_total": data["counts"]["queue_length"]}
                                       if isinstance(data.get("counts"), dict) and type(data["counts"].get("queue_length")) is int
                                       and 0 <= data["counts"]["queue_length"] <= 1_000_000 else {}),
                                    "lyrics_state": lyrics_state,
                                    "lyrics": lyrics,
                                    **({"lyrics_total": data["lyrics_total"], "lyrics_ref": data.get("lyrics_ref")}
                                       if lyrics_state == "ready" and type(data.get("lyrics_total")) is int
                                       and len(lyrics) <= data["lyrics_total"] <= 100000 else {}),
                                    "albums_state": data.get("albums_state") if supports_albums else "manifest_only",
                                    "albums": [{**album, "id": f"{sid}:{i}"}
                                               for i, album in enumerate(albums)]})
        elif adapter == "es-de":
            def game_row(row):
                if not row:
                    return None
                return {"id": sid + ":" + row["id"], "title": row["title"],
                        "img": row.get("image_url"), "platform": row["system"],
                        "desc": row.get("desc") or "",
                        "played": row.get("playcount", 0), "lastplayed": row.get("lastplayed", "")}
            game_instances.append({**summary, "library": [game_row(row) for row in data.get("games") or []],
                                   "hero": game_row(data.get("last_played")), "pick": game_row(data.get("daily_pick"))})
        if adapter == "docker":
            # A fresh, truncated snapshot still has verified rows, never a complete count.
            # Do not project container data from stale or failed observations.
            if data.get("state") in {"healthy", "partial"}:
                stopped.extend({**row, "id": sid + ":" + str(row["id"])}
                               for row in data.get("stopped", data.get("containers", [])))
                docker.extend({**row, "id": sid + ":" + str(row["id"])} for row in data.get("containers", []))
            continue
        # ES-DE can still provide a usable partial library when one gamelist is malformed.
        # Keep those bounded rows visible and let the UI show its partial-data notice.
        if data.get("state") != "healthy" and not (adapter in {"es-de","aria2","qbittorrent"} and data.get("state") == "partial"):
            continue
        if adapter in {"qbittorrent", "aria2"}:
            if data.get("state") == "partial":
                transfer = {"active_count":None,"download_speed":None,"statistics_state":"partial"}
            elif adapter == "aria2":
                counts = data.get("counts") or {}
                parts = [counts.get(k) for k in ("downloading","waiting","stopped")]
                transfer = {"active_count": counts.get("downloading"),
                            "total_count": sum(parts) if all(type(n) is int and n >= 0 for n in parts) else None,
                            "download_speed": (data.get("server") or {}).get("download_speed")}
            else:
                visible = data.get("visible_transfer") or {}
                transfer = {"total_count": (data.get("counts") or {}).get("visible_torrents"),
                            "active_count": visible.get("active_count"), "download_speed": visible.get("download_speed")}
            clients.append({"id": sid, "name": entry["name"], "tone": "info", "scope": data.get("scope"),
                            **transfer,
                            "items": [{**row, "id": sid + ":" + str(row.get("id") or i)}
                                      for i, row in enumerate((data.get("recent") or [])[:_MAX_TRANSFER_ROWS])]})
        elif adapter == "es-de":
            games.extend({"id": sid + ":" + row["id"], "title": row["title"],
                          "img": row.get("image_url"), "platform": row["system"]}
                         for row in data.get("games", []))

    pools = result["storage"].get("pools") or []
    result.update({
        "docker": docker, "transfers": {"clients": clients},
        "activity": store.collection_activity(user, visible_services=authorized_activity_entries),
        "alerts": _build_alerts(pools, stopped, result["updates"], docker_sources=[s for s in services if s["adapter_id"]=="docker"]),
        "media": {"instances": media_instances} if media_instances else None,
        "games": {"library": games[:100], "instances": game_instances},
        "music": {"instances": music_instances} if music_instances else None,
        "services": services,
        "rest": {"instances": rest_instances},
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    })
    return result
