"""Dashboard single-flight coordination tests."""
import asyncio
import unittest
from unittest.mock import patch

from app import main, sampling


class DashboardFlightTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_user_tabs_share_one_inflight_build(self):
        calls = 0
        user = {"id": "u-1", "role": "member", "groups": ["family"]}

        async def build(*, user):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.01)
            return {"services": [{"id": user["id"]}]}

        state = sampling.coordinator()
        state.dashboard_jobs.clear()
        with patch.object(main, "snapshot", side_effect=build):
            rows = await asyncio.gather(*(main._shared_snapshot(user) for _ in range(6)))

        self.assertEqual(calls, 1)
        self.assertEqual(rows, [{"services": [{"id": "u-1"}]}] * 6)
        self.assertFalse(state.dashboard_jobs)


if __name__ == "__main__":
    unittest.main()
