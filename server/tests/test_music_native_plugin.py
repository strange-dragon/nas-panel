"""Real Panel ASGI/SQLite ACL and fixed released plugin wire contract (synthetic provider)."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch, AsyncMock

import httpx
from app import auth, config, main, music_native_plugin as p, music_native_queue as n
from app.integrations import store, runtime
from app.rate_limit import SlidingWindowLimiter


class CloudPluginContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=root/"panel.db",SESSION_SECRET="test"*12,
                                         SERVICE_ENCRYPTION_KEY="fixture-only-key"*4,PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth,"is_configured",return_value=True))
        self.enterContext(patch.object(main,"_REQUEST_LIMITER",new=SlidingWindowLimiter()))
        self.enterContext(patch.object(p,"_refs",new=p.OrderedDict()))
        self.enterContext(patch.object(p,"_snapshots",new=p.OrderedDict()))
        await main.startup()
        self.users=[{"id":c*64,"role":"member","groups":[]} for c in "ab"]
        self.tokens=["ypm_api_"+c*43 for c in "ab"]
        self.cookies=[auth.create_session(u,"") for u in self.users]
        self.service=store.create_service({"name":"music","adapter_id":"webmusic","base_url":"https://music.test",
                    "public_url":"https://music.test","visibility":"members"},"fixture-admin")
        self.sid=self.service["id"];self.revs=[self.service["revision"]]*2
        for i in range(2):self.save(i,"native_plugin_token")
        self.provider=["100000000000001","200000000000002"];self.account=["Cloud A","Cloud B"]
        self.calls=[];self.writes=[];self.version=p.VERSION;self.exports=["account","search","stream","playlist","playlists","isLiked","like","signIn"]
        self.native_admin=False;self.ambiguous=False;self.after=None;self.page_changed=False
        self.current=0;self.revision=9;self.active="device01";self.queue=[self.track(100)];self.playing=False
        self.listed=True;self.playlist_size=257;self.playlist_declared=260;self.detail_changed=False;self.playlist_transform=None
        self.panel=httpx.AsyncClient(base_url="https://panel.test",transport=httpx.ASGITransport(app=main.app))
        self.addAsyncCleanup(self.panel.aclose)
        async def client(base,**kw):
            self.assertEqual(base,"https://music.test");self.assertTrue(kw["credentials"])
            self.assertIn(kw["limit"],(8192,n.MAX_BODY))
            return httpx.AsyncClient(transport=httpx.MockTransport(self.upstream),follow_redirects=False)
        self.enterContext(patch.object(p,"upstream_client",new=client))
        self.enterContext(patch.object(n,"upstream_client",new=client))

    def save(self,i,key):
        self.assertTrue(store.save_credentials(self.sid,self.users[i]["id"],{"token":"mcp-only-"+str(i),key:self.tokens[i]},
                         self.users[i]["id"],expected_revision=self.revs[i]))
        self.revs[i]=store.get_service(self.sid,self.users[i]["id"])["revision"]

    @staticmethod
    def track(i):
        return {"id":str(i),"name":"Cloud song "+str(i),"source":p.SOURCE,
                "duration":160000,"artists":[{"id":"9","name":"Singer"}],
                "album":{"id":"8","name":"Album","imageUrl":"https://secret.test/image?token=never"},
                "url":"https://secret.test/share?key=never","unavailable":False}

    def session(self):
        return {"session":{"activeDeviceId":self.active,"leaseExpiresAt":int(time.time()*1000)+20000,
                           "revision":self.revision,"authorityVersion":2,
                           "snapshot":{"tracks":self.queue,"index":self.current,"shuffle":False,"playing":self.playing}}}

    def upstream(self,req):
        who=self.tokens.index(req.headers["authorization"].removeprefix("Bearer "))
        self.assertNotIn("cookie",req.headers);self.assertEqual(req.url.host,"music.test")
        path=req.url.path
        body=json.loads(req.content) if req.method=="POST" else None
        self.calls.append((who,path,body))
        if path=="/api/v1/me":
            return httpx.Response(200,json={"user":{"id":who+10,"name":"native-"+str(who),"isAdmin":self.native_admin}})
        self.assertEqual(req.headers["x-ypm-account"],str(who+10))
        if path=="/api/v1/plugins/list":
            self.assertEqual(body,{})
            return httpx.Response(200,json={"plugins":[{"id":p.SOURCE,"manifest":{"id":p.SOURCE,"version":self.version},
                "exports":self.exports,"dir":"/secret/plugin/path","settings":{"private":"do-not-return"}}]})
        if path=="/api/v1/plugins/"+p.SOURCE+"/invoke":
            self.assertEqual(set(body),{"op","params"})
            op,params=body["op"],body["params"]
            self.assertIn(op,{"account","search","playlists","playlist","isLiked"})
            if op=="account":data={"id":self.provider[who],"name":self.account[who],"imageUrl":"https://secret.test/account"}
            elif op=="search":
                self.assertEqual(set(params),{"query","kind","offset"});self.assertEqual(params["kind"],"tracks")
                offset=params["offset"]
                if offset==0:
                    rows=[{"source":p.SOURCE,"id":"local:/private/music.flac","name":"Hidden local file"},self.track(100),self.track(101)]
                    if self.page_changed:rows[-1]=self.track(999)
                    data={"tracks":rows,"more":True,"total":4}
                else:
                    self.assertEqual(offset,3);data={"tracks":[self.track(102)],"more":False,"total":4}
            elif op=="playlists":
                self.assertEqual(params,{})
                data=[{"id":"77777777777","name":"My playlist","mine":True,"saved":False,"trackCount":self.playlist_declared,
                       "imageUrl":"https://secret.test/cover"}] if self.listed else []
            elif op=="playlist":
                self.assertEqual(params,{"id":"77777777777"})
                data={"id":"77777777777","name":"My playlist","trackCount":self.playlist_declared,
                      "tracks":[self.track(1000+i) for i in range(self.playlist_size)]}
                if self.detail_changed:data["tracks"][201]=self.track(9999)
                if self.playlist_transform:self.playlist_transform(data)
            else:
                self.assertEqual(set(params),{"ids"});data={k:k=="101" for k in params["ids"]}
            if self.after:self.after(op)
            return httpx.Response(200,json={"data":data},headers={"Set-Cookie":"synthetic-fixture=never; Path=/"})
        if path=="/api/v1/playback/session":
            result=self.session()
            if self.after:self.after("session")
            return httpx.Response(200,json=result)
        self.assertEqual(path,"/api/v1/playback/authority/intent")
        self.assertEqual(set(body),{"action","expectedRevision","intentId","payload"})
        self.assertEqual(body["action"],"playTrack");self.assertEqual(body["expectedRevision"],self.revision)
        self.writes.append(body)
        if self.ambiguous:raise httpx.ReadTimeout("fixture timeout",request=req)
        t=body["payload"]["track"];self.assertNotIn("url",t);self.assertNotIn("imageUrl",t.get("album",{}))
        found=[j for j,row in enumerate(self.queue) if (row["source"],row["id"])==(t["source"],t["id"])]
        if found:self.current=found[0]
        else:self.current=self.current+1 if self.queue else 0;self.queue.insert(self.current,t)
        self.playing=True;self.revision+=1
        if self.after:self.after("intent")
        return httpx.Response(200,json=self.session())

    async def req(self,op,body,who=0,revision=None):
        headers={"Cookie":auth.SESSION_COOKIE+"="+self.cookies[who],"Origin":"https://panel.test",
                 "X-NAS-User-ID":self.users[who]["id"],"X-NAS-Service-Revision":str(self.revs[who] if revision is None else revision)}
        return await self.panel.post("/api/services/"+self.sid+"/music-control/native/plugin/"+op,headers=headers,json=body)

    async def search(self,who=0):return await self.req("search",{"q":"song","offset":0},who)
    async def play(self,ref,who=0):return await self.req("play",{"ref":ref,"intentId":"a"*32},who)

    async def test_combined_grant_plays_current_account_only(self):
        uid=self.users[0]["id"];self.revs[0]=store.save_credentials(self.sid,uid,
            {"token":"unrelated-mcp","native_scoped_token":self.tokens[0],"native_scopes":"library,plugin"},uid,expected_revision=self.revs[0])
        q=(await self.search()).json();self.assertEqual(q["state"],"ready")
        ref=q["rows"][0]["ref"];self.assertEqual((await self.play(ref,1)).json()["state"],"target_changed")
        self.assertEqual((await self.play(ref)).json()["state"],"applied");self.assertEqual(len(self.writes),1)

    async def test_explicit_grant_and_exact_private_projection(self):
        r=await self.search();data=r.json();self.assertEqual(data["state"],"ready",r.text)
        self.assertEqual((data["accountId"],data["provider"],data["skippedLocal"],data["nextOffset"]),(10,"Cloud A",1,3))
        self.assertEqual([row["title"] for row in data["rows"]],["Cloud song 100","Cloud song 101"])
        self.assertEqual([row["liked"] for row in data["rows"]],[False,True])
        for secret in (self.provider[0],"secret.test","private/music","secret/plugin","ypm_api","77777777777","device01"):
            self.assertNotIn(secret,r.text)
        self.assertEqual((await self.req("search",{"q":"song","offset":3})).json()["rows"][0]["title"],"Cloud song 102")
        ref=data["rows"][1]["ref"]
        self.assertEqual((await self.play(ref,1)).json(),{"state":"target_changed"})
        self.assertEqual((await self.play(ref)).json()["state"],"applied")
        self.assertEqual(self.queue[1]["id"],"101");self.assertEqual(len(self.writes),1)
        self.assertEqual((await self.play(ref)).json(),{"state":"target_changed"})
        self.assertEqual(len(self.writes),1)
        self.save(0,"native_library_token");before=len(self.calls)
        self.assertEqual((await self.search()).json(),{"state":"not_configured"})
        self.assertEqual(len(self.calls),before)
        self.assertEqual(store.load_credentials(self.sid,self.users[0]["id"]),{"token":"mcp-only-0"})

    def test_actual_hybrid_first_page_can_exceed_thirty_total_rows(self):
        rows=[{"source":p.SOURCE,"id":"local:"+str(i)} for i in range(29)]
        tracks,count,more=p._search({"tracks":rows+[self.track(i) for i in range(100,130)],"more":True})
        self.assertEqual((len(tracks),count,more),(30,59,True))
        self.assertEqual((tracks[0][0],tracks[-1][0]),(29,58))
        with self.assertRaises(n.State):
            p._search({"tracks":[self.track(i) for i in range(100,131)],"more":False})

    async def test_bad_search_slot_does_not_block_adjacent_valid_songs(self):
        original=self.track
        def named(i):
            row=original(i);row['name']="/hidden/song" if i==100 else "春 / 夏"
            return row
        self.track=named
        r=(await self.search()).json();self.assertEqual(r['state'],'ready')
        self.assertEqual((r['skippedLocal'],r['nextOffset']),(1,3))
        self.assertNotIn('ref',r['rows'][0])
        self.assertEqual(r['rows'][1]['title'],"春 / 夏")
        self.assertEqual((await self.play(r['rows'][1]['ref'])).json()['state'],'applied')
        self.assertEqual(self.queue[1]['id'],'101')

    async def test_257_song_playlist_stable_page_and_partial_count(self):
        r=await self.req("playlists",{"offset":0});data=r.json();self.assertEqual(data["count"],1)
        self.assertNotIn("77777777777",r.text);ref=data["rows"][0]["ref"]
        d=(await self.req("playlist",{"ref":ref,"offset":0,"snapshot":None})).json()
        self.assertEqual((d["count"],d["reportedTotal"],d["partial"],len(d["rows"])),(257,260,True,40))
        # >200 songs accessible through an opaque, bounded same-account snapshot.
        before=len([c for c in self.calls if c[2] and c[2].get("op")=="playlist"])
        q=(await self.req("playlist",{"ref":ref,"offset":200,"snapshot":d["snapshot"]})).json()
        self.assertEqual((q["offset"],q["rows"][1]["title"],q["nextOffset"]),(200,"Cloud song 1201",240))
        self.assertEqual(len([c for c in self.calls if c[2] and c[2].get("op")=="playlist"]),before)
        self.assertEqual((await self.req("playlist",{"ref":ref,"offset":200,"snapshot":d["snapshot"]},1)).json()["state"],"target_changed")
        self.detail_changed=True
        self.assertEqual((await self.play(q["rows"][1]["ref"])).json()["state"],"target_changed")
        self.assertFalse(self.writes)

    async def test_packed_large_playlist_unicode_titles_and_isolated_bad_slots(self):
        self.playlist_size=self.playlist_declared=2500
        original=self.track
        def metadata(i):
            item=original(i)
            item["name"]={1000:"春 / 夏",1001:"Medley: One / Two",1002:"/private/not-public",
                          1003:"令牌 Bearer private"}.get(i,"测试曲目"*9+str(i))
            item["album"]["name"]="合成测试专辑"*7
            item["artists"]=[{"name":"虚构测试歌手"*4}]
            return item
        self.track=metadata
        seed=(await self.req("playlists",{"offset":0})).json()["rows"][0]["ref"]
        d=(await self.req("playlist",{"ref":seed,"offset":0,"snapshot":None})).json()
        self.assertEqual(d["state"],"ready")
        self.assertEqual(d["count"],2500)
        self.assertEqual([x["title"] for x in d["rows"][:2]],["春 / 夏","Medley: One / Two"])
        for row in d["rows"][2:4]:
            self.assertEqual(row,{"title":"无法读取的曲目","unavailable":True,"artists":[],"album":""})
        snap=p._snapshots[d["snapshot"]].snapshot
        self.assertGreater(sum(map(len,snap["pages"])),512*1024)
        self.assertLessEqual(sum(map(len,snap["pages"])),p.SNAPSHOT_BYTES)
        self.assertEqual((len(snap["pages"]),snap["length"]),(63,2500))
        self.assertNotIn("private",str(snap["pages"]))
        self.assertFalse(self.writes)
        page=(await self.req("playlist",{"ref":seed,"offset":2479,"snapshot":d["snapshot"]})).json()
        self.assertEqual((page["nextOffset"],len(page["rows"]),page["rows"][-1]["title"]),(None,21,metadata(3499)["name"]))
        self.assertEqual((await self.play(page["rows"][-1]["ref"])).json()["state"],"applied")
        self.assertEqual(len(self.writes),1)
        with patch.object(p,"SNAPSHOT_BYTES",100):
            with self.assertRaisesRegex(n.State,"too_large"):
                p._detail({"id":"1","name":"A","tracks":[metadata(1000)]},{"id":"1","name":"A"})

    async def test_expired_selection_re_read_only_same_target_same_native_and_provider(self):
        old=(await self.search()).json()["rows"][0]
        now=time.time()+41
        with patch("time.time",return_value=now):
            self.assertEqual((await self.play(old["ref"])).json()["state"],"target_changed")
            fresh=(await self.search()).json()["rows"][0]
            self.assertNotEqual(fresh["ref"],old["ref"]);self.assertEqual(fresh["targetKey"],old["targetKey"])
            self.assertEqual((await self.play(fresh["targetKey"])).json()["state"],"invalid_request")
            self.assertNotEqual((await self.search(1)).json()["rows"][0]["targetKey"],fresh["targetKey"])
            self.assertFalse(self.writes)
            self.revision+=1
            self.assertNotEqual((await self.search()).json()["rows"][0]["targetKey"],old["targetKey"])
            self.assertEqual((await self.play(fresh["ref"])).json()["state"],"target_changed")
            self.assertFalse(self.writes)

    async def test_switch_provider_revoke_and_invalid_input_before_native_calls(self):
        before=len(self.calls)
        for op,body in (("search",{"q":"x","offset":0,"source":"evil"}),("play",{"ref":"raw-id","intentId":"a"*32}),
                        ("playlist",{"ref":"77777777777","offset":200,"snapshot":None})):
            self.assertEqual((await self.req(op,body)).json()["state"],"invalid_request")
        self.assertEqual(len(self.calls),before)
        d=(await self.search()).json()
        self.provider[0]="300000000000003"
        self.assertEqual((await self.play(d["rows"][0]["ref"])).json()["state"],"target_changed")
        self.assertFalse(self.writes)
        self.after=lambda op:self.save(0,"native_token") if op=="search" else None
        r=await self.search();self.assertEqual((r.status_code,r.json()),(409,{"error":"service_changed"}))
        self.assertNotIn("Cloud song",r.text)

    async def test_ambiguous_or_stale_native_write_never_replayed(self):
        d=(await self.search()).json();ref=d["rows"][1]["ref"]
        self.page_changed=True
        self.assertEqual((await self.play(ref)).json()["state"],"target_changed");self.assertFalse(self.writes)
        self.page_changed=False
        d=(await self.search()).json();ref=d["rows"][1]["ref"]
        self.ambiguous=True
        self.assertEqual((await self.play(ref)).json()["state"],"unknown")
        self.assertEqual((await self.play(ref)).json()["state"],"target_changed")
        self.assertEqual(len(self.writes),1)

    async def test_no_player_browse_and_no_cloud_mutation_route(self):
        self.active=None
        r=(await self.search()).json();self.assertEqual(r["playerState"],"no_player")
        self.assertNotIn("ref",r["rows"][0]);before=len(self.calls)
        r=await self.req("favorite",{"ref":"forbidden","on":True})
        self.assertIn(r.status_code,(404,405));self.assertEqual(len(self.calls),before)
        self.version="unknown";self.assertEqual((await self.search()).json()["state"],"unsupported_plugin")
        self.native_admin=True;self.assertEqual((await self.search()).json()["state"],"not_authorized")

    async def test_queue_grant_does_not_initialize_plugin_and_local_is_not_granted(self):
        async def queue():
            uid=self.users[0]["id"]
            return await self.panel.get("/api/services/"+self.sid+"/music-control/native/queue",
                headers={"Cookie":auth.SESSION_COOKIE+"="+self.cookies[0],"X-NAS-User-ID":uid,
                         "X-NAS-Service-Revision":str(self.revs[0])})
        q=(await queue()).json()
        self.assertTrue(q["pluginGranted"]);self.assertFalse(q["libraryGranted"])
        self.assertFalse(any("plugins" in path for _,path,_ in self.calls))
        self.save(0,"native_local_favorite_token")
        q=(await queue()).json()
        self.assertTrue(q["libraryGranted"]);self.assertNotIn("pluginGranted",q)

    async def test_provider_switch_after_readback_or_native_commit_no_false_confirmation(self):
        def switch_after_search(op):
            if op=="search":self.provider[0]="300000000000003"
        self.after=switch_after_search
        r=await self.search()
        self.assertEqual(r.json(),{"state":"target_changed"});self.assertNotIn("Cloud song",r.text)
        self.after=None
        d=(await self.search()).json();ref=d["rows"][1]["ref"]
        self.after=lambda op:self.provider.__setitem__(0,"400000000000004") if op=="intent" else None
        r=await self.play(ref);self.assertEqual(r.json(),{"state":"unknown"})
        self.assertEqual(len(self.writes),1)
        self.assertEqual((await self.play(ref)).json(),{"state":"target_changed"})
        self.assertEqual(len(self.writes),1)

    async def test_explicit_plugin_credentials_verified_only_and_no_auto_scope(self):
        uid=self.users[0]["id"];base="/api/services/"+self.sid+"/credentials"
        headers={"Cookie":auth.SESSION_COOKIE+"="+self.cookies[0],"Origin":"https://panel.test","X-NAS-User-ID":uid}
        new={"token":"mcp","native_plugin_token":self.tokens[0]}
        body={"revision":self.revs[0],"credentials":new}
        denied=await self.panel.put(base,headers=headers,json=body)
        self.assertEqual((denied.status_code,denied.json()["error"]),(400,"native_token_requires_verification"))
        with patch.object(runtime,"verify_draft_credentials",new=AsyncMock(return_value="verified")) as mcp:
            verified=await self.panel.post(base+"/verify-and-save",headers=headers,json=body)
            self.assertTrue(verified.json()["saved"])
            self.assertEqual(mcp.await_args.args[2],{"token":"mcp"})
        self.revs[0]=store.get_service(self.sid,uid)["revision"]
        self.assertIsNone(store.load_music_library_token(self.sid,uid,expected_revision=self.revs[0]))
        self.assertIsNone(store.load_music_favorite_token(self.sid,uid,expected_revision=self.revs[0]))
        self.assertNotIn(self.tokens[0].encode(),config.AUTH_DB_PATH.read_bytes())

    async def open_detail(self):
        listing=await self.req("playlists",{"offset":0})
        ref=listing.json()["rows"][0]["ref"]
        data=(await self.req("playlist",{"ref":ref,"offset":0,"snapshot":None})).json()
        self.assertEqual(data["state"],"ready")
        return {"ref":ref,"snapshot":data["snapshot"],"offset":40}

    async def test_1200_titles_30_pages_145_seconds_read_quota_never_spends_play_budget(self):
        # Advance only the resolver clocks, not ASGI session/SQLite TTL or the
        # limiter. All 31 browse POSTs therefore run in ONE real limiter window.
        from types import SimpleNamespace
        tick=[0];clock=lambda:tick[0]
        self.enterContext(patch.object(p,"_browse_clock",new=clock))
        self.enterContext(patch.object(p,"time",new=SimpleNamespace(time=clock)))
        self.playlist_size=self.playlist_declared=1200
        request=await self.open_detail()
        ref=request["ref"];snap=request["snapshot"]
        for page in range(1,30):
            tick[0]=page*5
            r=await self.req("playlist",{**request,"offset":page*40})
            data=r.json()
            self.assertEqual((r.status_code,data.get("state"),data.get("offset")),(200,"ready",page*40),r.text)
            self.assertEqual([t["title"] for t in data["rows"]],
                             ["Cloud song "+str(i) for i in range(1000+page*40,1040+page*40)])
            self.assertEqual(data["snapshot"],snap)
            if page==14:
                self.assertEqual((await self.play(data["rows"][0]["ref"])).json()["state"],"applied")
        self.assertIsNone(data["nextOffset"]);self.assertEqual(len(self.writes),1)
        self.assertEqual((await self.req("playlist",{"ref":ref,"snapshot":None,"offset":0})).json()["state"],"target_changed")
        # No full-playlist download for each 40 rows: initial fetch, pre-play
        # authoritative check, and one resumable read checkpoint at t=90.
        self.assertEqual(sum(bool(c[2] and c[2].get("op")=="playlist") for c in self.calls),3)
        with patch.dict(main._RATE_LIMITS,music_plugin_browse=31):
            limited=await self.search()
            self.assertEqual(limited.status_code,429);self.assertIn("retry-after",limited.headers)
            self.assertEqual((await self.play(data["rows"][-1]["ref"])).json()["state"],"applied")
        with patch.dict(main._RATE_LIMITS,music_control_write=2):
            self.assertEqual((await self.play(data["rows"][-1]["ref"])).status_code,429)
            self.assertEqual((await self.search()).status_code,200)

    async def test_recover_page_30_after_41s_idle_181s_and_long_song(self):
        from types import SimpleNamespace
        tick=[0];clock=lambda:tick[0]
        self.enterContext(patch.object(p,"_browse_clock",new=clock))
        self.enterContext(patch.object(p,"time",new=SimpleNamespace(time=clock)))
        self.playlist_size=self.playlist_declared=1200
        listing=(await self.req("playlists",{"offset":0})).json()["rows"][0]
        selector=listing["playlistKey"]
        self.assertRegex(selector,r"^[a-f0-9]{64}$")
        self.assertNotIn("77777777777",selector)
        opened=(await self.req("playlist",{"ref":listing["ref"],"offset":0,"snapshot":None})).json()
        req={"ref":opened["playlistRef"],"offset":1160,"snapshot":opened["snapshot"]}
        first=(await self.req("playlist",req)).json()
        target=first["rows"][1]
        self.assertEqual(target["title"],"Cloud song 2161")
        tick[0]=41
        self.assertEqual((await self.play(target["ref"])).json()["state"],"target_changed")
        renewed=(await self.req("playlist",req)).json()
        self.assertEqual(renewed["rows"][1]["targetKey"],target["targetKey"])
        self.assertNotEqual(renewed["rows"][1]["ref"],target["ref"])
        for delay in (181,241):
            tick[0]+=delay
            self.assertEqual((await self.req("playlist",req)).json()["state"],"target_changed")
            self.assertEqual((await self.play(renewed["rows"][1]["ref"])).json()["state"],"target_changed")
            recovered=(await self.req("playlist",{"playlistKey":selector,"offset":1160})).json()
            self.assertEqual((recovered["state"],recovered["offset"],recovered["count"],recovered["nextOffset"]),("ready",1160,1200,None))
            self.assertEqual((recovered["playlistKey"],recovered["playlistVersion"]),(selector,first["playlistVersion"]))
            self.assertEqual(recovered["rows"][1]["targetKey"],target["targetKey"])
            self.assertNotEqual(recovered["snapshot"],req["snapshot"])
            self.assertNotEqual(recovered["playlistRef"],req["ref"])
            req={"ref":recovered["playlistRef"],"offset":1160,"snapshot":recovered["snapshot"]}
            renewed=recovered
        self.assertEqual(len(self.writes),0)
        self.assertEqual((await self.play(selector)).json()["state"],"invalid_request")
        self.assertEqual((await self.play(renewed["rows"][1]["ref"])).json()["state"],"applied")
        self.assertEqual(self.queue[self.current]["id"],"2161")
        self.assertEqual(len(self.writes),1)

    async def test_recovery_not_resurrection_after_hard_expiry_and_cache_loss(self):
        tick=[0];self.enterContext(patch.object(p,"_browse_clock",new=lambda:tick[0]))
        req=await self.open_detail();old=(await self.req("playlist",req)).json()
        for t in range(100,p.BROWSE_MAX,100):
            tick[0]=t;self.assertEqual((await self.req("playlist",req)).json()["state"],"ready")
        tick[0]=p.BROWSE_MAX
        self.assertEqual((await self.req("playlist",req)).json()["state"],"target_changed")
        p._refs.clear();p._snapshots.clear() # no worker-local pre-existing proof
        recovered=(await self.req("playlist",{"playlistKey":old["playlistKey"],"offset":40})).json()
        self.assertEqual(recovered["rows"][0]["targetKey"],old["rows"][0]["targetKey"])
        self.assertEqual(recovered["playlistVersion"],old["playlistVersion"])
        self.assertNotEqual(recovered["snapshot"],old["snapshot"])
        self.assertEqual((await self.req("playlist",req)).json()["state"],"target_changed")
        self.assertFalse(self.writes)

    async def test_same_title_reorder_and_shrinking_require_new_selection(self):
        def duplicate_names(data):
            data["tracks"][40]["name"]=data["tracks"][41]["name"]="合成同名曲目"
        self.playlist_transform=duplicate_names
        old=(await self.req("playlist",await self.open_detail())).json()
        def reordered(data):
            duplicate_names(data);data["tracks"][40],data["tracks"][41]=data["tracks"][41],data["tracks"][40]
        self.playlist_transform=reordered
        self.assertEqual((await self.play(old["rows"][0]["ref"])).json()["state"],"target_changed")
        fresh=(await self.req("playlist",{"playlistKey":old["playlistKey"],"offset":40})).json()
        self.assertEqual(fresh["rows"][0]["title"],old["rows"][0]["title"])
        self.assertEqual(fresh["playlistKey"],old["playlistKey"])
        self.assertNotEqual(fresh["playlistVersion"],old["playlistVersion"])
        self.assertNotEqual(fresh["rows"][0]["targetKey"],old["rows"][0]["targetKey"])
        self.assertFalse(self.writes)
        self.playlist_transform=None;self.playlist_size=self.playlist_declared=23
        shrunk=(await self.req("playlist",{"playlistKey":old["playlistKey"],"offset":200})).json()
        self.assertEqual((shrunk["state"],shrunk["offset"],shrunk["count"]),("ready",0,23))
        self.assertNotEqual(shrunk["playlistVersion"],old["playlistVersion"])
        self.assertFalse(self.writes)

    async def test_recovery_current_identity_membership_and_read_only_scope(self):
        first=(await self.req("playlist",await self.open_detail())).json()
        body={"playlistKey":first["playlistKey"],"offset":40}
        self.assertEqual((await self.req("playlist",body,1)).json()["state"],"target_changed")
        real=self.provider[0];self.provider[0]="333333333333333" # same visible name
        before=sum(bool(c[2] and c[2].get("op")=="playlist") for c in self.calls)
        self.assertEqual((await self.req("playlist",body)).json(),{"state":"target_changed"})
        self.assertEqual(sum(bool(c[2] and c[2].get("op")=="playlist") for c in self.calls),before)
        self.provider[0]="bad-provider"
        self.assertEqual((await self.req("playlist",body)).json(),{"state":"invalid_provider"})
        self.provider[0]=real;self.listed=False
        self.assertEqual((await self.req("playlist",body)).json(),{"state":"target_changed"})
        self.listed=True
        for malformed in ({**body,"playlistKey":"77777777777"}, {**body,"rawId":"77777777777"}):
            before=len(self.calls)
            self.assertEqual((await self.req("playlist",malformed)).json()["state"],"invalid_request")
            self.assertEqual(len(self.calls),before)
        self.after=lambda op:auth.revoke_session(self.cookies[0]) if op=="isLiked" else None
        denied=await self.req("playlist",body)
        self.assertEqual((denied.status_code,denied.json()),(401,{"error":"unauthorized"}))
        self.assertNotIn("Cloud song",denied.text)
        self.assertFalse(self.writes)

    async def test_provider_changes_during_read_recovery_no_detail_and_no_mutation(self):
        old=(await self.req("playlist",await self.open_detail())).json()
        body={"playlistKey":old["playlistKey"],"offset":40}
        prior=sum(bool(c[2] and c[2].get("op")=="playlist") for c in self.calls)
        self.after=lambda op:self.provider.__setitem__(0,"333333333333") if op=="playlists" else None
        reply=await self.req("playlist",body)
        self.assertEqual(reply.json(),{"state":"target_changed"})
        self.assertEqual(prior,sum(bool(c[2] and c[2].get("op")=="playlist") for c in self.calls))
        self.after=None
        current=(await self.search()).json()
        self.assertEqual(current["provider"],old["provider"]) # identical nickname
        self.assertNotEqual(current["accountKey"],old["accountKey"])
        self.assertFalse(self.writes)

    async def test_recovery_key_and_target_bound_to_queue_and_service_revision(self):
        self.queue=[self.track(100+i) for i in range(55)]
        old=(await self.req("playlist",await self.open_detail())).json()
        body={"playlistKey":old["playlistKey"],"offset":40}
        # Even an inconsistent upstream that changes IDs outside the current
        # queue page without advancing its revision cannot rebase a clicked row.
        self.queue[-1]=self.track(9876)
        changed=(await self.req("playlist",body)).json()
        self.assertEqual(changed["playlistVersion"],old["playlistVersion"])
        self.assertNotEqual(changed["rows"][0]["targetKey"],old["rows"][0]["targetKey"])
        self.assertEqual((await self.play(old["rows"][0]["ref"])).json()["state"],"target_changed")
        self.assertFalse(self.writes)
        self.save(0,"native_plugin_token")
        self.assertEqual((await self.req("playlist",body)).json()["state"],"target_changed")

    async def test_lease_idle_hard_expiry_inflight_prevents_renewal(self):
        tick=[0];self.enterContext(patch.object(p,"_browse_clock",new=lambda:tick[0]))
        req=await self.open_detail()
        # Valid browsing across many real 90s revalidation windows cannot
        # refresh the fixed hard cap or create a replacement snapshot.
        for t in range(100,p.BROWSE_MAX,100):
            tick[0]=t;self.assertEqual((await self.req("playlist",req)).json()["state"],"ready")
        tick[0]=p.BROWSE_MAX
        self.assertEqual((await self.req("playlist",req)).json(),{"state":"target_changed"})
        req=await self.open_detail();tick[0]+=p.BROWSE_IDLE-1
        self.after=lambda op:tick.__setitem__(0,tick[0]+2) if op=="isLiked" else None
        r=await self.req("playlist",req)
        self.assertEqual(r.json(),{"state":"target_changed"});self.assertNotIn("Cloud song",r.text)
        self.after=None
        self.assertEqual((await self.req("playlist",req)).json(),{"state":"target_changed"})

    async def test_scope_digest_and_revocation_during_page(self):
        tick=[0];self.enterContext(patch.object(p,"_browse_clock",new=lambda:tick[0]))
        req=await self.open_detail()
        self.assertEqual((await self.req("playlist",req,1)).json(),{"state":"target_changed"})
        self.provider[0]="700000000001"
        self.assertEqual((await self.req("playlist",req)).json(),{"state":"target_changed"})
        self.provider[0]="100000000000001"
        self.detail_changed=True;tick[0]=p.BROWSE_RECHECK+1
        self.assertEqual((await self.req("playlist",req)).json(),{"state":"target_changed"})
        self.detail_changed=False
        self.assertEqual((await self.req("playlist",req)).json(),{"state":"target_changed"})
        req=await self.open_detail()
        self.after=lambda op:auth.revoke_session(self.cookies[0]) if op=="isLiked" else None
        r=await self.req("playlist",req)
        self.assertEqual((r.status_code,r.json()),(401,{"error":"unauthorized"}))
        self.assertNotIn("Cloud song",r.text);self.assertFalse(self.writes)

    async def test_cache_pressure_and_genuine_retired_snapshot_fail_closed(self):
        req=await self.open_detail()
        for i in range(2080):
            p._issue(("other-user","other-server",1),99,"123","track",{"slot":i},1)
        self.assertNotIn(req["ref"],p._refs)
        self.assertEqual((await self.req("playlist",req)).json()["state"],"ready")
        for _ in range(4):await self.open_detail()
        self.assertEqual(len(p._snapshots),4)
        self.assertEqual((await self.req("playlist",req)).json(),{"state":"target_changed"})

    async def test_known_contracts_require_real_exports_and_unknown_versions_stay_closed(self):
        self.version="0.5.8"
        result=(await self.search()).json()
        self.assertEqual(result["state"],"ready");self.assertNotIn("ref",result["rows"][0])
        req=await self.open_detail()
        self.assertNotIn("ref",(await self.req("playlist",req)).json()["rows"][0])
        self.version="0.5.9"
        self.assertEqual((await self.req("playlist",req)).json(),{"state":"target_changed"})
        result=(await self.search()).json()
        self.assertIn("ref",result["rows"][0])
        self.version="0.5.10"
        self.assertEqual((await self.play(result["rows"][0]["ref"])).json(),{"state":"unsupported_plugin"})
        self.version="0.5.9";self.exports.remove("search")
        self.assertEqual((await self.search()).json(),{"state":"unsupported_plugin"})
        self.assertFalse(self.writes)

    async def test_plugin_changes_mid_page_and_removed_playlist_requires_new_open(self):
        req=await self.open_detail()
        self.listed=False
        self.assertEqual((await self.req("playlist",req)).json(),{"state":"target_changed"})
        self.listed=True
        self.assertEqual((await self.req("playlist",req)).json(),{"state":"target_changed"})
        req=await self.open_detail()
        self.after=lambda op:setattr(self,"version","0.5.8") if op=="isLiked" else None
        r=await self.req("playlist",req)
        self.assertEqual(r.json(),{"state":"target_changed"});self.assertNotIn("Cloud song",r.text)
        self.after=None;self.version="0.5.9"
        self.assertEqual((await self.req("playlist",req)).json(),{"state":"target_changed"})
