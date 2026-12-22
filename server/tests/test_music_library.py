"""Synthetic read-only Music MCP contract tests. No external server or account."""
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
from app import service_runtime_routes as routes
from app.integrations import music_library as library, owned_services as owned


class MusicLibraryTests(IsolatedAsyncioTestCase):
    def response(self, value):
        return httpx.Response(200,json={"jsonrpc":"2.0","id":"tools/call","result":{
            "content":[{"type":"text","text":json.dumps(value)}]}})

    async def test_paging_and_projection_are_scoped(self):
        call=AsyncMock(return_value=self.response({"source":"local","kind":"tracks","more":True,
                    "tracks":[{"title":"Song","artist":"Artist","private_token":"never-return"}]}))
        out=await library.read_page(call,"tracks",3,"local")
        call.assert_awaited_once_with("tools/call",{"name":"get_source_library","arguments":{
            "source":"local","offset":3,"kind":"tracks","limit":100}})
        self.assertEqual(out,{"source":"local","items":[{"title":"Song","artist":"Artist"}],
                              "next_offset":4,"limited":False})
        call.return_value=self.response({"source":"other","kind":"tracks","more":False})
        with self.assertRaises(owned.RpcError): await library.read_page(call,"tracks",3,"local")
        for invalid in (("control_playback",0,""),("recent",1,"local"),("tracks",1,""),("albums",10001,"local")):
            with self.assertRaises(ValueError): await library.read_page(call,*invalid)

    async def test_recent_and_playlists_are_read_only_and_bounded(self):
        for shelf, tool, key, name in (("recent","get_recent_played","tracks","title"),("playlists","list_playlists","playlists","name")):
            call=AsyncMock(return_value=self.response({"source":"p",key:[{name:"One","token":"hidden"}]*101}))
            out=await library.read_page(call,shelf,0,""); self.assertEqual(len(out["items"]),100)
            self.assertTrue(out["limited"]); self.assertNotIn("hidden",repr(out))
            self.assertEqual(call.await_args.args[1]["name"],tool); self.assertIsNone(out["next_offset"])

    def test_timing_reports_seconds_but_omits_invalid_numbers(self):
        for pos, dur, valid in ((12.75,60,True),(0,60,True),(61,60,False),(True,60,False),(0,0,False)):
            body={"track":{"title":"Song"},"hasQueue":True,"playing":True,"queueLength":1,"position":pos,"duration":dur}
            envelope={"contents":[{"uri":"ypm://now-playing","mimeType":"application/json","text":json.dumps(body)}]}
            row=owned._now_summary(envelope,{},'')[0][0]; self.assertEqual("timing" in row, valid)
            if valid: self.assertEqual((row["timing"]["position"],row["timing"]["duration"]),(pos,dur))

    async def test_route_refuses_unauthorized_and_rotated_credentials(self):
        service={"id":"a","revision":1,"adapter_id":"webmusic","credential_mode":"per-user"}
        user={"id":"one","role":"member"}; req=SimpleNamespace(state=SimpleNamespace(user=user),headers={},cookies={},query_params={})
        with patch.object(routes.service_store,"get_service",return_value=service), patch.object(
            routes.service_store,"can_access",return_value=False), patch.object(owned,"webmusic_data",new_callable=AsyncMock) as collect:
            self.assertEqual((await routes.service_music_library("a",req)).status_code,404)
            collect.assert_not_awaited()
        with patch.object(routes.service_store,"get_service",return_value=service), patch.object(
            routes.service_store,"can_access",return_value=True), patch.object(
            routes.auth,"session_user",return_value=user),patch.object(routes.service_store,"load_credentials",
            side_effect=[{"token":"old"},{"token":"old"},{"token":"new"}]), patch.object(
            owned,"webmusic_data",new_callable=AsyncMock,return_value={"state":"ready","page":{"items":[]}}):
            self.assertEqual((await routes.service_music_library("a",req)).status_code,409)

    async def test_authorized_library_request_uses_real_adapter_through_mock_mcp(self):
        seen = []
        service = {"id":"a","name":"Music","base_url":"https://m.example","adapter_id":"webmusic",
                   "revision":1,"credential_mode":"per-user"}
        user = {"id":"one","role":"member"}
        req=SimpleNamespace(state=SimpleNamespace(user=user),headers={"X-NAS-User-ID":"one"},cookies={},
                            query_params={"shelf":"recent"})
        def mcp(request):
            self.assertEqual(request.headers["authorization"], "Bearer fake-test-token")
            self.assertEqual(str(request.url), "https://m.example/mcp")
            if request.method == "DELETE":
                seen.append("delete"); return httpx.Response(200)
            data = json.loads(request.content)
            seen.append(data["method"])
            if data["method"] == "initialize":
                return httpx.Response(200, headers={"Mcp-Session-Id":"s"}, json={"jsonrpc":"2.0","id":"initialize",
                    "result":{"protocolVersion":"2025-03-26","serverInfo":{"name":"webMusic","version":"1-web"}}})
            self.assertEqual(request.headers["Mcp-Session-Id"], "s")
            if data["method"] == "notifications/initialized":
                return httpx.Response(202)
            self.assertEqual(data["params"], {"name":"get_recent_played","arguments":{"limit":100}})
            return self.response({"source":"local","tracks":[{"title":"Recent", "raw_url":"must-not-leak"}]})
        with patch.object(routes.service_store,"get_service",return_value=service), patch.object(
            routes.service_store,"can_access",return_value=True), patch.object(
            routes.auth,"session_user",return_value=user), patch.object(
            routes.service_store,"load_credentials",return_value={"token":"fake-test-token"}), patch.object(
            owned,"upstream_client",new=AsyncMock(return_value=httpx.AsyncClient(transport=httpx.MockTransport(mcp)))):
            resp = await routes.service_music_library("a",req)
        self.assertEqual(resp.status_code,200)
        self.assertEqual(json.loads(resp.body),{"state":"ready","source":"local","items":[{"title":"Recent","artist":""}],
                         "next_offset":None,"limited":False})
        self.assertEqual(seen,["initialize","notifications/initialized","tools/call","delete"])
