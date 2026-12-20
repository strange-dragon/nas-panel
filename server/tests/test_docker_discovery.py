"""Tests for opt-in Docker web service discovery."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import httpx
from app.collectors import docker

from app.collectors.docker import _docker_service_candidate


class DockerDiscoveryTests(unittest.TestCase):
    def test_unconfigured_socket_never_constructs_a_transport(self):
        with patch.object(docker.config, "DOCKER_SOCK", ""), patch.object(docker.httpx, "HTTPTransport") as transport:
            self.assertFalse(docker.ping_docker())
            self.assertEqual(docker.read_docker_result(), {"state": "disabled", "containers": []})
            self.assertFalse(docker.discover_web_services()["available"])
            transport.assert_not_called()

    def test_configured_docker_empty_headcount_is_observed_not_inferred(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=[]))
        with patch.object(docker.config, "DOCKER_SOCK", "/run/test-docker.sock"), patch.object(
            docker.httpx, "HTTPTransport", return_value=transport
        ) as factory:
            result = docker.read_docker_result()
            self.assertEqual(result["state"], "healthy")
            self.assertEqual(result["counts"]["containers_total"], 0)
            factory.assert_called_once_with(uds="/run/test-docker.sock")

    def test_configured_docker_unreachable_has_no_headcount(self):
        def unreachable(request):
            raise httpx.ConnectError("fixture", request=request)

        with patch.object(docker.config, "DOCKER_SOCK", "/run/test-docker.sock"), patch.object(
            docker.httpx, "HTTPTransport", return_value=httpx.MockTransport(unreachable)
        ):
            self.assertEqual(docker.read_docker_result(), {"state": "unreachable", "containers": []})

    def _container(self, labels=None):
        return {
            "Id": "a" * 64,
            "Names": ["/family-jellyfin"],
            "Image": "jellyfin/jellyfin:latest",
            "State": "running",
            "Labels": labels or {},
            "NetworkSettings": {"Networks": {"nas-panel-proxy": {"IPAddress": "172.20.0.8"}}},
        }

    def test_requires_explicit_opt_in_and_port(self):
        self.assertIsNone(_docker_service_candidate(self._container()))
        self.assertIsNone(_docker_service_candidate(self._container({"nas-panel.enable": "true"})))

    def test_returns_only_labelled_running_service_fields(self):
        result = _docker_service_candidate(self._container({
            "nas-panel.enable": "true",
            "nas-panel.port": "8096",
            "nas-panel.adapter": "jellyfin",
            "nas-panel.name": "Family Jellyfin",
            "private.token": "must-not-leak",
        }))
        self.assertEqual(result["base_url"], "http://172.20.0.8:8096")
        self.assertIsNone(result["public_url"])
        self.assertEqual(result["adapter_id"], "jellyfin")
        self.assertNotIn("private.token", str(result))
        self.assertNotIn("Labels", result)


    def test_accepts_explicit_browser_url_labels_only_as_draft_metadata(self):
        labels = {
            "nas-panel.enable": "true", "nas-panel.port": "7654",
            "nas-panel.url": "https://music.example/library?tab=recent",
        }
        result = _docker_service_candidate(self._container(labels))
        self.assertEqual(result["public_url"], "https://music.example/library?tab=recent")

        host_labels = {
            "nas-panel.enable": "true", "nas-panel.port": "7654",
            "nas-panel.host": "music.example", "nas-panel.scheme": "https",
            "nas-panel.path": "/library",
        }
        result = _docker_service_candidate(self._container(host_labels))
        self.assertEqual(result["public_url"], "https://music.example/library")

    def test_rejects_unsafe_browser_url_labels_without_affecting_candidate(self):
        for value in (
            "javascript:alert(1)", "https://user:pass@music.example/",
            "https://music.example/#fragment", "https://music.example/#", "https://music.example/\\n",
        ):
            result = _docker_service_candidate(self._container({
                "nas-panel.enable": "true", "nas-panel.port": "7654",
                "nas-panel.url": value,
            }))
            self.assertIsNone(result["public_url"])
        result = _docker_service_candidate(self._container({
            "nas-panel.enable": "true", "nas-panel.port": "7654",
            "nas-panel.host": "music.example", "nas-panel.scheme": "gopher",
            "nas-panel.path": "/",
        }))
        self.assertIsNone(result["public_url"])

    def test_prefers_the_shared_proxy_network(self):
        container = self._container({"nas-panel.enable": "true", "nas-panel.port": "8096"})
        container["NetworkSettings"]["Networks"] = {
            "bridge": {"IPAddress": "172.17.0.2"},
            "nas-panel-proxy": {"IPAddress": "172.20.0.8"},
        }
        result = _docker_service_candidate(container)
        self.assertEqual(result["base_url"], "http://172.20.0.8:8096")

    def test_malformed_daemon_metadata_is_ignored(self):
        malformed_labels = self._container()
        malformed_labels["Labels"] = ["not", "a", "mapping"]
        self.assertIsNone(_docker_service_candidate(malformed_labels))
        malformed_networks = self._container({"nas-panel.enable": "true", "nas-panel.port": "7654"})
        malformed_networks["NetworkSettings"]["Networks"] = []
        self.assertIsNone(_docker_service_candidate(malformed_networks))

    def test_rejects_invalid_ports_and_non_running_containers(self):
        invalid = _docker_service_candidate(self._container({
            "nas-panel.enable": "true", "nas-panel.port": "70000",
        }))
        self.assertIsNone(invalid)
        stopped = self._container({"nas-panel.enable": "true", "nas-panel.port": "8096"})
        stopped["State"] = "exited"
        self.assertIsNone(_docker_service_candidate(stopped))


if __name__ == "__main__":
    unittest.main()
