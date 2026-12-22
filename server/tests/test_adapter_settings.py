"""ES-DE registry/write contracts without a configured game library."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from app import auth, config, main
from app.integrations import store
from app.integrations.adapter_settings import validate_settings


class AdapterSettingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = folder / "settings.sqlite3"
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=self.db, PANEL_PUBLIC_ORIGIN="https://panel.test",
                                         ESDE_ROOT=""))
        self.admin = {"id": "a" * 64, "role": "admin"}
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.enterContext(patch.object(auth, "session_user", return_value=self.admin))
        self.enterContext(patch("app.integrations.esde._roots",
                                side_effect=AssertionError("settings validation should not inspect an ES-DE library")))
        await main.startup()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test",
            headers={"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": self.admin["id"]},
        )
        self.addAsyncCleanup(self.client.aclose)

    async def post(self, **extra):
        return await self.client.post("/api/services", json={
            "name": "Mock ES-DE", "adapter_id": "es-de", "base_url": "https://game.example.test", **extra,
        })

    async def test_manifest_declares_optional_field_and_write_needs_no_library(self):
        response = await self.client.get("/api/integrations")
        integrations = {entry["id"]: entry for entry in response.json()["integrations"]}
        self.assertEqual(integrations["es-de"]["settings_schema"], {
            "type": "object", "additionalProperties": True,
            "properties": {"library_subdir": {"type": "string", "minLength": 1, "maxLength": 240,
                                                "format": "relative-posix-directory", "default": "."},
                            "timezone": {"type": "string", "minLength": 1, "maxLength": 64,
                                         "default": "system",
                                         "description": "每日推荐使用的 IANA 时区；默认跟随容器系统时区"}},
        })
        self.assertEqual(integrations["rest-http"]["settings_schema"], {
            "type": "object", "additionalProperties": False,
            "properties": {
                "path": {"type": "string", "pattern": r"^/[A-Za-z0-9._~/-]{0,255}$", "default": "/"},
                "access_mode": {"type": "string", "enum": ["public", "bearer", "basic"], "default": "public"},
                "authelia_groups": {"type": "array", "maxItems": 32, "items": {"type": "string", "minLength": 1, "maxLength": 128}},
                "mapping": {"type": "object", "maxProperties": 16,
                            "additionalProperties": {"type": "string", "pattern": r"^\$\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){0,7}$"}},
            },
        })
        self.assertNotIn("settings_schema", integrations["jellyfin"])
        for extra, expected in (
            ({}, {}),
            ({"settings": None}, {}),
            ({"settings": {"library_subdir": ".", "ui": {"layout": "legacy"}}},
             {"library_subdir": ".", "ui": {"layout": "legacy"}}),
            ({"settings": {"library_subdir": "游戏/街机 2026"}}, {"library_subdir": "游戏/街机 2026"}),
            ({"settings": {"library_subdir": "a" * 240}}, {"library_subdir": "a" * 240}),
        ):
            response = await self.post(**extra)
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.json()["service"]["settings"], expected)

    async def test_esde_timezone_is_optional_but_validated(self):
        for value in ("system", "Asia/Shanghai", "UTC"):
            response = await self.post(settings={"timezone": value})
            self.assertEqual(response.status_code, 201, response.text)
        for value in ("", "Not/AZone", 0, True):
            with self.subTest(value=value):
                response = await self.post(settings={"timezone": value})
                self.assertEqual((response.status_code, response.json()["error"]), (400, "invalid_service"))

    async def test_invalid_explicit_paths_reject_before_create_or_update(self):
        service = (await self.post(settings={"library_subdir": "games"})).json()["service"]
        url = "/api/services/" + service["id"]
        for value in (0, True, [], {}, None, "", "   ", " games ", "/games", "C:/games",
                      "game\\arcade", "games/../arcade", "game\narcade", "a" * 241):
            with self.subTest(value=value):
                invalid = {"settings": {"library_subdir": value}}
                response = await self.post(**invalid)
                self.assertEqual((response.status_code, response.json()["error"]), (400, "invalid_service"))
                response = await self.client.patch(url, json={**invalid, "revision": service["revision"]})
                self.assertEqual((response.status_code, response.json()["error"]), (400, "invalid_service"))
                self.assertEqual(store.get_service(service["id"]), service)
        self.assertEqual(len(store.list_services(self.admin)), 1)

    async def test_legacy_data_is_readable_and_metadata_edits_do_not_revalidate_it(self):
        service = (await self.post()).json()["service"]
        url = "/api/services/" + service["id"]
        legacy = {"library_subdir": 123, "ui": {"layout": "legacy"}, "authelia_groups": ["family"]}
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE services SET settings_json = ? WHERE id = ?", (json.dumps(legacy), service["id"]))
        self.assertEqual((await self.client.get(url)).json()["service"]["settings"], legacy)
        renamed = await self.client.patch(url, json={"name": "Renamed", "revision": service["revision"]})
        self.assertEqual(renamed.status_code, 200)
        record = renamed.json()["service"]
        self.assertEqual(record["settings"], legacy)
        repaired = await self.client.patch(url, json={"revision": record["revision"], "settings": {
            **legacy, "library_subdir": "new/library",
        }})
        self.assertEqual(repaired.status_code, 200)
        self.assertEqual(repaired.json()["service"]["settings"], {**legacy, "library_subdir": "new/library"})
        cleared = await self.client.patch(url, json={"settings": None})
        self.assertEqual(cleared.json()["service"]["settings"], {})

    async def test_switching_to_esde_validates_effective_fields_instead_of_accepting_inert_values(self):
        created = await self.post(adapter_id="generic-http", settings={"library_subdir": 123, "theme": "dark"})
        self.assertEqual(created.status_code, 201)
        service = created.json()["service"]
        url = "/api/services/" + service["id"]
        response = await self.client.patch(url, json={"adapter_id": "es-de", "confirm_credentials_reset": True})
        self.assertEqual((response.status_code, response.json()["error"]), (400, "invalid_service"))
        self.assertEqual(store.get_service(service["id"]), service)
        response = await self.client.patch(url, json={"adapter_id": "es-de", "confirm_credentials_reset": True,
                                                      "settings": {"library_subdir": ".", "theme": "dark"}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["service"]["settings"], {"library_subdir": ".", "theme": "dark"})


class RestConnectorSettingTests(unittest.TestCase):
    def test_accepts_only_get_style_path_and_bounded_json_mapping(self):
        self.assertEqual(
            validate_settings("rest-http", {
                "path": "/api/system",
                "mapping": {"cpu": "$.cpu.percent", "name": "$.service.name"},
            }),
            {"path": "/api/system", "mapping": {"cpu": "$.cpu.percent", "name": "$.service.name"}},
        )

    def test_keeps_only_valid_provision_groups_with_rest_metrics(self):
        self.assertEqual(validate_settings("rest-http", {"mapping": {"cpu": "$.cpu"}, "authelia_groups": ["family", "family"]}),
                         {"path": "/", "mapping": {"cpu": "$.cpu"}, "authelia_groups": ["family"]})
        for groups in ("family", ["family\nadmin"], [" "], [1], ["x"] * 33):
            with self.assertRaises(ValueError):
                validate_settings("rest-http", {"authelia_groups": groups})

    def test_rejects_paths_and_expressions_that_could_escape_contract(self):
        invalid = (
            {"access_mode":"custom-header"},
            {"path": "https://other.example/api", "mapping": {}},
            {"path": "/api", "mapping": {"x": "$[0].secret"}},
            {"path": "/api", "mapping": {"x": "$.a.b.c.d.e.f.g.h.i"}},
            {"path": "/api", "mapping": {str(i): "$.x" for i in range(17)}},
            {"path": "/api", "mapping": {"bad.key": "$.x"}},
        )
        for settings in invalid:
            with self.subTest(settings=settings):
                with self.assertRaises(ValueError):
                    validate_settings("rest-http", settings)
