"""Tests for integration manifests, per-user credential isolation and access policies."""
from __future__ import annotations
import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from app.integrations import detector, registry, store
from app.integrations.plugin_registry import IntegrationPlugin, PluginRegistry
from app.integrations.runtime import _qbit_login_succeeded, _qbit_summary, _subsonic_params

class ServiceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "auth.sqlite3"
        self.patches = [
            patch.object(store.config, "AUTH_DB_PATH", self.database),
            patch.object(store.config, "SERVICE_ENCRYPTION_KEY", "a-service-encryption-key-with-more-than-32-bytes"),
        ]
        for item in self.patches: item.start()
        store.initialize_store()
        store._COLLECTION_STATUS.clear()
        store._COLLECTION_EVENTS.clear()
        self.admin={"id":"admin-1","role":"admin","groups":["nas-admins"]}
        self.member={"id":"member-1","role":"member","groups":["family"]}
        self.other={"id":"member-2","role":"member","groups":["family"]}
        self.guest={"id":"guest-1","role":"guest","groups":[]}

    def tearDown(self):
        for item in reversed(self.patches): item.stop()
        self.temp.cleanup()

    def test_target_change_requires_confirmation_and_clears_all_accounts(self):
        service = store.create_service({"name": "Media", "base_url": "http://old.internal",
                                        "adapter_id": "jellyfin"}, self.admin["id"])
        sid = service["id"]
        for user in (self.admin, self.member):
            store.save_credentials(sid, user["id"], {"token": user["id"]}, user["id"])
        current = store.get_service(sid)
        with self.assertRaises(store.CredentialResetRequired):
            store.update_service(sid, {"base_url": "http://new.internal"}, self.admin["id"])
        self.assertEqual(store.get_service(sid), current)
        store.update_service(sid, {"name": "Renamed"}, self.admin["id"])
        self.assertEqual(store.load_credentials(sid, self.member["id"]), {"token": self.member["id"]})
        changed = store.update_service(sid, {"base_url": "http://new.internal",
                        "confirm_credentials_reset": True}, self.admin["id"])
        self.assertGreater(changed["revision"], current["revision"])
        for user in (self.admin, self.member):
            self.assertEqual(store.load_credentials(sid, user["id"]), {})
        with self.assertRaises(store.ServiceChanged):
            store.save_credentials(sid, self.admin["id"], {"token": "stale"}, self.admin["id"],
                                   expected_revision=current["revision"])
        with self.assertRaises(store.ServiceChanged):
            store.load_credentials(sid, self.admin["id"], expected_revision=current["revision"])
        self.assertFalse(store.record_health(sid, {"reachable": True, "health_state": "healthy"}, expected_revision=current["revision"]))

    def test_adapter_change_clears_shared_credentials(self):
        service = store.create_service({"name": "Media", "base_url": "https://old.internal",
                    "adapter_id": "jellyfin", "credential_mode": "shared"}, self.admin["id"])
        sid = service["id"]
        store.save_credentials(sid, self.admin["id"], {"token": "shared"}, self.admin["id"])
        store.update_service(sid, {"adapter_id": "qbittorrent", "confirm_credentials_reset": True}, self.admin["id"])
        self.assertEqual(store.load_credentials(sid, self.admin["id"]), {})

    def test_concrete_adapter_rejects_undeclared_credential_fields(self):
        sid = store.create_service({"name":"Media","adapter_id":"jellyfin",
                                    "base_url":"https://nas.internal"}, self.admin["id"])["id"]
        with self.assertRaisesRegex(ValueError, "字段"):
            store.save_credentials(sid, self.admin["id"], {"cookie":"unexpected"}, self.admin["id"])
        self.assertEqual(store.load_credentials(sid, self.admin["id"]), {})
        self.assertTrue(store.save_credentials(sid, self.admin["id"], {"token":"valid"}, self.admin["id"]))

    def test_aria2_rpc_is_not_a_default_browser_link(self):
        data = {"adapter_id": "aria2", "name": "Downloads", "base_url": "https://rpc.test:46800"}
        service = store.create_service(data, self.admin["id"])
        self.assertEqual(service["base_url"], data["base_url"])
        self.assertEqual(service["url"], "")
        changed = store.update_service(service["id"], {"public_url": "https://downloads.test"}, self.admin["id"])
        self.assertEqual(changed["url"], "https://downloads.test")

    def test_default_is_per_user_and_inline_credentials_are_rejected(self):
        service=store.create_service({"name":"Private Media","base_url":"https://media.example.com"},"admin-1")
        self.assertEqual(service["credential_mode"],"per-user")
        self.assertEqual(store.load_credentials(service["id"],"member-1"),{})
        with self.assertRaisesRegex(ValueError,"独立的 credentials API"):
            store.create_service({"name":"Inline","base_url":"https://inline.example.com","credentials":{"key":"bad"}},"admin-1")

    def test_user_credentials_are_isolated_and_encrypted(self):
        service=store.create_service({"name":"Family Media","base_url":"https://family.internal","public_url":"https://family.example.com","visibility":"members"},"admin-1")
        store.save_credentials(service["id"],"member-1",{"api_key":"one"},"member-1")
        store.save_credentials(service["id"],"member-2",{"api_key":"two"},"member-2")
        self.assertEqual(store.load_credentials(service["id"],"member-1"),{"api_key":"one"})
        self.assertEqual(store.load_credentials(service["id"],"member-2"),{"api_key":"two"})
        self.assertNotEqual(store.load_credentials(service["id"],"member-1"),store.load_credentials(service["id"],"member-2"))
        self.assertTrue(store.for_user(service,self.member)["credentials_configured"])
        self.assertFalse(store.for_user(service,self.guest)["credentials_configured"])

    def test_shared_credentials_are_explicit(self):
        service=store.create_service({"name":"Shared","base_url":"https://shared.internal","public_url":"https://shared.example.com","visibility":"members","credential_mode":"shared"},"admin-1")
        store.save_credentials(service["id"],"admin-1",{"api_key":"shared"},"admin-1")
        self.assertEqual(store.load_credentials(service["id"],"admin-1"),{"api_key":"shared"})
        self.assertEqual(store.load_credentials(service["id"],"member-1"),{"api_key":"shared"})
        self.assertTrue(store.for_user(service,self.member)["credentials_configured"])

    def test_default_visibility_and_no_secret_return(self):
        service=store.create_service({"name":"Admin Only","base_url":"https://admin.example.com"},"admin-1")
        store.save_credentials(service["id"],"admin-1",{"api_key":"not-returned"},"admin-1")
        result=store.list_services(self.admin)[0]
        self.assertEqual(result["visibility"],"admin")
        self.assertTrue(result["credentials_configured"])
        self.assertNotIn("credentials",result)
        self.assertEqual(store.load_credentials(service["id"],"admin-1"),{"api_key":"not-returned"})
        self.assertEqual(store.list_services(self.member),[])

    def test_member_visible_service_requires_public_url_and_hides_internal_host(self):
        with self.assertRaisesRegex(ValueError, "public_url"):
            store.create_service({
                "name": "Unsafe Public Service",
                "base_url": "https://internal-only.example.com",
                "visibility": "members",
            }, "admin-1")
        service = store.create_service({
            "name": "Safe Public Service",
            "base_url": "https://internal-only.example.com",
            "public_url": "https://public.example.com",
            "visibility": "members",
        }, "admin-1")
        member_view = store.get_service_for_user(service["id"], self.member)
        self.assertEqual(member_view["url"], "https://public.example.com")
        self.assertNotIn("internal-only.example.com", str(member_view))
        self.assertNotIn("allowed_groups", member_view)

    def test_member_payload_redacts_internal_fields(self):
        service=store.create_service({"name":"Photos","base_url":"https://internal.example.com","public_url":"https://photos.example.com","visibility":"members","settings":{"theme":"dark"}},"admin-1")
        result=store.list_services(self.member)[0]
        self.assertEqual(result["url"],"https://photos.example.com")
        self.assertNotIn("base_url",result); self.assertNotIn("settings",result); self.assertNotIn("created_by",result)

    def test_member_and_group_visibility(self):
        service=store.create_service({"name":"Family","base_url":"https://family.internal","public_url":"https://family.example.com","visibility":"members"},"admin-1")
        grouped=store.create_service({"name":"Group","base_url":"https://group.internal","public_url":"https://group.example.com","visibility":"groups","allowed_groups":["family"]},"admin-1")
        self.assertEqual(len(store.list_services(self.member)),2)
        self.assertTrue(store.can_access(grouped,self.member))
        self.assertFalse(store.can_access(grouped,self.guest))

    def test_settings_reject_nested_secret_fields(self):
        with self.assertRaisesRegex(ValueError,"敏感信息"):
            store.create_service({"name":"Bad","base_url":"https://bad.example.com","settings":{"nested":{"api_token":"x"}}},"admin-1")

    def test_encryption_key_is_required(self):
        service=store.create_service({"name":"Secret","base_url":"https://secret.example.com"},"admin-1")
        with patch.object(store.config,"SERVICE_ENCRYPTION_KEY",""):
            with self.assertRaisesRegex(ValueError,"SERVICE_ENCRYPTION_KEY"):
                store.save_credentials(service["id"],"admin-1",{"token":"private"},"admin-1")

    def test_switching_from_per_user_to_shared_removes_private_credentials(self):
        service = store.create_service({
            "name": "Mode Switch",
            "base_url": "https://mode-switch.example.com",
        }, "admin-1")
        store.save_credentials(service["id"], "member-1", {"password": "private-user-password"}, "member-1")
        store.update_service(service["id"], {"credential_mode": "shared", "confirm_credentials_reset": True}, "admin-1")
        self.assertEqual(store.load_credentials(service["id"], "member-1"), {})
        self.assertFalse(store.for_user(service, self.member)["credentials_configured"])

    def test_switching_from_shared_to_per_user_clears_shared_credentials(self):
        service=store.create_service({"name":"Shared","base_url":"https://switch.example.com","credential_mode":"shared"},"admin-1")
        store.save_credentials(service["id"],"admin-1",{"token":"shared"},"admin-1")
        store.update_service(service["id"],{"credential_mode":"per-user", "confirm_credentials_reset": True},"admin-1")
        self.assertEqual(store.load_credentials(service["id"],"member-1"),{})



    def test_docker_adapter_uses_shared_socket_mode_and_local_sentinel(self):
        service = store.create_service({
            "name": "NAS Docker",
            "base_url": "docker://local",
            "adapter_id": "docker",
        }, "admin-1")
        self.assertEqual(service["credential_mode"], "shared")
        self.assertEqual(service["url"], "")
        with self.assertRaisesRegex(ValueError, "docker://local"):
            store.create_service({
                "name": "Remote Docker",
                "base_url": "https://docker.example.com",
                "adapter_id": "docker",
            }, "admin-1")

    def test_unknown_adapter_and_group_without_members(self):
        with self.assertRaisesRegex(ValueError,"未知的 integration adapter"):
            store.create_service({"name":"Unknown","base_url":"https://unknown.example.com","adapter_id":"no-such-adapter"},"admin-1")
        with self.assertRaises(ValueError):
            store.create_service({"name":"No Group","base_url":"https://nogroup.internal","public_url":"https://nogroup.example.com","visibility":"groups"},"admin-1")

class RuntimeAdapterTests(unittest.TestCase):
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
        store._COLLECTION_STATUS.clear()
        store._COLLECTION_EVENTS.clear()
        self.admin = {"id": "admin-1", "role": "admin", "groups": ["nas-admins"]}
        self.member = {"id": "member-1", "role": "member", "groups": ["family"]}

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_qbittorrent_summary_uses_only_display_safe_fields(self):
        result = _qbit_summary(
            {"dl_info_speed": 1000, "up_info_speed": 200, "free_space_on_disk": 4096},
            [
                {"name": "Movie A", "state": "downloading", "progress": 0.5, "hash": "secret-hash"},
                {"name": "Movie B", "state": "uploading", "progress": 1.0, "hash": "another-hash"},
            ],
        )
        self.assertEqual(result["counts"]["downloading"], 1)
        self.assertEqual(result["counts"]["seeding"], 1)
        self.assertNotIn("hash", result["recent"][0])

    def test_subsonic_auth_uses_api_key_without_password(self):
        params = _subsonic_params({"username": "family", "api_key": "private-key"})
        self.assertEqual(params["apiKey"], "private-key")
        self.assertNotIn("p", params)
        self.assertNotIn("password", params)
        self.assertNotIn("u", params)

    def test_qbittorrent_accepts_current_and_legacy_success_responses(self):
        self.assertTrue(_qbit_login_succeeded(204, ""))
        self.assertTrue(_qbit_login_succeeded(200, "Ok."))
        self.assertFalse(_qbit_login_succeeded(401, "Fails."))
        self.assertFalse(_qbit_login_succeeded(200, "Fails."))

    def test_subsonic_password_uses_salted_token_not_plaintext(self):
        params = _subsonic_params({"username": "family", "password": "private-password"})
        self.assertIn("s", params)
        self.assertIn("t", params)
        self.assertNotIn("p", params)
        self.assertNotIn("password", params)


    def test_collection_activity_tracks_transitions_and_acl(self):
        visible = store.create_service({"name": "Family Media", "base_url": "http://media.internal",
                                        "public_url": "https://media.example", "adapter_id": "jellyfin",
                                        "visibility": "members"}, self.admin["id"])
        hidden = store.create_service({"name": "Admin Media", "base_url": "http://admin.internal",
                                       "adapter_id": "jellyfin"}, self.admin["id"])
        store.record_collection_status(visible["id"], visible["revision"], {"state": "healthy", "status_code": 200}, user_id=self.member["id"])
        # Repeating the same state is coalesced instead of filling the activity feed.
        store.record_collection_status(visible["id"], visible["revision"], {"state": "healthy", "status_code": 200}, user_id=self.member["id"])
        store.record_collection_status(visible["id"], visible["revision"], {"state": "unreachable", "status_code": 503}, user_id=self.member["id"])
        store.record_collection_status(hidden["id"], hidden["revision"], {"state": "healthy", "status_code": 200}, user_id=self.admin["id"])
        store.record_collection_status(visible["id"], visible["revision"], {"state": "credentials_required"}, user_id=self.admin["id"])

        member_events = store.collection_activity(self.member, visible_services=store.list_services(self.member))
        self.assertEqual(len(member_events), 2)
        self.assertTrue(all("Admin Media" not in event["title"] for event in member_events))
        self.assertEqual(member_events[0]["tone"], "warn")
        self.assertEqual(store.get_service_for_user(visible["id"], self.member)["health"]["last_collection"]["state"], "unreachable")
        self.assertEqual(store.get_service_for_user(visible["id"], self.admin)["health"]["last_collection"]["state"], "credentials_required")
        self.assertNotIn("last_collection", store.get_service(visible["id"])["health"])
        self.assertFalse(any("unreachable" in e["title"] or e["tone"] == "warn" for e in store.collection_activity(self.admin)))
        self.assertEqual(store.collection_activity(self.member, limit=1,
                                                   visible_services=store.list_services(self.member))[0]["tone"], "warn")
class DetectorSafetyTests(unittest.TestCase):
    def test_url_normalization(self):
        self.assertEqual(detector.normalize_service_url("http://nas.lan:8080/"),"http://nas.lan:8080")
        self.assertEqual(detector.normalize_service_url("https://media.example.com/path/"),"https://media.example.com/path")

    def test_rejects_unsafe_urls(self):
        for url in ("file:///etc/passwd","ftp://host/path","https://user:pass@example.com","https://example.com/?token=x","http://127.0.0.1:8000","http://169.254.169.254/latest/meta-data","http://metadata.google.internal"):
            with self.subTest(url=url), self.assertRaises(ValueError): detector.normalize_service_url(url)

    def test_manifest_registry_is_copy_safe(self):
        manifests=registry.list_manifests()
        self.assertIn("generic-http",{item["id"] for item in manifests})
        manifests[0]["name"]="tampered"
        self.assertNotEqual(registry.get_manifest("generic-http")["name"],"tampered")

    def test_plugin_registry_is_versioned_duplicate_safe_and_copy_safe(self):
        manifest = registry.get_manifest("generic-http")
        self.assertEqual(manifest["schema_version"], 1)
        plugin = IntegrationPlugin("custom-http", {
            **manifest,
            "id": "custom-http",
            "name": "Custom HTTP",
        })
        plugins = PluginRegistry([plugin])
        self.assertEqual(plugins.ids(), {"custom-http"})
        public = plugins.manifests()[0]
        public["name"] = "tampered"
        self.assertEqual(plugins.get("custom-http").public_manifest()["name"], "Custom HTTP")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            plugins.register(plugin)

    def test_plugin_manifest_rejects_malformed_contract(self):
        manifest = registry.get_manifest("generic-http")
        for field, value in (
            ("name", ""),
            ("capabilities", []),
            ("default_widgets", [""]),
            ("credential_modes", ["unsupported"]),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                IntegrationPlugin("bad-plugin", {**manifest, "id": "bad-plugin", field: value})

    def test_plugin_manifest_normalizes_strings_and_validates_default_mode(self):
        manifest = registry.get_manifest("generic-http")
        plugin = IntegrationPlugin("custom-http", {
            **manifest,
            "id": "custom-http",
            "name": "  Custom HTTP  ",
            "credential_modes": ["per-user", "shared"],
            "default_credential_mode": "shared",
        })
        self.assertEqual(plugin.public_manifest()["name"], "Custom HTTP")
        self.assertEqual(plugin.public_manifest()["default_credential_mode"], "shared")
        with self.assertRaisesRegex(ValueError, "default_credential_mode"):
            IntegrationPlugin("invalid-mode", {
                **manifest,
                "id": "invalid-mode",
                "default_credential_mode": "unsupported",
            })

    def test_runtime_handlers_cover_registered_runtime_adapters(self):
        from app.integrations import runtime
        for adapter in ("jellyfin", "qbittorrent", "opensubsonic", "aria2", "webmusic", "es-de", "docker", "dockcg", "metax", "generic-http", "rest-http"):
            with self.subTest(adapter=adapter):
                self.assertIn(adapter, runtime._COLLECTOR_HANDLERS)

    def test_runtime_registry_is_explicit_and_manifest_independent(self):
        from app.integrations.plugin_registry import RuntimeAdapterRegistry

        adapters = RuntimeAdapterRegistry()

        async def collector(service, user_id, revision):
            return {"state": "ready"}

        adapters.register("trusted-http", collector)
        self.assertIs(adapters.get("trusted-http"), collector)
        self.assertEqual(adapters.ids(), {"trusted-http"})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            adapters.register("trusted-http", collector)
        with self.assertRaisesRegex(TypeError, "callable"):
            adapters.register("not-callable", object())

    def test_manifest_default_widgets_have_versioned_schema_and_capabilities_align(self):
        for manifest in registry.list_manifests():
            with self.subTest(adapter=manifest["id"]):
                defaults = set(manifest["default_widgets"])
                definitions = {item["id"]: item for item in manifest["widget_definitions"]}
                self.assertEqual(manifest["widget_schema_version"], 1)
                self.assertEqual(defaults, set(definitions))
                for widget_id, definition in definitions.items():
                    self.assertEqual(definition["schema_version"], 1)
                    self.assertTrue(definition["renderer"])
                    self.assertTrue(definition["data_fields"])
                    self.assertTrue(definition["states"])
                for widgets in manifest["capability_widgets"].values():
                    self.assertTrue(set(widgets).issubset(defaults))


if __name__=="__main__": unittest.main()
