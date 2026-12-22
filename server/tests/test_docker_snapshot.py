"""Synthetic local snapshots; no daemon, devices, or live inventory accesses."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.collectors import docker, docker_snapshot as snap


class DockerSnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(tmp) / "inventory.json"
        self.enterContext(patch.object(docker.config, "DOCKER_SNAPSHOT_FILE", str(self.path)))
        self.enterContext(patch.object(docker.config, "DOCKER_SOCK", "/unused"))
        self.client = self.enterContext(patch.object(docker, "_client", side_effect=AssertionError("unexpected socket")))
        self.addCleanup(self.client.assert_not_called)

    def document(self, delta=0, **changes):
        date = datetime.now(timezone.utc) + timedelta(seconds=delta)
        doc = {"sampled_at": date.isoformat().replace("+00:00", "Z"), "schema_version": 1,
               "containers": [], "truncated": False, **changes}
        self.path.write_text(json.dumps(doc))
        return doc

    def row(self, name, project=None, service=None, state="running"):
        return {"name": name, "project": project, "service": service, "state": state, "ports": []}

    def test_states_and_recovery(self):
        for delta, expected in ((None, "unreachable"), (-185, "stale"), (120, "unreachable"), (0, "ready")):
            with self.subTest(expected=expected):
                if delta is not None:
                    self.document(delta)
                inv = docker.read_docker_inventory()
                self.assertEqual(inv, {"state": expected, "containers": [], "truncated": False})
                data = docker.read_docker_result()
                self.assertEqual(data["state"], "healthy" if expected == "ready" else expected)
                self.assertEqual(docker.ping_docker(), expected == "ready")
                if expected == "ready":
                    self.assertEqual(data["counts"]["containers_total"], 0)
                else:
                    self.assertNotIn("counts", data)
                self.assertFalse(docker.discover_web_services()["available"])

    def test_ports_and_projects(self):
        mapping = {"host_port": 7654, "container_port": 80, "protocol": "tcp", "binding": "specific"}
        player = self.row("music-1", "media", "music")
        player["ports"] = [mapping]
        self.document(containers=[self.row("batch-1", "media", "batch", "stopped"), player, self.row("scratch")])
        self.assertEqual(docker.read_docker_inventory()["containers"], [
            {"name": "music-1", "project": "media", "service": "music", "ports": [mapping]}])
        result = docker.read_docker_result()
        self.assertEqual(result["counts"], {"containers_total": 3, "running_containers": 2,
                                            "compose_projects": 1, "unmanaged_containers": 1})
        self.assertEqual(result["compose_projects"], [{"name": "media", "running": 1, "total": 2}])
        self.assertTrue(all(row["cpu"] is None and row["mem"] is None for row in result["containers"]))

    def test_truncated_cannot_report_full_counts(self):
        self.document(truncated=True)
        self.assertTrue(docker.read_docker_inventory()["truncated"])
        self.assertEqual(docker.read_docker_result()["state"], "partial")
        self.assertNotIn("counts", docker.read_docker_result())
        self.assertNotIn("compose_projects", docker.read_docker_result())

    def test_schema_and_size_bounds(self):
        ordinary = self.row("example")
        for changes in ({"schema_version": True}, {"sampled_at": "2026-12-19"},
                        {"unexpected": "extra"}, {"containers": [dict(ordinary, extra=True)]},
                        {"containers": [dict(ordinary, ports=[{"protocol": "udp"}])]},
                        {"containers": [dict(ordinary, name="")]}, {"truncated": 1},
                        {"containers": [self.row(f"c{i}") for i in range(201)]}):
            with self.subTest(fields=list(changes)):
                self.document(**changes)
                self.assertEqual(docker.read_docker_inventory()["state"], "unreachable")
        self.document()
        with patch.object(snap, "MAX_BYTES", 24):
            self.assertEqual(docker.read_docker_inventory()["state"], "unreachable")

    def test_invalid_versions_do_not_open_socket_and_empty_setting_preserves_legacy(self):
        self.document(schema_version=4)
        self.assertEqual(docker.read_docker_result()["state"], "unreachable")
        with patch.object(docker.config, "DOCKER_SNAPSHOT_FILE", ""), patch.object(docker.config, "DOCKER_SOCK", ""):
            self.assertEqual(docker.read_docker_result()["state"], "disabled")

    def test_v3_optional_real_metrics_and_full_list(self):
        rows=[dict(self.row(f'c{i:02}'),hint=None,cpu=None,mem=None) for i in range(40)]
        rows[0].update(cpu=0.0,mem=24)
        self.document(schema_version=3,containers=rows)
        summary=docker.read_docker_result();full=docker.read_docker_result(full=True)
        self.assertEqual(len(summary['containers']),24)
        self.assertEqual(len(full['containers']),40)
        self.assertEqual(summary['containers'][0]['cpu'],0.0)
        self.assertEqual(summary['containers'][0]['mem'],24)
        self.assertIsNone(summary['containers'][1]['cpu'])
        # No fake resource values and stopped records cannot contain measurements.
        rows[0]['state']='stopped';self.document(schema_version=3,containers=rows)
        self.assertEqual(docker.read_docker_result()['state'],'unreachable')
