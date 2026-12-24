"""Dashboard and realtime authorization regressions using isolated SQLite."""
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import auth, config, main, snapshot
from app.collectors import docker_snapshot
from app.integrations import store, runtime

HOST = {"system": {}, "monitor": {"cpu": [], "net": []}, "storage": {"pools": []},
        "updates": None, "weather": None, "ziwei": None}


class DashboardACLTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        tmp = self.stack.enter_context(TemporaryDirectory())
        self.stack.enter_context(patch.multiple(
            config, AUTH_DB_PATH=Path(tmp) / "auth.sqlite3",
            SESSION_SECRET="test-secret-for-session-at-least-32-bytes",
            SERVICE_ENCRYPTION_KEY="test-secret-for-service-at-least-32-bytes",
            PANEL_PUBLIC_ORIGIN="https://panel.example.com", SNAPSHOT_INTERVAL=0.01))
        self.stack.enter_context(patch.object(auth, "is_configured", return_value=True))
        self.stack.enter_context(patch("app.snapshot._host_snapshot", return_value=HOST.copy()))
        self.client = self.stack.enter_context(TestClient(main.app))
        self.admin = {"id": "a" * 64, "role": "admin", "groups": ["nas-admins"]}
        self.member = {"id": "b" * 64, "role": "member", "groups": ["family"]}
        self.other = {"id": "c" * 64, "role": "member", "groups": ["other"]}
        self.secret = store.create_service({"name": "Private", "base_url": "http://private.internal:8096",
                                           "adapter_id": "jellyfin"}, self.admin["id"])
        self.shared = store.create_service({"name": "Family downloads", "base_url": "http://private-qbit.internal:8080",
                                           "public_url": "https://downloads.example.com",
                                           "adapter_id": "qbittorrent", "visibility": "groups",
                                           "allowed_groups": ["family"]}, self.admin["id"])

    def login(self, user):
        token = auth.create_session(user, "id-token")
        self.client.cookies.set(auth.SESSION_COOKIE, token)
        return token

    def test_discovery_does_not_return_after_session_revocation(self):
        token = self.login(self.admin)

        def revoke_probe(*args, **kwargs):
            auth.revoke_session(token)
            return {"matched": True, "reachable": True, "health_state": "healthy"}

        with patch("app.service_routes.service_detector.probe_service", side_effect=revoke_probe):
            response = self.client.post(
                "/api/services/discover",
                headers={"origin": config.PANEL_PUBLIC_ORIGIN},
                json={"url": "https://service.example.com", "adapter_id": "generic-http"},
            )
        self.assertEqual(response.status_code, 401)

        token = self.login(self.admin)

        def revoke_docker():
            auth.revoke_session(token)
            return {"available": True, "services": []}

        with patch("app.service_routes.dockc_discover_web_services", side_effect=revoke_docker):
            response = self.client.get("/api/services/discover/docker")
        self.assertEqual(response.status_code, 401)

    def test_docker_card_is_admin_only_and_preserves_partial_sample(self):
        directory = Path(self.stack.enter_context(TemporaryDirectory()))
        path = directory / "inventory.json"
        path.write_text(json.dumps({"schema_version": 1, "sampled_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                                    "truncated": True, "containers": [
                                        {"name": "known-container", "project": None, "service": None,
                                         "state": "running", "ports": []}]}))
        sample = docker_snapshot.summary(str(path))
        self.assertEqual(sample["state"], "partial")
        self.assertNotIn("counts", sample)
        dock = store.create_service({"name": "Private engine", "base_url": "docker://local",
                                     "adapter_id": "docker"}, self.admin["id"])
        async def collect(service, user, **kwargs):
            return sample if service["id"] == dock["id"] else {"state": "unavailable"}

        self.login(self.member)
        with patch.object(runtime, "collect_service_data", side_effect=collect):
            panel = self.client.get("/api/panel")
            self.assertEqual(panel.status_code, 200)
            self.assertEqual(panel.json()["docker"], [])
            self.assertNotIn(dock["id"], panel.text)
            self.assertEqual(self.client.get(f"/api/services/{dock['id']}/data").status_code, 404)

            self.login(self.admin)
            panel = self.client.get("/api/panel")
            self.assertEqual(panel.status_code, 200)
            body = panel.json()
            self.assertEqual([row["id"] for row in body["docker"]], [dock["id"] + ":known-container"])
            self.assertEqual(next(s["data_state"] for s in body["services"] if s["id"] == dock["id"]), "partial")
            sample = {**sample, "state": "stale"}
            stale = self.client.get("/api/panel").json()
            self.assertEqual(stale["docker"], [])
            self.assertEqual(next(s["data_state"] for s in stale["services"] if s["id"] == dock["id"]), "stale")

    def test_esde_failed_index_is_not_an_empty_game_library(self):
        root = Path(self.stack.enter_context(TemporaryDirectory()))
        gamelist = root / "gamelists" / "snes" / "gamelist.xml"
        gamelist.parent.mkdir(parents=True)
        gamelist.write_text("<gameList><")
        sid = store.create_service({"name": "Games", "adapter_id": "es-de",
                                    "base_url": "https://games.example.com",
                                    "public_url": "https://games.example.com",
                                    "visibility": "groups", "allowed_groups": ["family"]},
                                   self.admin["id"])["id"]
        self.login(self.member)
        with patch.object(config, "ESDE_ROOT", str(root)), patch.object(runtime, "_qbittorrent",
                                                                       new_callable=AsyncMock,
                                                                       return_value={"state": "empty"}):
            response = self.client.get("/api/panel")
        self.assertEqual(response.status_code, 200)
        instance = response.json()["games"]["instances"][0]
        self.assertEqual(instance["id"], sid)
        self.assertEqual(instance["state"], "unavailable")
        self.assertEqual(instance["library"], [])
        self.assertNotIn(str(root), response.text)

    def test_service_favorites_are_isolated_and_acl_checked(self):
        self.login(self.member)
        sid = self.shared["id"]
        url = f"/api/services/{sid}/favorite"
        headers = {"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": self.member["id"]}
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": True}).status_code, 200)
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": True}).status_code, 200)
        self.assertTrue(self.client.get("/api/services").json()["services"][0]["favorite"])
        self.assertTrue(self.client.get(f"/api/services/{sid}").json()["service"]["favorite"])
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": "true"}).status_code, 400)
        self.assertEqual(self.client.put(f"/api/services/{self.secret['id']}/favorite", headers=headers, json={"favorite": True}).status_code, 404)
        self.login(self.admin)
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": False}).status_code, 409)
        self.assertFalse(next(x for x in self.client.get("/api/services").json()["services"] if x["id"] == sid)["favorite"])
        self.login(self.other)
        self.assertEqual(self.client.put(url, headers={**headers, "X-NAS-User-ID": self.other["id"]}, json={"favorite": True}).status_code, 404)
        self.login(self.member)
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": False}).status_code, 200)
        self.assertFalse(self.client.get("/api/services").json()["services"][0]["favorite"])
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": True}).status_code, 200)
        store.update_service(sid, {"visibility": "admin"}, self.admin["id"])
        self.assertEqual(self.client.get("/api/services").json()["services"], [])
        self.assertEqual(self.client.put(url, headers=headers, json={"favorite": True}).status_code, 404)
        self.assertTrue(store.delete_service(sid, self.admin["id"]))
        with store._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM service_favorites").fetchone()[0], 0)

    def test_dashboard_never_uses_global_credentials_and_filters_registry(self):
        self.login(self.member)
        with patch.object(runtime, "collect_service_data", new_callable=AsyncMock) as collect:
            collect.return_value = {"state": "healthy", "recent": [
                {"name": "owned download", "progress": 50, "speed": 1, "size": "1 GB", "active": True}]}
            response = self.client.get("/api/panel")
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual([x["id"] for x in data["services"]], [self.shared["id"]])
            self.assertNotIn("private-qbit.internal", response.text)
            self.assertNotIn(self.secret["id"], response.text)
            self.assertEqual(data["transfers"]["clients"][0]["items"][0]["name"], "owned download")
            self.assertIsNone(data["media"])
            self.assertIsNone(data["music"])
            self.assertEqual(collect.await_args.args[1]["id"], self.member["id"])
            self.assertEqual(self.client.get(f"/api/services/{self.secret['id']}/data").status_code, 404)
            self.assertEqual(self.client.get("/api/media/jellyfin/legacy").status_code, 404)
            self.assertEqual(self.client.get("/api/media/music/legacy").status_code, 404)
            self.login(self.other)
            response = self.client.get("/api/panel")
            self.assertEqual(response.json()["services"], [])
            self.assertEqual(response.json()["transfers"]["clients"], [])
            self.assertEqual(collect.await_count, 1)

    def test_legacy_global_business_settings_never_supply_missing_instance_credentials(self):
        music = store.create_service({
            "name": "Family music", "adapter_id": "opensubsonic", "base_url": "https://account-music.test",
            "public_url": "https://music.example.com", "visibility": "groups", "allowed_groups": ["family"],
        }, self.admin["id"])
        self.login(self.member)
        with patch.multiple(config, create=True, QBIT_URL="https://legacy-qbit.test",
                            QBIT_USER="old-user", QBIT_PASSWORD="old-password", MUSIC_API="https://legacy-music.test",
                            MUSIC_USER="old-music-user", MUSIC_KEY="old-token", JELLYFIN_URL="https://legacy-films.test",
                            JELLYFIN_KEY="old-films-token"):
            with patch.object(runtime, "upstream_client", new_callable=AsyncMock) as upstream:
                panel = self.client.get("/api/panel")
                self.assertEqual(panel.status_code, 200)
                payload = panel.json()
                self.assertEqual({s["id"]: s["data_state"] for s in payload["services"]},
                                 {music["id"]: "credentials_required", self.shared["id"]: "credentials_required"})
                self.assertEqual(payload["transfers"]["clients"], [])
                self.assertEqual(payload["music"]["instances"][0]["albums"], [])
                self.assertIsNone(payload["media"])
                self.assertNotIn("legacy-", panel.text)
                self.assertNotIn("old-", panel.text)
                self.login(self.other)
                outside = self.client.get("/api/panel")
                self.assertEqual(outside.status_code, 200)
                self.assertEqual(outside.json()["services"], [])
                self.assertIsNone(outside.json()["music"])
                upstream.assert_not_called()

    def test_transfer_summaries_and_failed_sources_use_same_account_acl(self):
        aria = store.create_service({
            "adapter_id": "aria2", "name": "Family Aria2", "base_url": "http://aria.internal:6800",
            "public_url": "https://aria.example.com", "visibility": "groups",
            "allowed_groups": ["family"],
        }, self.admin["id"])
        failed = True

        async def collect(service, user, **kwargs):
            self.assertEqual(user["id"], self.member["id"])
            if service["id"] == aria["id"]:
                if failed:
                    return {"state": "unreachable", "counts": {"downloading": 900},
                            "recent": [{"name": "stale synthetic item", "active": True}]}
                return {"state": "healthy", "scope": "shared_instance", "counts": {"downloading": 9},
                        "server": {"download_speed": 1024}, "recent": []}
            self.assertEqual(service["id"], self.shared["id"])
            return {"state": "healthy", "server": {"download_speed": 999},
                    "visible_transfer": {"active_count": 13, "download_speed": 256}, "recent": []}

        self.login(self.member)
        with patch.object(runtime, "collect_service_data", side_effect=collect) as mocked:
            response = self.client.get("/api/panel")
            self.assertEqual(response.status_code, 200)
            first = response.json()
            self.assertNotIn("stale synthetic item", response.text)
            self.assertEqual({row["id"]: row["data_state"] for row in first["services"]},
                             {aria["id"]: "unreachable", self.shared["id"]: "healthy"})
            self.assertEqual([(c["id"], c["active_count"], c["download_speed"]) for c in first["transfers"]["clients"]],
                             [(self.shared["id"], 13, 256)])
            failed = False
            second = self.client.get("/api/panel").json()
            self.assertEqual({c["id"]: (c["active_count"], c["download_speed"]) for c in second["transfers"]["clients"]},
                             {aria["id"]: (9, 1024), self.shared["id"]: (13, 256)})
            self.login(self.other)
            other = self.client.get("/api/panel").json()
            self.assertEqual(other["services"], [])
            self.assertEqual(other["transfers"]["clients"], [])
            self.assertEqual(mocked.await_count, 4)

    def test_actual_aria_crossing_latest_stat_or_explicit_partial_in_dashboard(self):
        import httpx
        from app.integrations import owned_services
        service=store.create_service({"adapter_id":"aria2","name":"Family Aria2","base_url":"https://aria.test",
            "public_url":"https://aria-ui.test","visibility":"groups","allowed_groups":["family"]},self.admin["id"])
        sid=service["id"]
        store.save_credentials(sid,self.admin["id"],{"token":"synthetic"},self.admin["id"])
        gid="7"*16
        calls=[]; mode="completed"
        def upstream(req):
            q=json.loads(req.content);method=q["id"];calls.append(method)
            def row(status):
                return {"gid":gid,"status":status,"downloadSpeed": "5242880" if status=="active" else "0",
                        "totalLength":"100","completedLength":"94" if status=="active" else "100",
                        "files":[{"path":"/secret/movie.mp4"}]}
            if method=="getGlobalStat":
                latest=calls.count(method)%2==0
                if latest and mode=="failed":return httpx.Response(503)
                active=(not latest) or mode=="inconsistent"
                result={"downloadSpeed":"5242880" if active else "0","uploadSpeed":"0",
                        "numActive":"1" if active else "0","numWaiting":"0","numStopped":"1" if latest else "0"}
            else:
                result={"getVersion":{"version":"1.37.0","enabledFeatures":[]},"tellActive":[row("active")],
                        "tellWaiting":[],"tellStopped":[row("complete")]}[method]
            return httpx.Response(200,json={"jsonrpc":"2.0","id":method,"result":result})
        async def factory(*a,**k):return httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.login(self.member)
        with patch.object(owned_services,"upstream_client",side_effect=factory):
            for mode in ("completed","inconsistent","failed"):
                # A new authorized collection generation avoids the ordinary short snapshot cache.
                store.update_service(sid,{"name":"Family "+mode},self.admin["id"])
                runtime._CACHE.clear()
                r=self.client.get("/api/panel");self.assertEqual(r.status_code,200)
                data=r.json()
                aria=next(c for c in data["transfers"]["clients"] if c["id"]==sid)
                self.assertEqual([(t["status"],t["progress"]) for t in aria["items"]],[("complete",100)])
                self.assertNotIn("/secret",r.text)
                if mode=="completed":
                    self.assertEqual((aria["active_count"],aria["download_speed"]),(0,0))
                    self.assertNotIn("statistics_state",aria)
                else:
                    self.assertIsNone(aria["active_count"]);self.assertIsNone(aria["download_speed"])
                    self.assertEqual(aria["statistics_state"],"partial")
                self.assertTrue(any("下载完成" in e["title"] for e in data["activity"]))
                self.assertLess(calls.index("tellStopped"),len(calls)-1)
                self.assertEqual(calls[-1],"getGlobalStat")
                calls.clear()
            self.login(self.other)
            self.assertFalse(self.client.get("/api/panel").json()["transfers"]["clients"])

    def test_business_instances_use_acl_and_never_fallback_to_another_account(self):
        media = store.create_service({"name": "Family films", "base_url": "https://jellyfin.internal",
                                     "public_url": "https://films.example.com", "adapter_id": "jellyfin",
                                     "visibility": "members"}, self.admin["id"])
        second = store.create_service({"name": "Second films", "base_url": "https://jellyfin2.internal",
                                      "public_url": "https://films2.example.com", "adapter_id": "jellyfin",
                                      "visibility": "groups", "allowed_groups": ["family"]}, self.admin["id"])
        async def collect(service, user, **kwargs):
            if service["adapter_id"] == "jellyfin":
                return {"state": "healthy", "account_state": "ready", "recent": [
                    {"id": service["id"] + ":same", "title": user["id"]}]}
            return {"state": "credentials_required"}
        with patch.object(runtime, "collect_service_data", side_effect=collect):
            self.login(self.member)
            payload = self.client.get("/api/panel").json()
            instances = payload["media"]["instances"]
            self.assertEqual({item["id"] for item in instances}, {media["id"], second["id"]})
            self.assertEqual(len({item["recent"][0]["id"] for item in instances}), 2)
            self.assertNotIn(self.secret["id"], str(payload))
            self.assertNotIn("jellyfin.internal", str(payload))
            store.update_service(second["id"], {"visibility": "admin"}, self.admin["id"])
            self.login(self.other)
            payload = self.client.get("/api/panel").json()
            self.assertEqual(len(payload["media"]["instances"]), 1)
            self.assertEqual(payload["media"]["instances"][0]["recent"][0]["title"], self.other["id"])
            self.assertNotIn(self.member["id"], str(payload))

    def test_metax_identity_is_admin_only_without_credentials_or_public_url(self):
        draft = {"name":"metaX","base_url":"http://metax.internal:18080","adapter_id":"metax"}
        service = store.create_service(draft,self.admin["id"])
        self.assertEqual(service["url"],"")
        for invalid in ({"visibility":"members"}, {"public_url":"https://meta.example.com"}):
            with self.assertRaises(ValueError):
                store.create_service({**draft,**invalid},self.admin["id"])
            with self.assertRaises(ValueError):
                store.update_service(service["id"],invalid,self.admin["id"])
        with self.assertRaises(ValueError):
            store.save_credentials(service["id"],self.admin["id"],{"token":"test"},self.admin["id"])
        self.assertFalse(store.can_access({**service,"visibility":"members"},self.member))
        self.login(self.member)
        self.assertEqual(self.client.get(f"/api/services/{service['id']}/data").status_code,404)
        self.assertNotIn(service["id"],self.client.get("/api/panel").text)
        self.login(self.admin)
        with patch.object(runtime.detector,"probe_service",new=AsyncMock(return_value={"health_state":"healthy","matched":True,"reachable":True,"status_code":200,"version":"v0.1.0"})) as probe, patch.object(runtime.store,"load_credentials",side_effect=AssertionError("must not load credentials")):
            result = self.client.get(f"/api/services/{service['id']}/data")
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()["data"],{"adapter":"metax","state":"healthy","scope":"identity_only","status_code":200,"server":{"version":"v0.1.0"}})
            result = self.client.get("/api/panel").json()
            row = next(item for item in result["services"] if item["id"] == service["id"])
            self.assertEqual(row["scope"],"identity_only")
            self.assertEqual(row["url"],"")
            self.assertEqual(row["status"],"up")
            probe.assert_awaited_once_with(draft["base_url"],"metax",verify_selected=True)

    def test_dockcg_management_entry_is_admin_only_and_never_collects_credentials(self):
        self.stack.enter_context(patch.object(config, "DOCKER_SOCK", ""))
        transport = self.stack.enter_context(patch(
            "app.collectors.docker.httpx.HTTPTransport", side_effect=AssertionError("Docker is disabled")
        ))
        engine = store.create_service({"name": "Docker", "base_url": "docker://local",
                                       "adapter_id": "docker"}, self.admin["id"])
        with self.assertRaises(ValueError):
            store.create_service({"name": "Public Docker", "base_url": "docker://local",
                                  "public_url": "https://docker.example.com",
                                  "visibility": "members", "adapter_id": "docker"}, self.admin["id"])
        with self.assertRaises(ValueError):
            store.update_service(engine["id"], {"visibility": "groups",
                                                "allowed_groups": ["family"],
                                                "public_url": "https://docker.example.com"},
                                 self.admin["id"])
        service = store.create_service({"name":"Dockcg","base_url":"https://dockcg.internal","adapter_id":"dockcg"},self.admin["id"])
        with self.assertRaises(ValueError):
            store.create_service({"name":"Public","base_url":"https://dockcg.internal","public_url":"https://dockcg.example.com","visibility":"members","adapter_id":"dockcg"},self.admin["id"])
        with self.assertRaises(ValueError):
            store.update_service(service["id"],{"visibility":"members","public_url":"https://dockcg.example.com"},self.admin["id"])
        with self.assertRaises(ValueError):
            store.save_credentials(service["id"],self.admin["id"],{"token":"test-token"},self.admin["id"])
        # Even a corrupted or older row cannot expose infrastructure to members.
        self.assertTrue(store.can_access(engine, self.admin))
        self.assertFalse(store.can_access({**engine,"visibility":"members"}, self.member))
        self.assertFalse(store.can_access({**service,"visibility":"members"},self.member))
        self.login(self.member)
        self.assertEqual(self.client.get(f"/api/services/{service['id']}/data").status_code,404)
        self.assertEqual(self.client.get(f"/api/services/{engine['id']}/data").status_code,404)
        panel = self.client.get("/api/panel")
        self.assertNotIn(service["id"], panel.text)
        self.assertNotIn(engine["id"], panel.text)
        self.login(self.admin)
        with patch.object(runtime.detector,"probe_service",new=AsyncMock(return_value={"health_state":"healthy","reachable":True,"status_code":200})), patch.object(runtime.store,"load_credentials",side_effect=AssertionError("Dockcg must not load credentials")):
            result = self.client.get(f"/api/services/{service['id']}/data")
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()["data"]["scope"],"web_only")
            result = self.client.get("/api/panel").json()
            row = next(item for item in result["services"] if item["id"] == service["id"])
            self.assertEqual(row["scope"],"web_only")
            self.assertEqual(row["status"],"up")
            self.assertEqual(result["docker"],[])
            self.assertEqual(row["url"], "https://dockcg.internal")
            engine_row = next(item for item in result["services"] if item["id"] == engine["id"])
            self.assertEqual(engine_row["data_state"], "disabled")
            data = self.client.get(f"/api/services/{engine['id']}/data").json()["data"]
            self.assertEqual(data["state"], "disabled")
            self.assertNotIn("counts", data)
            self.assertFalse(self.client.get("/api/services/discover/docker").json()["available"])
            response = self.client.post(f"/api/services/{engine['id']}/test",
                                        headers={"origin": config.PANEL_PUBLIC_ORIGIN})
            self.assertEqual(response.status_code, 200, response.text)
            health = response.json()
            self.assertEqual(health["result"]["health_state"], "unknown")
            transport.assert_not_called()

    def test_owned_services_use_instance_acl_and_per_user_music_credentials(self):
        aria = store.create_service({"name":"Downloads","base_url":"https://aria.internal",
            "adapter_id":"aria2"}, self.admin["id"])
        music = store.create_service({"name":"Music","base_url":"https://music.internal",
            "public_url":"https://music.example.com","adapter_id":"webmusic","visibility":"members"}, self.admin["id"])
        with self.assertRaises(ValueError):
            store.update_service(music["id"], {"credential_mode":"shared","confirm_credentials_reset":True}, self.admin["id"])
        store.save_credentials(music["id"], self.member["id"], {"token":"member-music"}, self.member["id"])
        store.save_credentials(music["id"], self.other["id"], {"token":"other-music"}, self.other["id"])
        async def music_data(service, credentials, **kwargs):
            return {"adapter":"webmusic","state":"healthy","account_state":"ready","now_state":"ready",
                    "now":[{"title": "Member song" if credentials["token"] == "member-music" else "Other song"}]}
        with patch.object(runtime,"webmusic_data",side_effect=music_data) as collector:
            self.login(self.member)
            result = self.client.get("/api/panel").json()
            self.assertEqual(result["music"]["instances"][0]["now"]["title"],"Member song")
            self.assertEqual(result["music"]["instances"][0]["albums_state"], "manifest_only")
            self.assertEqual(result["music"]["instances"][0]["albums"], [])
            self.assertNotIn(aria["id"], str(result))
            self.assertNotIn("member-music", str(result))
            self.assertEqual(self.client.get(f"/api/services/{aria['id']}/data").status_code,404)
            self.login(self.other)
            result = self.client.get("/api/panel").json()
            self.assertEqual(result["music"]["instances"][0]["now"]["title"],"Other song")
            self.assertNotIn("Member song",str(result))
            self.assertEqual(collector.await_count,2)

    def test_business_failure_does_not_remove_authorized_instance_or_healthy_sibling(self):
        first = store.create_service({"name":"Film A", "base_url":"https://a.internal",
            "public_url":"https://a.example.com", "adapter_id":"jellyfin", "visibility":"members"}, self.admin["id"])
        second = store.create_service({"name":"Film B", "base_url":"https://b.internal",
            "public_url":"https://b.example.com", "adapter_id":"jellyfin", "visibility":"members"}, self.admin["id"])
        self.login(self.member)
        async def collect(service, user, **kwargs):
            if service["id"] == first["id"]:
                raise RuntimeError("private upstream error")
            return {"state":"healthy", "account_state":"ready", "recent":[]}
        with patch.object(runtime, "collect_service_data", side_effect=collect):
            payload = self.client.get("/api/panel").json()
        states = {row["id"]:row["state"] for row in payload["media"]["instances"]}
        self.assertEqual(states, {first["id"]:"unavailable", second["id"]:"ready"})
        self.assertNotIn("private upstream error", str(payload))

    def test_jellyfin_section_states_only_return_for_authorized_instance(self):
        service = store.create_service({"name": "Family films", "adapter_id": "jellyfin",
            "base_url": "https://library.internal.test", "public_url": "https://films.example.test",
            "visibility": "groups", "allowed_groups": ["family"]}, self.admin["id"])

        async def collect(candidate, user, refresh=False):
            if candidate["id"] != service["id"]:
                return {"state": "unavailable"}
            self.assertEqual(user["id"], self.member["id"])
            return {"state": "healthy", "account_state": "partial", "recent_state": "ready",
                    "recent": [], "continue_state": "unreachable"}

        with patch.object(runtime, "collect_service_data", side_effect=collect):
            self.login(self.member)
            member = self.client.get("/api/panel").json()["media"]["instances"][0]
            self.assertEqual(member["id"], service["id"])
            self.assertEqual(member["state"], "partial")
            self.assertEqual((member["recent_state"], member["recent"]), ("ready", []))
            self.assertEqual(member["continue_state"], "unreachable")
            self.assertNotIn("library.internal", str(member))
            self.login(self.other)
            self.assertIsNone(self.client.get("/api/panel").json()["media"])

    def test_jellyfin_artwork_requires_acl_and_rechecks_revision(self):
        self.login(self.member)
        self.assertEqual(self.client.get(f"/api/services/{self.secret['id']}/media/" + "a"*32).status_code, 404)
        self.login(self.admin)
        path = f"/api/services/{self.secret['id']}/media/" + "a"*32
        with patch.object(runtime, "jellyfin_artwork", new_callable=AsyncMock, return_value=(b"image", "image/png")):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
        async def changed(service, user, item_id):
            store.update_service(service["id"], {"name": "Renamed"}, user["id"])
            return b"private", "image/png"
        with patch.object(runtime, "jellyfin_artwork", side_effect=changed):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_acl_change_during_collection_discarded(self):
        self.login(self.member)
        async def revoke(service, user, **kwargs):
            store.update_service(service["id"], {"visibility": "admin"}, self.admin["id"])
            return {"state": "healthy", "recent": [{"name": "private", "active": True}]}
        with patch.object(runtime, "collect_service_data", side_effect=revoke):
            data = self.client.get("/api/panel").json()
            self.assertEqual(data["services"], [])
            self.assertEqual(data["transfers"]["clients"], [])

    def test_acl_change_while_collecting_later_service_discards_earlier_result(self):
        self.login(self.member)
        later = store.create_service({"name": "Z downloads", "base_url": "http://later.internal:8080",
                                      "public_url": "https://later.example.com", "adapter_id": "qbittorrent",
                                      "visibility": "members"}, self.admin["id"])
        async def collect(service, user, **kwargs):
            if service["id"] == later["id"]:
                store.update_service(self.shared["id"], {"visibility": "admin"}, self.admin["id"])
            return {"state": "healthy", "recent": [{"name": service["name"], "active": True}]}
        with patch.object(runtime, "collect_service_data", side_effect=collect):
            response = self.client.get("/api/panel")
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual([row["id"] for row in data["services"]], [later["id"]])
            self.assertEqual([row["id"] for row in data["transfers"]["clients"]], [later["id"]])

    def test_runtime_stale_cache_and_inflight_data_are_rejected(self):
        import asyncio
        self.login(self.member)
        sid = self.shared["id"]
        service = store.get_service(sid,self.member["id"])
        async def run():
            runtime.clear_service_cache(sid)
            with patch.object(runtime, "_qbittorrent", new_callable=AsyncMock) as collect:
                collect.return_value = {"state": "healthy", "recent": [{"name": "old"}]}
                await runtime.collect_service_data(service, self.member)
                store.save_credentials(sid, self.member["id"], {"username": "fixture-user", "password": "new"}, self.member["id"])
                with self.assertRaises(store.ServiceChanged):
                    await runtime.collect_service_data(service, self.member)
                fresh = store.get_service(sid,self.member["id"])
                async def change(*args, **kwargs):
                    self.assertTrue(kwargs.get("activity_sample"))
                    store.save_credentials(sid, self.member["id"], {}, self.member["id"])
                    return {"state": "healthy", "recent": [{"name": "stale"}]}
                collect.side_effect = change
                with self.assertRaises(store.ServiceChanged):
                    await runtime.collect_service_data(fresh, self.member, refresh=True)
                collect.side_effect = None
                collect.return_value = {"state": "credentials_required"}
                data = await runtime.collect_service_data(store.get_service(sid,self.member["id"]), self.member)
                self.assertEqual(data["state"], "credentials_required")
            runtime.clear_service_cache(sid)
        asyncio.run(run())

    def test_credentials_reject_stale_form_and_require_reset_confirmation(self):
        self.login(self.admin)
        sid = self.shared["id"]
        before = store.get_service(sid)
        headers = {"origin": config.PANEL_PUBLIC_ORIGIN}
        response = self.client.patch(f"/api/services/{sid}", headers=headers,
                                     json={"base_url": "http://changed.internal:8080"})
        self.assertEqual(response.status_code, 409)
        response = self.client.patch(f"/api/services/{sid}", headers=headers,
                     json={"base_url": "http://changed.internal:8080", "confirm_credentials_reset": True})
        self.assertEqual(response.status_code, 200)
        self.login(self.member)
        response = self.client.put(f"/api/services/{sid}/credentials", headers=headers,
                    json={"credentials": {"username": "fixture-user", "password": "old"}, "revision": before["revision"]})
        self.assertEqual(response.status_code, 409)
        response = self.client.put(f"/api/services/{sid}/credentials", headers=headers,
                    json={"credentials": {"username": "fixture-user", "password": "new"}, "revision": store.get_service(sid,self.member["id"])["revision"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(store.load_credentials(sid, self.member["id"]), {"username": "fixture-user", "password": "new"})

    def test_verify_and_save_preserves_old_credentials_on_failed_validation(self):
        self.login(self.member)
        sid = self.shared["id"]
        store.save_credentials(sid, self.member["id"], {"username": "old", "password": "old-secret"}, self.member["id"])
        rev = store.get_service(sid,self.member["id"])["revision"]
        url = f"/api/services/{sid}/credentials/verify-and-save"
        headers = {"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": self.member["id"]}
        payload = {"revision": rev, "credentials": {"username": "new", "password": "new-secret"}}
        with patch.object(runtime, "verify_draft_credentials", new_callable=AsyncMock, return_value="invalid_credentials") as verify:
            response = self.client.post(url, headers=headers, json=payload)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["saved"])
            self.assertNotIn("new-secret", response.text)
            self.assertEqual(store.load_credentials(sid, self.member["id"])["password"], "old-secret")
            self.assertEqual(store.get_service(sid,self.member["id"])["revision"], rev)
            self.assertEqual(verify.await_args.args[2], payload["credentials"])
            async def verified(service,user,credentials,*,evidence=None):
                self.assertIsNotNone(evidence)
                evidence["observed_version"]="v5.2.0"
                return "verified"
            verify.side_effect=verified
            response = self.client.post(url, headers=headers, json=payload)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["saved"])
            self.assertEqual(response.json()["observed_version"],"v5.2.0")
            self.assertEqual(response.json()["service"]["revision"], rev + 1)
            self.assertNotIn("new-secret", response.text)
            self.assertEqual(store.load_credentials(sid, self.member["id"])["password"], "new-secret")
            self.assertEqual(store.load_credentials(sid, self.other["id"]), {})
            self.assertEqual(self.client.post(url, headers=headers, json=payload).status_code, 409)

    def test_verify_and_save_rejects_wrong_account_acl_and_invalid_combination(self):
        self.login(self.member)
        sid = self.shared["id"]
        url = f"/api/services/{sid}/credentials/verify-and-save"
        rev = store.get_service(sid,self.member["id"])["revision"]
        headers = {"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": self.member["id"]}
        payload = {"revision": rev, "credentials": {"username": "new", "password": "secret"}}
        with patch.object(runtime, "verify_draft_credentials", new_callable=AsyncMock) as verify:
            self.assertEqual(self.client.post(url, headers={**headers, "X-NAS-User-ID": self.other["id"]}, json=payload).status_code, 409)
            self.assertEqual(self.client.post(url, headers=headers, json={**payload,"credentials":{"password":"incomplete"}}).status_code, 400)
            self.login(self.other)
            self.assertEqual(self.client.post(url, headers={**headers,"X-NAS-User-ID":self.other["id"]}, json=payload).status_code, 404)
            store.update_service(sid, {"credential_mode": "shared", "confirm_credentials_reset":True}, self.admin["id"])
            self.login(self.member)
            self.assertEqual(self.client.post(url, headers=headers, json={**payload, "revision":store.get_service(sid,self.member["id"])["revision"]}).status_code, 403)
            verify.assert_not_awaited()

    def test_verification_discards_draft_on_service_revision_or_session_change(self):
        token = self.login(self.member)
        sid = self.shared["id"]
        url = f"/api/services/{sid}/credentials/verify-and-save"
        headers = {"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": self.member["id"]}
        def payload():
            return {"revision":store.get_service(sid,self.member["id"])["revision"], "credentials":{"username":"draft","password":"secret"}}
        async def change(service,user,credentials,*,evidence=None):
            evidence["observed_version"]="v5.2.0"
            store.update_service(sid, {"name":"Updated"}, self.admin["id"])
            return "verified"
        with patch.object(runtime,"verify_draft_credentials",side_effect=change):
            result=self.client.post(url, headers=headers, json=payload())
            self.assertEqual(result.status_code,409)
            self.assertNotIn("observed_version",result.json())
        async def revoke(service,user,credentials,*,evidence=None):
            evidence["observed_version"]="v5.2.0"
            auth.revoke_session(token)
            return "verified"
        with patch.object(runtime,"verify_draft_credentials",side_effect=revoke):
            result=self.client.post(url, headers=headers, json=payload())
            self.assertEqual(result.status_code,401)
            self.assertNotIn("observed_version",result.json())
        self.assertEqual(store.load_credentials(sid,self.member["id"]),{})

    def test_setup_test_and_preview_reject_stale_revision_before_work(self):
        self.login(self.admin)
        sid = self.shared["id"]
        rev = store.get_service(sid,self.member["id"])["revision"]
        headers = {"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": self.admin["id"],
                   "X-NAS-Service-Revision": str(rev - 1)}
        with patch("app.service_runtime_routes.service_detector.probe_service", new_callable=AsyncMock) as probe, patch("app.service_actions.service_provisioning.build_preview") as preview:
            self.assertEqual(self.client.post(f"/api/services/{sid}/test", headers=headers).status_code,409)
            self.assertEqual(self.client.post(f"/api/services/{sid}/provision/preview", headers=headers, json={"auth_mode":"forward_auth"}).status_code,409)
            probe.assert_not_awaited()
            preview.assert_not_called()

    def test_layout_write_cannot_cross_accounts_after_cookie_switch(self):
        self.login(self.other)
        payload = {"groups": [], "services": []}
        headers = {"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": self.member["id"]}
        self.assertEqual(self.client.get("/api/layout", headers=headers).status_code, 409)
        self.assertEqual(self.client.put("/api/layout", json=payload, headers=headers).status_code, 409)
        headers["X-NAS-User-ID"] = self.other["id"]
        document = self.client.get("/api/layout", headers=headers)
        self.assertEqual(document.status_code, 200)
        headers["If-Match"] = document.headers["ETag"]
        response = self.client.put("/api/layout", json=payload, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/layout", headers=headers).json(), payload)

    def test_static_paths_confined_to_dist_and_unknown_api_is_json_404(self):
        self.login(self.member)
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "dist"
            root.mkdir()
            (root / "index.html").write_text("panel shell")
            (root / "assets").mkdir()
            (root / "assets" / "main.js").write_text("bundle")
            outside = Path(tmp) / "secret.js"
            outside.write_text("outside-secret")
            (root / "assets" / "leak.js").symlink_to(outside)
            (root / "assets" / ".env").write_text("secret")
            with patch.object(config, "WEB_DIST", root):
                self.assertEqual(self.client.get("/").text, "panel shell")
                self.assertEqual(self.client.get("/assets/main.js").text, "bundle")
                for path in ("/assets/leak.js", "/assets/.env", "/assets/%2e%2e/%2e%2e/secret.js", "/secret.js"):
                    self.assertEqual(self.client.get(path).status_code, 404)
                response = self.client.get("/api/unknown-endpoint")
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json(), {"error": "not_found"})

    def test_esde_health_does_not_call_http_and_empty_library_is_healthy(self):
        self.login(self.admin)
        sid = store.create_service({"name":"Games", "adapter_id":"es-de", "base_url":"https://games.example.com"}, self.admin["id"])["id"]
        with TemporaryDirectory() as tmp, patch.object(config, "ESDE_ROOT", tmp):
            with patch("app.service_runtime_routes.service_detector.probe_service", new_callable=AsyncMock) as probe:
                response = self.client.post(f"/api/services/{sid}/test", headers={"origin": config.PANEL_PUBLIC_ORIGIN})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()["ok"])
                self.assertEqual(response.json()["result"]["library_state"], "empty")
                probe.assert_not_awaited()

    def test_anonymous_dashboard_and_media_denied(self):
        self.assertEqual(self.client.get("/api/panel").status_code, 401)
        self.assertEqual(self.client.get("/api/media/jellyfin/legacy").status_code, 401)

    def test_websocket_revocation_stops_subsequent_snapshots(self):
        token = self.login(self.member)
        with patch("app.main.snapshot", new_callable=AsyncMock) as snap:
            snap.return_value = {"system": {"restricted": True}}
            with self.client.websocket_connect("/api/ws", headers={
                "origin": config.PANEL_PUBLIC_ORIGIN,
                "cookie": f"{auth.SESSION_COOKIE}={token}"}) as ws:
                self.assertEqual(ws.receive_json()["key"], "system")
                auth.revoke_session(token)
                with self.assertRaises(WebSocketDisconnect) as closed:
                    ws.receive_json()
                self.assertEqual(closed.exception.code, 4401)

    def test_list_services_batches_credential_visibility_without_n_plus_one(self):
        shared = store.create_service({
            "name": "Shared downloads", "base_url": "http://shared-qbit.internal:8080",
            "adapter_id": "qbittorrent", "credential_mode": "shared",
        }, self.admin["id"])
        self.assertTrue(store.save_credentials(
            shared["id"], self.admin["id"], {"username": "u", "password": "p"},
            self.admin["id"], expected_revision=shared["revision"],
        ))
        per_user = store.create_service({
            "name": "Personal downloads", "base_url": "http://personal-qbit.internal:8080",
            "adapter_id": "qbittorrent",
        }, self.admin["id"])
        self.assertTrue(store.save_credentials(
            per_user["id"], self.admin["id"], {"username": "u", "password": "p"},
            self.admin["id"], expected_revision=per_user["revision"],
        ))

        # list_services must use the single batch query, not one SQLite
        # connection per service through the legacy helper.
        with patch.object(store, "_has_credentials", side_effect=AssertionError("N+1 credential lookup")):
            rows = store.list_services(self.admin)

        configured = {row["name"]: row["credentials_configured"] for row in rows}
        self.assertTrue(configured["Shared downloads"])
        self.assertTrue(configured["Personal downloads"])


    def test_member_host_projection_is_safe_and_usable(self):
        with patch.object(snapshot.sysc, "host_name", return_value="nas"), \
                patch.object(snapshot.sysc, "uptime_str", return_value="2d"), \
                patch.object(snapshot.sysc, "read_cpu", return_value=17), \
                patch.object(snapshot.sysc, "read_mem", return_value={"used": 4, "total": 16}):
            public = snapshot._public_host()
        system = public["system"]
        self.assertTrue(system["public_summary"])
        self.assertTrue(system["restricted"])
        self.assertEqual(system["cpu"], 17)
        self.assertEqual(system["ram"], {"percent": 25})
        self.assertEqual(system["uptime"], "2d")
        self.assertNotIn("/", str(system))
        self.assertNotIn("path", str(system).lower())



if __name__ == "__main__":
    unittest.main()
