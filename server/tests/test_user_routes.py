"""Contract tests through FastAPI middleware and real isolated per-user storage."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from app import auth, config, main, profile
from app.integrations import store


class UserRouteContracts(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root / "auth.db", DATA_DIR=root / "data",
                          SESSION_SECRET="x" * 40, PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.enterContext(patch.object(profile, "BASE", root / "profiles"))
        await main.startup()
        self.users = [{"id": digit * 64, "role": "member", "groups": []} for digit in ("1", "2")]
        self.headers = [{"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": user["id"],
                         "cookie": f"{auth.SESSION_COOKIE}={auth.create_session(user, '')}"}
                        for user in self.users]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test")
        self.addAsyncCleanup(self.client.aclose)

    async def put_layout(self, index: int, payload, etag: str | None = None):
        headers = self.headers[index]
        if etag is None:
            etag = (await self.client.get("/api/layout", headers=headers)).headers["etag"]
        return await self.client.put("/api/layout", headers={**headers, "If-Match": etag}, json=payload)

    async def test_layout_preserves_empty_entries_and_extension_fields_without_cross_user_reads(self):
        body = {"groups": [{"id": "card", "extension": {"flags": [True, None]}}],
                "services": [], "rev": 7, "experiment": "retained"}
        self.assertEqual((await self.put_layout(0, body)).json(),
                         {"ok": True, "groups": 1, "services": 0})
        self.assertEqual((await self.client.get("/api/layout", headers=self.headers[0])).json(), body)
        self.assertEqual((await self.client.get("/api/layout", headers=self.headers[1])).json(),
                         {"groups": None, "services": None})
        empty = {"groups": [], "services": []}
        self.assertEqual((await self.put_layout(0, empty)).status_code, 200)
        self.assertEqual((await self.client.get("/api/layout", headers=self.headers[0])).json(), empty)

    async def test_new_layout_bindings_recheck_acl_before_save_without_discarding_old_pins(self):
        service = store.create_service({"name": "Video", "adapter_id": "jellyfin",
                          "base_url": "https://server.test", "public_url": "https://video.test",
                          "visibility": "members"}, "admin")
        group = {"id": "card", "widget": "posters", "serviceInstanceId": service["id"]}
        layout = {"groups": [group], "services": []}
        self.assertEqual((await self.put_layout(0, layout)).status_code, 200)
        store.update_service(service["id"], {"visibility": "admin"}, "admin")
        denied = await self.put_layout(1, layout)
        self.assertEqual((denied.status_code, denied.json()["error"]), (403, "layout_binding_unavailable"))
        self.assertIsNone((await self.client.get("/api/layout", headers=self.headers[1])).json()["groups"])
        renamed = {**group, "name": "Later"}
        self.assertEqual((await self.put_layout(0, {**layout, "groups": [renamed]})).status_code, 200)
        self.assertEqual((await self.put_layout(0, {**layout, "groups": [renamed, {**group, "id": "new"}]})).status_code, 403)

    async def test_personal_service_group_cannot_assign_or_expose_ungranted_services(self):
        service = store.create_service({"name": "Media", "adapter_id": "jellyfin",
                          "base_url": "https://nas.test", "visibility": "admin"}, "admin")
        group = {"id": "g-personal", "kind": "services", "name": "My picks", "serviceIds": [service["id"]]}
        payload = {"groups": [group], "services": []}
        self.assertEqual((await self.put_layout(0, payload)).status_code, 403)
        for bad in ({"bad": True}, [service["id"]] * 2, "one", ["https://outside.test"], [{}], ["x"] * 65):
            self.assertEqual((await self.put_layout(0, {**payload, "groups": [{**group, "serviceIds": bad}]})).status_code, 400)
        store.update_service(service["id"], {"visibility": "members", "public_url": "https://video.test"}, "admin")
        self.assertEqual((await self.put_layout(0, payload)).status_code, 200)
        self.assertIsNone((await self.client.get("/api/layout", headers=self.headers[1])).json()["groups"])
        store.update_service(service["id"], {"visibility": "admin"}, "admin")
        self.assertEqual((await self.put_layout(1, payload)).status_code, 403)
        self.assertEqual((await self.put_layout(0, {**payload, "groups": [{**group, "name": "Renamed"}]})).status_code, 200)
        self.assertEqual((await self.put_layout(0, {**payload, "groups": [{**group, "serviceIds": []}]})).status_code, 200)

    async def test_service_icons_require_admin_and_bundled_assets(self):
        admin = {"id": "a" * 64, "role": "admin", "groups": []}
        admin_headers = {"origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": admin["id"],
                         "cookie": f"{auth.SESSION_COOKIE}={auth.create_session(admin, '')}"}
        service = store.create_service({"name": "Icon", "base_url": "https://service.test", "icon": "film"}, admin["id"])
        endpoint = "/api/services/" + service["id"]
        self.assertEqual((await self.client.patch(endpoint, headers=self.headers[0], json={"icon": "music"})).status_code, 403)
        for invalid in ("constructor", "https://outside.test/icon", "<svg/>", "notBundled"):
            self.assertEqual((await self.client.patch(endpoint, headers=admin_headers, json={"icon": invalid})).status_code, 400)
        self.assertEqual((await self.client.patch(endpoint, headers=admin_headers, json={"icon": "music"})).status_code, 200)
        self.assertEqual(store.get_service(service["id"])["icon"], "music")
        # Legacy string remains when an admin changes only the display name.
        with store._connect() as db:
            db.execute("UPDATE services SET icon='oldIcon' WHERE id=?", (service["id"],))
            db.commit()
        self.assertEqual(store.update_service(service["id"], {"name": "Retitled"}, admin["id"])["icon"], "oldIcon")

    async def test_layout_rejects_wrong_shapes_without_overwriting(self):
        empty = {"groups": [], "services": []}
        self.assertEqual((await self.put_layout(0, empty)).status_code, 200)
        for body in ([], {"groups": [None], "services": []}, {"groups": [], "services": [], "rev": True},
                     {"groups": [{}] * 257, "services": []}, {"groups": [], "services": [{}] * 513}):
            with self.subTest(body_type=type(body).__name__):
                r = await self.put_layout(0, body)
                self.assertEqual(r.status_code, 400)
                self.assertEqual(r.json(), {"error": "groups/services required"})
        self.assertEqual((await self.client.get("/api/layout", headers=self.headers[0])).json(), empty)

    async def test_layout_cas_prevents_parallel_tabs_from_overwriting_each_other(self):
        path = "/api/layout"
        user = self.users[0]
        headers = self.headers[0]
        slot = await self.client.get(path, headers=headers)
        self.assertEqual(slot.headers["X-NAS-User-ID"], user["id"])
        self.assertEqual(slot.headers["Cache-Control"], "no-store")
        etag = slot.headers["etag"]
        left = {"groups": [{"id": "left"}], "services": []}
        right = {"groups": [{"id": "right"}], "services": []}
        first, second = await asyncio.gather(self.put_layout(0, left, etag), self.put_layout(0, right, etag))
        self.assertCountEqual([first.status_code, second.status_code], [200, 412])
        saved, other = (first, left) if first.status_code == 200 else (second, right)
        conflict = second if first.status_code == 200 else first
        self.assertEqual(conflict.json(), {"error": "layout_revision_conflict"})
        self.assertEqual(conflict.headers["etag"], saved.headers["etag"])
        self.assertEqual((await self.client.get(path, headers=headers)).json(), other)

        missing = await self.client.put(path, headers=headers, json=left)
        self.assertEqual(missing.status_code, 428)
        wildcard = await self.put_layout(0, left, "*")
        self.assertEqual(wildcard.status_code, 412)
        self.assertEqual((await self.client.get(path, headers=headers)).json(), other)
        self.assertEqual((await self.client.get(path, headers=self.headers[1])).json(),
                         {"groups": None, "services": None})

        new = await self.put_layout(0, {"groups": [], "services": []}, saved.headers["etag"])
        self.assertEqual(new.status_code, 200)
        self.assertNotEqual(new.headers["etag"], saved.headers["etag"])
        self.assertEqual((await self.client.get(path, headers=headers)).json(), {"groups": [], "services": []})

    async def test_legacy_layout_is_preserved_and_corruption_is_not_mistaken_for_empty(self):
        directory = config.DATA_DIR / "users" / self.users[0]["id"]
        directory.mkdir(parents=True)
        file = directory / "layout.json"
        legacy = {"groups": [{"id": "one", "span": "half"}], "services": [], "rev": 2}
        raw = json.dumps(legacy).encode()
        file.write_bytes(raw)
        path = "/api/layout"
        load = await self.client.get(path, headers=self.headers[0])
        self.assertEqual(load.json(), legacy)
        self.assertEqual(file.read_bytes(), raw)
        saved = await self.put_layout(0, {"groups": [], "services": []}, load.headers["etag"])
        self.assertEqual(saved.status_code, 200)
        self.assertNotEqual(saved.headers["etag"], load.headers["etag"])
        broken = b"{broken old file"
        file.write_bytes(broken)
        self.assertEqual((await self.client.get(path, headers=self.headers[0])).status_code, 500)
        self.assertEqual((await self.put_layout(0, legacy, saved.headers["etag"])).status_code, 500)
        self.assertEqual(file.read_bytes(), broken)

    async def test_malformed_and_non_json_values_are_not_echoed(self):
        for body in (b'{"payload":"form-data"', b'{"groups":[1e999]}', b'{"groups":["\\uD800"]}',
                     b'{"groups":' + b'[' * 17 + b'0' + b']' * 17 + b'}'):
            response = await self.client.put("/api/layout", headers=self.headers[0], content=body)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {"error": "invalid_json"})

    async def test_limits_apply_to_declared_and_streamed_bytes(self):
        r = await self.client.put("/api/profile/birth", headers=self.headers[0], content=b" " * 4097)
        self.assertEqual(r.status_code, 413)
        async def chunks():
            for _ in range(5):
                yield b" " * 1024
        r = await self.client.put("/api/profile/birth", headers=self.headers[0], content=chunks())
        self.assertNotIn("content-length", r.request.headers)
        self.assertEqual(r.status_code, 413)
        self.assertEqual(r.json(), {"error": "request_body_too_large"})
        r = await self.client.put("/api/layout", headers=self.headers[0], content=b" " * (256 * 1024 + 1))
        self.assertEqual(r.status_code, 413)

    async def test_birth_read_binds_user_and_stale_form_is_rejected(self):
        url = "/api/profile/birth"
        body = {"date": "2000-02-29", "hour": 0, "gender": "女", "sihua": "feixing"}
        initial = await self.client.get(url, headers=self.headers[0])
        self.assertEqual(initial.headers["X-NAS-User-ID"], self.users[0]["id"])
        self.assertFalse(initial.json()["configured"])
        self.assertEqual((await self.client.put(url, headers=self.headers[0], json=body)).status_code, 200)
        self.assertEqual((await self.client.get(url, headers=self.headers[0])).json(), {**body, "configured": True})
        stale = {**self.headers[1], "X-NAS-User-ID": initial.headers["X-NAS-User-ID"]}
        r = await self.client.put(url, headers=stale, json=body)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json(), {"error": "profile_user_mismatch"})
        self.assertFalse((await self.client.get(url, headers=self.headers[1])).json()["configured"])

    async def test_profile_does_not_coerce_invalid_hours_or_dates(self):
        url = "/api/profile/birth"
        body = {"date": "2000-02-29", "hour": 0, "gender": "女", "sihua": "feixing"}
        for update in ({"hour": True}, {"hour": 1.4}, {"hour": "5"}, {"hour": 13},
                       {"date": "2001-02-29"}, {"sihua": "unknown"}, {"gender": []}):
            with self.subTest(update=update):
                r = await self.client.put(url, headers=self.headers[0], json={**body, **update})
                self.assertEqual(r.status_code, 400)
                self.assertEqual(r.json()["error"], "invalid_birth_profile")
        self.assertFalse((await self.client.get(url, headers=self.headers[0])).json()["configured"])
