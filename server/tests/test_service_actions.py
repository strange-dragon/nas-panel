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
