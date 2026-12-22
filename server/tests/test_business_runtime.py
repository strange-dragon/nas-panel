import unittest
from unittest.mock import patch
import httpx
from app.integrations import runtime

SID = "a" * 32
USER = "b" * 32
ITEM = "c" * 32
SERVICE = {"id": SID, "base_url": "https://jellyfin.test", "revision": 1, "visibility": "members"}

class BusinessRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_qbit_uses_full_account_sample_and_preserves_true_empty(self):
        requests = []
        body = None

        def handler(req):
            requests.append((req.method, req.url.path))
            if req.method == "POST":
                return httpx.Response(204)
            self.assertEqual(req.url.path, "/api/v2/sync/maindata")
            return httpx.Response(200, json=body)

        async def client(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))

        with patch.object(runtime, "upstream_client", side_effect=client):
            cred = {"username": "fixture", "password": "synthetic"}
            # A first full sync can omit the empty torrents map.
            body = {"full_update": True, "rid": 1, "server_state": {"dl_info_speed": 999}}
            empty = await runtime._qbittorrent(SERVICE, "user", cred)
            self.assertEqual(empty["state"], "healthy")
            self.assertEqual(empty["recent"], [])
            self.assertEqual(empty["visible_transfer"], {"active_count": 0, "download_speed": 0})
            body["torrents"] = {str(i): {"state": "pausedDL", "dlspeed": 1000} for i in range(8)}
            body["torrents"].update({"active": {"state": "downloading", "dlspeed": 40},
                                     "seed": {"state": "uploading", "dlspeed": 0}})
            active = await runtime._qbittorrent(SERVICE, "user", cred)
            self.assertEqual(len(active["recent"]), 8)
            self.assertEqual([row["status"] for row in active["recent"][:2]], ["downloading", "uploading"])
            self.assertEqual(active["counts"]["visible_torrents"], 10)
            self.assertEqual(active["visible_transfer"], {"active_count": 2, "download_speed": 40})
            for bad in ({}, {"full_update": False}, {"full_update": True, "torrents": []},
                        {"full_update": True, "torrents": {"row": {}}}):
                body = bad
                unavailable = await runtime._qbittorrent(SERVICE, "user", cred)
                self.assertEqual(unavailable["state"], "unhealthy")
                self.assertNotIn("visible_transfer", unavailable)
            self.assertEqual(requests, [("POST", "/api/v2/auth/login"), ("GET", "/api/v2/sync/maindata")] * 6)

    async def test_jellyfin_uses_account_scoped_queries_and_whitelisted_fields(self):
        seen = []
        async def handler(req):
            seen.append(req)
            route = req.url.path
            if route == "/System/Info/Public":
                return httpx.Response(200,json={"ServerName":"Test","Version":"10.10","ProductName":"Jellyfin","Id":SID})
            self.assertEqual(req.headers["authorization"].removeprefix('MediaBrowser Client="NAS Panel", Token="').removesuffix('"'), "secret")
            if route == "/Users/Me":
                return httpx.Response(200,json={"Id":USER,"Name":"Family"})
            self.assertEqual(route, f"/Users/{USER}/Items")
            query = req.url.params
            self.assertEqual((query["Fields"], query["EnableUserData"]), ("Overview", "true"))
            if query.get("Filters") == "IsPlayed":
                self.assertEqual((query["Limit"], query["SortBy"], query["SortOrder"]), ("1", "DatePlayed", "Descending"))
                return httpx.Response(200, json={"Items":[{"Id":"d"*32, "Name":"Older episode", "Type":"Episode",
                    "SeriesName":"My show", "ParentIndexNumber":2, "IndexNumber":7,
                    "UserData":{"Played": True, "LastPlayedDate":"2026-03-21T11:30:22Z"}}]})
            if query.get("Filters") != "IsResumable":
                self.assertIn("Episode", query["IncludeItemTypes"].split(","))
            return httpx.Response(200,json={"Items":[{"Id":ITEM,"Name":"Movie","ImageTags":{"Primary":"tag"},"UserData":{"PlayedPercentage":45},"Path":"/private"}],"TotalRecordCount":1})
        async def client(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(runtime, "upstream_client", side_effect=client), patch.object(runtime.store, "load_credentials", return_value={"token":"secret"}):
            result = await runtime._jellyfin(SERVICE, "user")
        self.assertEqual(result["account_state"], "ready")
        self.assertEqual(result["continue"]["progress"], 45)
        self.assertEqual(result["server"]["id"], SID)
        self.assertEqual(result["played_state"], "ready")
        self.assertEqual(result["last_completed"]["title"], "My show · S02E07 · Older episode")
        self.assertNotEqual(result["continue"]["id"], result["last_completed"]["id"])
        self.assertEqual(result["recent"][0]["img"], f"/api/services/{SID}/media/{ITEM}")
        self.assertNotIn("/private", str(result))
        self.assertNotIn("secret", str(result))

    async def test_jellyfin_recent_empty_is_independent_of_resume_network_failure(self):
        requests = []
        def handler(req):
            path = req.url.path
            if path == "/System/Info/Public":
                return httpx.Response(200, json={"ServerName": "Fixture", "Version": "10.10",
                                                 "ProductName": "Jellyfin", "Id": SID})
            if path == "/Users/Me":
                return httpx.Response(200, json={"Id": USER})
            self.assertEqual(path, f"/Users/{USER}/Items")
            requests.append(req.url.params.get("Filters"))
            if req.url.params.get("Filters") == "IsResumable":
                raise httpx.ReadTimeout("fixture", request=req)
            return httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})

        async def client(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))

        with patch.object(runtime, "upstream_client", side_effect=client):
            result = await runtime._jellyfin(SERVICE, "user", {"token": "synthetic"})
        self.assertCountEqual(requests, [None, "IsResumable", "IsPlayed"])
        self.assertEqual(result["account_state"], "partial")
        self.assertEqual(result["recent_state"], "ready")
        self.assertEqual(result["recent"], [])
        self.assertEqual(result["library"], {"media_items": 0})
        self.assertEqual(result["played_state"], "ready")
        self.assertIsNone(result["last_completed"])
        self.assertEqual(result["continue_state"], "unreachable")
        self.assertNotIn("continue", result)

    async def test_jellyfin_resume_survives_malformed_or_denied_recent_query(self):
        response = None
        def handler(req):
            path = req.url.path
            if path == "/System/Info/Public":
                return httpx.Response(200, json={"ServerName": "Fixture", "Version": "10.10",
                                                 "ProductName": "Jellyfin", "Id": SID})
            if path == "/Users/Me":
                return httpx.Response(200, json={"Id": USER})
            self.assertEqual(path, f"/Users/{USER}/Items")
            if req.url.params.get("Filters") == "IsResumable":
                return httpx.Response(200, json={"Items": [{"Id": ITEM, "Name": "Film",
                                                          "UserData": {"PlayedPercentage": 45}}]})
            return response

        async def client(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))

        with patch.object(runtime, "upstream_client", side_effect=client):
            for reply, state in ((httpx.Response(200, json={"Items": "not-a-list"}), "unavailable"),
                                 (httpx.Response(403), "auth_required")):
                with self.subTest(state=state):
                    response = reply
                    result = await runtime._jellyfin(SERVICE, "user", {"token": "synthetic"})
                    self.assertEqual(result["account_state"], "partial")
                    self.assertEqual(result["recent_state"], state)
                    self.assertNotIn("recent", result)
                    self.assertNotIn("library", result)
                    self.assertEqual(result["continue_state"], "ready")
                    self.assertEqual(result["continue"]["progress"], 45)

    async def test_draft_verification_never_reads_saved_credentials_or_writes_cache(self):
        service = {**SERVICE, "adapter_id":"jellyfin"}
        user = {"id":"draft-user","role":"member"}
        before = dict(runtime._CACHE)
        with patch.object(runtime, "_jellyfin", new_callable=unittest.mock.AsyncMock, return_value={"state":"healthy","account_state":"ready"}) as collector:
            with patch.object(runtime.store,"load_credentials",side_effect=AssertionError("no fallback")):
                self.assertEqual(await runtime.verify_draft_credentials(service,user,{"token":"draft"}),"verified")
            collector.assert_awaited_once_with(service,user["id"],{"token":"draft"})
            collector.return_value = {"state":"healthy","account_state":"invalid_credentials"}
            self.assertEqual(await runtime.verify_draft_credentials(service,user,{"token":"bad"}),"invalid_credentials")
        self.assertEqual(runtime._CACHE,before)

    async def test_artwork_requires_upstream_account_item_access(self):
        seen = []
        async def handler(req):
            seen.append(req.url.path)
            if req.url.path == "/Users/Me": return httpx.Response(200,json={"Id":USER})
            return httpx.Response(403)
        async def client(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(runtime, "upstream_client", side_effect=client), patch.object(runtime.store,"load_credentials",return_value={"token":"secret"}):
            image = await runtime.jellyfin_artwork(SERVICE, {"id":"user","role":"member"}, ITEM)
            self.assertIsNone(image)
            self.assertIsNone(await runtime.jellyfin_artwork(SERVICE, {"id":"user","role":"member"}, "../bad"))
        self.assertEqual(seen, ["/Users/Me", f"/Users/{USER}/Items/{ITEM}"])

    async def test_opensubsonic_empty_album_envelope_is_not_a_malformed_payload(self):
        seen = []
        fixture = {}
        def handler(req):
            method = req.url.path.rsplit("/", 1)[-1]
            seen.append(method)
            body = {"status": "ok"}
            if method == "getAlbumList2.view":
                body.update(fixture)
            return httpx.Response(200, json={"subsonic-response": body})

        async def client(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))

        with patch.object(runtime, "upstream_client", side_effect=client):
            for payload, state in (({"albumList2": {}}, "ready"), ({"albumList2": {"album": []}}, "ready"),
                                   ({}, "unavailable"), ({"albumList2": {"album": "broken"}}, "unavailable"),
                                   ({"albumList2": {"album": [{}]}}, "partial")):
                with self.subTest(payload=payload):
                    fixture = payload
                    seen.clear()
                    result = await runtime._opensubsonic(SERVICE, "user", {"api_key": "synthetic"})
                    self.assertEqual(seen, ["ping.view", "getAlbumList2.view"])
                    self.assertEqual(result["albums_state"], state)
                    self.assertEqual(result["recent_albums"], [])
                    self.assertEqual(result["counts"], {"recent_albums": 0} if state == "ready" else {})
                    self.assertEqual(result["now_state"], "unavailable")

    async def test_opensubsonic_single_endpoint_failure_preserves_other_authorized_section(self):
        fail = ""
        seen = []
        def handler(req):
            method = req.url.path.rsplit("/", 1)[-1]
            seen.append(method)
            if method == fail:
                raise httpx.ReadTimeout("synthetic timeout", request=req)
            body = {"status": "ok"}
            if method == "getAlbumList2.view":
                body["albumList2"] = {"album": [{"name": "Album", "artist": "Artist", "path": "/not-returned"}]}
            if method == "getNowPlaying.view":
                body["nowPlaying"] = {"entry": [{"username":"family", "title":"Mine"},
                                                {"username":"other", "title":"Not mine"}]}
            return httpx.Response(200, json={"subsonic-response": body})

        async def client(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))

        with patch.object(runtime, "upstream_client", side_effect=client):
            for failure in ("getNowPlaying.view", "getAlbumList2.view"):
                with self.subTest(failure=failure):
                    fail = failure
                    seen.clear()
                    result = await runtime._opensubsonic(SERVICE, "user", {"username": "family", "password": "fixture"})
                    self.assertEqual(seen, ["ping.view", "getAlbumList2.view", "getNowPlaying.view"])
                    if fail == "getNowPlaying.view":
                        self.assertEqual(result["albums_state"], "ready")
                        self.assertEqual(result["recent_albums"], [{"title": "Album", "artist": "Artist"}])
                        self.assertEqual(result["now_state"], "unavailable")
                        self.assertNotIn("now_playing", result["counts"])
                    else:
                        self.assertEqual(result["albums_state"], "unreachable")
                        self.assertNotIn("recent_albums", result["counts"])
                        self.assertEqual(result["now_state"], "ready")
                        self.assertEqual(result["now"], [{"title": "Mine", "artist": ""}])

    async def test_music_filters_other_users_and_key_mode_does_not_request_global_sessions(self):
        seen = []
        async def handler(req):
            method = req.url.path.rsplit("/",1)[-1]
            seen.append(method)
            b = {"status":"ok"}
            if method == "getNowPlaying.view":
                b["nowPlaying"] = {"entry":[{"username":"family","title":"Mine"},{"username":"other","title":"Private"}]}
            if method == "getAlbumList2.view":
                b["albumList2"] = {"album":[{"name":"Album","artist":"Artist"}]}
            return httpx.Response(200,json={"subsonic-response":b})
        async def client(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(runtime, "upstream_client", side_effect=client), patch.object(runtime.store,"load_credentials",return_value={"username":"family","password":"secret"}):
            result = await runtime._opensubsonic(SERVICE, "user")
        self.assertEqual(result["now"], [{"title":"Mine","artist":""}])
        seen.clear()
        with patch.object(runtime, "upstream_client", side_effect=client), patch.object(runtime.store,"load_credentials",return_value={"api_key":"secret"}):
            result = await runtime._opensubsonic(SERVICE, "user")
        self.assertEqual(result["now_state"], "unavailable")
        self.assertNotIn("getNowPlaying.view", seen)


    async def test_rest_http_maps_only_declared_json_scalars(self):
        seen = []
        def handler(req):
            seen.append(req)
            self.assertEqual(req.method, "GET")
            self.assertEqual(req.url.path, "/api/status")
            self.assertEqual(req.headers["Accept"], "application/json")
            return httpx.Response(200, json={
                "title": "NAS status", "cpu": 42, "memory": {"used": 3},
                "secret": {"token": "must-not-leak"},
            })

        async def client(*args, **kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))

        service = {**SERVICE, "id": SID, "adapter_id": "rest-http",
                   "settings": {"path": "/api/status", "mapping": {
                       "cpu": "$.cpu", "memory_used": "$.memory.used",
                       "missing": "$.not_present", "secret": "$.secret",
                   }}}
        with patch.object(runtime, "upstream_client", side_effect=client):
            result = await runtime._collect_rest_http(service, USER, 1)
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["title"], "NAS status")
        self.assertEqual(result["data"], {"cpu": 42, "memory_used": 3, "missing": None, "secret": None})
        self.assertNotIn("must-not-leak", str(result))
        self.assertEqual(len(seen), 1)
