"""Local readiness and liveness regressions with synthetic stores."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack, closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config, health, main


class HealthEndpointTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temporary = self.stack.enter_context(TemporaryDirectory())
        self.db = Path(temporary) / "private fixture?.sqlite3"
        self.stack.enter_context(patch.object(config, "AUTH_DB_PATH", self.db))
        self.auth_configured = self.stack.enter_context(patch("app.auth.is_configured", return_value=True))
        # Assert read-only handling independent of the on-demand short cache.
        self.stack.enter_context(patch.object(health, "_CACHE_TTL", 0))
        self.client = self.stack.enter_context(TestClient(main.app))

    def assert_readiness(self, expected, reason=None):
        response = self.client.get("/api/ready")
        self.assertEqual(response.status_code, expected)
        body = {"ok": expected == 200}
        if reason:
            body["reason"] = reason
        self.assertEqual(response.json(), body)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertNotIn(str(self.db), response.text)

    def test_ready_without_cookie_does_not_contact_auth_provider(self):
        with patch("app.auth.session_user", side_effect=AssertionError), patch("app.auth.metadata", side_effect=AssertionError):
            self.assert_readiness(200)
        self.assertEqual(self.client.get("/api/health").json(), {"ok": True})
        # Both probes are public, but data routes still require a session.
        self.assertEqual(self.client.get("/api/panel").status_code, 401)

    def test_readiness_503_does_not_change_liveness_or_recreate_database(self):
        original = self.db.read_bytes()
        self.db.unlink()
        self.assert_readiness(503, "database_unavailable")
        self.assertFalse(self.db.exists())
        self.assertEqual(self.client.get("/api/health").json(), {"ok": True})

        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE unrelated (id INTEGER)")
        incomplete = self.db.read_bytes()
        self.assert_readiness(503, "database_uninitialized")
        self.assertEqual(self.db.read_bytes(), incomplete)

        self.db.write_bytes(b"not a SQLite database")
        self.assert_readiness(503, "database_unavailable")
        self.assertEqual(self.db.read_bytes(), b"not a SQLite database")

        self.db.write_bytes(original)
        self.assert_readiness(200)

    def test_database_lock_fails_readiness_until_released(self):
        with closing(sqlite3.connect(self.db)) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            self.assert_readiness(503, "database_unavailable")
            self.assertEqual(self.client.get("/api/health").status_code, 200)
            lock.rollback()
        self.assert_readiness(200)

    def test_precondition_failures_are_generic_and_skip_db(self):
        self.auth_configured.return_value = False
        with patch.object(health, "_database_issue", side_effect=AssertionError):
            self.assert_readiness(503, "authentication_unconfigured")
            with patch.object(main.app.state, "readiness", None):
                self.assert_readiness(503, "initializing")


class ReadinessConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_failure_still_propagates_and_does_not_mark_ready(self):
        with patch("app.auth.initialize_store"), patch("app.main.service_store.initialize_store", side_effect=OSError):
            with self.assertRaises(OSError):
                await main.startup()
        self.assertIsNone(main.app.state.readiness)

    async def test_slow_probe_times_out_without_starting_more_reads(self):
        release = Event()
        started = asyncio.Event()
        loop = asyncio.get_running_loop()
        calls = []

        def blocked(path):
            calls.append(path)
            loop.call_soon_threadsafe(started.set)
            if not release.wait(2):
                return "database_unavailable"
            return None

        with patch.object(health, "_database_issue", side_effect=blocked), patch.object(health, "_PROBE_TIMEOUT", 0.02):
            probe = health.ReadinessProbe(Path("/unused-synthetic-db"))
            try:
                first_call = asyncio.create_task(probe.issue())
                await asyncio.wait_for(started.wait(), timeout=1)
                first = await asyncio.wait_for(asyncio.gather(first_call, *(probe.issue() for _ in range(7))), timeout=1)
                self.assertEqual(first, ["database_unavailable"] * 8)
                self.assertEqual(await probe.issue(), "database_unavailable")
                self.assertEqual(calls, [Path("/unused-synthetic-db")])
            finally:
                release.set()
                if probe._probe is not None:
                    await asyncio.wait_for(probe._probe, timeout=1)
            self.assertIsNone(await probe.issue())
            self.assertEqual(len(calls), 1)
