"""Service control-plane API contracts using real auth/ACL, with mock detection."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import auth, config, main, service_routes
from app import snapshot as dashboard
from app.collectors import docker


class ServiceRouteContracts(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root / "auth.db",
                                         SESSION_SECRET="x" * 40, PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        await main.startup()
        self.users = [
            {"id": "a" * 64, "role": "admin", "groups": []},
            {"id": "b" * 64, "role": "member", "groups": ["family"]},
            {"id": "c" * 64, "role": "member", "groups": ["other"]},
        ]
        self.headers = [{
            "origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": user["id"],
            "cookie": f"{auth.SESSION_COOKIE}={auth.create_session(user, '')}",
        } for user in self.users]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test")
        self.addAsyncCleanup(self.client.aclose)
        self.config = {"name": "Family music", "base_url": "https://music.private.test",
                       "public_url": "https://music.test", "adapter_id": "webmusic", "visibility": "groups",
                       "allowed_groups": ["family"], "settings": {"ui": {"quality": "standard"}}}

    async def create(self, **extra):
        r = await self.client.post("/api/services", headers=self.headers[0], json={**self.config, **extra})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["service"]

    async def test_service_list_refuses_stale_owner_and_revoked_session(self):
        stale=self.headers[1]|{"X-NAS-User-ID":self.users[0]["id"]}
        result=await self.client.get("/api/services",headers=stale)
        self.assertEqual(result.status_code,409)
        self.assertNotIn("services",result.json())
        cookie=self.headers[1]["cookie"].split("=",1)[1]
        def revoked(_):
            auth.revoke_session(cookie)
            return [{"id":"must-not-leak"}]
        with patch.object(service_routes.service_store,"list_services",side_effect=revoked):
            result=await self.client.get("/api/services",headers=self.headers[1])
        self.assertEqual(result.status_code,401)
        self.assertNotIn("must-not-leak",result.text)
        self.assertEqual(result.headers["cache-control"],"no-store")

    async def test_registry_lifecycle_and_group_projection(self):
        service = await self.create()
        url = "/api/services/" + service["id"]
        r = await self.client.get(url, headers=self.headers[1])
        self.assertEqual(r.status_code, 200)
        member = r.json()["service"]
        self.assertEqual(member["url"], self.config["public_url"])
        self.assertTrue({"base_url", "settings", "created_by", "allowed_groups"}.isdisjoint(member))
        admin = (await self.client.get(url, headers=self.headers[0])).json()["service"]
        self.assertEqual(admin["base_url"], self.config["base_url"])
        self.assertEqual(admin["settings"], self.config["settings"])
        self.assertEqual((await self.client.get(url, headers=self.headers[2])).json(), {"error": "service_not_found"})
        self.assertEqual((await self.client.get("/api/services", headers=self.headers[2])).json(), {"services": []})
        r = await self.client.patch(url, headers=self.headers[0], json={"name":"Updated", "revision": service["revision"]})
        self.assertEqual(r.status_code, 200, r.text)
        r = await self.client.patch(url, headers=self.headers[0], json={"name":"Stale", "revision": service["revision"]})
        self.assertEqual((r.status_code, r.json()["error"]), (409, "service_changed"))
        r = await self.client.get("/api/services", headers=self.headers[1])
        self.assertEqual([row["name"] for row in r.json()["services"]], ["Updated"])
        self.assertEqual((await self.client.delete(url, headers=self.headers[1])).status_code, 403)
        bad_admin = {**self.headers[0], "X-NAS-User-ID": "f" * 64}
        self.assertEqual((await self.client.delete(url, headers=bad_admin)).status_code, 409)
        self.assertEqual((await self.client.delete(url, headers=self.headers[0])).json(), {"ok": True})
        self.assertEqual((await self.client.get(url, headers=self.headers[1])).status_code, 404)

    async def test_create_checks_role_then_schema_without_echoing_values(self):
        for index, status in ((1, 403), (0, 400)):
            r = await self.client.post("/api/services", headers=self.headers[index], content=b'{broken')
            self.assertEqual(r.status_code, status)
        for update in ({"name": {"unexpected": "not-for-error-output"}}, {"adapter_id": []},
                       {"visibility": "public"}, {"allowed_groups": ["a"] * 65},
                       {"settings": []}, {"credentials": {"token": "not-for-error-output"}}):
            r = await self.client.post("/api/services", headers=self.headers[0], json={**self.config, **update})
            self.assertEqual(r.status_code, 400, r.text)
            self.assertEqual(r.json()["error"], "invalid_service")
            self.assertNotIn("not-for-error-output", r.text)
        self.assertEqual((await self.client.get("/api/services", headers=self.headers[0])).json(), {"services": []})

    async def test_create_defaults_and_patch_explicit_clear_do_not_coerce(self):
        r = await self.client.post("/api/services", headers=self.headers[0],
                                   json={"name": "Default", "base_url": "https://app.test"})
        self.assertEqual(r.status_code, 201, r.text)
        row = r.json()["service"]
        self.assertEqual((row["adapter_id"], row["visibility"], row["public_url"]), ("generic-http", "admin", None))
        service = await self.create(visibility="admin")
        url = "/api/services/" + service["id"]
        for update in ({"revision": True}, {"revision": "1"}, {"name": None},
                       {"confirm_credentials_reset": "true"}, {"public_url": 0}):
            r = await self.client.patch(url, headers=self.headers[0], json=update)
            self.assertEqual((r.status_code, r.json()["error"]), (400, "invalid_service"))
        r = await self.client.patch(url, headers=self.headers[0], json={"public_url": None, "settings": None})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["service"]["public_url"])
        self.assertEqual(r.json()["service"]["settings"], {})

    async def test_discovery_access_and_contract_do_not_start_rejected_requests(self):
        url = "/api/services/discover"
        probe = AsyncMock(return_value={"adapter_id": "webmusic", "reachable": True})
        with patch.object(service_routes.service_detector, "probe_service", probe):
            rejected = [
                (self.headers[1], {"url": "https://music.test"}, 403, "admin_required"),
                (self.headers[0], {"url": 123}, 400, "url_required"),
                (self.headers[0], {"url": "https://music.test", "adapter_id": ["webmusic"]}, 400, "unsafe_or_invalid_service_url"),
            ]
            for headers, body, status, error in rejected:
                r = await self.client.post(url, headers=headers, json=body)
                self.assertEqual((r.status_code, r.json()["error"]), (status, error))
            probe.assert_not_awaited()
            body = {"url": "https://music.test", "adapter_id": "webmusic"}
            r = await self.client.post(url, headers=self.headers[0], json=body)
            self.assertEqual(r.json(), {"adapter_id":"webmusic", "reachable": True})
            probe.assert_awaited_once_with(body["url"], body["adapter_id"])

    async def test_limits_for_streamed_discovery_and_service_registration(self):
        async def chunks():
            for _ in range(5):
                yield b" " * 1024
        with patch.object(service_routes.service_detector, "probe_service", new_callable=AsyncMock) as probe:
            r = await self.client.post("/api/services/discover", headers=self.headers[0], content=chunks())
            self.assertNotIn("content-length", r.request.headers)
            self.assertEqual((r.status_code, r.json()["error"]), (413, "request_body_too_large"))
            probe.assert_not_awaited()
        r = await self.client.post("/api/services", headers=self.headers[0], content=b" " * (64 * 1024 + 1))
        self.assertEqual((r.status_code, r.json()["error"]), (413, "request_body_too_large"))

    def test_weather_zero_and_storage_alert(self):
        from app.collectors import weather
        self.assertEqual(weather._cond(0), "晴")
        self.assertEqual(weather._cond(None), "—")
        [alert] = dashboard._build_alerts([{"id": "root", "name": "SSD", "used": 85, "total": 100}], [], None)
        self.assertNotIn("停写入", alert["title"])

    async def test_esde_is_local_even_without_a_web_address(self):
        created = await self.client.post("/api/services", headers=self.headers[0], json={
            "name": "Arcade", "adapter_id": "es-de", "visibility": "members"})
        self.assertEqual(created.status_code, 201, created.text)
        service = created.json()["service"]
        self.assertEqual(service["base_url"], "esde://local")
        self.assertEqual(service["url"], "")
        path = "/api/services/" + service["id"]
        edited = await self.client.patch(path, headers=self.headers[0], json={
            "name": "Games", "revision": service["revision"]})
        self.assertEqual(edited.status_code, 200, edited.text)
        [member] = (await self.client.get("/api/services", headers=self.headers[1])).json()["services"]
        self.assertEqual(member["url"], "")
        self.assertNotIn("esde://", str(member))

    async def test_runtime_snapshot_probe_alerts_and_invalidation(self):
        import json
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, DOCKER_SNAPSHOT_FILE="", DOCKER_SOCK=""))
        inventory = root / "inventory.json"
        inventory.write_text(json.dumps({
            "schema_version": 2, "sampled_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "truncated": False, "containers": [
                {"name": f"ct{i:02d}", "project": None, "service": None, "ports": [], "hint": None,
                 "state": "running" if i < 24 else "stopped"} for i in range(25)]}))
        async def switch(path):
            revision = (await self.client.get("/api/runtime-settings", headers=self.headers[0])).json()["revision"]
            result = await self.client.put("/api/runtime-settings", headers=self.headers[0], json={"expected_revision": revision, "settings": {
                "DOCKER_SNAPSHOT_ENABLE": True, "DOCKER_SNAPSHOT_FILE": str(path)}})
            self.assertEqual(result.status_code, 200, result.text)
        await switch(inventory)
        service = await self.create(adapter_id="docker", name="Local", base_url="docker://local",
                                    public_url=None, visibility="admin", settings={})
        path = "/api/services/" + service["id"]
        probe = await self.client.post(path + "/test", headers=self.headers[0])
        self.assertTrue(probe.json()["result"]["reachable"], probe.text)
        with patch.object(dashboard, "_host_snapshot", new=AsyncMock(return_value={"storage": {}, "updates": None})):
            panel = (await self.client.get("/api/panel", headers=self.headers[0])).json()
            self.assertEqual(len(panel["docker"]), 24)
            self.assertIn("ct24", panel["alerts"][0]["title"])
            await switch(root / "missing.json")
            data = await self.client.get(path + "/data", headers=self.headers[0])
            self.assertNotEqual(data.json()["data"]["state"], "healthy")

    async def test_untagged_discovery_snapshot_to_registry_without_socket(self):
        import json
        writer = runpy.run_path(str(Path(__file__).resolve().parents[2] / "deploy/docker-inventory/collect.py"))
        rows = [{"Names": ["/family-player"], "State": "running", "Id": "a"*64,
                 "Image": "ghcr.io/strange-dragon/webmusic:latest",
                 "Labels": {"com.docker.compose.project": "media", "com.docker.compose.service": "player"},
                 "Ports": [{"Type": "tcp", "PrivatePort": 7654, "PublicPort": 17654, "IP": "0.0.0.0"}]}]
        rows.extend([{**rows[0], "Names": ["/opted-out"], "Labels": {"nas-panel.enable": "false"}},
                     {**rows[0], "Names": ["/lookalike"], "Image": "example.invalid/strange-dragon/webmusic"}])
        stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        make_snapshot, write_snapshot = writer["make_snapshot"], writer["write_snapshot"]
        sample = make_snapshot(rows, stamp)
        self.assertNotIn("ghcr.io", json.dumps(sample))
        base = "/api/services/discover/docker"
        with TemporaryDirectory() as folder, patch.object(docker, "_client", side_effect=AssertionError("socket")), patch.multiple(
                config, DOCKER_WEBUI_HOST="nas.local", DOCKER_WEBUI_SCHEME="http"):
            write_snapshot(Path(folder), sample)
            with patch.object(docker, "_snapshot_file", return_value=str(Path(folder) / "inventory.json")):
                self.assertEqual((await self.client.get(base, headers=self.headers[1])).status_code, 403)
                result = await self.client.get(base, headers=self.headers[0])
                self.assertEqual(result.status_code, 200)
                [candidate] = result.json()["services"]
                self.assertEqual(candidate["source"], "docker-image")
                self.assertEqual(candidate["base_url"], "http://nas.local:17654")
                self.assertEqual(docker._docker_service_candidate(rows[0]), candidate)
                selection = {"container_ids": [candidate["container_id"]]}
                preview = await self.client.post(base + "/plan", headers=self.headers[0], json=selection)
                self.assertFalse(preview.json()["applied"])
                self.assertEqual((await self.client.get("/api/services", headers=self.headers[0])).json()["services"], [])
                unconfirmed = await self.client.post(base + "/register", headers=self.headers[0], json=selection)
                self.assertEqual(unconfirmed.status_code, 400)
                for outcome in ("created", "already_registered"):
                    registered = await self.client.post(base + "/register", headers=self.headers[0],
                                                        json={**selection, "confirm": True})
                    self.assertEqual(registered.json()["plans"][0]["result"], outcome)
                rows[0]["Ports"][0]["PublicPort"] = 27654
                write_snapshot(Path(folder), make_snapshot(rows, stamp))
                stale = await self.client.post(base + "/register", headers=self.headers[0],
                                               json={**selection, "confirm": True})
                self.assertEqual(stale.status_code, 409)

                [changed] = (await self.client.get(base, headers=self.headers[0])).json()["services"]
                repeated = await self.client.post(base + "/register", headers=self.headers[0],
                                                  json={"container_ids": [changed["container_id"]], "confirm": True})
                self.assertEqual(repeated.json()["plans"][0]["result"], "already_registered")
                rows[0]["Labels"].update({"nas-panel.enable": "true", "nas-panel.adapter": "webmusic",
                                         "nas-panel.port": "7654", "nas-panel.base_url": "https://private.test"})
                labeled = make_snapshot(rows, stamp)
                self.assertNotIn("private.test", json.dumps(labeled))
                write_snapshot(Path(folder), labeled)
                [explicit] = (await self.client.get(base, headers=self.headers[0])).json()["services"]
                self.assertEqual(explicit["adapter_id"], "webmusic")
                self.assertEqual(explicit["base_url"], "")

                # Carry the actual registered ID through the dashboard API, but
                # never open a Docker socket or contact a real media server.
                [record] = (await self.client.get("/api/services", headers=self.headers[0])).json()["services"]
                service_id = record["id"]
                path = "/api/services/" + service_id
                unconfigured = await self.client.get(path + "/data", headers=self.headers[0])
                self.assertEqual(unconfigured.json()["data"]["state"], "credentials_required")
                with patch.object(config, "UPSTREAM_ALLOW_HTTP_CREDENTIALS", False):
                    blocked = await self.client.post(path + "/credentials/verify-and-save", headers=self.headers[0],
                        json={"revision": record["revision"], "credentials": {"token": "fixture-only"}})
                    self.assertEqual(blocked.json()["verification"], "http_credentials_blocked")
                    self.assertFalse(blocked.json()["saved"])
                track = {"title": "Synthetic linked track"}
                upstream = AsyncMock(return_value={"state": "healthy", "now_state": "ready", "now": [track]})
                with patch.object(dashboard, "_host_snapshot", new=AsyncMock(return_value={"storage": {}, "updates": None})), patch.object(
                        dashboard.runtime, "collect_service_data", new=upstream):
                    member = await self.client.get("/api/panel?fresh=1", headers=self.headers[1])
                    self.assertEqual(member.status_code, 200, member.text)
                    self.assertEqual(member.json()["services"], [])
                    self.assertIsNone(member.json()["music"])
                    upstream.assert_not_awaited()

                    panel = await self.client.get("/api/panel?fresh=1", headers=self.headers[0])
                    self.assertEqual(panel.status_code, 200, panel.text)
                    [shortcut] = panel.json()["services"]
                    [instance] = panel.json()["music"]["instances"]
                    self.assertEqual((shortcut["id"], shortcut["group"], shortcut["status"]),
                                     (service_id, "music", "up"))
                    self.assertEqual((instance["id"], instance["now_state"], instance["now"]),
                                     (service_id, "ready", track))
                    upstream.assert_awaited_once()
                    args = upstream.await_args.args
                    self.assertEqual((args[0]["id"], args[0]["base_url"], args[1]["id"]),
                                     (service_id, "http://nas.local:17654", self.users[0]["id"]))

                    deleted = await self.client.delete("/api/services/" + service_id, headers=self.headers[0])
                    self.assertEqual(deleted.status_code, 200, deleted.text)
                    refreshed = await self.client.get("/api/panel?fresh=1", headers=self.headers[0])
                    self.assertEqual(refreshed.status_code, 200, refreshed.text)
                    self.assertEqual(refreshed.json()["services"], [])
                    self.assertIsNone(refreshed.json()["music"])
                    upstream.assert_awaited_once()



    async def test_rest_mapping_reaches_authorized_home_widget(self):
        from app.integrations import runtime
        service = await self.create(adapter_id="rest-http", settings={
            "path": "/api/system", "mapping": {"disk": "$.stats.free", "blocked": "$.array"},
        })
        seen = []
        def upstream(req):
            self.assertEqual(str(req.url), self.config["base_url"] + "/api/system")
            seen.append(req.method)
            return httpx.Response(200, json={"stats": {"free": 638}, "array": ["private"], "secret": "omitted"})
        async def connect(*args, **kwargs):
            self.assertFalse(kwargs.get("credentials"))
            return httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        with patch.object(runtime, "upstream_client", side_effect=connect), patch.object(
                dashboard, "_host_snapshot", new=AsyncMock(return_value={"storage": {}, "updates": None})):
            outsider = await self.client.get("/api/panel?fresh=1", headers=self.headers[2])
            self.assertEqual(outsider.json()["rest"]["instances"], [])
            self.assertEqual(seen, [])
            member = await self.client.get("/api/panel?fresh=1", headers=self.headers[1])
            self.assertEqual(member.status_code, 200, member.text)
            [rest] = member.json()["rest"]["instances"]
            [shortcut] = member.json()["services"]
            self.assertEqual(rest["id"], service["id"])
            self.assertEqual(shortcut["id"], service["id"])
            self.assertEqual(shortcut["status"], "up")
            self.assertEqual(rest["metrics"], {"disk": 638})
            self.assertEqual(shortcut["metrics"], rest["metrics"])
            self.assertNotIn("omitted", member.text)
            self.assertNotIn("private", str(rest["metrics"]))
            self.assertEqual(seen, ["GET"])

    async def test_docker_linked_webmusic_authenticated_mcp_reaches_dashboard(self):
        import json
        from app.integrations import owned_services as owned
        self.enterContext(patch.object(config, "SERVICE_ENCRYPTION_KEY", "fixture-encryption-key-" + "x" * 32))

        candidate = {
            "container_id": "abc123", "name": "Linked fixture",
            "adapter_id": "webmusic", "base_url": "https://music.private.test",
            "public_url": None,
        }
        seen = []
        track = {"source": "local", "id": "42", "title": "Authenticated fixture track"}
        def handler(req):
            self.assertEqual(str(req.url), "https://music.private.test/mcp")
            token = req.headers["Authorization"]
            if token == "Bearer rejected-fixture-token":
                seen.append("rejected")
                return httpx.Response(401)
            self.assertEqual(token, "Bearer accepted-fixture-token")
            if req.method == "DELETE":
                self.assertEqual(req.headers["Mcp-Session-Id"], "fixture-session")
                seen.append("delete")
                return httpx.Response(200)
            self.assertEqual(req.method, "POST")
            body = json.loads(req.content)
            method = body["method"]
            seen.append(method)
            def rpc(value, **kwargs):
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": value}, **kwargs)
            if method == "initialize":
                return rpc({"protocolVersion": "2025-03-26",
                            "serverInfo": {"name": "webMusic", "version": "3.0.0-web"}},
                           headers={"Mcp-Session-Id": "fixture-session"})
            self.assertEqual(req.headers["Mcp-Session-Id"], "fixture-session")
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method == "resources/read":
                uri = body["params"]["uri"]
                if uri == "ypm://now-playing":
                    data = {"hasQueue": True, "playing": True, "queueLength": 2, "track": track}
                else:
                    self.assertEqual(uri, "ypm://queue")
                    data = {"total": 2, "tracks": [{**track, "current": True},
                            {"source": "local", "id": "43", "title": "Next fixture track"}]}
                return rpc({"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(data)}]})
            self.assertEqual(method, "tools/call")
            self.assertEqual(body["params"], {"name": "get_lyrics",
                "arguments": {"format": "lines", "source": "local", "id": "42"}})
            return rpc({"content": [{"type": "text", "text": json.dumps({
                "source": "local", "id": "42", "lines": [{"text": "Fixture lyric", "startMs": 1000}]
            })}]})

        async def upstream(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(service_routes, "dockc_discover_web_services", return_value={"available": True, "services": [candidate]}), patch.object(
                owned, "upstream_client", side_effect=upstream), patch.object(
                dashboard, "_host_snapshot", new=AsyncMock(return_value={"storage": {}, "updates": None})):
            base = "/api/services/discover/docker"
            # Authenticate through real Panel session and persist the actual association.
            found = await self.client.get(base, headers=self.headers[0])
            self.assertEqual(found.status_code, 200, found.text)
            self.assertEqual(found.json()["services"][0]["container_id"], candidate["container_id"])
            linked = await self.client.post(base + "/register", headers=self.headers[0],
                json={"container_ids": [candidate["container_id"]], "confirm": True})
            self.assertEqual(linked.status_code, 200, linked.text)
            self.assertEqual(linked.json()["plans"][0]["result"], "created")
            [record] = (await self.client.get("/api/services", headers=self.headers[0])).json()["services"]
            service_id = record["id"]
            url = "/api/services/" + service_id + "/credentials/verify-and-save"
            initial = await self.client.get("/api/panel?fresh=1", headers=self.headers[0])
            [instance] = initial.json()["music"]["instances"]
            self.assertEqual((instance["id"], instance["state"]), (service_id, "credentials_required"))
            self.assertIsNone(instance["now"])
            self.assertEqual(seen, [])
            draft = {"revision": record["revision"], "credentials": {"token": "accepted-fixture-token"}}
            denied = await self.client.post(url, headers=self.headers[1], json=draft)
            self.assertEqual(denied.status_code, 404)
            self.assertEqual(seen, [])
            invalid = await self.client.post(url, headers=self.headers[0], json={**draft,
                "credentials": {"token": "rejected-fixture-token"}})
            self.assertFalse(invalid.json()["saved"], invalid.text)
            self.assertEqual(seen, ["rejected"])
            verified = await self.client.post(url, headers=self.headers[0], json=draft)
            self.assertTrue(verified.json()["saved"], verified.text)
            panel = await self.client.get("/api/panel?fresh=1", headers=self.headers[0])
            self.assertEqual(panel.status_code, 200, panel.text)
            [instance] = panel.json()["music"]["instances"]
            self.assertEqual(instance["id"], service_id)
            self.assertEqual(instance["now"]["title"], track["title"])
            self.assertEqual(instance["queue"][1]["title"], "Next fixture track")
            self.assertEqual(instance["lyrics"][0]["text"], "Fixture lyric")
            self.assertNotIn("fixture-token", panel.text)
            self.assertEqual(seen, ["rejected", "initialize", "notifications/initialized", "delete",
                "initialize", "notifications/initialized", "resources/read", "resources/read", "tools/call", "delete"])
            member = await self.client.get("/api/panel?fresh=1", headers=self.headers[1])
            self.assertIsNone(member.json()["music"])
            self.assertEqual(seen.count("initialize"), 2)

    async def test_docker_association_preview_requires_admin_and_registration_confirmation(self):
        candidate = {
            "container_id": "abc123",
            "name": "webMusic",
            "adapter_id": "webmusic",
            "base_url": "http://nas.local:7654",
            "public_url": None,
        }
        plan_url = "/api/services/discover/docker/plan"
        register_url = "/api/services/discover/docker/register"
        with patch.object(service_routes, "dockc_discover_web_services",
                          return_value={"available": True, "services": [candidate]}) as source:
            denied = await self.client.post(plan_url, headers=self.headers[1],
                                            json={"container_ids": ["abc123"]})
            self.assertEqual((denied.status_code, denied.json()["error"]), (403, "admin_required"))
            preview = await self.client.post(plan_url, headers=self.headers[0],
                                             json={"container_ids": ["abc123"]})
            self.assertEqual(preview.status_code, 200, preview.text)
            payload = preview.json()
            self.assertFalse(payload["applied"])
            self.assertTrue(payload["requires_confirmation"])
            self.assertEqual(payload["plans"][0]["state"], "ready")
            self.assertNotIn("credentials", payload["plans"][0]["draft"])

            missing = await self.client.post(register_url, headers=self.headers[0],
                                             json={"container_ids": ["abc123"]})
            self.assertEqual((missing.status_code, missing.json()["error"]), (400, "confirmation_required"))
            created = await self.client.post(register_url, headers=self.headers[0],
                                             json={"container_ids": ["abc123"], "confirm": True})
            self.assertEqual(created.status_code, 200, created.text)
            created_payload = created.json()
            self.assertTrue(created_payload["applied"])
            self.assertEqual(created_payload["plans"][0]["result"], "created")
            self.assertFalse(created_payload["plans"][0]["service"]["credentials_configured"])
            repeated = await self.client.post(register_url, headers=self.headers[0],
                                              json={"container_ids": ["abc123"], "confirm": True})
            self.assertEqual(repeated.status_code, 200, repeated.text)
            self.assertEqual(repeated.json()["plans"][0]["result"], "already_registered")
            source.assert_called()
        self.assertEqual(len((await self.client.get("/api/services", headers=self.headers[0])).json()["services"]), 1)

    async def test_conflicting_identity_never_creates_on_register(self):
        candidate = {"container_id":"abc123", "name":"qB", "adapter_id":"qbittorrent",
                     "service_id":"d"*32, "base_url":"http://nas.test:8090"}
        start = (await self.client.get("/api/services", headers=self.headers[0])).json()
        with patch.object(service_routes, "dockc_discover_web_services",
                          return_value={"available":True, "services":[candidate]}):
            for action in ("plan","register"):
                result = await self.client.post("/api/services/discover/docker/"+action,
                    headers=self.headers[0], json={"container_ids":["abc123"],"confirm":True})
                self.assertEqual(result.status_code, 200, result.text)
                plan, = result.json()["plans"]
                self.assertEqual((plan["state"],plan["can_register"]),("needs_review",False))
                if action == "register":
                    self.assertEqual(plan["result"], "needs_review")
        self.assertEqual((await self.client.get("/api/services", headers=self.headers[0])).json(), start)

    async def test_docker_association_deduplicates_one_batch_and_skips_missing_addresses(self):
        first = {"container_id": "first", "name": "Music", "adapter_id": "webmusic",
                 "base_url": "http://nas.local:17654"}
        second = {"container_id": "second", "name": "Music 2", "adapter_id": "webmusic",
                  "base_url": ""}
        third = {"container_id": "third", "name": "No address", "adapter_id": "generic-http",
                 "base_url": ""}
        with patch.object(service_routes, "dockc_discover_web_services", return_value={
            "available": True, "services": [third, second, first],
        }):
            result = await self.client.post("/api/services/discover/docker/register", headers=self.headers[0], json={
                "container_ids": ["third", "second", "first"], "confirm": True,
                "overrides": {"second": {"base_url": "http://NAS.local:17654/"}},
            })
            self.assertEqual(result.status_code, 200, result.text)
            rows = {row["container_id"]: row for row in result.json()["plans"]}
            self.assertEqual(rows["first"]["result"], "created")
            self.assertEqual(rows["second"]["result"], "already_registered")
            self.assertEqual(rows["second"]["matched_service_id"], rows["first"]["service_id"])
            self.assertEqual(rows["third"]["result"], "needs_address")
        self.assertEqual(len((await self.client.get("/api/services", headers=self.headers[0])).json()["services"]), 1)

    async def test_docker_inventory_is_admin_only(self):
        url = "/api/services/discover/docker/inventory"
        payload = {"state": "ready", "containers": [], "truncated": False}
        with patch.object(service_routes, "read_docker_inventory", return_value=payload) as source:
            self.assertEqual((await self.client.get(url, headers=self.headers[1])).status_code, 403)
            source.assert_not_called()
            stale = await self.client.get(url, headers={**self.headers[0], "X-NAS-User-ID": self.users[1]["id"]})
            self.assertEqual((stale.status_code, stale.json()), (409, {"error": "inventory_user_mismatch"}))
            unbound = {key: value for key, value in self.headers[0].items() if key != "X-NAS-User-ID"}
            self.assertEqual((await self.client.get(url, headers=unbound)).status_code, 409)
            source.assert_not_called()
            response = await self.client.get(url, headers=self.headers[0])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), payload)
            self.assertEqual(response.headers["cache-control"], "no-store")
            source.assert_called_once_with()

    async def test_exported_docker_snapshot_reaches_admin_inventory_only(self):
        exporter = runpy.run_path(str(Path(__file__).resolve().parents[2] / "deploy/docker-inventory/collect.py"))
        make_snapshot = exporter["make_snapshot"]
        write_snapshot = exporter["write_snapshot"]
        directory = Path(self.enterContext(TemporaryDirectory()))
        path = directory / "inventory.json"
        url = "/api/services/discover/docker/inventory"
        admin, member = self.headers[:2]
        captured = datetime.now(timezone.utc)

        def sample(delta=0, running=True):
            when = (captured + timedelta(seconds=delta)).isoformat(timespec="seconds").replace("+00:00", "Z")
            rows = [{
                "Names": ["/music-1"],
                "State": "running" if running else "exited",
                "Labels": {"com.docker.compose.project": "media",
                           "com.docker.compose.service": "music",
                           "ignored.label": "label-fixture", "nas-panel.url": "https://music.example/"},
                "Ports": [{"IP": "0.0.0.0", "PublicPort": 7654, "PrivatePort": 80, "Type": "tcp"},
                          {"IP": "192.0.2.10", "PublicPort": 8080, "PrivatePort": 80, "Type": "tcp"},
                          {"IP": "::1", "PublicPort": 9090, "PrivatePort": 90, "Type": "tcp"},
                          {"IP": "0.0.0.0", "PublicPort": 8000, "PrivatePort": 80, "Type": "udp"}],
                "Image": "image-fixture", "Env": ["EXAMPLE=env-fixture"],
                "NetworkSettings": {"Networks": {"net-fixture": {"IPAddress": "192.0.2.55"}}},
            }]
            write_snapshot(directory, make_snapshot(rows, when))
            raw = path.read_text()
            for value in ("label-fixture", "nas-panel.url", "image-fixture", "env-fixture", "net-fixture", "192.0.2.", "::1"):
                self.assertNotIn(value, raw)

        with patch.object(docker, "_client") as direct:
            with patch.multiple(config, DOCKER_SNAPSHOT_FILE="", DOCKER_SOCK=""):
                disabled = await self.client.get(url, headers=admin)
                self.assertEqual(disabled.json(), {"state": "disabled", "containers": [], "truncated": False})
                self.assertEqual(docker.read_docker_result()["state"], "disabled")

            with patch.multiple(config, DOCKER_SNAPSHOT_FILE=str(path), DOCKER_SOCK="/unused.sock"):
                unavailable = await self.client.get(url, headers=admin)
                self.assertEqual(unavailable.json(), {"state": "unreachable", "containers": [], "truncated": False})
                sample(-200)
                stale = await self.client.get(url, headers=admin)
                self.assertEqual(stale.json(), {"state": "stale", "containers": [], "truncated": False})
                self.assertEqual(docker.read_docker_result()["state"], "stale")
                self.assertFalse(docker.ping_docker())
                sample()
                forbidden = await self.client.get(url, headers=member)
                self.assertEqual(forbidden.status_code, 403)
                live = await self.client.get(url, headers=admin)
                self.assertEqual(live.status_code, 200)
                self.assertEqual(live.headers["cache-control"], "no-store")
                self.assertEqual(live.json(), {"state": "ready", "truncated": False, "containers": [
                    {"name": "music-1", "project": "media", "service": "music", "ports": [
                        {"host_port": 7654, "container_port": 80, "protocol": "tcp", "binding": "any"},
                        {"host_port": 8080, "container_port": 80, "protocol": "tcp", "binding": "specific"},
                        {"host_port": 9090, "container_port": 90, "protocol": "tcp", "binding": "loopback"},
                    ]}
                ]})
                self.assertEqual(docker.read_docker_result()["counts"]["running_containers"], 1)
                sample(running=False)
                self.assertEqual((await self.client.get(url, headers=admin)).json(),
                                 {"state": "ready", "containers": [], "truncated": False})
                self.assertEqual(docker.read_docker_result()["counts"]["containers_total"], 1)
                write_snapshot(directory, make_snapshot([], captured.strftime("%Y-%m-%dT%H:%M:%SZ")))
                self.assertEqual((await self.client.get(url, headers=admin)).json(),
                                 {"state": "ready", "containers": [], "truncated": False})
                self.assertEqual(docker.read_docker_result()["counts"]["containers_total"], 0)
            direct.assert_not_called()

    async def test_docker_discovery_still_routes_to_the_static_admin_endpoint(self):
        with patch.object(service_routes, "dockc_discover_web_services", return_value={"available": True, "services": []}) as source:
            url = "/api/services/discover/docker"
            self.assertEqual((await self.client.get(url, headers=self.headers[1])).status_code, 403)
            source.assert_not_called()
            self.assertEqual((await self.client.get(url, headers=self.headers[0])).json(),
                             {"available": True, "services": []})
            source.assert_called_once()

    async def test_full_docker_detail_admin_only_bounded_no_unlisted_fields(self):
        service = await self.create(adapter_id="docker",name="Local",base_url="docker://local",public_url=None,visibility="admin",allowed_groups=[],settings={})
        url=f"/api/services/{service['id']}/docker-containers"
        fixture={"state":"healthy","containers":[{"id":str(i),"name":f"container-{i}","state":"running","cpu":None,"mem":20,"port":80,"private":"never-return"} for i in range(40)]}
        with patch.object(docker,"read_docker_result",return_value=fixture) as source:
            self.assertEqual((await self.client.get(url,headers=self.headers[1])).status_code,403)
            bad={**self.headers[0],"X-NAS-User-ID":self.users[1]["id"]}
            self.assertEqual((await self.client.get(url,headers=bad)).status_code,409)
            source.assert_not_called()
            r=await self.client.get(url,headers=self.headers[0]);self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(len(r.json()["containers"]),40);self.assertIn('container-39',r.text);self.assertNotIn('never-return',r.text)
            self.assertEqual(r.json()["containers"][0]["mem"],20)
            source.assert_called_once_with(full=True)
            self.assertIn("no-store",r.headers["cache-control"])

    async def test_full_docker_detail_rechecks_service_after_io(self):
        from app.integrations import store
        service=await self.create(adapter_id='docker',name='Local',base_url='docker://local',public_url=None,visibility='admin',allowed_groups=[],settings={})
        url=f"/api/services/{service['id']}/docker-containers"
        def change(*,full):
            self.assertTrue(full)
            store.update_service(service['id'],{'name':'Changed'},self.users[0]['id'])
            return {'state':'healthy','containers':[{'id':'one','name':'stale-private','state':'running'}]}
        with patch.object(docker,'read_docker_result',side_effect=change):
            r=await self.client.get(url,headers=self.headers[0]);self.assertEqual(r.status_code,404);self.assertNotIn('stale-private',r.text)
