"""Protocol fixtures based on Aria2 1.37 and strange-dragon/webMusic source."""
import asyncio
import base64
import json
import unittest
from unittest.mock import patch, AsyncMock

import httpx
from app.integrations import owned_services as owned, detector, runtime, registry, store

ARIA = {"id": "a", "base_url": "https://aria.test", "adapter_id": "aria2", "credential_mode": "shared", "revision": 1}
MUSIC = {"id": "m", "base_url": "https://music.test", "adapter_id": "webmusic", "credential_mode": "per-user", "revision": 1}

def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))

def rpc(body, value, **kwargs):
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": value}, **kwargs)

class OwnedServiceTests(unittest.IsolatedAsyncioTestCase):
    def test_track_change_does_not_pair_new_queue_or_lyrics_with_old_title(self):
        old = {"source": "local", "id": "42", "title": "same"}
        new = {**old, "id": "43", "current": True}
        queue = {"contents": [{"uri": "ypm://queue", "mimeType": "application/json",
                               "text": json.dumps({"total": 1, "tracks": [new]})}]}
        lyrics = {"content": [{"type": "text", "text": json.dumps({**new, "lines": [{"text": "wrong"}]})}]}
        with self.assertRaises(owned.RpcError):
            owned._queue_summary(queue, old)
        with self.assertRaises(owned.RpcError):
            owned._lyrics_summary(lyrics, owned._track_ref(old))

    def test_queue_preview_keeps_verified_current_beyond_first_fifty(self):
        tracks = [{"source":"local", "id":str(i),"title":f"Song {i}", "current":i==50} for i in range(60)]
        resource = {"contents":[{"uri":owned._QUEUE,"mimeType":"application/json",
                      "text":json.dumps({"total":60,"tracks":tracks})}]}
        rows,total = owned._queue_summary(resource,tracks[50])
        self.assertEqual(total,60)
        self.assertEqual(len(rows),50)
        self.assertEqual([r["title"] for r in rows if r.get("current")],["Song 50"])
        with self.assertRaises(owned.RpcError):
            owned._queue_summary(resource,tracks[49])

    async def test_slow_lyrics_keeps_current_and_queue_available_to_snapshot(self):
        release, entered = asyncio.Event(), asyncio.Event()
        async def handler(req):
            if req.method == "DELETE":
                return httpx.Response(200)
            body = json.loads(req.content)
            method = body["method"]
            if method == "initialize":
                return rpc(body,{"protocolVersion":"2025-03-26","serverInfo":{"name":"webmusic","version":"3-web"}},headers={"Mcp-Session-Id":"fixture"})
            if method == "notifications/initialized":
                return httpx.Response(202)
            track = {"source":"local","id":"42","title":"Current"}
            if method == "resources/read":
                uri=body["params"]["uri"]
                data={"hasQueue":True,"playing":True,"queueLength":1,"track":track} if uri==owned._NOW else {"total":1,"tracks":[{**track,"current":True}]}
                return rpc(body,{"contents":[{"uri":uri,"mimeType":"application/json","text":json.dumps(data)}]})
            entered.set()
            await release.wait()
            return rpc(body,{"content":[{"type":"text","text":json.dumps({**track,"lines":[{"text":"Lyric"}]})}]})
        user={"id":"alice"}
        async def collect(service, user, **kw):
            return await asyncio.shield(task)
        from app import snapshot, config
        host={"system":{},"monitor":{"cpu":[],"net":[]},"storage":{"pools":[]},"updates":None,"weather":None,"ziwei":None}
        with (patch.object(owned,"upstream_client",new=AsyncMock(return_value=client(handler))),
              patch.object(store,"load_credentials",return_value={"token":"fixture"}),
              patch.object(store,"get_service",return_value={**MUSIC,"name":"Fixture","url":"","icon":""}),
              patch.object(store,"can_access",side_effect=lambda service,u:u["id"]=="alice"),
              patch.object(store,"list_services",return_value=[{"id":"m","favorite":False}]),
              patch.object(store,"for_user",side_effect=lambda service,u:service),
              patch.object(snapshot,"_host_snapshot",new=AsyncMock(return_value=host)),
              patch.object(snapshot.runtime,"collect_service_data",side_effect=collect),
              patch.object(config,"PANEL_COLLECTION_BUDGET",0.15)):
            task=asyncio.create_task(runtime._collect_owned_service(MUSIC,"alice",1))
            try:
                await asyncio.wait_for(entered.wait(),2)
                self.assertIsNone(runtime.partial_music_snapshot(MUSIC,{"id":"bob"}))
                self.assertIsNone(runtime.partial_music_snapshot({**MUSIC,"revision":2},user))
                result=await snapshot.snapshot(user=user)
                music=result["music"]["instances"][0]
                self.assertEqual(music["now"]["title"],"Current")
                self.assertTrue(music["queue"][0]["current"])
                self.assertEqual(music["lyrics_state"],"unavailable")
                self.assertNotIn("_media_observation",str(result))
            finally:
                release.set()
                final=await task
            self.assertEqual(final["lyrics"][0]["text"],"Lyric")
            self.assertIsNone(runtime.partial_music_snapshot(MUSIC,user))

    def test_webmusic_artwork_is_opt_in_scoped_and_track_bound(self):
        track = {"title": "Fixture", "source": "local", "id": "42", "hasArtwork": True,
                 "image_url": "https://private.example/cover?token=secret"}
        now = {"track": track, "hasQueue": True, "playing": False, "queueLength": 1}
        def resource():
            return {"contents": [{"uri": owned._NOW, "mimeType": "application/json", "text": json.dumps(now)}]}
        rows, _ = owned._now_summary(resource(), MUSIC, "alice")
        cover = rows[0]["img"].rsplit("/", 1)[-1]
        self.assertRegex(cover, r"^wm-[0-9a-f]{64}$")
        self.assertNotIn("private.example", str(rows))
        self.assertNotEqual(cover, owned._art_id(track, MUSIC, "bob"))
        self.assertNotEqual(cover, owned._art_id(track, {**MUSIC, "revision": 2}, "alice"))
        raw = b"\xff\xd8\xff" + b"fixture image"
        image = {"type": "image", "mimeType": "image/jpeg", "data": base64.b64encode(raw).decode()}
        def attach(img):
            return {"content": [{"type": "text", "text": json.dumps(now)}, img]}
        self.assertEqual(owned._art_attachment(attach(image), MUSIC, "alice", cover), (raw, "image/jpeg"))
        for wrong in ({**image, "data": "not base64"}, {**image, "mimeType": "image/png"},
                      {**image, "mimeType": "image/svg+xml"}, {**image, "data": "A" * 710_000}):
            self.assertIsNone(owned._art_attachment(attach(wrong), MUSIC, "alice", cover))
        track["id"] = "changed"
        self.assertIsNone(owned._art_attachment(attach(image), MUSIC, "alice", cover))
        del track["hasArtwork"]
        rows, _ = owned._now_summary(resource(), MUSIC, "alice")
        self.assertNotIn("img", rows[0])

    async def test_unissued_webmusic_cover_does_not_contact_upstream(self):
        with (patch.object(store, "can_access", return_value=True), patch.object(runtime, "_CACHE", {}),
              patch.object(runtime, "webmusic_data", new_callable=AsyncMock) as call):
            self.assertIsNone(await runtime.webmusic_artwork(MUSIC, {"id": "bob"}, "wm-" + "a" * 64))
            call.assert_not_awaited()

    async def test_aria2_readonly_and_sanitized(self):
        seen = []
        task = {"gid": "a"*16, "status": "active", "totalLength": "200", "completedLength": "100",
                "downloadSpeed": "1048576", "files": [{"path": "/private/folder/movie.mkv", "uris": [{"uri": "https://secret.test"}]}]}
        def handler(req):
            self.assertEqual(req.url.path, "/jsonrpc")
            body = json.loads(req.content)
            self.assertEqual(body["params"][0], "token:rpc-secret")
            seen.append(body["method"])
            values = {"aria2.getVersion": {"version": "1.37.0", "enabledFeatures": []},
                      "aria2.getGlobalStat": {"downloadSpeed": "1048576", "uploadSpeed": "0",
                          "numActive": "1", "numWaiting": "0", "numStopped": "0"},
                      "aria2.tellActive": [task], "aria2.tellWaiting": [], "aria2.tellStopped": []}
            return rpc(body, values[body["method"]])
        with patch.object(owned, "upstream_client", new=AsyncMock(return_value=client(handler))):
            result = await owned.aria2_data(ARIA, {"token":"rpc-secret"})
        self.assertEqual(result["state"], "healthy")
        self.assertEqual(result["scope"], "shared_instance")
        self.assertEqual(result["recent"][0]["name"], "movie.mkv")
        self.assertEqual(result["recent"][0]["progress"], 50)
        self.assertEqual(result["recent"][0]["speed"], 1)
        self.assertNotIn("private/", str(result))
        self.assertNotIn("secret", str(result))
        self.assertEqual(set(seen), {"aria2.getVersion", "aria2.getGlobalStat", "aria2.tellActive", "aria2.tellWaiting", "aria2.tellStopped"})

    async def test_aria2_latest_count_covers_unpaginated_active_bank_not_eight_row_preview(self):
        def handler(req):
            q=json.loads(req.content)
            vals={"getVersion":{"version":"1.37.0","enabledFeatures":[]},
                  "getGlobalStat":{"downloadSpeed":"5242880","uploadSpeed":"0","numActive":"12",
                                   "numStopped":"100","numWaiting":"0"},
                  "tellActive":[{"gid":f"{i:016x}","status":"active","totalLength":"200","completedLength":"100",
                                 "downloadSpeed":"0"} for i in range(12)],
                  "tellWaiting":[],"tellStopped":[{"gid":f"{i+100:016x}","status":"complete","totalLength":"100",
                                  "completedLength":"100","downloadSpeed":"0"} for i in range(8)]}
            return rpc(q,vals[q["id"]])
        with patch.object(owned,"upstream_client",new=AsyncMock(return_value=client(handler))):
            r=await owned.aria2_data(ARIA,{"token":"synthetic"})
        self.assertEqual(r["state"],"healthy")
        self.assertEqual(sum(x["active"] for x in r["recent"]),8)
        self.assertEqual(r["counts"]["downloading"],12)
        self.assertEqual(r["server"]["download_speed"],5242880)

    async def test_aria2_missing_and_wrong_token(self):
        with patch.object(owned, "upstream_client", new=AsyncMock()) as call:
            self.assertEqual((await owned.aria2_data(ARIA, {}))["state"], "credentials_required")
            call.assert_not_awaited()
        def handler(req):
            body = json.loads(req.content)
            return httpx.Response(400, json={"jsonrpc":"2.0","id":body["id"],"error":{"code":1,"message":"Unauthorized"}})
        with patch.object(owned, "upstream_client", new=AsyncMock(return_value=client(handler))):
            self.assertEqual((await owned.aria2_data(ARIA, {"token":"wrong"}))["state"], "invalid_credentials")

    async def test_webmusic_mcp_account_and_browser_states(self):
        for offline in (False, True):
            seen = []
            def handler(req):
                self.assertEqual(req.url.path, "/mcp")
                self.assertEqual(req.headers["Authorization"], "Bearer user-token")
                if req.method == "DELETE":
                    self.assertEqual(req.headers["Mcp-Session-Id"], "session-1")
                    self.assertEqual(req.headers["MCP-Protocol-Version"], "2025-03-26")
                    seen.append("delete")
                    return httpx.Response(200)
                body = json.loads(req.content)
                method = body["method"]
                seen.append(method)
                if method == "initialize":
                    return rpc(body, {"protocolVersion":"2025-03-26","serverInfo":{"name":"yesplaymusic","version":"3.0.0-web"}}, headers={"Mcp-Session-Id":"session-1"})
                self.assertEqual(req.headers["Mcp-Session-Id"], "session-1")
                if method == "notifications/initialized":
                    return httpx.Response(202)
                if offline:
                    self.assertEqual(method, "resources/read")
                    self.assertEqual(body["params"], {"uri":"ypm://now-playing"})
                    return httpx.Response(504)
                if method == "resources/read" and body["params"] == {"uri":"ypm://now-playing"}:
                    result = {"hasQueue":True,"playing":False,"queueLength":2,"track":{"source":"local","id":"42","title":"Mine","artist":"Artist","album":"Album","private":"secret"}}
                    return rpc(body, {"contents":[{"uri":"ypm://now-playing","mimeType":"application/json","text":json.dumps(result)}]})
                if method == "resources/read" and body["params"] == {"uri":"ypm://queue"}:
                    result = {"total":2,"tracks":[
                        {"title":"Mine","artist":"Artist","album":"Album","current":True,"duration":180000},
                        {"title":"Next","artist":"Artist","album":"Album","private":"secret"},
                    ]}
                    return rpc(body, {"contents":[{"uri":"ypm://queue","mimeType":"application/json","text":json.dumps(result)}]})
                if method == "tools/call":
                    self.assertEqual(body["params"], {"name":"get_lyrics","arguments":{"format":"lines","source":"local","id":"42"}})
                    result = {"source":"local","id":"42","lines":[{"text":"first","translation":"第一","startMs":1000},{"text":"", "translation":"ignored", "startMs":-1}]}
                    return rpc(body, {"content":[{"type":"text","text":json.dumps(result)}]})
                raise AssertionError(f"unexpected webMusic method: {method} {body.get('params')}")
            with patch.object(owned, "upstream_client", new=AsyncMock(return_value=client(handler))):
                result = await owned.webmusic_data(MUSIC, {"token":"user-token"})
            self.assertEqual(result["account_state"], "ready")
            self.assertEqual(result["now_state"], "unavailable" if offline else "ready")
            if offline:
                self.assertEqual(seen, ["initialize","notifications/initialized","resources/read","delete"])
                self.assertNotIn("now", result)
                self.assertNotIn("queue", result)
                self.assertNotIn("lyrics", result)
            else:
                self.assertEqual(seen, ["initialize","notifications/initialized","resources/read","resources/read","tools/call","delete"])
                self.assertEqual(result["now"], [{"title":"Mine","artist":"Artist","album":"Album","playing":False}])
                self.assertEqual(result["queue_state"], "ready")
                self.assertEqual(result["queue"], [
                    {"title":"Mine","artist":"Artist","album":"Album","current":True,"duration":180000},
                    {"title":"Next","artist":"Artist","album":"Album"},
                ])
                self.assertEqual(result["lyrics_state"], "ready")
                self.assertEqual(result["lyrics"], [{"text":"first","translation":"第一","startMs":1000}])
                self.assertNotIn("secret", str(result))

    async def test_webmusic_mock_action_contract_stays_readonly_at_panel_boundary(self):
        # webMusic exposes this real tool, but explicitly marks it non-read-only
        # and non-idempotent.  NAS Panel must not proxy it until an action-safe
        # contract (dedupe, cancellation outcome and replay semantics) exists.
        mock_control_playback = {
            "name": "control_playback",
            "annotations": {"readOnlyHint": False, "idempotentHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["play", "pause", "toggle", "next", "prev",
                                 "seek", "seek_by", "volume", "mute", "shuffle",
                                 "repeat"],
                    },
                    "value": {},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        }
        self.assertFalse(mock_control_playback["annotations"]["readOnlyHint"])
        self.assertFalse(mock_control_playback["annotations"]["idempotentHint"])
        self.assertIn("next", mock_control_playback["inputSchema"]["properties"]["action"]["enum"])
        seen = []

        def handler(req):
            if req.method == "DELETE":
                return httpx.Response(200)
            body = json.loads(req.content)
            method = body["method"]
            params = body.get("params") or {}
            seen.append((method, params))
            if method == "initialize":
                return rpc(body, {
                    "protocolVersion": "2025-03-26",
                    "serverInfo": {"name": "webMusic", "version": "3.11.0-web"},
                }, headers={"Mcp-Session-Id": "action-contract"})
            self.assertEqual(req.headers["Mcp-Session-Id"], "action-contract")
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method == "tools/list":
                return rpc(json.loads(req.content), {"tools": [mock_control_playback]})
            if method == "resources/read" and params == {"uri": "ypm://now-playing"}:
                body = {"hasQueue": True, "playing": True, "queueLength": 1,
                        "track": {"source": "local", "id": "42", "title": "Fixture", "artist": "Artist", "album": "Album"}}
                return rpc(json.loads(req.content), {
                    "contents": [{"uri": "ypm://now-playing", "mimeType": "application/json",
                                  "text": json.dumps(body)}]})
            if method == "resources/read" and params == {"uri": "ypm://queue"}:
                body = {"total": 1, "tracks": [{"title": "Fixture", "artist": "Artist",
                                                 "album": "Album", "current": True}]}
                return rpc(json.loads(req.content), {
                    "contents": [{"uri": "ypm://queue", "mimeType": "application/json",
                                  "text": json.dumps(body)}]})
            if method == "tools/call":
                self.assertEqual(params["name"], "get_lyrics")
                self.assertEqual(params["arguments"], {"format": "lines", "source": "local", "id": "42"})
                return rpc(json.loads(req.content), {
                    "content": [{"type": "text", "text": json.dumps({"source": "local", "id": "42", "lines": []})}]})
            raise AssertionError(f"unexpected mock MCP method: {method}")

        async with client(handler) as mock:
            advertised = await mock.post(
                "https://music.test/mcp",
                headers={"Mcp-Session-Id": "action-contract"},
                json={"jsonrpc": "2.0", "id": "tools-list", "method": "tools/list", "params": {}},
            )
        self.assertEqual(advertised.status_code, 200)
        advertised_tool = advertised.json()["result"]["tools"][0]
        self.assertEqual(advertised_tool["name"], "control_playback")
        self.assertFalse(advertised_tool["annotations"]["readOnlyHint"])
        self.assertFalse(advertised_tool["annotations"]["idempotentHint"])

        with patch.object(owned, "upstream_client", new=AsyncMock(return_value=client(handler))):
            result = await owned.webmusic_data(MUSIC, {"token": "user-token"})
        self.assertEqual(result["account_state"], "ready")
        self.assertEqual(
            [params["name"] for method, params in seen if method == "tools/call"],
            ["get_lyrics"],
        )
        # The read-only adapter never sends the non-idempotent playback tool,
        # even when a mock server advertises it.
        self.assertFalse(any(
            method == "tools/call" and params.get("name") == "control_playback"
            for method, params in seen
        ))

    async def test_webmusic_verify_without_browser_and_no_shared_token(self):
        seen = []
        def handler(req):
            if req.method == "DELETE":
                return httpx.Response(200)
            body = json.loads(req.content)
            seen.append(body["method"])
            if body["method"] == "initialize":
                return rpc(body, {"protocolVersion":"2025-03-26","serverInfo":{"name":"yesplaymusic","version":"3.0.0-web"}}, headers={"Mcp-Session-Id":"s"})
            self.assertEqual(body["method"],"notifications/initialized")
            return httpx.Response(202)
        with patch.object(owned, "upstream_client", new=AsyncMock(return_value=client(handler))):
            self.assertEqual((await owned.webmusic_data(MUSIC, {"token":"draft"}, verify_only=True))["account_state"], "ready")
        self.assertEqual(seen, ["initialize", "notifications/initialized"])
        with patch.object(owned, "upstream_client", new=AsyncMock()) as call:
            result = await owned.webmusic_data({**MUSIC,"credential_mode":"shared"}, {"token":"draft"})
            self.assertEqual(result["state"],"unhealthy")
            call.assert_not_awaited()

    async def test_manifest_and_detection(self):
        self.assertEqual(registry.get_manifest("aria2")["credential_modes"], ["shared"])
        self.assertEqual(registry.get_manifest("webmusic")["credential_modes"], ["per-user"])
        with self.assertRaises(ValueError):
            store.validate_draft_credentials("aria2", {"token":"token:bad"})
        self.assertEqual(store.validate_draft_credentials("webmusic", {"token":"draft"}), {"token":"draft"})
        def handler(req):
            if req.url.path == "/api/version":
                return httpx.Response(200,json={"version":"3.1.1-web","server":"3.1.1-web","repo":"https://github.com/strange-dragon/webMusic"})
            return httpx.Response(404)
        with patch("app.integrations.upstream.upstream_client", new=AsyncMock(return_value=client(handler))):
            result = await detector.probe_service("https://music.test")
        self.assertEqual(result["adapter_id"], "webmusic")
        def aria(req):
            self.assertEqual(req.url.path,"/jsonrpc")
            body = json.loads(req.content)
            self.assertEqual(body["method"],"aria2.getVersion")
            return rpc(body, {"version":"1.37.0","enabledFeatures":[]})
        with patch("app.integrations.upstream.upstream_client", new=AsyncMock(return_value=client(aria))):
            result = await detector.probe_service("https://aria.test/jsonrpc", "aria2", verify_selected=True)
        self.assertEqual(result["adapter_id"], "aria2")
        self.assertTrue(result["matched"])

    async def test_runtime_draft_acl_and_no_credential_fallback(self):
        user = {"id":"u","role":"member"}
        with patch.object(runtime.store,"can_access", return_value=False), patch.object(runtime, "webmusic_data",new_callable=AsyncMock) as call:
            self.assertEqual(await runtime.verify_draft_credentials(MUSIC,user,{"token":"draft"}),"unavailable")
            call.assert_not_awaited()
        with patch.object(runtime.store,"can_access", return_value=True), patch.object(runtime.store,"load_credentials",side_effect=AssertionError("no fallback")), patch.object(runtime,"webmusic_data",new_callable=AsyncMock,return_value={"account_state":"ready"}) as call:
            self.assertEqual(await runtime.verify_draft_credentials(MUSIC,user,{"token":"draft"}),"verified")
            call.assert_awaited_once_with(MUSIC,{"token":"draft"},verify_only=True)

    async def test_webmusic_accepts_current_brand_identity(self):
        def handler(req):
            if req.method == "DELETE":
                return httpx.Response(200)
            body = json.loads(req.content)
            if body["method"] == "initialize":
                return rpc(body, {"protocolVersion": "2025-03-26",
                                  "serverInfo": {"name": "webMusic", "version": "3.11.0-web"}},
                           headers={"Mcp-Session-Id": "current"})
            return httpx.Response(202)
        with patch.object(owned, "upstream_client", new=AsyncMock(return_value=client(handler))):
            result = await owned.webmusic_data(MUSIC, {"token": "draft"}, verify_only=True)
        self.assertEqual(result["account_state"], "ready")


    def test_download_state_matrix_is_projected_without_real_transfers(self):
        qbit_rows = [
            {"name": "downloading", "state": "downloading", "progress": 0.5, "dlspeed": 2 * 1024 * 1024, "size": 1000},
            {"name": "queued", "state": "queuedDL", "progress": 0.2, "dlspeed": 0, "size": 1000},
            {"name": "paused", "state": "pausedDL", "progress": 0.4, "dlspeed": 0, "size": 1000},
            {"name": "error", "state": "error", "progress": 0.1, "dlspeed": 0, "size": 1000},
            {"name": "complete", "state": "uploading", "progress": 1, "dlspeed": 0, "size": 1000},
        ]
        qbit = runtime._qbit_summary({"dl_info_speed": 2 * 1024 * 1024,
                                      "up_info_speed": 0, "free_space_on_disk": 100}, qbit_rows)
        self.assertEqual(qbit["state"], "healthy")
        self.assertEqual(qbit["visible_transfer"]["active_count"], 2)
        self.assertEqual(qbit["counts"]["completed"], 1)
        self.assertEqual(
            [row["status"] for row in qbit["recent"]],
            ["downloading", "uploading", "queuedDL", "pausedDL", "error"],
        )
        self.assertEqual([row["active"] for row in qbit["recent"]], [True, True, False, False, False])

        aria_rows = [
            {"gid": "a" * 16, "status": "active", "totalLength": "1000", "completedLength": "100",
             "downloadSpeed": "1048576", "files": [{"path": "/tmp/downloading"}]},
            {"gid": "b" * 16, "status": "waiting", "totalLength": "1000", "completedLength": "0",
             "downloadSpeed": "0", "files": [{"path": "/tmp/queued"}]},
            {"gid": "c" * 16, "status": "paused", "totalLength": "1000", "completedLength": "400",
             "downloadSpeed": "0", "files": [{"path": "/tmp/paused"}]},
            {"gid": "d" * 16, "status": "error", "totalLength": "1000", "completedLength": "100",
             "downloadSpeed": "0", "files": [{"path": "/tmp/error"}]},
            {"gid": "e" * 16, "status": "complete", "totalLength": "1000", "completedLength": "1000",
             "downloadSpeed": "0", "files": [{"path": "/tmp/complete"}]},
        ]
        projected = [owned._task(row) for row in aria_rows]
        self.assertEqual([row["status"] for row in projected],
                         ["active", "waiting", "paused", "error", "complete"])
        self.assertEqual([row["active"] for row in projected], [True, False, False, False, False])
        self.assertEqual([row["progress"] for row in projected], [10, 0, 40, 10, 100])
