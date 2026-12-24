"""Protocol recognition must distinguish response, product and health."""
import unittest
from unittest.mock import patch, AsyncMock
import httpx
from app.integrations import detector, registry
from app.collectors import docker


class DetectionTests(unittest.IsolatedAsyncioTestCase):
    async def probe(self, handler, adapter=None, selected=False):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch("app.integrations.upstream.upstream_client", new=AsyncMock(return_value=client)):
            return await detector.probe_service("http://nas.lan", adapter, verify_selected=selected)

    async def test_generic_auth_gateway_is_not_qbittorrent(self):
        for code in (401, 403):
            result = await self.probe(lambda req: httpx.Response(code, text="login"))
            self.assertTrue(result["reachable"])
            self.assertEqual(result["adapter_id"], "generic-http")
            self.assertTrue(result["requires_confirmation"])
            self.assertEqual(result["health_state"], "auth_required")

    async def test_html_response_not_qbittorrent_or_subsonic(self):
        result = await self.probe(lambda req: httpx.Response(200, headers={"content-type": "text/html"},
                                  text="<title>Login</title>subsonic-response"))
        self.assertEqual(result["adapter_id"], "generic-http")
        self.assertEqual(result["title"], "Login")
        self.assertTrue(result["requires_confirmation"])

    async def test_qbittorrent_requires_version_signature(self):
        def handler(req):
            if req.url.path == "/api/v2/app/version":
                return httpx.Response(200, text="v5.2.0")
            return httpx.Response(404)
        result = await self.probe(handler)
        self.assertEqual(result["adapter_id"], "qbittorrent")
        self.assertEqual(result["version"], "v5.2.0")
        self.assertFalse(result["requires_confirmation"])

    async def test_jellyfin_and_subsonic_structured_signatures(self):
        async def jellyfin(req):
            return httpx.Response(200, json={"ProductName":"Jellyfin Server", "Version":"10.11.0", "ServerName":"NAS"})
        result = await self.probe(jellyfin)
        self.assertEqual(result["adapter_id"], "jellyfin")
        def subsonic(req):
            if req.url.path == "/rest/ping.view":
                return httpx.Response(200, json={"subsonic-response":{"status":"failed","version":"1.16.1","error":{"code":40}}})
            return httpx.Response(404)
        result = await self.probe(subsonic)
        self.assertEqual(result["adapter_id"], "opensubsonic")
        self.assertEqual(result["health_state"], "auth_required")

    async def test_navidrome_product_evidence_is_exact_and_not_a_claim_of_sso(self):
        for value in ("navidrome", "other", None):
            response={"status":"failed","version":"1.16.1","serverVersion":"0.65.0 (fixture)","type":value,"error":{"code":40}}
            result=await self.probe(lambda req:httpx.Response(200,json={"subsonic-response":response}),"opensubsonic",True)
            self.assertTrue(result["matched"])
            self.assertEqual(result.get("product"),"navidrome" if value=="navidrome" else None)
            self.assertEqual(result["health_state"],"auth_required")

    async def test_selected_adapter_only_probes_own_endpoint(self):
        requested = []
        def handler(req):
            requested.append(req.url.path)
            return httpx.Response(404)
        result = await self.probe(handler, "jellyfin", True)
        self.assertEqual(requested, ["/System/Info/Public"])
        self.assertTrue(result["reachable"])
        self.assertEqual(result["health_state"], "unhealthy")
        self.assertFalse(result["matched"])

    async def test_generic_root_only_health_check(self):
        result = await self.probe(lambda req: httpx.Response(302, headers={"location":"https://auth.example.com/"}), "generic-http", True)
        self.assertEqual(result["health_state"], "redirect")
        self.assertEqual(len(result["checked_paths"]), 1)

    async def test_metax_identity_only_and_generic_root_reuse(self):
        calls = []
        def handler(req):
            calls.append((req.method, req.url.path))
            if req.url.path == "/":
                return httpx.Response(200, json={"data":{"app":"metaX","version":"v0.1.0-abc123","private":"do-not-return"}})
            return httpx.Response(404)
        result = await self.probe(handler)
        self.assertEqual(result["adapter_id"], "metax")
        self.assertEqual(result["version"], "v0.1.0-abc123")
        self.assertNotIn("do-not-return", str(result))
        calls.clear()
        self.assertTrue((await self.probe(handler,"metax",True))["matched"])
        self.assertEqual(calls,[("GET","/")])
        for payload in ({"data":{"app":"other","version":"v0.1.0"}},
                        {"data":{"app":"metaX","version":"<script>"}},
                        {"app":"metaX","version":"v0.1.0"}):
            result = await self.probe(lambda req: httpx.Response(200,json=payload),"metax",True)
            self.assertFalse(result["matched"])
            self.assertEqual(result["health_state"],"unhealthy")
        calls.clear()
        def generic(req):
            calls.append(req.url.path)
            return httpx.Response(200,text="other") if req.url.path == "/" else httpx.Response(404)
        self.assertEqual((await self.probe(generic))["adapter_id"],"generic-http")
        self.assertEqual(calls.count("/"),1)
        self.assertTrue(detector.fingerprint("metax",200,"application/json",'{"data":{"app":"metaX","version":"unknown"}}')[0])

    async def test_dockcg_manifest_not_generic_spa_or_dockge(self):
        manifest = {"name":"Dockcg","short_name":"Dockcg","start_url":"/","display":"standalone",
                    "icons":[{"src":"icon-192x192.png"},{"src":"icon-512x512.png"}]}
        def handler(req):
            if req.url.path == "/manifest.json":
                return httpx.Response(200,json=manifest,headers={"Content-Type":"application/manifest+json"})
            return httpx.Response(404)
        result = await self.probe(handler)
        self.assertEqual(result["adapter_id"],"dockcg")
        self.assertIsNone(result["version"])
        self.assertEqual(result["confidence"],0.85)
        selected = await self.probe(handler,"dockcg",True)
        self.assertEqual(selected["checked_paths"],[{"path":"/manifest.json","status_code":200}])
        manifest["name"] = "Dockge"
        self.assertEqual((await self.probe(handler,"dockcg",True))["health_state"],"unhealthy")
        result = await self.probe(lambda req: httpx.Response(200,headers={"Content-Type":"text/html"},text="<title>Dockcg</title>"),"dockcg",True)
        self.assertFalse(result["matched"])

    @patch.object(docker.config, "DOCKER_SOCK", "/run/test-docker.sock")
    def test_docker_compose_summary_uses_full_listing_without_extra_requests(self):
        calls = []
        listing = [{"Id":str(i),"Names":[f"/app-{i}"],"State":"exited",
                    "Labels":{"com.docker.compose.project":"example","com.docker.compose.project.working_dir":"/private"}}
                   for i in range(25)]
        listing.append({"Id":"unmanaged","State":"exited","Labels":{}})
        def handler(req):
            calls.append(req.url.path)
            return httpx.Response(200,json=listing)
        with patch.object(docker,"_client",return_value=httpx.Client(transport=httpx.MockTransport(handler))):
            result = docker.read_docker_result()
        self.assertEqual(calls,["/containers/json"])
        self.assertEqual(len(result["containers"]),24)
        self.assertEqual(result["counts"],{"containers_total":26,"running_containers":0,"compose_projects":1,"unmanaged_containers":1})
        self.assertEqual(result["compose_projects"],[{"name":"example","total":25,"running":0}])
        self.assertNotIn("/private",str(result))

    @patch.object(docker.config, "DOCKER_SOCK", "/run/test-docker.sock")
    def test_docker_empty_inventory_distinct_from_failure(self):
        def client(handler):
            return httpx.Client(transport=httpx.MockTransport(handler))
        with patch.object(docker, "_client", return_value=client(lambda req: httpx.Response(200, json=[]))):
            self.assertEqual(docker.read_docker_result(), {"state":"healthy", "containers":[], "counts":{"containers_total":0,"running_containers":0,"compose_projects":0,"unmanaged_containers":0},"compose_projects":[]})
        with patch.object(docker, "_client", return_value=client(lambda req: httpx.Response(500))):
            self.assertEqual(docker.read_docker_result()["state"], "unreachable")
        with patch.object(docker, "_client", return_value=client(lambda req: httpx.Response(200, text="OK"))):
            self.assertTrue(docker.ping_docker())

    def test_manifest_reports_implemented_not_planned_widgets(self):
        manifest = registry.get_manifest("jellyfin")
        self.assertEqual(manifest["schema_version"], 1)
        self.assertNotIn("continue-watching", manifest["planned_widgets"])
        self.assertIn("continue-watching", manifest["default_widgets"])
        self.assertEqual(manifest["dashboard_view"], "media")
        fields = registry.get_manifest("qbittorrent")["credential_fields"]
        self.assertEqual({field["key"] for field in fields}, {"username","password"})
        self.assertTrue(next(field for field in fields if field["key"] == "password")["secret"])

    def test_manifest_credential_combinations_are_alternatives_of_declared_fields(self):
        expected = {
            "rest-http": [["token"], ["username", "password"]],
            "jellyfin": [["token"], ["api_key"], ["resume_token"]],
            "qbittorrent": [["username", "password"]],
            "aria2": [["token"]],
            "webmusic": [["token"], ["token", "native_token"], ["token","native_library_token"], ["token","native_local_favorite_token"], ["token","native_plugin_token"], ["token","native_scoped_token","native_scopes"]],
            "opensubsonic": [["api_key"], ["token"], ["username", "password"]],
        }
        for manifest in registry.list_manifests():
            with self.subTest(adapter=manifest["id"]):
                combinations = manifest.get("credential_combinations")
                self.assertEqual(combinations, expected.get(manifest["id"]))
                self.assertEqual({key for fields in combinations or [] for key in fields},
                                 {field["key"] for field in manifest["credential_fields"]})
        changed = registry.get_manifest("jellyfin")
        changed["credential_combinations"][0].append("not-declared")
        self.assertEqual(registry.get_manifest("jellyfin")["credential_combinations"], expected["jellyfin"])
