"""Two admin tabs, actual settings/grant HTTP and SQLite; synthetic downloader and weather."""
import asyncio
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from app import auth, config, main, runtime_settings, shared_downloads
from app.integrations import runtime, store
from app.sampling import coordinator
from tools import panel_backup


class SettingsConcurrency(unittest.IsolatedAsyncioTestCase):
    path = "/api/runtime-settings"

    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.url = "https://panel.test"
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root/"db", SESSION_SECRET="x"*48,
            SERVICE_ENCRYPTION_KEY="y"*48, PANEL_PUBLIC_ORIGIN=self.url, DOWNLOAD_ACTIVITY_BACKGROUND=False))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        auth.initialize_store(); store.initialize_store(); runtime_settings.initialize_store()
        self.addCleanup(setattr, runtime_settings, "_CACHE", None)
        self.addCleanup(setattr, runtime_settings, "_OVERRIDES", set())
        self.admin = {"id": "a"*64, "role": "admin", "groups": []}
        self.headers = {"cookie": auth.SESSION_COOKIE+"="+auth.create_session(self.admin, ""),
                        "origin": self.url, "X-NAS-User-ID": self.admin["id"]}
        self.panel = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url=self.url)
        self.addAsyncCleanup(self.panel.aclose)

    async def snapshot(self):
        response = await self.panel.get(self.path, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def put(self, revision, values, **extra):
        return await self.panel.put(self.path, headers=self.headers,
            json={"settings": values, "expected_revision": revision, **extra})

    async def test_old_tab_weather_save_does_not_retire_an_offline_grant_or_event(self):
        before = await self.snapshot()
        self.assertFalse(before["settings"]["DOWNLOAD_ACTIVITY_BACKGROUND"])
        enabled = await self.put(before["revision"], {"DOWNLOAD_ACTIVITY_BACKGROUND": True})
        self.assertEqual(enabled.status_code, 200, enabled.text)
        sid = store.create_service({"adapter_id":"qbittorrent","credential_mode":"shared","name":"shared",
            "visibility":"admin","base_url":"https://downloads.test","public_url":"https://ui.test"}, self.admin["id"])["id"]
        store.save_credentials(sid, self.admin["id"], {"username":"fixture","password":"fixture"}, self.admin["id"])
        service = store.get_service(sid)
        grant_path = f"/api/services/{sid}/shared-download-observation"
        headers = self.headers | {"X-NAS-Service-Revision": str(service["revision"])}
        view = (await self.panel.get(grant_path, headers=headers)).json()["view"]
        granted = await self.panel.put(grant_path, headers=headers, json={"enabled": True, "expected": None, "view": view})
        self.assertEqual(granted.status_code, 200, granted.text)
        grant = granted.json()["grant"]
        [ticket] = shared_downloads.grants()
        done = False
        async def fake_client(base, **kw):
            def respond(req):
                return (httpx.Response(204) if req.url.path.endswith("/auth/login") else
                        httpx.Response(200, json={"full_update":True,"server_state":{},"torrents":{
                            "d"*40:{"state":"uploading" if done else "downloading","progress":1 if done else .8}}}))
            return httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch.object(runtime, "upstream_client", side_effect=fake_client):
            await shared_downloads.observe(ticket); done = True; await shared_downloads.observe(ticket)

        def counts():
            with auth._db(read_only=True) as db:
                return [db.execute("SELECT count(*) FROM "+t).fetchone()[0] for t in
                        ("panel_shared_download_grants", "panel_shared_download_events")]
        self.assertEqual(counts(), [1, 1])
        # Old, whole-form browser bundle is denied even if it sends stale 'false'.
        old = await self.panel.put(self.path, headers=self.headers, json={"settings": before["settings"]})
        self.assertEqual(old.status_code, 428)
        # Even confirming with an obsolete whole-form revision cannot delete anything.
        self.assertEqual((await self.put(before["revision"], before["settings"], confirm_download_revoke=True)).status_code, 409)
        # Modern A submits ONLY the changed city. It merges with B's unrelated update.
        weather = await self.put(before["revision"], {"WEATHER_CITY":"New City"})
        self.assertEqual(weather.status_code, 200, weather.text)
        self.assertTrue(weather.json()["settings"]["DOWNLOAD_ACTIVITY_BACKGROUND"])
        self.assertEqual(grant, (await self.panel.get(grant_path, headers=headers)).json()["grant"])
        self.assertEqual(counts(), [1, 1])
        rev = weather.json()["revision"]
        reset = await self.panel.post(self.path+"/reset", headers=self.headers, json={"expected_revision":rev})
        self.assertEqual(reset.json()["error"], "confirm_download_revoke")
        denied = await self.put(rev, {"DOWNLOAD_ACTIVITY_BACKGROUND":False}, confirm_download_revoke="true")
        self.assertEqual((denied.status_code, denied.json()["error"]), (409, "confirm_download_revoke"))
        self.assertEqual(counts(), [1, 1])
        # No changes persisted from either rejected write. An intentional confirmed reset clears both.
        self.assertEqual((await self.snapshot())["revision"], rev)
        result = await self.panel.post(self.path+"/reset", headers=self.headers,
                                       json={"expected_revision":rev, "confirm_download_revoke":True})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertFalse(result.json()["settings"]["DOWNLOAD_ACTIVITY_BACKGROUND"])
        self.assertEqual(counts(), [0, 0])
        self.assertEqual((await self.put(rev, {"DOWNLOAD_ACTIVITY_BACKGROUND":True})).status_code, 409)

    async def test_same_field_conflict_persists_over_restart_and_aba(self):
        base = await self.snapshot(); first = await self.put(base["revision"], {"WEATHER_CITY":"A"})
        second = await self.put(first.json()["revision"], {"WEATHER_CITY":base["settings"]["WEATHER_CITY"]})
        self.assertGreater(second.json()["revision"], first.json()["revision"])
        runtime_settings.initialize_store()
        self.assertEqual((await self.put(base["revision"], {"WEATHER_CITY":"B"})).status_code, 409)
        self.assertEqual((await self.snapshot())["revision"], second.json()["revision"])
        wrong_user = self.headers | {"X-NAS-User-ID":"different"}
        self.assertEqual((await self.panel.get(self.path, headers=wrong_user)).status_code,409)

    async def test_additive_clock_migrates_legacy_overrides_and_survives_sqlite_backup(self):
        # Simulate a pre-clock database, not a new installation with generated rows.
        with auth._db() as db:
            db.execute("DROP TABLE panel_runtime_setting_versions")
            db.execute("INSERT INTO panel_runtime_settings VALUES (?,?,?,?)", ("WEATHER_CITY", '"Legacy"', 1, "operator"))
        def verify_copy(suffix):
            import sqlite3
            from contextlib import closing
            copy = config.AUTH_DB_PATH.with_suffix(suffix)
            with auth._db(read_only=True) as src, closing(sqlite3.connect(copy)) as dest:
                src.backup(dest)
            panel_backup._verify_sqlite(copy, check_restore_compatibility=True)
            return copy
        verify_copy(".before")
        runtime_settings.initialize_store()
        legacy = await self.snapshot()
        self.assertEqual((legacy["revision"], legacy["settings"]["WEATHER_CITY"]), (0, "Legacy"))
        edited = await self.put(0, {"WEATHER_CITY":"Modern"})
        self.assertEqual(edited.status_code, 200, edited.text)
        with patch.object(config,"AUTH_DB_PATH",verify_copy(".after")):
            runtime_settings.initialize_store()
            restored = await self.snapshot()
            self.assertEqual((restored["revision"], restored["settings"]["WEATHER_CITY"]), (1, "Modern"))
            self.assertEqual((await self.put(0, {"WEATHER_CITY":"stale"})).status_code, 409)

    async def test_read_failure_is_not_an_editable_defaults_response(self):
        # Public settings must read the durable row, not use a previous in-memory value.
        with auth._db() as db:
            db.execute("INSERT INTO panel_runtime_settings VALUES ('WEATHER_LAT','broken-json',0,'test')")
        res = await self.panel.get(self.path, headers=self.headers)
        self.assertEqual(res.status_code, 503)
        self.assertNotIn("settings", res.json())
        self.assertEqual((await self.put(0, {"WEATHER_CITY":"B"})).status_code,503)

    async def test_late_weather_results_and_retry_deadlines_are_generation_bound(self):
        state = coordinator()
        for idx, late_value in enumerate(({"city":"old"}, None)):
            with self.subTest(late_value=late_value):
                state.invalidate_sample("weather")
                started, release = threading.Event(), threading.Event()
                def old_fetch():
                    started.set(); release.wait(4); return late_value
                def observe(reader):
                    return state.observe("weather", reader, 600, stale_for=1800)
                old = asyncio.create_task(observe(old_fetch))
                try:
                    self.assertTrue(await asyncio.to_thread(started.wait, 2))
                    snap = await self.snapshot()
                    result = await self.put(snap["revision"], {"WEATHER_CITY": f"New City {idx}"})
                    self.assertEqual(result.status_code, 200, result.text)
                    # New requests must start separate work despite the outstanding old request.
                    fresh = await observe(lambda: {"city":f"New City {idx}"})
                    self.assertEqual(fresh.data, {"city":f"New City {idx}"})
                finally:
                    release.set(); await old
                self.assertNotIn("weather", state.observed_retries)
                self.assertEqual((await observe(lambda: self.fail("Unexpected re-fetch"))).data, fresh.data)
