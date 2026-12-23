"""OpenSubsonic artwork with synthetic identities, SQLite and mocked upstream."""
from base64 import b64decode
from collections import OrderedDict
from hashlib import md5
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from app import auth, config, main
from app.integrations import runtime, store, subsonic_covers

COVER = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGMQlHT6DwACFwFsRQllCQAAAABJRU5ErkJggg==")
ART = "al-local-mock-1"
TRACK_ART = "track-local-mock-1"
PRIVATE_BASE = "https://music.internal.test/library"
PUBLIC = "https://music.example.test"


class SubsonicCoverRoutes(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root / "auth.db",
                                         SESSION_SECRET="synthetic-session-key-at-least-32-bytes",
                                         SERVICE_ENCRYPTION_KEY="synthetic-service-key-at-least-32-bytes"))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.enterContext(patch.object(runtime, "_CACHE", OrderedDict()))
        self.enterContext(patch.object(subsonic_covers, "_SCOPES", OrderedDict()))
        self.enterContext(patch("app.snapshot._host_snapshot", return_value={
            "system": {}, "monitor": {"cpu": [], "net": []}, "storage": {"pools": []}, "updates": None,
        }))
        await main.startup()
        self.admin = {"id": "a" * 64, "role": "admin"}
        self.first = {"id": "b" * 64, "role": "member"}
        self.second = {"id": "c" * 64, "role": "member"}
        self.tokens = {user["id"]: auth.create_session(user, "") for user in (self.admin, self.first, self.second)}
        self.service = self.add_service("Music")
        self.calls = []
        self.get_cover = httpx.Response(200, headers={"content-type": "image/png"}, content=COVER)
        self.on_cover = lambda: None
        self.accepted_art = {ART}
        self.playing = [
            {"username": "synthetic-user", "title": "Indexed", "albumId": "ordinary-album-id"},
            {"username": "synthetic-user", "title": "Not indexed", "albumId": "unknown-album", "coverArt": ART},
            {"username": "synthetic-user", "title": "Only a name", "album": "Album", "coverArt": ART},
            {"username": "another-user", "title": "Other session", "albumId": "ordinary-album-id"},
        ]

        async def handler(req):
            self.assertEqual(req.url.host, "music.internal.test")
            self.assertEqual(req.url.query, b"")
            self.assertEqual(req.method, "POST")
            self.assertTrue(req.url.path.startswith("/library/rest/"))
            method = req.url.path.rsplit("/", 1)[-1]
            form = {key: values[0] for key, values in parse_qs(req.content.decode()).items()}
            self.calls.append((method, form))
            reply = {"status": "ok"}
            if method == "getAlbumList2.view":
                reply["albumList2"] = {"album": [
                    {"name": "Album", "artist": "Artist", "id": "ordinary-album-id", "coverArt": ART},
                    {"name": "No artwork", "id": "ordinary-without-art"},
                    {"name": "Other provider format", "coverArt": "https://image.example.test/cover"},
                ]}
            if method == "getNowPlaying.view":
                reply["nowPlaying"] = {"entry": self.playing}
            if method == "getCoverArt.view":
                self.assertIn(form["id"], self.accepted_art)
                self.assertEqual(form["size"], "480")
                self.on_cover()
                # Return a new response because the same fixture can be read again.
                return httpx.Response(self.get_cover.status_code, headers=self.get_cover.headers, content=self.get_cover.content)
            return httpx.Response(200, json={"subsonic-response": reply})

        async def client(base, **options):
            self.assertEqual(base, PRIVATE_BASE + "/rest")
            self.assertTrue(options["credentials"])
            if "limit" in options:
                self.assertEqual(options["limit"], 2 * 1024 * 1024)
            return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)

        self.transport = self.enterContext(patch.object(runtime, "upstream_client", side_effect=client))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test")
        self.addAsyncCleanup(self.client.aclose)

    def add_service(self, name, *, visibility="members", credential_mode="per-user"):
        service = store.create_service({"name": name, "base_url": PRIVATE_BASE, "public_url": PUBLIC,
                                        "adapter_id": "opensubsonic", "visibility": visibility,
                                        "credential_mode": credential_mode}, self.admin["id"])
        for user, api_key in ((self.first, "synthetic-first-api-key"), (self.second, "synthetic-second-api-key")):
            self.assertTrue(store.save_credentials(service["id"], user["id"], {"api_key": api_key}, user["id"]))
        return store.get_service(service["id"],self.first["id"])

    async def get(self, path, user=None):
        headers = {"cookie": f"{auth.SESSION_COOKIE}={self.tokens[user['id']]}"} if user else {}
        return await self.client.get(path, headers=headers)

    async def album_images(self, user=None, service=None):
        sid = (service or self.service)["id"]
        response = await self.get(f"/api/services/{sid}/data", user or self.first)
        self.assertEqual(response.status_code, 200, response.text)
        return response

    async def test_dashboard_and_service_summary_only_project_current_album_covers(self):
        panel = await self.get("/api/panel", self.first)
        self.assertEqual(panel.status_code, 200, panel.text)
        rows = panel.json()["music"]["instances"][0]["albums"]
        self.assertEqual([row["title"] for row in rows], ["Album", "No artwork", "Other provider format"])
        local = rows[0]["img"]
        self.assertRegex(local, fr"^/api/services/{self.service['id']}/media/os-[0-9a-f]{{64}}$")
        self.assertTrue(all("img" not in row for row in rows[1:]))
        for private in (ART, PRIVATE_BASE, "synthetic-first-api-key", "ordinary-album-id", "image.example.test"):
            self.assertNotIn(private, panel.text)
        summary = await self.album_images()
        self.assertEqual(summary.json()["data"]["recent_albums"][0]["img"], local)
        seen_before = len(self.calls)
        for _ in range(2):
            image = await self.get(local, self.first)
            self.assertEqual((image.status_code, image.content), (200, COVER))
            self.assertEqual(image.headers["content-type"], "image/png")
            self.assertEqual(image.headers["cache-control"], "no-store")
            self.assertEqual(image.headers["x-content-type-options"], "nosniff")
        self.assertEqual([method for method, _ in self.calls[seen_before:]], ["getCoverArt.view"] * 2)
        self.assertEqual(self.calls[-1][1]["apiKey"], "synthetic-first-api-key")
        self.assertNotIn("u", self.calls[-1][1])

    async def test_current_user_track_reuses_only_an_indexed_album_cover(self):
        store.save_credentials(self.service["id"], self.first["id"],
                               {"username": "synthetic-user", "password": "synthetic-password"}, self.first["id"])
        data = (await self.album_images()).json()["data"]
        local = data["recent_albums"][0]["img"]
        self.assertEqual([row["title"] for row in data["now"]], ["Indexed", "Not indexed", "Only a name"])
        self.assertEqual([row.get("img") for row in data["now"]], [local, None, None])
        self.assertNotIn("ordinary-album-id", str(data))
        self.assertEqual([method for method, _ in self.calls],
                         ["ping.view", "getAlbumList2.view", "getNowPlaying.view"])
        panel = (await self.get("/api/panel", self.first)).json()
        self.assertEqual(panel["music"]["instances"][0]["now"]["img"], local)
        draft = await runtime._opensubsonic(self.service, self.first["id"],
                                            {"username": "synthetic-user", "password": "draft"})
        self.assertTrue(all("img" not in row for row in draft["now"]))

    async def test_exact_current_track_cover_wins_and_uses_fixed_account_proxy(self):
        self.accepted_art.add(TRACK_ART)
        self.playing = [
            {"username": "another-user", "id": "foreign-item", "title": "First song", "coverArt": "foreign-cover"},
            {"username": "synthetic-user", "id": "current-item", "title": "First song",
             "type": "music", "coverArt": TRACK_ART, "albumId": "ordinary-album-id"},
            {"username": "synthetic-user", "id": "second-item", "title": "Second song", "coverArt": "second-cover"},
        ]
        store.save_credentials(self.service["id"], self.first["id"],
                               {"username": "synthetic-user", "password": "synthetic-password"}, self.first["id"])
        response = await self.album_images()
        data = response.json()["data"]
        self.assertEqual([item["title"] for item in data["now"]], ["First song", "Second song"])
        local = data["now"][0]["img"]
        self.assertNotEqual(local, data["recent_albums"][0]["img"])
        self.assertNotIn("img", data["now"][1])
        self.assertTrue(all(quoted not in response.text for quoted in (TRACK_ART, "foreign-cover", "second-cover", "current-item")))
        self.assertEqual([method for method, _ in self.calls],
                         ["ping.view", "getAlbumList2.view", "getNowPlaying.view"])
        self.assertEqual((await self.get("/api/panel", self.first)).json()["music"]["instances"][0]["now"]["img"], local)
        self.assertEqual((await self.get(local)).status_code, 401)
        self.assertEqual((await self.get(local, self.second)).status_code, 404)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual((await self.get(local, self.first)).content, COVER)
        self.assertEqual([method for method, _ in self.calls[3:]], ["getCoverArt.view"])
        self.assertEqual(self.calls[-1][1]["id"], TRACK_ART)
        self.assertEqual(self.calls[-1][1]["u"], "synthetic-user")
        # On the next valid collection, a missing song cover drops that grant even at the same revision.
        del self.playing[1]["coverArt"]
        current_service = store.get_service(self.service["id"],self.first["id"])
        refreshed = await runtime._opensubsonic(current_service, self.first["id"])
        self.assertEqual(refreshed["now"][0]["img"], data["recent_albums"][0]["img"])
        before = len(self.calls)
        self.assertEqual((await self.get(local, self.first)).status_code, 404)
        self.assertEqual(len(self.calls), before)
        # A collection for another named upstream account never borrows its prior account's current song.
        store.save_credentials(self.service["id"], self.first["id"],
                               {"username": "no-current-session", "password": "next-password"}, self.first["id"])
        before = len(self.calls)
        self.assertEqual((await self.get(local, self.first)).status_code, 404)
        self.assertEqual(len(self.calls), before)
        self.assertEqual((await self.album_images()).json()["data"]["now"], [])

    async def test_unconfirmed_track_cover_never_grants_a_foreign_or_name_match(self):
        store.save_credentials(self.service["id"], self.first["id"],
                               {"username": "synthetic-user", "password": "synthetic-password"}, self.first["id"])
        service = store.get_service(self.service["id"],self.first["id"])
        base = {"username": "synthetic-user", "id": "recorded-song", "title": "Local song", "album": "Album"}
        for override in ({"id": None, "coverArt": TRACK_ART}, {"coverArt": None},
                         {"coverArt": "https://image.example.test/song"}, {"isVideo": True, "coverArt": TRACK_ART},
                         {"isDir": True, "coverArt": TRACK_ART}):
            with self.subTest(fields=list(override)):
                self.playing = [{**base, **override}]
                data = await runtime._opensubsonic(service, self.first["id"])
                self.assertNotIn("img", data["now"][0])
        self.playing = [{**base, "coverArt": TRACK_ART}]
        draft = await runtime._opensubsonic(service, self.first["id"],
                                           {"username": "synthetic-user", "password": "draft-fixture"})
        self.assertNotIn("img", draft["now"][0])
        self.assertNotIn("getCoverArt.view", [method for method, _ in self.calls])

    def test_ambiguous_album_identity_does_not_select_an_arbitrary_cover(self):
        lookup = subsonic_covers.indexed_album_cover
        self.assertIsNone(lookup("same", [{"id": "same"}] * 2, [{"img": "first"}, {"img": "second"}]))
        self.assertIsNone(lookup(None, [{"id": None}], [{"img": "sample"}]))
        self.assertIsNone(lookup("no-artwork", [{"id": "no-artwork"}], [{}]))

    async def test_foreign_user_instance_version_and_unknown_id_do_not_reach_upstream(self):
        local = (await self.album_images()).json()["data"]["recent_albums"][0]["img"]
        other_service = self.add_service("Other")
        before = len(self.calls)
        self.assertEqual((await self.get(local)).status_code, 401)
        self.assertEqual((await self.get(local, self.second)).status_code, 404)
        self.assertEqual((await self.get(local.replace(self.service["id"], other_service["id"]), self.first)).status_code, 404)
        unknown = f"/api/services/{self.service['id']}/media/os-{'0' * 64}"
        self.assertEqual((await self.get(unknown, self.first)).status_code, 404)
        self.assertEqual((await self.get(local.rsplit("/", 1)[0] + "/" + ART, self.first)).status_code, 404)
        store.update_service(self.service["id"], {"visibility": "admin"}, self.admin["id"])
        self.assertEqual((await self.get(local, self.first)).status_code, 404)
        store.update_service(self.service["id"], {"visibility": "members"}, self.admin["id"])
        self.assertEqual((await self.get(local, self.first)).status_code, 404)
        self.assertEqual(len(self.calls), before)
        second = (await self.album_images(self.second)).json()["data"]["recent_albums"][0]["img"]
        self.assertNotEqual(second, local)
        self.assertEqual((await self.get(second, self.second)).status_code, 200)
        self.assertEqual(self.calls[-1][1]["apiKey"], "synthetic-second-api-key")

    async def test_shared_upstream_account_does_not_share_panel_media_ids(self):
        service = self.add_service("Shared", credential_mode="shared")
        first = (await self.album_images(self.first, service)).json()["data"]["recent_albums"][0]["img"]
        second = (await self.album_images(self.second, service)).json()["data"]["recent_albums"][0]["img"]
        self.assertNotEqual(first, second)
        before = len(self.calls)
        self.assertEqual((await self.get(first, self.second)).status_code, 404)
        self.assertEqual((await self.get(second, self.first)).status_code, 404)
        self.assertEqual(len(self.calls), before)
        self.assertEqual((await self.get(first, self.first)).status_code, 200)
        self.assertEqual((await self.get(second, self.second)).status_code, 200)
        self.assertEqual(self.calls[-1][1]["apiKey"], self.calls[-2][1]["apiKey"])

    async def test_session_or_service_revision_changed_during_read_drops_bytes(self):
        local = (await self.album_images()).json()["data"]["recent_albums"][0]["img"]
        self.on_cover = lambda: auth.revoke_session(self.tokens[self.first["id"]])
        response = await self.get(local, self.first)
        self.assertEqual((response.status_code, response.content), (401, b""))
        other = (await self.album_images(self.second)).json()["data"]["recent_albums"][0]["img"]

        def change_credentials():
            store.save_credentials(self.service["id"], self.second["id"], {"api_key": "replacement-fixture"}, self.second["id"])

        self.on_cover = change_credentials
        response = await self.get(other, self.second)
        self.assertEqual((response.status_code, response.content), (404, b""))

    async def test_invalid_images_unexpected_status_and_expiration_fail_closed(self):
        local = (await self.album_images()).json()["data"]["recent_albums"][0]["img"]
        for response in (
            httpx.Response(200, headers={"content-type": "image/svg+xml"}, content=b"unsupported image type"),
            httpx.Response(200, headers={"content-type": "image/png"}, content=b"not PNG"),
            httpx.Response(200, headers={"content-type": "image/png"}, content=COVER + b"x" * (2 * 1024 * 1024)),
            httpx.Response(401), httpx.Response(302, headers={"location": "https://other.example.test/cover"}),
        ):
            self.get_cover = response
            image = await self.get(local, self.first)
            self.assertEqual((image.status_code, image.content), (404, b""))
            self.assertNotIn("location", image.headers)
        before = len(self.calls)
        with patch("app.integrations.subsonic_covers.monotonic", return_value=10**12):
            self.assertEqual((await self.get(local, self.first)).status_code, 404)
        self.assertEqual(len(self.calls), before)

    async def test_salted_mode_preserves_existing_auth_and_drafts_do_not_issue_covers(self):
        draft = await runtime._opensubsonic(self.service, self.first["id"], {"api_key": "draft-fixture"})
        self.assertTrue(all("img" not in row for row in draft["recent_albums"]))
        self.assertFalse(subsonic_covers._SCOPES)
        store.save_credentials(self.service["id"], self.first["id"],
                               {"username": "synthetic-user", "password": "synthetic-password"}, self.first["id"])
        local = (await self.album_images()).json()["data"]["recent_albums"][0]["img"]
        self.assertEqual((await self.get(local, self.first)).status_code, 200)
        form = self.calls[-1][1]
        self.assertEqual(form["u"], "synthetic-user")
        self.assertEqual(form["t"], md5(("synthetic-password" + form["s"]).encode()).hexdigest())
        self.assertNotIn("password", form)
        self.assertNotIn("apiKey", form)

    async def test_allowlist_is_bounded_and_old_collections_cannot_replace_new_revision(self):
        with patch.object(subsonic_covers, "_SCOPE_LIMIT", 2):
            album = [{"name": "Fixture", "coverArt": ART}]
            version1, version2 = {"id": "example", "revision": 1}, {"id": "example", "revision": 2}
            project = subsonic_covers.project_media
            newest = project(version2, self.admin["id"], album, issue_covers=True)[0][0]["img"].rsplit("/", 1)[-1]
            self.assertNotIn("img", project(version1, self.admin["id"], album, issue_covers=True)[0][0])
            self.assertEqual(subsonic_covers.resolve_cover(version2, self.admin["id"], newest), ART)
            self.assertIsNone(subsonic_covers.resolve_cover(version1, self.admin["id"], newest))
            for user in (self.first, self.second):
                project(version2, user["id"], album * 20, issue_covers=True)
            self.assertEqual(len(subsonic_covers._SCOPES), 2)
            self.assertIsNone(subsonic_covers.resolve_cover(version2, self.admin["id"], newest))
