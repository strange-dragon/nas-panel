"""Tests for safe HAProxy / Authelia configuration previews."""
from __future__ import annotations

import unittest

from app.integrations.provisioning import build_preview


class ProvisioningPreviewTests(unittest.TestCase):
    def _service(self, **overrides):
        service = {
            "id": "svc-1", "slug": "jellyfin", "name": "Jellyfin",
            "adapter_id": "jellyfin", "base_url": "http://jellyfin:8096",
            "public_url": "https://media.example.com", "visibility": "members",
            "allowed_groups": [], "settings": {"authelia_groups": ["family"]},
        }
        service.update(overrides)
        return service

    def test_forward_auth_preview_is_review_only_and_contains_no_secrets(self):
        result = build_preview(self._service())
        self.assertIn("lua.auth-intercept be_authelia /api/authz/forward-auth", result["haproxy_frontend"])
        self.assertIn("server jellyfin http://jellyfin:8096 check", result["haproxy_backend"])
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

    def test_yaml_values_are_quoted_not_interpreted_as_structure(self):
        service = self._service(name='Media\n      public: true', settings={
            "authelia_groups": ['family",\n        - group:intruder']
        })
        oidc_result = build_preview(service, "oidc")
        self.assertIn('client_name: "Media\\n      public: true"', oidc_result["authelia_oidc_client"])
        proxy_result = build_preview(service, "forward_auth")
        self.assertIn('group:family\\",\\n        - group:intruder', proxy_result["authelia_access_control"])

    def test_admin_visibility_maps_to_admin_group(self):
        result = build_preview(self._service(visibility="admin"), "forward_auth")
        self.assertIn("group:nas-admins", result["authelia_access_control"])

    def test_rejects_path_prefixes_and_docker_socket(self):
        with self.assertRaises(ValueError):
            build_preview(self._service(public_url="https://example.com/panel"))
        with self.assertRaises(ValueError):
            build_preview(self._service(adapter_id="docker", base_url="docker://local"))

    def test_members_without_group_mapping_warns_instead_of_opening_access(self):
        result = build_preview(self._service(settings={}), "forward_auth")
        self.assertEqual(result["authelia_access_control"], "")
        self.assertTrue(any("尚未映射" in item for item in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
