"""Bounded private chart cache: alternate accounts, outage, stale and malformed upstream."""
import unittest
from unittest.mock import patch
import httpx
from app.collectors import ziwei

URL = "https://fixture.invalid"
PROFILE = {"configured": True, "date": "2000-2-29", "hour": 4, "gender": "女", "sihua": "feixing"}

class ZiweiCacheTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(ziwei, "_cache", {}))
        self.enterContext(patch.object(ziwei.config, "ZIWEI_API", URL))
        self.profiles = {"a": dict(PROFILE), "b": {**PROFILE, "date": "2001-3-1"}}
        self.enterContext(patch.object(ziwei.profile, "load", side_effect=lambda uid: self.profiles.get(uid, PROFILE)))
        self.tick = 100
        self.enterContext(patch.object(ziwei.time, "monotonic", side_effect=lambda: self.tick))
        self.calls = []
        self.outcome = "ok"
        client = httpx.Client
        self.enterContext(patch.object(ziwei.httpx, "Client",
            side_effect=lambda **kw: client(transport=httpx.MockTransport(self.upstream), **kw)))

    def upstream(self, req):
        self.calls.append(req.url.params["date"])
        if self.outcome == "fail":
            return httpx.Response(503)
        if self.outcome == "large":
            return httpx.Response(200, content=b"x" * (ziwei._MAX_RESPONSE + 1))
        if self.outcome == "changed":
            self.profiles["a"] = {**PROFILE, "date": "2002-4-1"}
        return httpx.Response(200, json={"ok": True, "data": {
            "chart": {"target_date": req.url.params["targetDate"]},
            "daily": {"sign": "test " + req.url.params["date"]},
            "meta": {"limitations": {"unsafe": True} if self.outcome == "invalid" else ["test limitation"]},
        }})

    def test_alternating_accounts_have_independent_cache(self):
        for _ in range(4):
            self.assertEqual(ziwei.read_ziwei("a")[1]["sign"], "test 2000-2-29")
            self.assertEqual(ziwei.read_ziwei("b")[1]["sign"], "test 2001-3-1")
        self.assertEqual(self.calls, ["2000-2-29", "2001-3-1"])
        self.profiles["a"]["date"] = "2002-4-1"
        self.assertEqual(ziwei.read_ziwei("a")[1]["sign"], "test 2002-4-1")
        self.assertEqual(len(self.calls), 3)
        self.tick += ziwei._TTL
        self.assertEqual(ziwei.read_ziwei("b")[0], "fresh")
        self.assertEqual(len(self.calls), 4)

    def test_failure_cooldown_and_recovery(self):
        self.outcome = "fail"
        for _ in range(5):
            self.assertEqual(ziwei.read_ziwei("a"), ("unavailable", None))
        self.assertEqual(len(self.calls), 1)
        self.tick += ziwei._RETRY_TTL
        self.outcome = "ok"
        self.assertEqual(ziwei.read_ziwei("a")[0], "fresh")
        self.assertEqual(len(self.calls), 2)

    def test_changed_profile_during_request_is_discarded(self):
        self.outcome = "changed"
        self.assertEqual(ziwei.read_ziwei("a"), ("unavailable", None))
        self.assertNotIn("a", ziwei._cache)
        self.outcome = "ok"
        self.assertEqual(ziwei.read_ziwei("a")[1]["sign"], "test 2002-4-1")

    def test_malformed_or_oversize_result_is_not_rendered(self):
        for outcome in ("invalid", "large"):
            self.outcome = outcome
            self.assertEqual(ziwei.read_ziwei("a"), ("unavailable", None))
            self.tick += ziwei._RETRY_TTL

    def test_lru_is_bounded_and_unconfigured_profile_removes_old_data(self):
        with patch.object(ziwei, "_MAX_USERS", 2):
            for uid in ("a", "b", "a", "c"):
                self.assertEqual(ziwei.read_ziwei(uid)[0], "fresh")
            self.assertEqual(set(ziwei._cache), {"a", "c"})
            self.profiles["a"] = {"configured": False}
            self.assertEqual(ziwei.read_ziwei("a"), ("profile_required", None))
            self.assertNotIn("a", ziwei._cache)
