"""Start the real Panel ASGI app on a staged backup of entirely synthetic data."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app import auth, config, main, profile
from app.integrations import runtime
from tools import panel_backup


ORIGIN = "https://panel.example.test"
MEDIA = "https://media.example.test"
SESSION_KEY = "fixture-session-key-only-for-this-test"
SERVICE_KEY = "fixture-service-key-only-for-this-test"
WRONG_KEY = "wrong-fixture-key-not-used-to-create-data"
ADMIN = {"id": "a" * 64, "role": "admin", "groups": ["fixture-admins"]}
ALICE = {"id": "b" * 64, "role": "member", "groups": ["family"]}
BEA = {"id": "c" * 64, "role": "member", "groups": ["family"]}
OUTSIDER = {"id": "d" * 64, "role": "member", "groups": ["guests"]}
PROFILES = (
    {"date": "2001-1-2", "hour": 1, "gender": "女", "sihua": "feixing"},
    {"date": "2002-3-4", "hour": 9, "gender": "男", "sihua": "quanshu"},
)


class RecoveredPanelTests(unittest.TestCase):
    @contextmanager
    def app_at(self, data):
        with patch.multiple(
            config, DATA_DIR=data, AUTH_DB_PATH=data / panel_backup.DB,
            PANEL_PUBLIC_ORIGIN=ORIGIN, OIDC_ISSUER_URL="https://identity.example.test",
            OIDC_CLIENT_ID="backup-test-panel", OIDC_CLIENT_SECRET="fixture-only-client-secret",
            OIDC_REDIRECT_URI=ORIGIN + "/api/auth/callback",
            OIDC_POST_LOGOUT_REDIRECT_URI=ORIGIN, OIDC_SCOPES=["openid", "groups"],
            OIDC_GROUPS_CLAIM="groups", OIDC_ADMIN_GROUPS=["fixture-admins"], OIDC_TOKEN_AUTH_METHOD="client_secret_basic",
            SESSION_COOKIE_SECURE=True, SESSION_SECRET=SESSION_KEY, SERVICE_ENCRYPTION_KEY=SERVICE_KEY,
        ), patch.object(profile, "BASE", data / "profiles"), TestClient(main.app, base_url=ORIGIN) as client:
            self.assertEqual(client.get("/api/ready").json(), {"ok": True})
            yield client

    def session(self, user):
        token = auth.create_session(user, "synthetic-oidc-id-token")
        return {"Cookie": f"{auth.SESSION_COOKIE}={token}", "Origin": ORIGIN, "X-NAS-User-ID": user["id"]}

    def service(self, client, admin, mode="per-user"):
        reply = client.post("/api/services", headers=admin, json={
            "name": "Synthetic media", "adapter_id": "jellyfin", "base_url": MEDIA, "public_url": MEDIA,
            "visibility": "groups", "allowed_groups": ["family"], "credential_mode": mode,
        })
        self.assertEqual(reply.status_code, 201, reply.text)
        return "/api/services/" + reply.json()["service"]["id"]

    def revision(self, client, url, admin):
        return client.get(url, headers=admin).json()["service"]["revision"]

    def save(self, client, url, admin, caller, key):
        return client.put(url + "/credentials", headers=caller, json={
            "revision": self.revision(client, url, caller), "credentials": {"api_key": key},
        })

    def dump(self, data):
        uri = (data / panel_backup.DB).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            return tuple(db.iterdump())

    def test_staged_app_restores_sessions_layout_profiles_and_account_isolation(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        source, stage, bundle, environment = (root / name for name in ("source", "stage", "bundle", "test.env"))
        source.mkdir()
        environment.write_text("# Synthetic config; not sourced.\n", encoding="utf-8")
        expected = []
        with self.app_at(source) as original:
            admin, alice, bea, outsider = map(self.session, (ADMIN, ALICE, BEA, OUTSIDER))
            url = self.service(original, admin)
            for i, caller in enumerate((alice, bea)):
                etag = original.get("/api/layout", headers=caller).headers["etag"]
                layout = {"groups": [{"id": f"group-{i}"}], "services": []}
                saved = original.put("/api/layout", headers={**caller, "If-Match": etag}, json=layout)
                self.assertEqual(saved.status_code, 200, saved.text)
                expected.append((layout, saved.headers["etag"]))
                self.assertEqual(original.put("/api/profile/birth", headers=caller, json=PROFILES[i]).status_code, 200)
                self.assertEqual(self.save(original, url, admin, caller, f"fixture-account-{i}").status_code, 200)
            saved_revisions = [self.revision(original, url, actor) for actor in (admin, alice, bea)]
            self.assertEqual(len(set(saved_revisions)), 3)
            self.assertEqual(panel_backup.create_backup(
                db=source / panel_backup.DB, data_dir=source, env_file=environment, output=bundle), 6)
            self.assertEqual(self.save(original, url, admin, alice, "later-source-only-token").status_code, 200)
        self.assertEqual(panel_backup.stage_backup(directory=bundle, output=stage, live_data_dir=source), 5)
        self.assertFalse((stage / panel_backup.ENV).exists())
        source_before = self.dump(source)
        bundle_before = (bundle / panel_backup.DB).read_bytes()

        calls = []
        tokens = {"fixture-account-0": ("1" * 32, "Account A"), "fixture-account-1": ("2" * 32, "Account B")}

        def upstream(request):
            self.assertEqual(request.url.host, "media.example.test")
            self.assertEqual(request.method, "GET")
            if request.url.path == "/System/Info/Public":
                return httpx.Response(200, json={"ProductName": "Jellyfin", "Version": "10.10.7"})
            token = request.headers["authorization"].removeprefix('MediaBrowser Client="NAS Panel", Token="').removesuffix('"')
            self.assertIn(token, tokens)
            account, name = tokens[token]
            if request.url.path == "/Users/Me":
                calls.append(name)
                return httpx.Response(200, json={"Name": name, "Id": account})
            self.assertEqual(request.url.path, f"/Users/{account}/Items")
            return httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})

        async def offline_client(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(upstream))

        data = stage / "data"
        with self.app_at(data) as restored, patch.object(runtime, "upstream_client", side_effect=offline_client):
            self.assertEqual([self.revision(restored, url, actor) for actor in (admin, alice, bea)], saved_revisions)
            data_url = url + "/data"
            self.assertEqual(restored.get(data_url, headers=outsider).status_code, 404)
            self.assertEqual(restored.get(data_url).status_code, 401)
            self.assertEqual(calls, [])
            for i, (caller, identity) in enumerate(((alice, ALICE), (bea, BEA))):
                self.assertEqual(restored.get("/api/auth/me", headers=caller).json()["user"], identity)
                layout = restored.get("/api/layout", headers=caller)
                self.assertEqual((layout.json(), layout.headers["etag"]), expected[i])
                self.assertEqual(restored.get("/api/profile/birth", headers=caller).json(),
                                 {**PROFILES[i], "configured": True})
                response = restored.get(data_url, headers=caller)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["data"]["account"]["name"], ("Account A", "Account B")[i])
                self.assertNotIn("fixture-account-", response.text)
            self.assertEqual(calls, ["Account A", "Account B"])
            self.assertEqual(restored.get("/api/layout", headers={**alice, "X-NAS-User-ID": BEA["id"]}).status_code, 409)
            before = self.dump(data)
            runtime.clear_service_cache(url.rsplit("/", 1)[-1])
            with patch.object(config, "SESSION_SECRET", WRONG_KEY):
                self.assertEqual(restored.get(data_url, headers=alice).status_code, 401)
            with patch.object(config, "SERVICE_ENCRYPTION_KEY", WRONG_KEY):
                bad = restored.get(data_url, headers=alice)
                self.assertEqual(bad.status_code, 400, bad.text)
                self.assertEqual(bad.json()["error"], "service_configuration_error")
                self.assertIn("SERVICE_ENCRYPTION_KEY", bad.json()["message"])
                self.assertNotIn(WRONG_KEY, bad.text)
                failed_save = self.save(restored, url, admin, alice, "wrong-replacement")
                revision = self.revision(restored, url, alice)
                failed_delete = restored.delete(url + "/credentials", headers=alice, params={"revision": revision})
                for failure in (failed_save, failed_delete):
                    self.assertEqual(failure.status_code, 400, failure.text)
                    self.assertEqual(failure.json()["error"], "credential_storage_failed")
                    for sensitive in (WRONG_KEY, "wrong-replacement", "fixture-account-0"):
                        self.assertNotIn(sensitive, failure.text)
            self.assertTrue(self.dump(data) == before)
            self.assertEqual(calls, ["Account A", "Account B"])
            self.assertEqual(restored.get(data_url, headers=alice).json()["data"]["account"]["name"], "Account A")
        self.assertTrue(self.dump(source) == source_before)
        self.assertTrue((bundle / panel_backup.DB).read_bytes() == bundle_before)

    def test_shared_scope_existing_wrong_key_and_correct_key_lifecycle(self):
        data = Path(self.enterContext(TemporaryDirectory()))
        with self.app_at(data) as client:
            admin, alice = map(self.session, (ADMIN, ALICE))
            url = self.service(client, admin, "shared")
            self.assertEqual(self.save(client, url, admin, alice, "not-authorized").status_code, 403)
            self.assertEqual(self.save(client, url, admin, admin, "initial-fixture-token").status_code, 200)
            self.assertEqual(self.save(client, url, admin, admin, "new-fixture-token").status_code, 200)
            original = self.dump(data)
            revision = self.revision(client, url, admin)
            credential_url = url + "/credentials"
            with patch.object(config, "SERVICE_ENCRYPTION_KEY", WRONG_KEY), patch.object(
                runtime, "verify_draft_credentials", return_value="verified"
            ):
                rejected = client.post(credential_url + "/verify-and-save", headers=admin, json={
                    "revision": revision, "credentials": {"api_key": "wrong-key-replacement"},
                })
                self.assertEqual(rejected.status_code, 400, rejected.text)
                self.assertEqual(rejected.json()["error"], "credential_storage_failed")
                for sensitive in (WRONG_KEY, "wrong-key-replacement", "new-fixture-token"):
                    self.assertNotIn(sensitive, rejected.text)
                self.assertEqual(client.delete(credential_url, headers=admin, params={"revision": revision}).status_code, 400)
            self.assertTrue(self.dump(data) == original)
            for _ in range(2):
                revision = self.revision(client, url, admin)
                self.assertEqual(client.delete(credential_url, headers=admin, params={"revision": revision}).status_code, 200)
                self.assertFalse(client.get(url, headers=admin).json()["service"]["credentials_configured"])
