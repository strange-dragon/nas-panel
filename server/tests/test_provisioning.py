"""Tests for safe HAProxy / Authelia configuration previews."""
from __future__ import annotations

import unittest
from unittest.mock import patch
from app import config

from app.integrations.provisioning import build_preview


class ProvisioningPreviewTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.multiple(config, AUTHELIA_COOKIE_DOMAIN="example.com",
                                OIDC_ISSUER_URL="https://auth.example.com", OIDC_ADMIN_GROUPS=["custom-admin"])
        patcher.start()
        self.addCleanup(patcher.stop)

    def _service(self, **overrides):
        service = {
            "id": "svc-1", "slug": "jellyfin", "name": "Jellyfin",
            "adapter_id": "jellyfin", "base_url": "http://jellyfin:8096",
            "public_url": "https://media.example.com", "visibility": "members",
            "allowed_groups": [], "settings": {"authelia_groups": ["family"]},
        }
        service.update(overrides)
        return service

    def test_bootstrap_default_deny_has_explicit_deny_rule(self):
        from pathlib import Path
        template = (Path(__file__).resolve().parents[2] / "deploy/authelia/configuration.example.yml").read_text()
        access = template.split("access_control:", 1)[1].split("regulation:", 1)[0]
        self.assertIn("default_policy: 'deny'", access)
        self.assertIn("rules:", access)
        self.assertIn("policy: 'deny'", access)

    def test_forward_auth_preview_is_review_only_and_contains_no_secrets(self):
        result = build_preview(self._service())
        self.assertIn("lua.auth-intercept be_authelia /api/authz/forward-auth", result["haproxy_frontend"])
        self.assertIn("server jellyfin jellyfin:8096 check", result["haproxy_backend"])
        self.assertIn('group:family', result["authelia_access_control"])
        self.assertFalse(result["applied"])
        self.assertTrue(result["requires_manual_merge"])
        self.assertNotIn("client_secret", result["haproxy_frontend"])

    def test_oidc_preview_contains_explicit_placeholders(self):
        result = build_preview(self._service(), "oidc")
        self.assertIn("nas-panel-jellyfin", result["authelia_oidc_client"])
        self.assertIn("REPLACE_WITH_APPLICATION_CALLBACK_URI", result["authelia_oidc_client"])
        self.assertIn("REPLACE_WITH_AUTHELIA_CLI_HASH", result["authelia_oidc_client"])
        self.assertNotIn("lua.auth-intercept", result["haproxy_frontend"])

    def test_oidc_client_method_is_explicit_allowlisted_and_never_installation(self):
        service = self._service()
        for choice, expected in ((None, "client_secret_basic"), ("client_secret_post", "client_secret_post")):
            result = build_preview(service, "oidc", oidc_client_auth_method=choice)
            self.assertEqual(result["oidc_client_auth_method"], expected)
            self.assertIn(f"token_endpoint_auth_method: {expected}\n", result["authelia_oidc_client"])
            self.assertIn("pkce_challenge_method: S256", result["authelia_oidc_client"])
            self.assertTrue(any("不会自动安装" in warning for warning in result["warnings"]))
            self.assertFalse(result["applied"])
        for mode, method in (("forward_auth", "client_secret_basic"), ("oidc", "none"),
                             ("oidc", "client_secret_post\n        public: true")):
            with self.assertRaisesRegex(ValueError, "客户端认证方式"):
                build_preview(service, mode, oidc_client_auth_method=method)

    def test_yaml_values_are_quoted_and_control_characters_rejected(self):
        service = self._service(name='Media\n      public: true')
        oidc_result = build_preview(service, "oidc")
        self.assertIn('client_name: "Media\\n      public: true"', oidc_result["authelia_oidc_client"])
        with self.assertRaises(ValueError):
            build_preview(self._service(settings={"authelia_groups": ["family\nintruder"]}))

    def test_admin_visibility_maps_to_admin_group(self):
        result = build_preview(self._service(visibility="admin"), "forward_auth")
        self.assertIn("group:custom-admin", result["authelia_access_control"])
        self.assertIn("default_policy: deny", result["authelia_access_control"])
        self.assertIn("policy: deny", result["authelia_access_control"])

    def test_rejects_path_prefixes_and_docker_socket(self):
        with self.assertRaises(ValueError):
            build_preview(self._service(public_url="https://example.com/panel"))
        with self.assertRaises(ValueError):
            build_preview(self._service(adapter_id="docker", base_url="docker://local"))

    def test_members_without_group_mapping_rejects_route(self):
        with self.assertRaisesRegex(ValueError, "组映射"):
            build_preview(self._service(settings={}), "forward_auth")

    def test_cookie_scope_and_capability_mismatch_rejected(self):
        with self.assertRaisesRegex(ValueError, "COOKIE_DOMAIN"):
            build_preview(self._service(public_url="https://media.other.example"))
        with self.assertRaisesRegex(ValueError, "认证方式"):
            build_preview(self._service(adapter_id="qbittorrent"), "oidc")

    def test_admin_is_also_allowed_on_group_services(self):
        result = build_preview(self._service(visibility="groups", allowed_groups=["family"],
                            base_url="https://jellyfin.example.com"))
        for required in ("group:family", "group:custom-admin", "policy: deny"):
            self.assertIn(required, result["authelia_access_control"])
        self.assertIn("jellyfin.example.com:443", result["haproxy_backend"])
        self.assertIn("verifyhost jellyfin.example.com", result["haproxy_backend"])
        self.assertIn("add-header Set-Cookie", result["haproxy_backend"])
        self.assertIn("del-header Remote-User", result["haproxy_common"])
        self.assertIn("http-request deny if protected_jellyfin !", result["haproxy_frontend"])

if __name__ == "__main__":
    unittest.main()
