"""Concurrent dashboard traffic through the actual HTTP route, no live NAS or IdP."""
import asyncio
import json
from collections import Counter, OrderedDict
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

import httpx

from app import auth, config, main, sampling, snapshot
from app.integrations import runtime, store, upstream


class SamplingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        s = self.s = ExitStack()
        self.addCleanup(s.close)
        tmp = s.enter_context(TemporaryDirectory())
        s.enter_context(patch.multiple(config, AUTH_DB_PATH=Path(tmp) / "auth.db",
                          SESSION_SECRET="x" * 40, SERVICE_ENCRYPTION_KEY="y" * 40,
                          WEATHER_ENABLE=True, UPDATES_ENABLE=True, ZIWEI_API="https://ziwei.example.test"))
        s.enter_context(patch.object(auth, "is_configured", return_value=True))
        s.enter_context(patch.object(runtime, "_CACHE", OrderedDict()))
        await main.startup()
        self.users = [{"id": str(i) * 64, "role": "admin" if i == 1 else "member", "groups": []}
                      for i in range(1, 6)]
        self.cookies = [auth.SESSION_COOKIE + "=" + auth.create_session(user, "") for user in self.users]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://panel")
        self.addAsyncCleanup(self.client.aclose)
        self.service = store.create_service({"name": "Music", "adapter_id": "webmusic",
            "base_url": "https://music.test", "public_url": "https://music.test", "visibility": "members"}, self.users[0]["id"])
        self.counts = Counter()
        def fake(name, value):
            def run(*args):
                self.counts[name] += 1
                return value(*args) if callable(value) else value
            return run
        self.s.enter_context(patch.object(snapshot, "_fast_host", fake("fast",
            {"system": {"host": "private-host"}, "monitor": {"cpu": [72], "net": [1]}})))
        self.s.enter_context(patch.object(snapshot.sysc, "read_storage", fake("disk", {"pools": []})))
        self.s.enter_context(patch.object(snapshot.updc, "read_updates", fake("updates", {"total": 0})))
        self.s.enter_context(patch.object(snapshot.wxc, "read_weather", fake("weather", {"temp": 20})))
        self.s.enter_context(patch.object(snapshot.zwc, "read_ziwei", fake("personal", lambda uid: ("fresh", {"id": uid}))))

    async def get(self, user=0, path="/api/panel"):
        response = await self.client.get(path, headers={"cookie": self.cookies[user]})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_1_2_5_tabs_share_system_history_and_service_work(self):
        async def collector(service, uid, revision):
            self.counts["service"] += 1
            await asyncio.sleep(.01)
            return {"adapter": "webmusic", "state": "healthy", "now": [{"title": uid}]}
        with patch.object(runtime, "_collect_uncached", collector):
            for n in [1, 2, 5]:
                with self.subTest(clients=n):
                    self.counts.clear()
                    runtime._CACHE.clear()
                    asyncio.get_running_loop()._nas_panel_sampling = sampling.Coordinator()
                    rows = await asyncio.gather(*(self.get() for _ in range(n)))
                    for label in ("fast", "disk", "updates", "weather", "service"):
                        self.assertEqual(self.counts[label], 1, label)
                    self.assertTrue(all(r["monitor"]["cpu"] == [72] for r in rows))

    async def test_member_cannot_trigger_admin_sampler_and_users_stay_separate(self):
        async def collector(service, uid, revision):
            return {"adapter": "webmusic", "state": "healthy", "now": [{"title": uid}]}
        with patch.object(runtime, "_collect_uncached", collector):
            a, b = await asyncio.gather(self.get(1), self.get(2))
            self.assertEqual([self.counts[k] for k in ("fast", "disk", "updates")], [0, 0, 0])
            admin = await self.get()
            self.assertEqual(admin["system"]["host"], "private-host")
            a2 = await self.get(1)
            for item, uid in [(a, self.users[1]["id"]), (b, self.users[2]["id"]), (a2, self.users[1]["id"])]:
                self.assertTrue(item["system"]["restricted"])
                self.assertTrue(item["system"]["public_summary"])
                self.assertTrue(item["system"]["online"])
                self.assertIn("host", item["system"])
                self.assertIn("uptime", item["system"])
                self.assertIn("ram", item["system"])
                self.assertNotIn("cores", item["system"])
                self.assertNotIn("temp", item["system"])
                self.assertNotIn("net", item["system"])
                self.assertIsNone(item["updates"])
                self.assertEqual(item["ziwei"], {"id": uid})
                self.assertEqual(item["music"]["instances"][0]["now"]["title"], uid)

    async def test_slow_adapter_does_not_hide_fast_host_or_duplicate_after_timeout(self):
        started, finish = asyncio.Event(), asyncio.Event()
        async def slow(*args):
            self.counts["slow"] += 1
            started.set()
            await finish.wait()
            return {"adapter": "webmusic", "state": "healthy", "now": [{"title": "ready"}]}
        with patch.object(runtime, "_collect_uncached", slow), patch.object(config, "PANEL_COLLECTION_BUDGET", .05):
            panel = asyncio.create_task(self.get())
            await asyncio.wait_for(started.wait(), 1)
            row = await asyncio.wait_for(panel, 1)
            self.assertEqual(row["system"]["host"], "private-host")
            self.assertEqual(row["music"]["instances"][0]["state"], "unavailable")
            detail = asyncio.create_task(self.get(path="/api/services/" + self.service["id"] + "/data?refresh=1"))
            try:
                await asyncio.sleep(.01)
            finally:
                finish.set()
            self.assertEqual((await detail)["data"]["state"], "healthy")
            self.assertEqual((await self.get())["music"]["instances"][0]["now"]["title"], "ready")
            self.assertEqual(self.counts["slow"], 1)

    async def test_concurrent_media_and_download_waits_are_pending_not_failed(self):
        # Three adapters contend for the existing bounded transport. Do not
        # extend the UI budget just to hide an in-progress collection.
        services = {adapter: store.create_service({
            "name": adapter, "adapter_id": adapter,
            "base_url": "https://" + adapter + ".test", "public_url": "https://" + adapter + ".test", "visibility": "members",
        }, self.users[0]["id"]) for adapter in ("jellyfin", "aria2", "qbittorrent")}
        ids = {service["id"] for service in services.values()}
        release, entered = asyncio.Event(), asyncio.Event()
        active = peak = 0
        calls = Counter()

        async def collect(service, uid, revision):
            nonlocal active, peak
            adapter = service["adapter_id"]
            calls[adapter] += 1
            if adapter == "webmusic":
                return {"state": "healthy"}
            active += 1
            peak = max(peak, active)
            if active == 3:
                entered.set()
            try:
                await release.wait()
                return {"adapter": adapter, "state": "unreachable" if adapter == "aria2" else "healthy"}
            finally:
                active -= 1

        with patch.object(runtime, "_collect_uncached", collect), patch.object(config, "PANEL_COLLECTION_BUDGET", .08):
            # Warm host separately so thread scheduling does not affect the service check.
            await sampling.coordinator().observe("admin-fast", snapshot._fast_host, 3, stale_for=30)
            try:
                pending = asyncio.create_task(self.get())
                await asyncio.wait_for(entered.wait(), 1)
                row = await asyncio.wait_for(pending, 1)
                self.assertFalse(release.is_set())
                self.assertEqual({s["data_state"] for s in row["services"] if s["id"] in ids}, {"pending"})
                self.assertEqual(row["transfers"]["clients"], [])
                self.assertEqual(row["media"]["instances"][0]["state"], "pending")
                self.assertEqual(row["system"]["host"], "private-host")
                self.assertEqual(peak, 3)
                # A second tab joins the same work, not an additional request.
                again = await self.get()
                self.assertEqual({s["data_state"] for s in again["services"] if s["id"] in ids}, {"pending"})
                self.assertEqual({a: calls[a] for a in services}, {a: 1 for a in services})
            finally:
                release.set()
                await asyncio.gather(*list(sampling.coordinator().adapter_jobs.values()), return_exceptions=True)
            row = await self.get()
            status = {s["adapter_id"]: s["data_state"] for s in row["services"] if s["id"] in ids}
            self.assertEqual(status, {"jellyfin": "healthy", "qbittorrent": "healthy", "aria2": "unreachable"})
            self.assertEqual([c["id"] for c in row["transfers"]["clients"]], [services["qbittorrent"]["id"]])
            self.assertEqual({a: calls[a] for a in services}, {a: 1 for a in services})

    async def test_detached_download_deadline_remains_unavailable_with_backoff(self):
        service = store.create_service({"name": "qBit", "adapter_id": "qbittorrent",
            "base_url": "https://qbit.test", "public_url": "https://qbit.test",
            "visibility": "members"}, self.users[0]["id"])
        sid, uid = service["id"], self.users[0]["id"]
        started, released = asyncio.Event(), asyncio.Event()
        calls = 0

        async def collect(item, current_uid, revision):
            nonlocal calls
            if item["id"] != sid:
                return {"state": "healthy"}
            calls += 1
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                released.set()

        with patch.object(runtime, "_collect_uncached", collect), patch.object(config, "PANEL_COLLECTION_BUDGET", .05), patch.object(runtime, "_COLLECTION_LIMIT", 3):
            first = await self.get()
            status = lambda row: next(s["data_state"] for s in row["services"] if s["id"] == sid)
            self.assertEqual(status(first), "pending")
            self.assertTrue(started.is_set())
            self.assertFalse(released.is_set())
            state = sampling.coordinator()
            self.assertTrue(state.adapter_pending(sid, uid, service["revision"], "qbittorrent"))
            self.assertFalse(state.adapter_pending(sid, self.users[1]["id"], service["revision"], "qbittorrent"))
            self.assertFalse(state.adapter_pending(sid, uid, service["revision"] + 1, "qbittorrent"))
            await asyncio.wait_for(released.wait(), 6)
            await asyncio.gather(*list(state.adapter_jobs.values()), return_exceptions=True)
            self.assertFalse(state.adapter_pending(sid, uid, service["revision"], "qbittorrent"))
            self.assertEqual(status(await self.get()), "unavailable")
            self.assertEqual(calls, 1, "hard deadline must not trigger retries in failure backoff")

    async def test_detached_download_failure_after_revocation_is_not_cached(self):
        admin, member = self.users[0], self.users[1]
        service = store.create_service({"name": "qBit", "adapter_id": "qbittorrent",
            "base_url": "https://qbit.test", "public_url": "https://qbit.test",
            "visibility": "members"}, admin["id"])
        sid = service["id"]
        release = asyncio.Event()

        async def collect(item, uid, revision):
            if item["id"] != sid:
                return {"state": "healthy"}
            await release.wait()
            raise TimeoutError

        with patch.object(runtime, "_collect_uncached", collect), patch.object(config, "PANEL_COLLECTION_BUDGET", .10):
            try:
                first = await self.get(1)
                self.assertEqual(next(s["data_state"] for s in first["services"] if s["id"] == sid), "pending")
                store.update_service(sid, {"visibility": "admin"}, admin["id"])
            finally:
                release.set()
                await asyncio.gather(*list(sampling.coordinator().adapter_jobs.values()), return_exceptions=True)
            self.assertNotIn((sid, member["id"]), runtime._CACHE)
            self.assertNotIn(sid, {s["id"] for s in (await self.get(1))["services"]})

    async def test_slow_disk_not_restarted_or_waited_on_per_client(self):
        # Warm only the independent fast source before using the deliberately tiny
        # 50ms collection budget; unrelated thread scheduling on CI is not a disk test.
        warmed = await sampling.coordinator().observe("admin-fast", snapshot._fast_host, 3, stale_for=30)
        self.assertEqual(warmed.state, "fresh")
        finish, disk_finished = threading.Event(), threading.Event()
        def disk():
            self.counts["blocked_disk"] += 1
            # Keep the worker blocked until the requests return. This is a causal
            # concurrency check, not a sub-second benchmark of a shared CI host.
            finish.wait(10)
            disk_finished.set()
            return {"pools": [{"id": "p", "name": "p", "used": 1, "total": 2}]}
        with patch.object(snapshot.sysc, "read_storage", disk), patch.object(config, "PANEL_COLLECTION_BUDGET", .05), \
                patch.object(runtime, "_collect_uncached", return_value={"state":"healthy"}):
            try:
                rows = await asyncio.wait_for(asyncio.gather(self.get(), self.get()), 5)
                self.assertFalse(disk_finished.is_set(), "HTTP clients waited for the blocked disk worker")
                self.assertEqual(self.counts["blocked_disk"], 1)
                self.assertTrue(all(r["storage"]["pools"] == [] for r in rows))
                self.assertTrue(all(r["system"]["host"] == "private-host" for r in rows))
                self.assertTrue(all("storage" not in r["system"] for r in rows))
            finally:
                finish.set()
            row = await self.get()
            self.assertEqual(row["system"]["storage"], {"used": 1, "total": 2})
            self.assertEqual(self.counts["blocked_disk"], 1)

    async def test_cross_user_adapters_capped_and_cancelled_waiter_does_not_cancel_owner(self):
        active = peak = 0
        finish, full = asyncio.Event(), asyncio.Event()
        async def collector(service, uid, revision):
            nonlocal active, peak
            active += 1; peak = max(peak, active)
            if active == 3:
                full.set()
            try:
                await finish.wait()
                return {"state": "healthy", "user": uid}
            finally:
                active -= 1
        with patch.object(runtime, "_collect_uncached", collector):
            jobs = [asyncio.create_task(runtime.collect_service_data(self.service, u)) for u in self.users]
            await asyncio.wait_for(full.wait(), 1)
            jobs[0].cancel()
            with self.assertRaises(asyncio.CancelledError):
                await jobs[0]
            duplicate = asyncio.create_task(runtime.collect_service_data(self.service, self.users[0]))
            self.assertEqual(active, 3)
            finish.set()
            results = await asyncio.gather(duplicate, *jobs[1:])
            self.assertEqual(peak, 3)
            self.assertEqual([r["user"] for r in results], [u["id"] for u in self.users])

    async def test_transport_budget_is_shared_across_clients(self):
        starts = []
        active = peak = 0
        clock = asyncio.get_running_loop().time
        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"ok"
        class Fake(httpx.AsyncBaseTransport):
            async def handle_async_request(_, request):
                nonlocal active, peak
                starts.append(clock())
                active += 1; peak = max(peak, active)
                await asyncio.sleep(.01)
                active -= 1
                return httpx.Response(200, stream=Body())
        async def get():
            transport = upstream.PinnedTransport(httpx.URL("https://music.test"), "192.0.2.1", limit=9, inner=Fake())
            async with httpx.AsyncClient(transport=transport) as c:
                self.assertEqual((await c.get("https://music.test/")).text, "ok")
        with patch.multiple(config, UPSTREAM_CONCURRENCY=2, UPSTREAM_STARTS_PER_SECOND=20):
            before = clock()
            await asyncio.gather(*(get() for _ in range(5)))
            self.assertLessEqual(peak, 2)
            self.assertGreaterEqual(starts[-1] - before, .14)  # two immediate, three rate-limited

    async def test_completed_adapter_cache_is_bounded_and_refresh_cannot_burst(self):
        with patch.object(runtime, "_CACHE_LIMIT", 2):
            for sid in ("a","b","c"):
                runtime._save_cache(sid, "u", 1, {"state":"healthy"})
            self.assertEqual(list(runtime._CACHE), [("b","u"),("c","u")])
        with patch.object(runtime, "_collect_uncached", return_value={"state": "healthy"}) as c:
            for _ in range(2):
                await runtime.collect_service_data(self.service, self.users[0], refresh=True)
            self.assertEqual(c.await_count, 1)

    async def test_failed_adapter_backoff_grows_and_success_resets(self):
        runtime._CACHE.clear()
        runtime._FAILURES.clear()
        calls = 0

        async def failed(*args):
            nonlocal calls
            calls += 1
            return {"adapter": "webmusic", "state": "unreachable"}

        with patch.object(runtime, "_collect_uncached", failed):
            first = await runtime.collect_service_data(self.service, self.users[0])
            second = await runtime.collect_service_data(self.service, self.users[0])
            self.assertEqual(first["state"], "unreachable")
            self.assertEqual(second["state"], "unreachable")
            self.assertEqual(calls, 1)
            failure_key = (self.service["id"], self.users[0]["id"], self.service["revision"])
            self.assertEqual(runtime._FAILURES[failure_key], 1)

            cache_key = (self.service["id"], self.users[0]["id"])
            runtime._CACHE[cache_key] = (time.monotonic() - 9, self.service["revision"], first)
            await runtime.collect_service_data(self.service, self.users[0])
            self.assertEqual(calls, 2)
            self.assertEqual(runtime._FAILURES[failure_key], 2)

        async def healthy(*args):
            return {"adapter": "webmusic", "state": "healthy"}

        with patch.object(runtime, "_collect_uncached", healthy):
            runtime._CACHE[cache_key] = (time.monotonic() - 17, self.service["revision"], first)
            result = await runtime.collect_service_data(self.service, self.users[0])
            self.assertEqual(result["state"], "healthy")
            self.assertNotIn(failure_key, runtime._FAILURES)


    async def test_collection_status_is_separate_from_probe_health(self):
        runtime._CACHE.clear()
        runtime._FAILURES.clear()
        store._COLLECTION_STATUS.clear()

        async def collector(*args):
            return {"adapter": "webmusic", "state": "healthy", "now": [{"title": "ready"}]}

        with patch.object(runtime, "_collect_uncached", collector):
            await runtime.collect_service_data(self.service, self.users[0])
        service = store.get_service_for_user(self.service["id"], self.users[0])
        self.assertNotIn("last_collection", store.get_service_for_user(self.service["id"], self.users[1])["health"])
        self.assertEqual(service["health"]["state"], "unknown")
        self.assertIsNone(service["health"]["checked_at"])
        self.assertEqual(service["health"]["last_collection"]["state"], "healthy")
        self.assertIsNotNone(service["health"]["last_collection"]["checked_at"])
        self.assertEqual(store.list_services(self.users[0])[0]["health"]["last_collection"]["state"], "healthy")


    async def test_inflight_revision_is_not_reused_after_edit(self):
        started, finish = asyncio.Event(), asyncio.Event()
        old_rev = self.service["revision"]
        async def collect(service, uid, revision):
            if revision == old_rev:
                started.set()
                await finish.wait()
            return {"state": "healthy", "marker": revision}
        u = self.users[0]
        with patch.object(runtime, "_collect_uncached", collect):
            old = asyncio.create_task(runtime.collect_service_data(self.service, u))
            try:
                await asyncio.wait_for(started.wait(), 1)
                store.update_service(self.service["id"], {"name": "Updated"}, u["id"])
                new = store.get_service(self.service["id"])
                result = await asyncio.wait_for(runtime.collect_service_data(new, u), 1)
                self.assertEqual(result["marker"], new["revision"])
            finally:
                finish.set()
            with self.assertRaises(store.ServiceChanged):
                await old
            self.assertEqual((await runtime.collect_service_data(new, u))["marker"], old_rev + 1)

    async def test_first_fast_sample_failure_does_not_invent_online_or_zero_cpu(self):
        with patch.object(snapshot, "_fast_host", side_effect=OSError), \
                patch.object(runtime, "_collect_uncached", return_value={"state": "healthy"}):
            row = await self.get()
            self.assertNotIn("online", row["system"])
            self.assertNotIn("cpu", row["system"])
            self.assertEqual(row["monitor"], {"cpu": [], "net": []})
            self.assertEqual(row["weather"]["temp"], 20)

    async def test_runtime_switch_discards_an_inflight_docker_sample(self):
        from app.runtime_settings_routes import _invalidate
        admin = self.users[0]
        service = store.create_service({"name": "Local", "adapter_id": "docker",
            "base_url": "docker://local", "visibility": "admin"}, admin["id"])
        started, release = threading.Event(), threading.Event()
        def old_read():
            started.set()
            release.wait(3)
            return {"state": "healthy", "containers": [{"id": "old"}]}
        with patch.object(runtime.docker_collector, "read_docker_result", side_effect=old_read):
            old = asyncio.create_task(runtime.collect_service_data(service, admin))
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            _invalidate({"DOCKER_SNAPSHOT_FILE"})
            try:
                with patch.object(runtime.docker_collector, "read_docker_result",
                                  return_value={"state": "healthy", "containers": [{"id": "new"}]}):
                    fresh = await runtime.collect_service_data(service, admin)
                    self.assertEqual(fresh["containers"][0]["id"], "new")
            finally:
                release.set()
            with self.assertRaises(store.ServiceChanged):
                await old
            self.assertEqual((await runtime.collect_service_data(service, admin))["containers"][0]["id"], "new")

    async def test_local_docker_stats_shared_only_after_instance_acl(self):
        admin = self.users[0]
        other_admin = {**self.users[1], "role": "admin"}
        service = store.create_service({"name": "Local Docker", "adapter_id": "docker",
            "base_url": "docker://local", "visibility": "admin"}, admin["id"])
        with patch.object(runtime.docker_collector, "read_docker_result",
                          return_value={"state": "healthy", "containers": []}) as source:
            with self.assertRaises(store.ServiceChanged):
                await runtime.collect_service_data(service, self.users[2])
            self.assertEqual(source.call_count, 0)
            a, b = await asyncio.gather(*(runtime.collect_service_data(service, u)
                                          for u in (admin, other_admin)))
            self.assertEqual(a, b)
            self.assertEqual(a["state"], "healthy")
            self.assertEqual(source.call_count, 1)

    async def test_default_websocket_route_1_2_5_tabs(self):
        async def collector(*args):
            self.counts["ws-adapter"] += 1
            await asyncio.sleep(.01)
            return {"adapter": "webmusic", "state": "healthy"}

        async def first_monitor():
            received = asyncio.Queue()
            await received.put({"type": "websocket.connect"})
            monitor = asyncio.get_running_loop().create_future()
            async def send(message):
                if message["type"] == "websocket.send":
                    row = json.loads(message["text"])
                    if row["key"] == "monitor" and not monitor.done():
                        monitor.set_result(row["data"])
                elif message["type"] == "websocket.close" and not monitor.done():
                    monitor.set_exception(AssertionError(message))
            scope = {"type": "websocket", "scheme": "ws", "path": "/api/ws",
                "root_path": "", "query_string": b"", "subprotocols": [],
                "headers": [(b"cookie", self.cookies[0].encode()), (b"origin", b"http://panel")]}
            connection = asyncio.create_task(main.app(scope, received.get, send))
            try:
                # This is a single-flight/count test, not a latency benchmark.
                # Permit slow CI scheduling without relaxing production deadlines.
                return await asyncio.wait_for(monitor, 5)
            finally:
                connection.cancel()
                await asyncio.gather(connection, return_exceptions=True)
        with patch.object(runtime, "_collect_uncached", collector), patch.object(config, "PANEL_PUBLIC_ORIGIN", "http://panel"):
            for n in (1, 2, 5):
                with self.subTest(clients=n):
                    self.counts.clear()
                    runtime._CACHE.clear()
                    asyncio.get_running_loop()._nas_panel_sampling = sampling.Coordinator()
                    rows = await asyncio.gather(*(first_monitor() for _ in range(n)))
                    self.assertTrue(all(row["cpu"] == [72] for row in rows))
                    for key in ("ws-adapter", "fast", "disk", "weather", "updates"):
                        self.assertEqual(self.counts[key], 1, key)

    async def test_network_adapter_deadline_cancels_work_and_allows_retry(self):
        cleanup = asyncio.Event()
        async def stalls(*args):
            try:
                await asyncio.Event().wait()
            finally:
                cleanup.set()
        with patch.object(runtime, "_COLLECTION_LIMIT", .04), patch.object(runtime, "_collect_uncached", stalls):
            result = await runtime.collect_service_data(self.service, self.users[0])
            self.assertEqual(result["state"], "unavailable")
            await asyncio.wait_for(cleanup.wait(), .5)
        with patch.object(runtime, "_collect_uncached", return_value={"state": "healthy"}):
            self.assertEqual((await runtime.collect_service_data(self.service, self.users[0]))["state"], "healthy")

    async def test_expired_host_data_is_removed_from_panel_after_source_failure(self):
        with patch.object(runtime, "_collect_uncached", return_value={"state": "healthy"}):
            row = await self.get()
            self.assertEqual(row["system"]["host"], "private-host")
            measured = row["sourceStatus"]["system"]
            self.assertEqual(measured["state"], "fresh")
            self.assertIsNotNone(measured["last_success"])
            state = sampling.coordinator()
            previous = state.observed_samples["admin-fast"]
            clock = asyncio.get_running_loop().time
            state.observed_samples["admin-fast"] = replace(previous, tick=clock() - 4)
            with patch.object(snapshot, "_fast_host", side_effect=OSError) as broken:
                stale = await self.get()
                self.assertNotIn("host", stale["system"])
                self.assertNotIn("online", stale["system"])
                self.assertEqual(stale["monitor"], {"cpu": [], "net": []})
                self.assertEqual(stale["sourceStatus"]["system"],
                                 {"state": "stale", "last_success": measured["last_success"]})
                self.assertEqual((await self.get())["sourceStatus"]["system"]["state"], "stale")
                broken.assert_called_once()  # retry cap, not one retry per browser
                state.observed_samples["admin-fast"] = replace(previous, tick=clock() - 34)
                self.assertEqual((await self.get())["sourceStatus"]["system"],
                                 {"state": "unavailable", "last_success": None})
                self.assertNotIn("admin-fast", state.observed_samples)
            member = await self.get(1)
            for name in ("system", "storage", "updates"):
                self.assertEqual(member["sourceStatus"][name], {"state": "restricted", "last_success": None})

    async def test_source_states_distinguish_disabled_from_unavailable_and_zero(self):
        with patch.object(runtime, "_collect_uncached", return_value={"state": "healthy"}), \
             patch.object(snapshot, "_fast_host", return_value={"system": {"cpu": 0, "net": {"down": 0, "up": 0}}}), \
             patch.object(config, "WEATHER_ENABLE", False), patch.object(snapshot.wxc, "read_weather") as weather:
            row = await self.get()
            self.assertEqual(row["system"]["cpu"], 0)
            self.assertEqual(row["system"]["net"], {"down": 0, "up": 0})
            self.assertEqual(row["sourceStatus"]["system"]["state"], "fresh")
            self.assertEqual(row["sourceStatus"]["weather"], {"state": "disabled", "last_success": None})
            self.assertIsNone(row["weather"])
            weather.assert_not_called()
            self.assertEqual(row["updates"]["total"], 0)
            self.assertEqual(row["sourceStatus"]["updates"]["state"], "fresh")
        with patch.object(runtime, "_collect_uncached", return_value={"state": "healthy"}), \
             patch.object(snapshot.wxc, "read_weather", return_value=None) as weather:
            row = await self.get()
            self.assertIsNone(row["weather"])
            self.assertEqual(row["sourceStatus"]["weather"], {"state": "unavailable", "last_success": None})
            await self.get()
            weather.assert_called_once()

    async def test_stale_storage_deadline_does_not_trigger_previous_capacity_warning(self):
        ready = {"pools": [{"id": "p", "name": "p", "used": 9, "total": 10}]}
        with patch.object(snapshot.sysc, "read_storage", return_value=ready), \
             patch.object(runtime, "_collect_uncached", return_value={"state": "healthy"}):
            row = await self.get()
            self.assertIn("pool-p", [a["id"] for a in row["alerts"]])
            state = sampling.coordinator()
            original = state.observed_samples["admin-storage"]
            state.observed_samples["admin-storage"] = replace(original, tick=asyncio.get_running_loop().time() - 61)
        finish = threading.Event()
        def slow():
            finish.wait(1)
            return ready
        with patch.object(snapshot.sysc, "read_storage", slow), patch.object(config, "PANEL_COLLECTION_BUDGET", .05), \
             patch.object(runtime, "_collect_uncached", return_value={"state": "healthy"}):
            try:
                row = await asyncio.wait_for(self.get(), 1)
                self.assertEqual(row["sourceStatus"]["storage"]["state"], "stale")
                self.assertEqual(row["storage"], {"pools": []})
                self.assertNotIn("storage", row["system"])
                self.assertNotIn("pool-p", [a["id"] for a in row["alerts"]])
            finally:
                finish.set()
            next_row = await self.get()
            self.assertEqual(next_row["sourceStatus"]["storage"]["state"], "fresh")
            self.assertEqual(next_row["storage"], ready)

    async def test_startup_and_health_checks_do_not_start_dashboard_sampling(self):
        await main.startup()  # all source functions are mocked by the fixture
        for _ in range(2):
            response = await self.client.get("/api/health")
            self.assertEqual(response.status_code, 200)
        await asyncio.sleep(.015)
        self.assertFalse(self.counts)
        self.assertFalse(sampling.coordinator().host_jobs)
        self.assertFalse(sampling.coordinator().observed_samples)