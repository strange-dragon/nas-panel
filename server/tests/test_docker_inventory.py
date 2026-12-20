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

    def test_webui_template_is_validated_and_returned(self):
        with patch.object(docker.config, "DOCKER_SOCK", ""), patch.object(
            docker.config, "DOCKER_WEBUI_HOST", " [fd00::2] "
        ), patch.object(docker.config, "DOCKER_WEBUI_SCHEME", "https"):
            self.assertEqual(docker.read_docker_inventory()["webui_defaults"],
                             {"host": "[fd00::2]", "scheme": "https"})
        with patch.object(docker.config, "DOCKER_SOCK", ""), patch.object(
            docker.config, "DOCKER_WEBUI_HOST", "nas.local:8443/path"
        ), patch.object(docker.config, "DOCKER_WEBUI_SCHEME", "https"):
            self.assertNotIn("webui_defaults", docker.read_docker_inventory())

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

    def _mapping(self, host, ip="::", internal=80):
        return {"IP": ip, "PublicPort": host, "PrivatePort": internal, "Type": "tcp"}

    def _ports(self, mappings):
        value = self.read([{"Names": ["/player"], "State": "running", "Ports": mappings}])
        self.assertEqual(value["state"], "ready")
        self.assertEqual(len(value["containers"]), 1)
        return value["truncated"], [(p["host_port"], p["container_port"], p["binding"])
                                    for p in value["containers"][0]["ports"]]

    def test_late_published_ipv6_only_port_after_unpublished_and_udp(self):
        ignored = ([{"PrivatePort": 1000 + i, "Type": "tcp"} for i in range(64)] +
                   [{**self._mapping(2000 + i), "Type": "udp"} for i in range(64)])
        partial, ports = self._ports(ignored + [self._mapping(7654, "2001:db8::1")])
        self.assertFalse(partial)
        self.assertEqual(ports, [(7654, 80, "specific")])

    def test_limit_counts_distinct_normalized_mappings(self):
        dual_stack = [self._mapping(i, ip) for i in range(1, 127) for ip in ("0.0.0.0", "::")]
        # Same published port, different target or binding must not be collapsed.
        at_limit = dual_stack + [self._mapping(126, internal=81), self._mapping(126, "::1")]
        # An equivalent binding at capacity is not an omitted mapping.
        partial, ports = self._ports(at_limit + [self._mapping(126, "127.0.0.1")])
        expected = sorted([(i, 80, "any") for i in range(1, 127)] +
                          [(126, 81, "any"), (126, 80, "loopback")])
        self.assertFalse(partial)
        self.assertEqual(ports, expected)
        partial, ports = self._ports(at_limit + [self._mapping(7654, "2001:db8::1")])
        self.assertTrue(partial)
        self.assertEqual(ports, expected)

    def test_truncated(self):
        self.assertTrue(self.read([None] * 201)["truncated"])
