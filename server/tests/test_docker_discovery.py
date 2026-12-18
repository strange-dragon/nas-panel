"""Tests for opt-in Docker web service discovery."""
from __future__ import annotations

import unittest

from app.collectors.docker import _docker_service_candidate


class DockerDiscoveryTests(unittest.TestCase):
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
        self.assertEqual(result["adapter_id"], "jellyfin")
        self.assertNotIn("private.token", str(result))
        self.assertNotIn("Labels", result)

    def test_prefers_the_shared_proxy_network(self):
        container = self._container({"nas-panel.enable": "true", "nas-panel.port": "8096"})
        container["NetworkSettings"]["Networks"] = {
            "bridge": {"IPAddress": "172.17.0.2"},
            "nas-panel-proxy": {"IPAddress": "172.20.0.8"},
        }
        result = _docker_service_candidate(container)
        self.assertEqual(result["base_url"], "http://172.20.0.8:8096")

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
