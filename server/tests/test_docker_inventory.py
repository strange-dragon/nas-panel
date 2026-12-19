import unittest
from unittest.mock import patch

import httpx
from app.collectors import docker


class DockerInventoryTests(unittest.TestCase):
    def read(self, payload):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json=payload)

        with patch.object(docker.config, "DOCKER_SOCK", "/test/socket"), patch.object(
            docker, "_client", return_value=httpx.Client(transport=httpx.MockTransport(handler))
        ):
            value = docker.read_docker_inventory()
        self.assertEqual([(r.method, r.url.path, dict(r.url.params)) for r in requests],
                         [("GET", "/containers/json", {"all": "0"})])
        return value

    def test_disabled_has_no_client(self):
        with patch.object(docker.config, "DOCKER_SOCK", ""), patch.object(docker, "_client") as client:
            self.assertEqual(docker.read_docker_inventory(),
                             {"state": "disabled", "containers": [], "truncated": False})
            client.assert_not_called()

    def test_failure_and_empty_distinct(self):
        self.assertEqual(self.read({})["state"], "unreachable")
        self.assertEqual(self.read([]), {"state": "ready", "containers": [], "truncated": False})

    def test_compose_and_published_ports_only(self):
        project = {"com.docker.compose.project": "music", "com.docker.compose.service": "player"}
        def port(ip, public=7654, protocol="tcp"):
            return {"IP": ip, "PublicPort": public, "PrivatePort": 80, "Type": protocol}
        value = self.read([
            {"Names": ["/player"], "State": "running", "Labels": project, "Ports": [
                port("0.0.0.0"), port("::"), port("::1"), port("127.0.0.1"), port("192.0.2.10"),
                port("bad"), port("", 2000), port("::", None), port("::", True),
                port("::", 65536), port("::", 9999, "udp"), {"PrivatePort": 8010, "Type": "tcp"}]},
            {"Names": ["/worker"], "State": "running", "Labels": project},
            {"Names": ["/stopped"], "State": "exited", "Labels": project},
        ])
        rows = value["containers"]
        self.assertEqual([(r["name"], r["project"], r["service"]) for r in rows],
                         [("player", "music", "player"), ("worker", "music", "player")])
        self.assertEqual(rows[1]["ports"], [])
        self.assertEqual(rows[0]["ports"], [
            {"host_port": 7654, "container_port": 80, "protocol": "tcp", "binding": b}
            for b in ("any", "loopback", "specific")])

    def test_truncated(self):
        self.assertTrue(self.read([None] * 201)["truncated"])
