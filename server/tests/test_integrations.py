"""Tests for the integration registry, service isolation and encrypted credentials."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.integrations import detector, registry, store


class ServiceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "auth.sqlite3"
        self.patches = [
            patch.object(store.config, "AUTH_DB_PATH", self.database),
            patch.object(store.config, "SERVICE_ENCRYPTION_KEY", "a-service-encryption-key-with-more-than-32-bytes"),
        ]
        for item in self.patches:
            item.start()
        store.initialize_store()
        self.admin = {"id": "admin-1", "role": "admin", "groups": ["nas-admins"]}
        self.member = {"id": "member-1", "role": "member", "groups": ["family"]}
        self.guest = {"id": "guest-1", "role": "guest", "groups": []}

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_default_new_service_is_admin_only_and_secrets_are_hidden(self):
        service = store.create_service({
            "name": "Test Media",
            "base_url": "https://media.example.com",
            "credentials": {"api_key": "do-not-return"},
        }, "admin-1")
        self.assertEqual(service["visibility"], "admin")
        self.assertTrue(service["credentials_configured"])
        self.assertNotIn("credentials", service)
        self.assertEqual(store.list_services(self.member), [])
        self.assertEqual(store.list_services(self.admin)[0]["id"], service["id"])
        self.assertEqual(store.load_credentials(service["id"]), {"api_key": "do-not-return"})

    def test_member_visibility_is_explicit(self):
        service = store.create_service({
            "name": "Family Photos",
            "base_url": "https://photos.example.com",
            "visibility": "members",
        }, "admin-1")
        self.assertEqual(len(store.list_services(self.member)), 1)
        self.assertEqual(len(store.list_services(self.guest)), 0)
        self.assertEqual(len(store.list_services(self.admin)), 1)

    def test_group_visibility_requires_intersection(self):
        service = store.create_service({
            "name": "Family Only",
            "base_url": "https://private.example.com",
            "visibility": "groups",
            "allowed_groups": ["family"],
        }, "admin-1")
        self.assertTrue(store.can_access(service, self.member))
        self.assertFalse(store.can_access(service, self.guest))

    def test_settings_cannot_contain_secret_like_fields(self):
        with self.assertRaises(ValueError):
            store.create_service({
                "name": "Unsafe Settings",
                "base_url": "https://unsafe.example.com",
                "settings": {"api_token": "not-here"},
            }, "admin-1")

    def test_credentials_require_a_server_encryption_key(self):
        with patch.object(store.config, "SERVICE_ENCRYPTION_KEY", ""):
            with self.assertRaisesRegex(ValueError, "SERVICE_ENCRYPTION_KEY"):
                store.create_service({
                    "name": "Credential Service",
                    "base_url": "https://credential.example.com",
                    "credentials": {"token": "private"},
                }, "admin-1")

    def test_unknown_adapter_and_no_groups_visibility_validation(self):
        with self.assertRaisesRegex(ValueError, "未知的 integration adapter"):
            store.create_service({
                "name": "Unknown",
                "base_url": "https://unknown.example.com",
                "adapter_id": "not-installed",
            }, "admin-1")
        with self.assertRaises(ValueError):
            store.create_service({
                "name": "No Group",
                "base_url": "https://nogroup.example.com",
                "visibility": "groups",
            }, "admin-1")

    def test_nested_secret_fields_are_rejected_in_settings(self):
        with self.assertRaisesRegex(ValueError, "敏感信息"):
            store.create_service({
                "name": "Nested Secret",
                "base_url": "https://nested.example.com",
                "settings": {"display": {"api_token": "not-safe"}},
            }, "admin-1")

    def test_update_without_credentials_keeps_existing_encrypted_credentials(self):
        service = store.create_service({
            "name": "Credential Keep",
            "base_url": "https://keep.example.com",
            "credentials": {"api_key": "still-private"},
        }, "admin-1")
        store.update_service(service["id"], {"name": "Credential Keep 2"}, "admin-1")
        self.assertEqual(store.load_credentials(service["id"]), {"api_key": "still-private"})


class DetectorSafetyTests(unittest.TestCase):
    def test_accepts_normal_service_urls(self):
        self.assertEqual(detector.normalize_service_url("http://nas.lan:8080/"), "http://nas.lan:8080")
        self.assertEqual(detector.normalize_service_url("https://media.example.com/path/"), "https://media.example.com/path")

    def test_rejects_unsafe_schemes_and_embedded_credentials(self):
        for url in ("file:///etc/passwd", "ftp://host/path", "https://user:pass@example.com", "https://example.com/?token=x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                detector.normalize_service_url(url)

    def test_rejects_localhost_and_cloud_metadata_addresses(self):
        for url in ("http://127.0.0.1:8000", "http://169.254.169.254/latest/meta-data", "http://metadata.google.internal"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                detector.normalize_service_url(url)

    def test_registry_returns_copies_and_has_generic_fallback(self):
        manifests = registry.list_manifests()
        self.assertIn("generic-http", {item["id"] for item in manifests})
        manifests[0]["name"] = "tampered"
        self.assertNotEqual(registry.get_manifest("generic-http")["name"], "tampered")


if __name__ == "__main__":
    unittest.main()
