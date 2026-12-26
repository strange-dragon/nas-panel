"""Tests for opt-in Docker web service discovery."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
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

    def test_direct_listing_payload_is_bounded(self):
        huge = b"[]" + b"x" * (docker.MAX_LISTING_BYTES + 1)
        requests = []
        transport = httpx.MockTransport(lambda request: (
            requests.append(request) or httpx.Response(200, content=huge)
        ))
        with patch.object(docker.config, "DOCKER_SOCK", "/run/test-docker.sock"), patch.object(
            docker.httpx, "HTTPTransport", return_value=transport
        ):
            result = docker.read_docker_result()
        self.assertEqual(result, {"state": "unreachable", "containers": []})
        self.assertEqual([request.url.path for request in requests], ["/containers/json"])

    def test_direct_listing_over_cap_is_partial_without_fake_counts(self):
        rows = [{"Id": str(i), "Names": [f"/container-{i}"], "State": "exited",
                 "Labels": {}, "Ports": []} for i in range(docker.MAX_CONTAINERS + 1)]
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=rows))
        with patch.object(docker.config, "DOCKER_SOCK", "/run/test-docker.sock"), patch.object(
            docker.httpx, "HTTPTransport", return_value=transport
        ):
            result = docker.read_docker_result()
        self.assertEqual(result["state"], "partial")
        self.assertEqual(len(result["containers"]), docker.STATS_CONTAINERS)
        self.assertNotIn("counts", result)
        self.assertNotIn("compose_projects", result)

    def test_stats_keep_basic_rows_when_shared_budget_runs_out(self):
        # Real Engine-shaped IDs and a genuine two-read CPU baseline. The
        # old synthetic precpu system=0 was not a measured delta.
        from threading import Event
        rows = [{"Id": f"{i:012x}" + "a"*52, "Names": [f"/container-{i}"], "State": "running",
                 "Labels": {}, "Ports": []} for i in range(docker.STATS_CONTAINERS)]
        stats = {"cpu_stats": {"cpu_usage": {"total_usage": 5}, "system_cpu_usage": 110, "online_cpus": 1},
                 "precpu_stats": {"cpu_usage": {"total_usage": 0}, "system_cpu_usage": 100},
                 "memory_stats": {"usage": 4096}}
        requests = []
        expired = Event()
        first = rows[0]["Id"]
        metric_parse = docker.docker_hints.resource_metrics
        def handler(request):
            requests.append(request)
            if request.url.path == "/containers/json":
                return httpx.Response(200, json=rows)
            if first not in request.url.path:
                # Concurrent responses become available only after the
                # first timely sample consumed the shared wall-clock budget.
                if not expired.wait(3):
                    raise AssertionError("first fixture response never completed")
            return httpx.Response(200, json=stats)
        def parse(data):
            result = metric_parse(data)
            if data is not None:
                expired.set()
            return result
        transport = httpx.MockTransport(handler)
        clock = lambda: docker.TIMEOUT + 1 if expired.is_set() else 0.0
        with patch.object(docker.config, "DOCKER_SOCK", "/run/test-docker.sock"), patch.object(
            docker.httpx, "HTTPTransport", return_value=transport
        ), patch.object(docker, "time", SimpleNamespace(monotonic=clock, time=lambda: 0.0)), patch.object(
            docker.docker_hints, "resource_metrics", side_effect=parse
        ):
            result = docker.read_docker_result()
        stat_requests = [request for request in requests if "/stats" in request.url.path]
        self.assertEqual(result["state"], "healthy")
        self.assertEqual(len(result["containers"]), docker.STATS_CONTAINERS)
        self.assertGreaterEqual(len(stat_requests), 1)
        self.assertLessEqual(len(stat_requests), docker.STATS_BATCH)
        self.assertTrue(all(req.url.params["one-shot"] == "false" for req in stat_requests))
        self.assertEqual(result["containers"][0]["cpu"], 50.0)
        self.assertTrue(all(r["cpu"] is None for r in result["containers"][1:]))
        self.assertEqual(result["counts"]["containers_total"], docker.STATS_CONTAINERS)

    def test_discovery_listing_payload_is_bounded(self):
        huge = b"[]" + b"x" * (docker.MAX_LISTING_BYTES + 1)
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=huge))
        with patch.object(docker.config, "DOCKER_SOCK", "/run/test-docker.sock"), patch.object(
            docker.httpx, "HTTPTransport", return_value=transport
        ):
            result = docker.discover_web_services()
        self.assertFalse(result["available"])
        self.assertEqual(result["services"], [])

    def test_requires_explicit_opt_in_and_port(self):
        self.assertIsNone(_docker_service_candidate(self._container()))
        self.assertIsNone(_docker_service_candidate(self._container({"nas-panel.enable": "true"})))

    def test_untagged_suggestions_are_exact_positive_evidence(self):
        row = self._container()
        mapping = {"Type": "tcp", "PrivatePort": 8096, "PublicPort": 29096, "IP": "0.0.0.0"}
        row["Ports"] = [mapping]
        with patch.object(docker.config, "DOCKER_WEBUI_HOST", "192.0.2.9"), patch.object(docker.config, "DOCKER_WEBUI_SCHEME", "http"):
            self.assertEqual(_docker_service_candidate(row)["base_url"], "http://192.0.2.9:29096")
            for patch_row in ({"Image": "random/jellyfin"}, {"Image": "foo.io/jellyfin/jellyfin"},
                              {"Image": "jellyfin/jellyfin-extra"}, {"Labels": {"nas-panel.enable": "false"}},
                              {"Labels": {"nas-panel.port": "8096"}}, {"State": "exited"},
                              {"Ports": [dict(mapping, Type="udp")]}, {"Ports": [dict(mapping, PrivatePort=443)]}):
                self.assertIsNone(_docker_service_candidate({**row, **patch_row}))
            for mappings in ([dict(mapping, IP="::")], [dict(mapping, IP="127.0.0.1")],
                             [mapping, dict(mapping, PublicPort=19096)]):
                self.assertEqual(_docker_service_candidate({**row, "Ports": mappings})["base_url"], "")

    def test_supported_download_and_admin_hints_require_the_right_published_app_port(self):
        meta = {"org.opencontainers.image.source": "https://github.com/strange-dragon/metaX"}
        cases = (
            ("docker.io/superng6/aria2:latest", "aria2", 6800, {}),
            ("ghcr.io/superng6/aria2:a2b-latest", "aria2", 6800, {}),
            ("p3terx/aria2-pro:latest", "aria2", 6800, {}),
            ("ghcr.io/strange-dragon/dockcg:v1.5.15", "dockcg", 5001, {}),
            ("metax-backend:local", "metax", 18080, meta),
        )
        with patch.multiple(docker.config, DOCKER_WEBUI_HOST="192.0.2.1", DOCKER_WEBUI_SCHEME="https"):
            for image, adapter, port, labels in cases:
                with self.subTest(image=image):
                    rpc = {"Type": "tcp", "PrivatePort": port, "PublicPort": 40123, "IP": "0.0.0.0"}
                    web = dict(rpc, PrivatePort=8080, PublicPort=48080)
                    row = dict(self._container(labels), Image=image, Ports=[web, rpc])
                    candidate = _docker_service_candidate(row)
                    self.assertEqual((candidate["adapter_id"], candidate["port"], candidate["base_url"]),
                                     (adapter, port, "https://192.0.2.1:40123"))
                    self.assertIsNone(candidate["public_url"])
                    for ports in ([web], [dict(rpc, Type="udp")], [dict(rpc, PublicPort=None)]):
                        self.assertIsNone(_docker_service_candidate(dict(row, Ports=ports)))
                    ambiguous = _docker_service_candidate(dict(row, Ports=[rpc, dict(rpc, PublicPort=40124)]))
                    self.assertEqual(ambiguous["base_url"], "")
                    self.assertIsNone(_docker_service_candidate(dict(row, Labels={**labels, "nas-panel.enable": "false"})))
            ports = [{"Type": "tcp", "PrivatePort": 18080, "PublicPort": 18080, "IP": "0.0.0.0"}]
            for image, labels in (("metax-backend:local", {}), ("example.test/metax-backend", meta),
                                  ("metax-backend", {"org.opencontainers.image.source": meta["org.opencontainers.image.source"] + "-fork"})):
                self.assertIsNone(_docker_service_candidate(dict(self._container(labels), Image=image, Ports=ports)))

    def test_returns_only_labelled_running_service_fields(self):
        result = _docker_service_candidate(self._container({
            "nas-panel.enable": "true",
            "nas-panel.port": "8096",
            "nas-panel.adapter": "jellyfin",
            "nas-panel.name": "Family Jellyfin",
            "private.token": "must-not-leak",
        }))
        self.assertEqual(result["base_url"], "")
        self.assertFalse(result["published"])
        self.assertIn("未生成", result["network_note"])
        self.assertIsNone(result["public_url"])
        self.assertEqual(result["adapter_id"], "jellyfin")
        self.assertNotIn("private.token", str(result))
        self.assertNotIn("Labels", result)

    def test_published_labelled_port_does_not_imply_container_address(self):
        container = self._container({
            "nas-panel.enable": "true",
            "nas-panel.port": "8096",
        })
        container["Ports"] = [{
            "IP": "0.0.0.0", "PublicPort": 8096, "PrivatePort": 8096, "Type": "tcp",
        }]
        result = _docker_service_candidate(container)
        self.assertEqual(result["base_url"], "")
        self.assertTrue(result["published"])
        self.assertIn("不能直接使用容器 IP", result["network_note"])

    def test_explicit_base_url_label_is_used_without_container_ip(self):
        result = _docker_service_candidate(self._container({
            "nas-panel.enable": "true", "nas-panel.port": "8096",
            "nas-panel.base_url": "http://nas.example:8096",
        }))
        self.assertEqual(result["base_url"], "http://nas.example:8096")
        self.assertIn("nas-panel.base_url", result["network_note"])

    def test_explicit_base_url_candidate_does_not_require_network_settings(self):
        container = self._container({
            "nas-panel.enable": "true", "nas-panel.port": "8096",
            "nas-panel.base_url": "http://nas.example:8096",
        })
        container.pop("NetworkSettings")
        result = _docker_service_candidate(container)
        self.assertIsNotNone(result)
        self.assertEqual(result["base_url"], "http://nas.example:8096")

    def test_deployment_webui_defaults_build_base_url_from_published_port(self):
        container = self._container({
            "nas-panel.enable": "true", "nas-panel.port": "7654",
        })
        container["Ports"] = [{
            "IP": "0.0.0.0", "PublicPort": 17654, "PrivatePort": 7654, "Type": "tcp",
        }, {
            "IP": "::", "PublicPort": 17654, "PrivatePort": 7654, "Type": "tcp",
        }, {
            "IP": "0.0.0.0", "PublicPort": 9000, "PrivatePort": 9000, "Type": "tcp",
        }, {
            "IP": "0.0.0.0", "PublicPort": 27654, "PrivatePort": 7654, "Type": "udp",
        }]
        with patch.object(docker.config, "DOCKER_WEBUI_HOST", "nas.example"), patch.object(
            docker.config, "DOCKER_WEBUI_SCHEME", "https"
        ):
            result = _docker_service_candidate(container)
        self.assertEqual(result["base_url"], "https://nas.example:17654")
        self.assertEqual(result["port"], 7654)
        self.assertTrue(result["published"])
        self.assertIn("部署时配置", result["network_note"])

    def test_default_host_does_not_guess_loopback_specific_or_ambiguous_ports(self):
        container = self._container({"nas-panel.enable": "true", "nas-panel.port": "7654"})

        def mapping(bind, host_port):
            return {"IP": bind, "PublicPort": host_port, "PrivatePort": 7654, "Type": "tcp"}

        with patch.multiple(docker.config, DOCKER_WEBUI_HOST="nas.example", DOCKER_WEBUI_SCHEME="https"):
            for mappings in (
                [mapping("127.0.0.1", 17654), mapping("::1", 17654)],
                [mapping("192.0.2.20", 17654)],
                [mapping("0.0.0.0", 17654), mapping("::", 27654)],
            ):
                with self.subTest(mappings=mappings):
                    container["Ports"] = mappings
                    result = _docker_service_candidate(container)
                    self.assertTrue(result["published"])
                    self.assertEqual(result["base_url"], "")
            container["Labels"]["nas-panel.base_url"] = "http://music.example:4567/service"
            result = _docker_service_candidate(container)
            self.assertEqual(result["base_url"], "http://music.example:4567/service")
            self.assertIn("nas-panel.base_url", result["network_note"])

    def test_matching_specific_bind_is_supported_for_configured_nas_ip(self):
        container = self._container({"nas-panel.enable": "true", "nas-panel.port": "7654"})
        container["Ports"] = [
            {"IP": "192.0.2.20", "PublicPort": 17654, "PrivatePort": 7654, "Type": "tcp"},
            {"IP": "192.0.2.30", "PublicPort": 27654, "PrivatePort": 7654, "Type": "tcp"},
        ]
        with patch.multiple(docker.config, DOCKER_WEBUI_HOST="192.0.2.20", DOCKER_WEBUI_SCHEME="http"):
            result = _docker_service_candidate(container)
        self.assertEqual(result["base_url"], "http://192.0.2.20:17654")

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

    def test_shared_proxy_network_does_not_change_browser_address(self):
        container = self._container({"nas-panel.enable": "true", "nas-panel.port": "8096"})
        container["NetworkSettings"]["Networks"] = {
            "bridge": {"IPAddress": "172.17.0.2"},
            "nas-panel-proxy": {"IPAddress": "172.20.0.8"},
        }
        container["Ports"] = [{
            "IP": "0.0.0.0", "PublicPort": 8096, "PrivatePort": 8096, "Type": "tcp",
        }]
        result = _docker_service_candidate(container)
        self.assertEqual(result["base_url"], "")
        self.assertIn("不能直接使用容器 IP", result["network_note"])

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
