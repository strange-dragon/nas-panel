"""Real SQLite files, ASGI auth/session boundaries, synthetic host counters only."""
import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import httpx
from app import auth, config, main, runtime_settings
from app.metric_history import FLUSH_INTERVAL, MetricHistory, PERIOD, RETENTION


class ResourceHistory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "panel.sqlite"
        with closing(sqlite3.connect(self.path)): pass
        self.h = MetricHistory(self.path)

    async def test_window_real_bins_distinct_gaps_missing_and_zero_exact_stats(self):
        h, now = self.h, 2_000_001_600
        for age, cpu, net in [(RETENTION + 10, 66, None), (86520, 99, 7.), (3700, 20, None),
                              (180, 0, None), (60, None, 0.), (0, 10, .5)]:
            h.record(now - age, cpu, net)
        hour = h.query("1H", now)
        self.assertEqual(len(hour["bins"]["cpu"]), 60)
        self.assertEqual(hour["bins"]["cpu"][-4:], [0., None, None, 10.])
        self.assertEqual(hour["stats"]["cpu"], {"avg": 5., "peak": 10})
        self.assertEqual(hour["stats"]["net"], {"avg": .25, "peak": .5})
        self.assertEqual(hour["sampleCount"], 3)
        day, week = h.query("24H", now), h.query("7D", now)
        self.assertEqual((day["sampleCount"], len(day["bins"]["cpu"])), (4,144))
        self.assertEqual((week["sampleCount"], len(week["bins"]["cpu"])), (5,168))
        self.assertEqual(week["stats"]["cpu"]["peak"], 99)

    async def test_offline_restart_retention_and_graceful_shutdown(self):
        now = int(time.time())
        h = self.h
        await h.restore(now)
        h.record(now - RETENTION - 60, 98, .1)
        h.record(now - 300, 0, None)
        h.record(now - 60, 10, 0.)
        h.stop.set()
        await h.run()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM host_metric_minutes").fetchone()[0], 2)
        recovered = MetricHistory(self.path)
        await recovered.restore(now)
        view = recovered.query("1H", now)
        self.assertEqual(view["cpu"], [0., 10.]); self.assertEqual(view["net"], [0.])
        self.assertEqual(view["capturedAt"], now-60)
        self.assertEqual(len([v for v in view["bins"]["net"] if v is None]), 59)

    async def test_background_tick_batch_flush_toggle_suspend_and_retry_with_no_dashboard(self):
        h, now, start = self.h, 2_000_001_600, 90_000.
        h.next_flush = start + FLUSH_INTERVAL
        with patch("app.metric_history.RateCounters") as counters, \
             patch("app.metric_history.runtime_settings.get_bool", return_value=True) as enabled, \
             patch("app.metric_history.time.time", return_value=now) as wall, \
             patch("app.metric_history.monotonic", return_value=start) as mono, \
             patch.object(h, "_write", wraps=h._write) as write:
            counters.return_value.read_cpu.return_value = 12
            counters.return_value.read_net.return_value = {"down": 0, "up": 2}
            for i in range(15):
                wall.return_value, mono.return_value = now+i*PERIOD, start+i*PERIOD
                await h.tick()
            self.assertEqual(write.call_count, 0); self.assertEqual(counters.call_count, 1)
            wall.return_value += PERIOD; mono.return_value += PERIOD
            with patch.object(h, "_write", side_effect=sqlite3.OperationalError("busy")):
                await h.tick()
            self.assertEqual(len(h.pending), 16); self.assertFalse(h.durable)
            enabled.return_value = False
            reads = counters.return_value.read_cpu.call_count
            wall.return_value += FLUSH_INTERVAL; mono.return_value += FLUSH_INTERVAL
            await h.tick(); self.assertEqual(write.call_count, 1)
            self.assertEqual(reads, counters.return_value.read_cpu.call_count)
            self.assertTrue(h.durable); self.assertFalse(h.pending)
            enabled.return_value = True
            await h.tick()
            wall.return_value += 900; mono.return_value += 60
            await h.tick()
            self.assertEqual(counters.call_count, 3)  # restart and suspension reseeded, not interpolated

    async def test_host_snapshot_history_uses_capture_time_and_separate_persistent_source(self):
        now=int(time.time())
        await self.h.restore(now)
        self.h.record(now-300,99,8.)
        await self.h.flush(now)
        with patch.object(config,"HOST_METRICS_FILE","/configured"):
            host=MetricHistory(self.path)
            await host.restore(now)
            self.assertEqual(host.query("1H",now)["sampleCount"],0)
            doc={"sampled_at":now-30,"cpu":12.5,"network":[2**20,0]}
            with patch("app.metric_history.host_file.read",return_value=doc) as read, \
                 patch("app.metric_history.RateCounters") as local, \
                 patch("app.metric_history.runtime_settings.get_bool",return_value=True), \
                 patch("app.metric_history.time.time",return_value=now):
                await host.tick()
                await host.tick()
                self.assertEqual(len(host.pending),1)
                self.assertEqual(host.query("1H",now)["capturedAt"],now-30)
                self.assertEqual(host.query("1H",now)["stats"]["cpu"]["avg"],12.5)
                read.return_value=None
                await host.tick()
                read.return_value=doc|{"sampled_at":now-300}
                await host.tick()
                self.assertEqual(len(host.pending),1)
                local.assert_not_called()
            await host.flush(now)
            restored=MetricHistory(self.path)
            await restored.restore(now)
            result=restored.query("1H",now)
            self.assertEqual(result["scope"],"host_snapshot")
            self.assertEqual(result["cpu"],[12.5])
            self.assertEqual(result["net"],[1.])
        runtime=MetricHistory(self.path)
        await runtime.restore(now)
        result=runtime.query("1H",now)
        self.assertEqual(result["scope"],"panel_runtime")
        self.assertEqual(result["cpu"],[99.])

    async def test_admin_endpoint_survives_restart_members_blocked_collection_toggle(self):
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=self.path, SESSION_SECRET="s"*48,
                                         SERVICE_ENCRYPTION_KEY="k"*48, PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.enterContext(patch("app.metric_history.MetricHistory._sample", return_value=(None, None)))
        await main.startup()
        try:
            h = main.app.state.metric_history
            for role in ("admin", "member"):
                user = {"id":role[0]*64, "role":role, "groups":[]}
                token = auth.create_session(user, "")
                setattr(self, role, {"cookie": f"{auth.SESSION_COOKIE}={token}", "origin":"https://panel.test"})
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test") as client:
                url = "/api/metrics?range=7D"
                self.assertEqual((await client.get(url)).status_code, 401)
                self.assertEqual((await client.get(url, headers=self.member)).status_code, 403)
                self.assertEqual((await client.get("/api/metrics?range=9D", headers=self.admin)).status_code, 400)
                h.record(int(time.time())-100, 22, 3.1)
                r = await client.get(url, headers=self.admin)
                self.assertEqual((r.status_code,r.json()["stats"]["cpu"]["peak"]), (200,22))
                self.assertEqual(r.headers["cache-control"], "no-store")
                settings = "/api/runtime-settings"
                revision = (await client.get(settings, headers=self.admin)).json()["revision"]
                body = {"settings":{"METRICS_HISTORY_ENABLE":False}, "expected_revision":revision}
                self.assertEqual((await client.put(settings, headers=self.member,json=body)).status_code, 403)
                self.assertEqual((await client.put(settings, headers=self.admin,json=body)).status_code, 200)
                await main.stop_metric_history()
                await main.startup()
                restored = (await client.get(url, headers=self.admin)).json()
                self.assertEqual((restored["enabled"], restored["stats"]["net"]["peak"]), (False,3.1))
        finally:
            await main.stop_metric_history()
