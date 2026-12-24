"""Unit tests for the OIDC session store and per-user profile isolation."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import auth, profile


class AuthStoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "auth.sqlite3"
        self.secret = "test-session-secret-that-is-at-least-32-bytes-long"
        self.config_patchers = [
            patch.object(auth.config, "AUTH_DB_PATH", self.database),
            patch.object(auth.config, "SESSION_SECRET", self.secret),
            patch.object(auth.config, "SESSION_TTL_SECONDS", 3600),
            patch.object(auth.config, "OIDC_ADMIN_GROUPS", ["nas-admins"]),
            patch.object(auth.config, "OIDC_GROUPS_CLAIM", "groups"),
        ]
        for patcher in self.config_patchers:
            patcher.start()
        auth.initialize_store()

    def tearDown(self):
        for patcher in reversed(self.config_patchers):
            patcher.stop()
        self.temp.cleanup()

    def test_session_is_opaque_and_can_be_revoked(self):
        user = {"id": "a" * 64, "username": "member", "role": "member"}
        token = auth.create_session(user, "test-id-token")
        self.assertNotEqual(token, user["id"])
        self.assertEqual(auth.session_user(token), user)
        self.assertEqual(auth.session_logout_hint(token), "test-id-token")
        auth.revoke_session(token)
        self.assertIsNone(auth.session_user(token))

    def test_session_hash_uses_server_secret(self):
        first = auth._hash("same-token")
        with patch.object(auth.config, "SESSION_SECRET", "different-secret-value-which-is-long-enough"):
            second = auth._hash("same-token")
        self.assertNotEqual(first, second)

    def test_post_logout_redirect_must_be_same_origin(self):
        with patch.object(auth.config, "OIDC_ISSUER_URL", "https://auth.example.com/application/o/nas-panel/"), \
             patch.object(auth.config, "OIDC_CLIENT_ID", "client"), \
             patch.object(auth.config, "OIDC_CLIENT_SECRET", "secret"), \
             patch.object(auth.config, "OIDC_REDIRECT_URI", "https://panel.example.com/api/auth/callback"), \
             patch.object(auth.config, "PANEL_PUBLIC_ORIGIN", "https://panel.example.com"), \
             patch.object(auth.config, "SESSION_SECRET", self.secret), \
             patch.object(auth.config, "SESSION_COOKIE_SECURE", True), \
             patch.object(auth.config, "OIDC_POST_LOGOUT_REDIRECT_URI", "https://evil.example/"):
            self.assertIn("必须与面板使用相同协议和主机", auth.configuration_error())

    def test_authelia_groups_claim_maps_to_admin_role(self):
        id_claims = {"iss": "https://auth.example.com", "sub": "subject-1"}
        userinfo = {
            "sub": "subject-1",
            "preferred_username": "administrator",
            "groups": ["nas-admins", "family"],
        }
        claims = auth.merge_userinfo_claims(id_claims, userinfo)
        user = auth.build_user(claims)
        self.assertEqual(user["role"], "admin")
        self.assertEqual(user["username"], "administrator")
        self.assertEqual(len(user["id"]), 64)

    def test_userinfo_cannot_overwrite_signed_protocol_claims(self):
        signed = {"sub": "user", "iss": "https://auth.example.com", "aud": "panel",
                  "nonce": "nonce", "exp": 123, "email": "old@example.com", "email_verified": True}
        merged = auth.merge_userinfo_claims(signed, {
            "sub": "user", "iss": "evil", "aud": "other", "nonce": "wrong", "exp": 999,
            "email": "new@example.com", "groups": ["family"], "arbitrary": "ignored"})
        for key in ("iss", "aud", "nonce", "exp"):
            self.assertEqual(merged[key], signed[key])
        self.assertFalse(merged["email_verified"])
        self.assertEqual(merged["groups"], ["family"])
        self.assertNotIn("arbitrary", merged)
        self.assertFalse(auth.merge_userinfo_claims({**signed, "email_verified": False},
                         {"sub": "user", "email_verified": True})["email_verified"])

    async def test_concurrent_oidc_state_consumed_only_once(self):
        import asyncio
        auth._save_flow("one-state", "nonce", "verifier", "/")
        results = await asyncio.gather(*(asyncio.to_thread(auth._consume_flow, "one-state") for _ in range(8)))
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_userinfo_subject_must_match_validated_id_token(self):
        with self.assertRaises(auth.AuthError) as raised:
            auth.merge_userinfo_claims(
                {"iss": "https://auth.example.com", "sub": "user-a"},
                {"sub": "user-b", "groups": ["nas-admins"]},
            )
        self.assertEqual(raised.exception.code, "oidc_userinfo_subject_mismatch")

    async def test_provider_without_end_session_endpoint_uses_local_logout(self):
        token = auth.create_session(
            {"id": "b" * 64, "username": "member", "role": "member"},
            "provider-id-token",
        )
        with patch("app.auth.metadata", new=AsyncMock(return_value={})):
            self.assertIsNone(await auth.end_session_url(token))
        # Local session revocation succeeds independently of IdP logout support.
        auth.revoke_session(token)
        self.assertIsNone(auth.session_user(token))

    def test_callback_must_match_the_panel_auth_callback_route(self):
        with patch.multiple(
            auth.config,
            OIDC_ISSUER_URL="https://auth.example.com",
            OIDC_CLIENT_ID="nas-panel",
            OIDC_CLIENT_SECRET="secret",
            OIDC_REDIRECT_URI="https://panel.example.com/wrong-callback",
            PANEL_PUBLIC_ORIGIN="https://panel.example.com",
            SESSION_SECRET=self.secret,
            SESSION_COOKIE_SECURE=True,
            OIDC_POST_LOGOUT_REDIRECT_URI="",
            OIDC_SCOPES=["openid", "profile", "email", "groups"],
            OIDC_GROUPS_CLAIM="groups",
            OIDC_TOKEN_AUTH_METHOD="client_secret_basic",
            OIDC_ALLOW_INSECURE_HTTP=False,
        ):
            self.assertIn("/api/auth/callback", auth.configuration_error())

    def test_openid_and_groups_scopes_are_required(self):
        with patch.multiple(
            auth.config,
            OIDC_ISSUER_URL="https://auth.example.com",
            OIDC_CLIENT_ID="nas-panel",
            OIDC_CLIENT_SECRET="secret",
            OIDC_REDIRECT_URI="https://panel.example.com/api/auth/callback",
            PANEL_PUBLIC_ORIGIN="https://panel.example.com",
            SESSION_SECRET=self.secret,
            SESSION_COOKIE_SECURE=True,
            OIDC_POST_LOGOUT_REDIRECT_URI="",
            OIDC_SCOPES=["openid", "profile", "email"],
            OIDC_GROUPS_CLAIM="groups",
            OIDC_TOKEN_AUTH_METHOD="client_secret_basic",
            OIDC_ALLOW_INSECURE_HTTP=False,
        ):
            self.assertIn("groups", auth.configuration_error())

    def test_missing_admin_groups_is_explicit_configuration_error_without_granting_admin(self):
        with patch.multiple(
            auth.config,
            OIDC_ISSUER_URL="https://auth.example.com",
            OIDC_CLIENT_ID="nas-panel",
            OIDC_CLIENT_SECRET="test-client-secret",
            OIDC_REDIRECT_URI="https://panel.example.com/api/auth/callback",
            PANEL_PUBLIC_ORIGIN="https://panel.example.com",
            SESSION_SECRET=self.secret,
            SESSION_COOKIE_SECURE=True,
            OIDC_POST_LOGOUT_REDIRECT_URI="",
            OIDC_SCOPES=["openid", "profile", "email", "groups"],
            OIDC_GROUPS_CLAIM="groups",
            OIDC_ADMIN_GROUPS=[],
        ):
            self.assertIn("OIDC_ADMIN_GROUPS", auth.configuration_error())
            self.assertFalse(auth.is_configured())
            self.assertEqual(auth.build_user({
                "iss": "https://auth.example.com", "sub": "test-user", "groups": ["nas-admins"],
            })["role"], "member")
        with patch.multiple(
            auth.config,
            OIDC_ISSUER_URL="https://auth.example.com",
            OIDC_CLIENT_ID="nas-panel",
            OIDC_CLIENT_SECRET="test-client-secret",
            OIDC_REDIRECT_URI="https://panel.example.com/api/auth/callback",
            PANEL_PUBLIC_ORIGIN="https://panel.example.com",
            SESSION_SECRET=self.secret,
            SESSION_COOKIE_SECURE=True,
            OIDC_POST_LOGOUT_REDIRECT_URI="",
            OIDC_SCOPES=["openid", "profile", "email", "groups"],
            OIDC_GROUPS_CLAIM="groups",
            OIDC_ADMIN_GROUPS=["operators"],
        ):
            self.assertIsNone(auth.configuration_error())
            self.assertEqual(auth.build_user({
                "iss": "https://auth.example.com", "sub": "member", "groups": ["nas-admins"],
            })["role"], "member")
            self.assertEqual(auth.build_user({
                "iss": "https://auth.example.com", "sub": "operator", "groups": ["operators"],
            })["role"], "admin")

    def test_untrusted_email_is_not_returned_as_verified(self):
        user = auth.build_user({
            "iss": "https://auth.example.com/application/o/nas-panel/",
            "sub": "subject-2",
            "email": "not-verified@example.com",
            "email_verified": False,
        })
        self.assertIsNone(user["email"])


class ProfileIsolationTests(unittest.TestCase):
    def test_profiles_are_isolated_by_user_id(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(profile, "BASE", Path(directory)):
                profile.save({
                    "date": "1990-1-2",
                    "hour": 3,
                    "gender": "男",
                    "sihua": "feixing",
                }, "user-a")
                self.assertEqual(profile.load("user-a")["date"], "1990-1-2")
                self.assertEqual(profile.load("user-b")["configured"], False)
                self.assertEqual(profile.load("user-b")["date"], profile.DEFAULT["date"])


if __name__ == "__main__":
    unittest.main()
