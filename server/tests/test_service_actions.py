"""Credential and review-only preview contracts through the authenticated ASGI API."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import auth, config, main, service_actions
from app.integrations import store


class ServiceActionContracts(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root / "auth.db",
                                         SESSION_SECRET="x" * 40, SERVICE_ENCRYPTION_KEY="y" * 40,
                                         PANEL_PUBLIC_ORIGIN="https://panel.test",
                                         OIDC_ISSUER_URL="https://auth.panel.test",
                                         AUTHELIA_COOKIE_DOMAIN="panel.test", OIDC_ADMIN_GROUPS=["admins"]))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        await main.startup()
        self.users = [
            {"id": "a" * 64, "role": "admin", "groups": ["admins"]},
            {"id": "b" * 64, "role": "member", "groups": []},
            {"id": "c" * 64, "role": "member", "groups": []},
        ]
        self.headers = [{
            "origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": user["id"],
            "cookie": f"{auth.SESSION_COOKIE}={auth.create_session(user, '')}",
        } for user in self.users]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test")
        self.addAsyncCleanup(self.client.aclose)
        self.service = store.create_service({
            "adapter_id": "jellyfin", "name": "Test server", "base_url": "https://media.internal.test",
            "public_url": "https://media.panel.test", "visibility": "members",
            "settings": {"authelia_groups": ["family"]},
        }, self.users[0]["id"])
        self.url = "/api/services/" + self.service["id"]
        self.credentials = self.url + "/credentials"
        self.preview = self.url + "/provision/preview"

    async def test_malformed_credentials_are_not_returned_or_passed_to_verification(self):
        verify = AsyncMock()
        revision = self.service["revision"]
        with patch.object(service_actions.integration_runtime, "verify_draft_credentials", verify):
            for payload in ({"token": ["fixture-private"]}, {"token": 42},
                            {"token": "y" * 8193}, {"invalid field": "fixture-private"}):
                for method, path in (("PUT", self.credentials), ("POST", self.credentials + "/verify-and-save")):
                    r = await self.client.request(method, path, headers=self.headers[1],
                                                  json={"revision": revision, "credentials": payload})
                    self.assertEqual((r.status_code, r.json()["error"]), (400, "invalid_credentials"))
                    self.assertNotIn("fixture-private", r.text)
            verify.assert_not_awaited()
        self.assertEqual(store.load_credentials(self.service["id"], self.users[1]["id"]), {})

    async def test_incomplete_or_mixed_drafts_leave_existing_credentials_unchanged(self):
        cases = (
            ("qbittorrent", {"username": "fixture-user", "password": "fixture-saved"},
             {"username": "fixture-incomplete"}),
            ("opensubsonic", {"api_key": "fixture-saved"},
             {"api_key": "fixture-mixed-key", "username": "fixture-user", "password": "fixture-mixed-password"}),
            ("jellyfin", {"token": "fixture-saved"}, {"api_key": "fixture-first", "token": "fixture-second"}),
        )
        uid = self.users[1]["id"]
        verify = AsyncMock()
        with patch.object(service_actions.integration_runtime, "verify_draft_credentials", verify):
            for adapter, saved, invalid in cases:
                with self.subTest(adapter=adapter):
                    service = store.create_service({
                        "adapter_id": adapter, "name": adapter, "base_url": "https://adapter.internal.test",
                        "visibility": "members", "public_url": "https://adapter.panel.test",
                    }, self.users[0]["id"])
                    sid = service["id"]
                    path = f"/api/services/{sid}/credentials"
                    store.save_credentials(sid, uid, saved, uid)
                    revision = store.get_service(sid)["revision"]
                    with store._connect() as db:
                        audit_count = db.execute("SELECT COUNT(*) FROM service_audit_events").fetchone()[0]
                    for method, target in (("PUT", path), ("POST", path + "/verify-and-save")):
                        response = await self.client.request(method, target, headers=self.headers[1],
                                                             json={"revision": revision, "credentials": invalid})
                        self.assertEqual((response.status_code, response.json()["error"]),
                                         (400, "invalid_credentials"))
                        for value in invalid.values():
                            self.assertNotIn(value, response.text)
                    self.assertEqual(store.load_credentials(sid, uid), saved)
                    self.assertEqual(store.get_service(sid)["revision"], revision)
                    with store._connect() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM service_audit_events").fetchone()[0],
                                         audit_count)
            verify.assert_not_awaited()

    async def test_direct_save_accepts_replacement_and_still_allows_clearing(self):
        uid = self.users[1]["id"]
        verify = AsyncMock()
        with patch.object(service_actions.integration_runtime, "verify_draft_credentials", verify):
            for credentials in ({"token": "fixture-token"}, {"api_key": "fixture-key"}, {"api_key": ""}, {}):
                revision = store.get_service(self.service["id"])["revision"]
                result = await self.client.put(self.credentials, headers=self.headers[1],
                                               json={"revision": revision, "credentials": credentials})
                self.assertEqual(result.status_code, 200)
                expected = {key: value for key, value in credentials.items() if value}
                self.assertEqual(result.json(), {"ok": True, "credentials_configured": bool(expected)})
                self.assertEqual(store.load_credentials(self.service["id"], uid), expected)
                self.assertNotIn("fixture-", result.text)
            verify.assert_not_awaited()

    async def test_account_authorization_precedes_combination_validation(self):
        service = store.create_service({
            "adapter_id": "aria2", "name": "Aria2", "base_url": "https://aria2.internal.test",
            "visibility": "members", "public_url": "https://aria2.panel.test",
        }, self.users[0]["id"])
        path = f"/api/services/{service['id']}/credentials"
        payload = {"revision": service["revision"], "credentials": {"token": "token:fixture-secret"}}
        blocked = await self.client.put(path, headers=self.headers[1], json=payload)
        self.assertEqual((blocked.status_code, blocked.json()["error"]), (403, "admin_required_for_shared_credentials"))
        denied = await self.client.put(path, headers=self.headers[0], json=payload)
        self.assertEqual((denied.status_code, denied.json()["error"]), (400, "invalid_credentials"))
        self.assertNotIn("fixture-secret", denied.text)
        payload["credentials"] = {"token": "fixture-rpc-secret"}
        accepted = await self.client.put(path, headers=self.headers[0], json=payload)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(store.load_credentials(service["id"]), {"token": "fixture-rpc-secret"})

    async def test_credential_revision_conflict_before_verifying_and_stale_delete_bound_to_user(self):
        verify = AsyncMock()
        uid = self.users[2]["id"]
        store.save_credentials(self.service["id"], uid, {"token": "unrelated-fixture"}, uid)
        revision = store.get_service(self.service["id"])["revision"]
        with patch.object(service_actions.integration_runtime, "verify_draft_credentials", verify):
            r = await self.client.post(self.credentials + "/verify-and-save", headers=self.headers[1],
                                       json={"revision": revision - 1, "credentials": {"token": "draft-fixture"}})
            self.assertEqual((r.status_code, r.json()["error"]), (409, "service_changed"))
            verify.assert_not_awaited()
        switched = {**self.headers[2], "X-NAS-User-ID": self.users[1]["id"]}
        r = await self.client.delete(self.credentials, headers=switched, params={"revision": revision})
        self.assertEqual((r.status_code, r.json()["error"]), (409, "service_user_mismatch"))
        self.assertEqual(store.load_credentials(self.service["id"], uid), {"token": "unrelated-fixture"})
        self.assertEqual((await self.client.delete(self.credentials, headers=self.headers[2],
                                                  params={"revision": revision})).json(), {"ok": True})
        self.assertEqual(store.load_credentials(self.service["id"], uid), {})

    async def test_credential_body_budget_streamed_without_length(self):
        async def chunks():
            for _ in range(129):
                yield b" " * 1024
        verify = AsyncMock()
        with patch.object(service_actions.integration_runtime, "verify_draft_credentials", verify):
            r = await self.client.post(self.credentials + "/verify-and-save", headers=self.headers[1], content=chunks())
            self.assertNotIn("content-length", r.request.headers)
            self.assertEqual((r.status_code, r.json()["error"]), (413, "request_body_too_large"))
            verify.assert_not_awaited()

    async def test_preview_rejects_duplicate_registered_https_host(self):
        first = await self.client.post(self.preview, headers=self.headers[0])
        self.assertEqual(first.status_code, 200)
        self.assertIs(first.json()["preview"]["applied"], False)
        store.create_service({
            "adapter_id": "jellyfin", "name": "Second test server",
            "base_url": "https://second.internal.test",
            "public_url": "https://MEDIA.panel.test:443/",
        }, self.users[0]["id"])
        member = await self.client.post(self.preview, headers=self.headers[1])
        self.assertEqual(member.status_code, 403)
        admin = await self.client.post(self.preview, headers=self.headers[0])
        self.assertEqual(admin.status_code, 400)
        self.assertIn("相同", admin.json()["message"])
        self.assertNotIn("preview", admin.json())
        self.assertNotIn("second.internal.test", admin.text)

    async def test_preview_defaults_only_when_empty_and_never_generates_on_invalid_input(self):
        builder = service_actions.service_provisioning.build_preview
        with patch.object(service_actions.service_provisioning, "build_preview", wraps=builder) as preview:
            r = await self.client.post(self.preview, headers=self.headers[1], content=b"not JSON")
            self.assertEqual((r.status_code, r.json()["error"]), (403, "admin_required"))
            for body, code, err in ((b"{", 400, "invalid_json"),
                                    (b"[]", 400, "provisioning_preview_invalid"),
                                    (b'{"auth_mode":[]}', 400, "provisioning_preview_invalid"),
                                    (b" " * 4097, 413, "request_body_too_large")):
                r = await self.client.post(self.preview, headers=self.headers[0], content=body)
                self.assertEqual((r.status_code, r.json()["error"]), (code, err))
            preview.assert_not_called()
            r = await self.client.post(self.preview, headers=self.headers[0])
            self.assertEqual(r.status_code, 200, r.text)
            result = r.json()["preview"]
            self.assertEqual(result["auth_mode"], "forward_auth")
            self.assertTrue(result["requires_manual_merge"])
            self.assertFalse(result["applied"])
            self.assertIn("HAProxy", result["warnings"][0])
            preview.assert_called_once()

    async def test_batch_preview_is_ordered_explicit_and_read_only(self):
        second = store.create_service({
            "adapter_id": "jellyfin", "name": "Second test server",
            "base_url": "https://second.internal.test",
            "public_url": "https://second.panel.test", "visibility": "admin",
        }, self.users[0]["id"])
        items = [{"service_id": s["id"], "revision": s["revision"], "auth_mode": mode}
                 for s, mode in ((self.service, "forward_auth"), (second, "oidc"))]
        url = "/api/services/provision/batch-preview"
        first = await self.client.post(url, headers=self.headers[0], json={"services": items})
        reverse = await self.client.post(url, headers=self.headers[0], json={"services": items[::-1]})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json(), reverse.json())
        payload = first.json()
        self.assertFalse(payload["applied"])
        self.assertTrue(payload["requires_manual_merge"])
        self.assertEqual([item["service_id"] for item in payload["previews"]],
                         sorted(item["service_id"] for item in items))
        self.assertEqual({item["service_id"]: item["auth_mode"] for item in payload["previews"]},
                         {item["service_id"]: item["auth_mode"] for item in items})

    async def test_batch_preview_refuses_implicit_mode_stale_duplicates_and_nonadmin(self):
        url = "/api/services/provision/batch-preview"
        item = {"service_id": self.service["id"], "revision": self.service["revision"],
                "auth_mode": "forward_auth"}
        for index, items, expected in (
            (1, [item], 403),
            (0, [{k: v for k, v in item.items() if k != "auth_mode"}], 400),
            (0, [{**item, "revision": item["revision"] + 1}], 409),
            (0, [item, item], 400),
            (0, [item] * 21, 400),
        ):
            response = await self.client.post(url, headers=self.headers[index], json={"services": items})
            self.assertEqual(response.status_code, expected, response.text)
            self.assertNotIn("previews", response.json())
        store.create_service({
            "adapter_id": "jellyfin", "name": "Collision",
            "base_url": "https://confidential.internal.test",
            "public_url": "https://MEDIA.panel.test:443/",
        }, self.users[0]["id"])
        response = await self.client.post(url, headers=self.headers[0], json={"services": [item]})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("相同", response.json()["message"])
        self.assertNotIn("previews", response.json())
        self.assertNotIn("confidential.internal.test", response.text)
