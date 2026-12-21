"""Pure tests for the Docker association draft contract."""
import unittest

from app.docker_association import build_docker_association_plan


class DockerAssociationPlanTests(unittest.TestCase):
    def test_matches_explicit_identity_and_is_idempotent(self):
        candidate = {
            "container_id": "abc123",
            "name": "webMusic",
            "adapter_id": "webmusic",
            "base_url": "http://nas.local:7654",
            "public_url": "https://music.example.test",
        }
        existing = [{
            "id": "a" * 32, "name": "Existing", "adapter_id": "webmusic",
            "base_url": "http://nas.local:7654", "public_url": "https://music.example.test",
            "settings": {"docker_container_id": "abc123"},
        }]
        plan = build_docker_association_plan([candidate], existing)
        self.assertEqual(plan[0]["state"], "matched")
        self.assertEqual(plan[0]["matched_service_id"], "a" * 32)
        self.assertFalse(plan[0]["can_register"])
        self.assertEqual(plan[0]["draft"]["settings"], {"docker_container_id": "abc123"})

    def test_unpublished_or_unconfigured_address_is_never_implied(self):
        plan = build_docker_association_plan([{
            "container_id": "abc124", "name": "private", "adapter_id": "generic-http",
            "base_url": "", "public_url": None,
        }], [])
        self.assertEqual(plan[0]["state"], "needs_address")
        self.assertFalse(plan[0]["can_register"])
        self.assertEqual(plan[0]["draft"]["base_url"], "")

    def test_unknown_adapter_falls_back_without_credentials(self):
        plan = build_docker_association_plan([{
            "container_id": "abc125", "name": "unknown", "adapter_id": "not-an-adapter",
            "base_url": "http://nas.local:9000",
        }], [])
        self.assertEqual(plan[0]["adapter_id"], "generic-http")
        self.assertNotIn("credentials", plan[0]["draft"])
        self.assertEqual(plan[0]["layout"]["view"], "home")


if __name__ == "__main__":
    unittest.main()
