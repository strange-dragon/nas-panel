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

    def test_pre_upgrade_review_key_still_matches_after_remap(self):
        from app.collectors.docker import _suggested_candidate
        from app import config
        from unittest.mock import patch
        def candidate(port, name="player"):
            hint = {"adapter": "webmusic", "ipv4": port, "ipv6": None, "hostname": port}
            return _suggested_candidate(name, "media", "web", hint)
        with patch.multiple(config, DOCKER_WEBUI_HOST="nas.test", DOCKER_WEBUI_SCHEME="http"):
            old = candidate(17654)
            existing = {"id": "f" * 32, "base_url": old["base_url"],
                        "settings": {"docker_container_id": old["container_id"]}}
            [same] = build_docker_association_plan([candidate(27654)], [existing])
            [different] = build_docker_association_plan([candidate(27654, "player2")], [existing])
            self.assertEqual(same["state"], "matched")
            self.assertTrue(different["can_register"])

    def test_strongest_evidence_is_order_independent_and_agrees_on_adapter(self):
        from itertools import permutations
        a, b, c = (ch * 32 for ch in "abc")
        url = "http://nas.test:8090"
        candidate = dict(container_id="cont", name="new-name", source="docker-label", adapter_id="qbittorrent",
                         base_url=url, compose_project="downloads", compose_service="qb")
        weak = dict(id=a, adapter_id="qbittorrent", base_url=url)
        container = dict(id=b, adapter_id="qbittorrent", settings={"docker_container_id": "cont"})
        compose = dict(id=c, adapter_id="qbittorrent", settings={"docker_origin":"downloads/qb/new-name/qbittorrent"})
        for services in permutations((weak, container, compose)):
            for override, wanted in (({}, b), ({"service_id":c}, c), ({"container_id":"rebuilt"}, c)):
                plan, = build_docker_association_plan([{**candidate, **override}], list(services))
                self.assertEqual((plan["state"], plan["matched_service_id"]), ("matched", wanted))
        generic = {**weak, "adapter_id":"generic-http"}
        plan, = build_docker_association_plan([candidate], [generic])
        self.assertIsNone(plan["matched_service_id"])
        for rows, override in (([weak, {**weak,"id":b}], {}), ([generic], {"service_id":a}),
                               ([weak], {"service_id":b}), ([weak], {"service_id":"invalid"}),
                               ([weak], {"service_id_invalid":True}), ([compose, weak], {"name":"replica2"}),
                               ([weak], {"adapter_id":"bad-adapter"}),
                               ([weak], {"adapter_id_invalid":True})):
            plan, = build_docker_association_plan([{**candidate, **override}], rows)
            self.assertEqual((plan["state"], plan["can_register"], plan["matched_service_id"]),
                             ("needs_review", False, None))

    def test_exporter_to_discovery_keeps_strong_identity_and_never_guesses_qbit_port(self):
        import runpy, json
        from pathlib import Path
        from datetime import datetime, timezone
        from unittest.mock import patch
        from app.collectors import docker, docker_snapshot
        from app import config
        export = runpy.run_path(str(Path(__file__).resolve().parents[2] / "deploy/docker-inventory/collect.py"))
        sid = "b" * 32
        def row(name, labels):
            return dict(Id="01234567890123456", Names=["/" + name], Image="linuxserver/qbittorrent", State="running",
                        Labels=labels, Ports=[dict(Type="tcp", PrivatePort=8090, PublicPort=18090, IP="0.0.0.0")])
        labels = {"nas-panel.enable":"true", "nas-panel.adapter":"qbittorrent", "nas-panel.port":"8090",
                  "nas-panel.service-id":sid}
        rows = [row("declared",labels), row("unknown",{}), row("broken",{**labels,"nas-panel.service-id":"leak-me-not"})]
        sample = export["make_snapshot"](rows, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(sample["schema_version"], 4)
        self.assertEqual(docker_snapshot._validate(sample, datetime.now(timezone.utc)), "ready")
        self.assertNotIn(sid, json.dumps(sample))
        self.assertNotIn("leak-me-not", json.dumps(sample))
        weak = {"id":"a"*32,"adapter_id":"generic-http","base_url":"http://nas.test:18090"}
        real = {"id":sid,"adapter_id":"qbittorrent","base_url":"http://elsewhere.test"}
        with patch.multiple(config, DOCKER_WEBUI_HOST="nas.test", DOCKER_WEBUI_SCHEME="http"):
            direct = [docker._docker_service_candidate(r) for r in rows]
            with patch.object(docker, "_snapshot_file", return_value="/fixture"), patch.object(
                    docker_snapshot, "read",return_value=("ready",sample)):
                snapshot = docker.discover_web_services()["services"]
        for candidates in (direct, snapshot):
            observed = {r["name"]:build_docker_association_plan([r], [weak,real])[0] for r in candidates}
            self.assertEqual(observed["declared"]["matched_service_id"], sid)
            self.assertEqual(observed["declared"]["base_url"], "http://nas.test:18090")
            self.assertEqual(observed["unknown"]["state"], "needs_address")
            self.assertEqual(observed["broken"]["state"], "needs_review")
            self.assertFalse(observed["broken"]["can_register"])
        # Old schema cannot smuggle new fields, and an uncertain port cannot become a destination.
        from copy import deepcopy
        tampered = deepcopy(sample)
        next(r for r in tampered["containers"] if r["name"]=="unknown")["hint"]["hostname"] = 18090
        for invalid in (tampered, {**sample,"schema_version":3}):
            with self.assertRaises(ValueError):
                docker_snapshot._validate(invalid, datetime.now(timezone.utc))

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
