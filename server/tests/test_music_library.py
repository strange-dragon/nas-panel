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

    async def test_playlist_detail_entry_uses_current_account_list_and_only_fixed_read_tools(self):
        from contextlib import ExitStack
        from app import main
        from app.rate_limit import SlidingWindowLimiter
        source, private_id = 'local', 'private-id-A'
        member = {"id":"alice","role":"member"}
        service = {"id":"music","name":"Music","base_url":"https://music.invalid","adapter_id":"webmusic",
                   "revision":7,"credential_mode":"per-user"}
        calls, creds = [], {"token":"synthetic-token"}
        listing = [{'id':private_id,'name':'我的歌单','cover':'https://secret.invalid'}]
        detail = {"source": source, "id":private_id,"name":"我的歌单","owner":"private-account",
                  "trackCount":0,"tracks":[]}
        def upstream(request):
            self.assertEqual(request.url.path, '/mcp')
            self.assertEqual(request.headers["authorization"],'Bearer synthetic-token')
            if request.method == "DELETE": return httpx.Response(200)
            rpc = json.loads(request.content)
            if rpc["method"] == "initialize":
                return httpx.Response(200,headers={"Mcp-Session-Id":"test"},json={"jsonrpc":"2.0","id":"initialize",
                    "result":{"protocolVersion":"2025-03-26","serverInfo":{"name":"webMusic","version":"1-web"}}})
            if rpc["method"] == "notifications/initialized": return httpx.Response(202)
            self.assertEqual(rpc["method"],"tools/call")
            tool,args=rpc['params']['name'],rpc['params']['arguments'];calls.append((tool,args))
            if tool == 'list_playlists':return self.response({'source':source,'playlists':listing})
            self.assertEqual(tool,'get_playlist');self.assertEqual(args,{'source':source,'id':private_id,'limit':200})
            return self.response(detail)
        async def client(base,**kw):
            self.assertEqual(base,service['base_url']);self.assertTrue(kw['credentials'])
            return httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        with ExitStack() as mocks:
            def mock(obj,name,**kw):return mocks.enter_context(patch.object(obj,name,**kw))
            mock(routes.config,'SESSION_SECRET',new='test-secret-only'*3)
            mock(routes.auth,'is_configured',return_value=True)
            mock(routes.auth,'session_user',side_effect=lambda cookie:dict(member) if cookie=='session' else None)
            mock(routes.service_store,'get_service',side_effect=lambda sid, uid:{**service,'id':sid})
            mock(routes.service_store,'can_access',return_value=True)
            mock(routes.service_store,'load_credentials',side_effect=lambda *a,**kw:dict(creds))
            mock(owned,'upstream_client',new=client)
            mock(main,'_REQUEST_LIMITER',new=SlidingWindowLimiter())
            async with httpx.AsyncClient(base_url='https://panel.test',transport=httpx.ASGITransport(app=main.app),
                                         cookies={routes.auth.SESSION_COOKIE:'session'}) as panel:
                async def get(params,sid='music',rev=None):
                    return await panel.get('/api/services/'+sid+'/music-library',params=params,
                        headers={'X-NAS-User-ID':member['id'],'X-NAS-Service-Revision':str(rev or service['revision'])})
                res=await get({'shelf':'playlists'}); self.assertEqual(res.status_code,200);self.assertNotIn(private_id,res.text)
                self.assertNotIn('secret.invalid',res.text);item=res.json()['items'][0]
                self.assertEqual(set(item),{'title','artist','detail_ref'});ref=item['detail_ref'];self.assertRegex(ref,r'^[0-9a-f]{64}$')
                q={'shelf':'playlists','source':source,'detail_ref':ref}
                res=await get(q);self.assertEqual(res.json(),{'state':'ready','source':source,'items':[],'limited':False,'next_offset':None})
                self.assertEqual([x[0] for x in calls],['list_playlists','list_playlists','get_playlist'])
                detail['tracks']=[{'id':'hidden','source':'local','title':'Song','artist':'Artist','url':'https://private.invalid'}]*200
                detail['trackCount']=251
                res=await get(q);self.assertEqual(len(res.json()['items']),200);self.assertTrue(res.json()['limited'])
                detail['trackCount']=200
                self.assertFalse((await get(q)).json()['limited'])
                detail['trackCount']=251
                self.assertEqual(res.json()['items'][0],{'title':'Song','artist':'Artist'})
                self.assertNotIn('hidden',res.text);self.assertNotIn('private.invalid',res.text)
                for field,wrong in [('id','another'),('source','another'),('tracks','invalid')]:
                    previous=detail[field];detail[field]=wrong
                    self.assertEqual((await get(q)).json(),{'state':'unavailable'});detail[field]=previous
                count=len(calls);self.assertEqual((await get({**q,'detail_ref':'invalid'})).status_code,400)
                self.assertEqual((await get({**q,'offset':1})).status_code,400)
                self.assertEqual((await get(q,rev=4)).status_code,409);self.assertEqual(len(calls),count)
                details_so_far=sum(t=='get_playlist' for t,_ in calls)
                member['id']='bob';self.assertEqual((await get(q)).json()['state'],'unavailable');member['id']='alice'
                self.assertEqual((await get(q,sid='another')).json()['state'],'unavailable')
                service['revision']=8;self.assertEqual((await get(q)).json()['state'],'unavailable');service['revision']=7
                listing.clear();self.assertEqual((await get(q)).json()['state'],'unavailable')
                self.assertEqual(sum(t=='get_playlist' for t,_ in calls),details_so_far)
                listing.append({'name':'Legacy without ID'})
                self.assertNotIn('detail_ref',(await get({'shelf':'playlists'})).json()['items'][0])
