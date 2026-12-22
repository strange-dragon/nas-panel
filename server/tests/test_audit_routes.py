"""Recent audit events: synthetic fixtures, real admin authentication and SQLite."""
import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from app import audit_routes, auth, config, main
from app.integrations import store


class AuditRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.db = root / "private fixture?.sqlite3"
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=self.db,
                                         SESSION_SECRET="audit-test-secret-only", PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        await main.startup()
        self.admin = {"id": "a" * 64, "role": "admin"}
        self.member = {"id": "b" * 64, "role": "member"}
        self.admin_token = auth.create_session(self.admin, "")
        self.member_token = auth.create_session(self.member, "")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test")
        self.addAsyncCleanup(self.client.aclose)

    def get_audit(self, token=None, params=None):
        headers = {"cookie": f"{auth.SESSION_COOKIE}={token}"} if token else {}
        return self.client.get(audit_routes.AUDIT_PATH, params=params, headers=headers)

    def add_events(self, count):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executemany("""
                INSERT INTO service_audit_events(actor_id, action, service_id, details_json, created_at)
                VALUES (?, 'service.update', ?, '{}', 123)
            """, [(self.admin["id"], "c" * 32)] * count)

    async def test_anonymous_and_member_rejected_before_reading(self):
        with patch.object(audit_routes, "_read_page", side_effect=AssertionError):
            for token, status, message in ((None, 401, "unauthorized"), (self.member_token, 403, "admin_required")):
                response = await self.get_audit(token, {"include_record_bounds": "1"})
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json(), {"error": message})
                self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_optional_request_account_binding_rejects_a_stale_admin_tab(self):
        headers = {"cookie": f"{auth.SESSION_COOKIE}={self.admin_token}", "X-NAS-User-ID": self.member["id"]}
        with patch.object(audit_routes, "_read_page", side_effect=AssertionError):
            response = await self.client.get(audit_routes.AUDIT_PATH, headers=headers)
        self.assertEqual((response.status_code, response.json()), (409, {"error": "audit_user_mismatch"}))
        headers["X-NAS-User-ID"] = self.admin["id"]
        self.assertEqual((await self.client.get(audit_routes.AUDIT_PATH, headers=headers)).status_code, 200)
        self.assertEqual((await self.get_audit(self.admin_token)).status_code, 200)

    async def test_page_count_cursor_and_new_events_do_not_repeat_or_skip_old_events(self):
        self.add_events(105)
        first = (await self.get_audit(self.admin_token)).json()
        self.assertEqual(first["count"], 50)
        self.assertEqual(first["next_before"], "56")
        self.assertEqual([event["id"] for event in first["events"]], list(map(str, range(105, 55, -1))))
        self.add_events(1)
        second = (await self.get_audit(self.admin_token, {"limit": 100, "before": first["next_before"]})).json()
        self.assertEqual(second["count"], 55)
        self.assertIsNone(second["next_before"])
        self.assertEqual([event["id"] for event in second["events"]], list(map(str, range(55, 0, -1))))
        self.assertEqual((await self.get_audit(self.admin_token, {"before": "1"})).json(),
                         {"events": [], "count": 0, "next_before": None})

    async def test_first_page_bounds_are_opt_in_and_follow_row_order_even_after_clock_rollback(self):
        params = {"include_record_bounds": "1", "limit": "1"}
        empty = (await self.get_audit(self.admin_token, params)).json()
        self.assertEqual(empty, {"events": [], "count": 0, "next_before": None, "record_bounds": None})
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executemany("""
                INSERT INTO service_audit_events(actor_id, action, created_at)
                VALUES (?, 'service.update', ?)
            """, [(self.admin["id"], stamp) for stamp in (900, 1200, 500)])

        response = await self.get_audit(self.admin_token, params)
        self.assertEqual(response.status_code, 200)
        page = response.json()
        self.assertEqual(page.pop("record_bounds"), {"first_written_at": 900, "last_written_at": 500})
        self.assertEqual(page, (await self.get_audit(self.admin_token, {"limit": "1"})).json())
        self.assertEqual(page["next_before"], "3")
        older = (await self.get_audit(self.admin_token, {"before": page["next_before"]})).json()
        self.assertEqual([event["id"] for event in older["events"]], ["2", "1"])
        self.assertNotIn("record_bounds", older)

    async def test_bounds_do_not_skip_invalid_endpoints_or_change_the_database(self):
        params = {"include_record_bounds": "1"}
        self.add_events(1)
        single = (await self.get_audit(self.admin_token, params)).json()
        self.assertEqual(single["record_bounds"], {"first_written_at": 123, "last_written_at": 123})
        self.add_events(2)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE service_audit_events SET created_at = 'invalid private value' WHERE id = 1")
            db.execute("UPDATE service_audit_events SET created_at = -1 WHERE id = 3")
        snapshot = self.db.read_bytes()
        response = await self.get_audit(self.admin_token, {**params, "limit": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["record_bounds"], {"first_written_at": None, "last_written_at": None})
        self.assertNotIn("invalid private value", response.text)
        self.assertEqual(self.db.read_bytes(), snapshot)

    def test_bounds_use_at_most_one_additional_primary_key_query(self):
        self.add_events(105)
        original = sqlite3.connect
        queries = []

        def trace_connection(*args, **kwargs):
            db = original(*args, **kwargs)
            db.set_trace_callback(lambda query: queries.append(" ".join(query.lower().split())))
            return db

        with patch.object(audit_routes.sqlite3, "connect", side_effect=trace_connection):
            audit_routes._read_page(1, None, True)
            self.assertEqual(queries[0], "begin")
            self.assertEqual(len(queries), 3)
            self.assertTrue(queries[-1].endswith("where id > 0 order by id asc limit 1"))
            bound_queries = queries[1:]
            queries.clear()
            audit_routes._read_page(100, None, False)
            self.assertEqual(len(queries), 1)
            queries.clear()
            audit_routes._read_page(10, 50, False)
            self.assertEqual(len(queries), 1)

        with closing(original(self.db)) as db:
            for query in bound_queries:
                plan = db.execute("EXPLAIN QUERY PLAN " + query).fetchall()
                self.assertEqual(len(plan), 1)
                self.assertRegex(plan[0][3], r"^SEARCH .* USING INTEGER PRIMARY KEY")
                self.assertNotIn("SCAN", plan[0][3])

    def test_bounds_and_first_page_share_the_same_wal_snapshot(self):
        # The writer below uses an isolated synthetic DB and commits between
        # the first-page lookup and the lookup of its oldest record.
        original = sqlite3.connect
        with closing(original(self.db)) as db, db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            db.executemany(
                "INSERT INTO service_audit_events(id, actor_id, action, created_at) VALUES (?, ?, 'service.update', ?)",
                [(identifier, self.admin["id"], stamp) for identifier, stamp in ((10, 900), (20, 1200))],
            )

        write_result = []

        def track_query(sql):
            if "ORDER BY id ASC LIMIT 1" not in sql:
                return
            try:
                with closing(original(self.db)) as writer, writer:
                    writer.execute(
                        "INSERT INTO service_audit_events(id, actor_id, action, created_at) VALUES (1, ?, 'service.update', 77)",
                        (self.admin["id"],),
                    )
                write_result.append(True)
            except sqlite3.Error:
                write_result.append(False)

        def attach_tracker(*args, **kwargs):
            connection = original(*args, **kwargs)
            connection.set_trace_callback(track_query)
            return connection

        with patch.object(audit_routes.sqlite3, "connect", side_effect=attach_tracker):
            page = audit_routes._read_page(1, None, True)
        self.assertEqual(write_result, [True], "the concurrent synthetic write was not committed")
        self.assertEqual(page["events"][0]["id"], "20")
        self.assertEqual(page["record_bounds"], {"first_written_at": 900, "last_written_at": 1200})
        self.assertEqual(audit_routes._read_page(1, None, True)["record_bounds"],
                         {"first_written_at": 77, "last_written_at": 1200})

    async def test_projection_excludes_details_and_masks_malformed_legacy_data(self):
        service = store.create_service({"name": "Not in audit response", "base_url": "https://only.internal.test",
                                        "adapter_id": "jellyfin"}, self.admin["id"])
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""
                INSERT INTO service_audit_events(actor_id, action, service_id, details_json, created_at)
                VALUES (?, 'service.credentials.user', ?, ?, 1700000000)
            """, (self.member["id"], service["id"], '{"token":"test-not-for-output","password":"synthetic"}'))
            db.execute("""
                INSERT INTO service_audit_events(actor_id, action, service_id, details_json, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, ("private-address", "unknown:synthetic-secret", "home/path", "malformed", "not-for-output"))
        response = await self.get_audit(self.admin_token)
        self.assertEqual(response.status_code, 200)
        events = response.json()["events"]
        self.assertEqual(events[0], {"id": "3", "actor_id": None, "action": "unknown",
                                     "service_id": None, "created_at": None})
        self.assertEqual(events[1], {"id": "2", "actor_id": self.member["id"], "action": "service.credentials.user",
                                     "service_id": service["id"], "created_at": 1700000000})
        self.assertEqual(events[2]["action"], "service.create")
        for private in ("details_json", "synthetic", "not-for-output", "only.internal", "home/path", "private-address"):
            self.assertNotIn(private, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_invalid_pagination_has_no_echo_and_does_not_start_query(self):
        samples = [
            {"limit": "0"}, {"limit": "101"}, {"limit": "2.5"}, {"limit": "synthetic"},
            {"before": "-1"}, {"before": "9223372036854775808"}, {"before": "9" * 100},
            [("before", "2"), ("before", "3")], [("limit", "1"), ("limit", "2")],
            {"include_record_bounds": "true"}, {"include_record_bounds": "1", "before": "1"},
            [("include_record_bounds", "1"), ("include_record_bounds", "1")],
        ]
        with patch.object(audit_routes, "_read_page", side_effect=AssertionError):
            for params in samples:
                with self.subTest(params=params):
                    response = await self.get_audit(self.admin_token, params)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json(), {"error": "invalid_audit_pagination"})

    async def test_query_and_even_expired_session_check_do_not_write(self):
        self.add_events(2)
        expired = auth.create_session(self.admin, "")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE auth_sessions SET expires_at = 0 WHERE token_hash = ?", (auth._hash(expired),))
        snapshot = self.db.read_bytes()
        self.assertEqual((await self.get_audit(expired)).status_code, 401)
        self.assertEqual((await self.get_audit(self.admin_token)).status_code, 200)
        self.assertEqual(self.db.read_bytes(), snapshot)

    async def test_revoked_session_drops_events_read_in_flight(self):
        self.add_events(2)
        original = audit_routes._read_page

        def read_and_revoke(*args):
            page = original(*args)
            auth.revoke_session(self.admin_token)
            return page

        with patch.object(audit_routes, "_read_page", side_effect=read_and_revoke):
            response = await self.get_audit(self.admin_token, {"include_record_bounds": "1"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"error": "unauthorized"})

    async def test_sqlite_wal_reads_while_a_writer_holds_an_uncommitted_change(self):
        self.add_events(1)
        with closing(sqlite3.connect(self.db, timeout=1)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("""
                INSERT INTO service_audit_events(actor_id, action, service_id, details_json, created_at)
                VALUES (?, 'service.delete', NULL, '{}', 124)
            """, (self.admin["id"],))
            # The writer remains uncommitted until all readers return. The guard
            # detects a real blocked reader without benchmarking a loaded CI host.
            replies = await asyncio.wait_for(asyncio.gather(*(self.get_audit(self.admin_token) for _ in range(5))), timeout=5)
            self.assertTrue(writer.in_transaction)
            for response in replies:
                self.assertEqual(response.status_code, 200)
                self.assertEqual([e["id"] for e in response.json()["events"]], ["1"])
            writer.commit()
        self.assertEqual([e["id"] for e in (await self.get_audit(self.admin_token)).json()["events"]], ["2", "1"])

    async def test_db_error_is_redacted_and_does_not_change_liveness(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DROP TABLE service_audit_events")
        response = await self.get_audit(self.admin_token)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"error": "audit_unavailable"})
        self.assertEqual((await self.client.get("/api/health")).status_code, 200)
        self.db.unlink()
        response = await self.get_audit(self.admin_token)
        self.assertEqual((response.status_code, response.json()), (503, {"error": "audit_unavailable"}))
        self.assertFalse(self.db.exists())
