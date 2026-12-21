"""Member host summary stays minimal and never leaks admin infrastructure details."""
import asyncio
import unittest
from unittest.mock import patch

from app import snapshot
from app.sampling import Observation


class MemberHostSummaryTests(unittest.TestCase):
    def test_public_host_contains_only_safe_current_summary(self):
        with patch.object(snapshot.sysc, "read_cpu", return_value=37), \
             patch.object(snapshot.sysc, "read_mem", return_value={"used": 3.0, "total": 8.0}), \
             patch.object(snapshot.sysc, "host_name", return_value="nas-family"), \
             patch.object(snapshot.sysc, "uptime_str", return_value="2d 4h"):
            summary = snapshot._public_host()

        self.assertEqual(summary["system"], {
            "host": "nas-family",
            "uptime": "2d 4h",
            "online": True,
            "cpu": 37,
            "ram": {"percent": 38},
            "restricted": True,
            "public_summary": True,
        })
        self.assertEqual(summary["monitor"], {"cpu": [], "net": []})
        self.assertNotIn("cores", summary["system"])
        self.assertNotIn("temp", summary["system"])
        self.assertNotIn("net", summary["system"])
        self.assertNotIn("path", summary["system"])

    def test_member_snapshot_has_summary_but_not_storage_updates_or_docker(self):
        class FakeCoordinator:
            async def observe(self, name, read, ttl, **kwargs):
                if name == "member-host":
                    return Observation("fresh", read())
                if name == "member-storage-summary":
                    return Observation("fresh", read())
                if name == "member-network-summary":
                    return Observation("fresh", read())
                if name == "weather":
                    return Observation("fresh", {"temperature": 22})
                raise AssertionError(name)

        async def run():
            with patch.object(snapshot, "coordinator", return_value=FakeCoordinator()), \
                 patch.object(snapshot.zwc, "is_configured", return_value=False), \
                 patch.object(snapshot.sysc, "read_cpu", return_value=19), \
                 patch.object(snapshot.sysc, "read_mem", return_value={"used": 1.0, "total": 4.0}), \
                 patch.object(snapshot.sysc, "read_storage", return_value={"pools": [
                     {"id": "/secret/media", "name": "/secret/media", "used": 3.0, "total": 10.0},
                     {"id": "/secret/archive", "name": "/secret/archive", "used": 2.0, "total": 10.0},
                 ]}), \
                 patch.object(snapshot.sysc, "read_net", return_value={"down": 4.5, "up": 1.2}), \
                 patch.object(snapshot.sysc, "host_name", return_value="nas-family"), \
                 patch.object(snapshot.sysc, "uptime_str", return_value="6h"):
                body = await snapshot._host_snapshot({"id": "member-1", "role": "member"})

            self.assertEqual(body["system"]["host"], "nas-family")
            self.assertEqual(body["system"]["ram"], {"percent": 25})
            self.assertTrue(body["system"]["public_summary"])
            self.assertEqual(body["storage"], {"pools": []})
            self.assertEqual(body["system"]["storage_summary"], {"state": "ready", "used_percent": 25})
            self.assertEqual(body["system"]["network_summary"], {
                "state": "ready", "down_mb_s": 4.5, "up_mb_s": 1.2,
            })
            self.assertEqual(body["sourceStatus"]["storage"]["state"], "fresh")
            self.assertEqual(body["sourceStatus"]["network"]["state"], "fresh")
            self.assertIsNone(body["updates"])
            self.assertNotIn("docker", body)
            self.assertNotIn("paths", str(body))
            self.assertNotIn("internal", str(body))
            self.assertNotIn("/secret", str(body["system"]))

        asyncio.run(run())

    def test_public_summary_reports_unavailable_without_fabricating_zero(self):
        self.assertEqual(snapshot._public_storage_summary(Observation("unavailable")), {"state": "unavailable"})
        self.assertEqual(snapshot._public_network_summary(Observation("disabled")), {"state": "disabled"})
        self.assertEqual(
            snapshot._public_storage_summary(Observation("fresh", {"pools": [{"used": 7, "total": 0}]})),
            {"state": "unavailable"},
        )


if __name__ == "__main__":
    unittest.main()
