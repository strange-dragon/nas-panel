"""Panel ASGI/CSRF, real sessions and per-user encrypted store; deterministic native wire contract."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch, AsyncMock

import httpx
from app import auth, config, main, music_native_library as lib, music_native_queue as n
from app.integrations import store,runtime
from app.rate_limit import SlidingWindowLimiter


class LibraryPlayback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=root/"panel.db",SESSION_SECRET="test"*12,
                              SERVICE_ENCRYPTION_KEY="test-key"*8,PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth,"is_configured",return_value=True))
        self.enterContext(patch.object(main,"_REQUEST_LIMITER",new=SlidingWindowLimiter()))
        await main.startup()
        self.svc=store.create_service({"name":"music","adapter_id":"webmusic","base_url":"https://music.test",
                                      "public_url":"https://music.test","visibility":"members"},"admin")
        self.sid=self.svc["id"];self.user_revs=[self.svc["revision"]]*2
        self.users=[{"id":c*64,"role":"member","groups":[]} for c in ("a","b")]
        self.cookies=[auth.create_session(u,"") for u in self.users]
        self.tokens=["ypm_api_"+c*43 for c in ("a","b")]
        self.panel=httpx.AsyncClient(base_url="https://panel.test",transport=httpx.ASGITransport(app=main.app))
        self.addAsyncCleanup(self.panel.aclose)
        self.queue=[[],[]];self.index=[0,0];self.revisions=[25,25];self.calls=[];self.posts=[]
        self.likes=[{},{}];self.favorite_writes=[];self.batch_works=True;self.lose_favorite=False;self.after_batch=None
        self.active=True;self.version=2;self.admin=False;self.lost=False;self.after=None;self.after_post=None
        self.catalog=[{"source":"local","id":f"/private/NAS/album/{i}.flac","name":"track "+str(i),
                       "added":"2026-12-22T01:02:03.123456","duration":3,"album":{"id":"/secret/album","name":"album","imageUrl":"https://private.test/cover"},
                       "url":"https://secret.test/stream","artists":[{"id":"/secret/artist","name":"AC/DC","imageUrl":"file:///private/cover.jpg"}]} for i in range(61)]
        self.catalog[2]["name"]="/secret/should-not-appear"
        async def client(base,**kw):
            self.assertEqual(base,"https://music.test");self.assertIn(kw["limit"],(8192,n.MAX_BODY));self.assertTrue(kw["credentials"])
            return httpx.AsyncClient(transport=httpx.MockTransport(self.upstream),follow_redirects=False)
        self.enterContext(patch.object(lib,"upstream_client",new=client))
        self.enterContext(patch.object(n,"upstream_client",new=client))
        for i in range(2):self.save(i,"native_library_token")
    def save(self,i,key):
        uid=self.users[i]["id"]
        self.assertTrue(store.save_credentials(self.sid,uid,{"token":"mcp-other-account",key:self.tokens[i]},uid,expected_revision=self.user_revs[i]));self.user_revs[i]=store.get_service(self.sid,uid)["revision"]
    def snapshot(self,i):
        return {"activeDeviceId":f"device{i}" if self.active else None,"leaseExpiresAt":int(time.time()*1000)+20000,
                "authorityVersion":self.version,"revision":self.revisions[i],"snapshot":{"tracks":deepcopy(self.queue[i]),"index":self.index[i],"shuffle":False,"playing":True}}
    def upstream(self,req):
        path=req.url.path;token=req.headers["authorization"].removeprefix("Bearer ");i=self.tokens.index(token)
        self.assertNotIn("cookie",req.headers);self.calls.append((req.method,path,i))
        if path=="/api/v1/me":
            self.assertEqual(req.method,"GET")
            return httpx.Response(200,json={"user":{"id":i+1,"name":"Native "+str(i),"isAdmin":self.admin}},headers={"Set-Cookie":"ypm_session=test; Path=/"})
        self.assertEqual(req.headers["x-ypm-account"],str(i+1))
        if path=="/api/v1/playback/session":return httpx.Response(200,json={"session":self.snapshot(i)})
        if path=="/api/v1/library/search":
            self.assertEqual(set(req.url.params.keys()),{"kind","q","offset"});self.assertEqual(req.url.params["kind"],"tracks")
            offset=int(req.url.params["offset"]);self.assertEqual(offset%50,0);tracks=deepcopy(self.catalog)
            if self.after:self.after()
            return httpx.Response(200,json={"tracks":tracks[offset:offset+50],"more":offset+50<len(tracks),"total":len(tracks),"albums":[],"artists":[]})
        if path=="/api/v1/favorites/batch":
            self.assertEqual(req.method,"POST")
            keys=json.loads(req.content)["keys"];self.assertLessEqual(len(keys),50)
            self.assertTrue(all(key.startswith("local:/private/NAS/album/") for key in keys))
            if self.after_batch:self.after_batch()
            return httpx.Response(200,json={"liked":{k:k in self.likes[i] for k in keys}}) if self.batch_works else httpx.Response(503)
        if path=="/api/v1/favorites":
            self.assertEqual(req.method,"POST")
            b=json.loads(req.content);self.favorite_writes.append(b)
            if b["on"]:self.likes[i][b["key"]]=b["track"]
            else:self.likes[i].pop(b["key"],None)
            if self.lose_favorite:raise httpx.ReadTimeout("ambiguous",request=req)
            return httpx.Response(200,json={"on":b["on"],"count":len(self.likes[i])})
        self.assertEqual((req.method,path),("POST","/api/v1/playback/authority/intent"))
        body=json.loads(req.content);self.posts.append(body)
        self.assertEqual(body["action"],"playTrack");self.assertEqual(set(body),{"action","expectedRevision","intentId","payload"})
        self.assertEqual(set(body["payload"]),{"track"});t=body["payload"]["track"]
        self.assertEqual(t["source"],"local");self.assertNotIn("url",t);self.assertNotIn("imageUrl",str(t));self.assertNotIn("/secret/artist",str(t))
        if self.lost:raise httpx.ReadTimeout("ambiguous",request=req)
        if body["expectedRevision"]!=self.revisions[i]:return httpx.Response(409,json={"code":"revision_conflict"})
        seen=next((j for j,v in enumerate(self.queue[i]) if [v["source"],v["id"]]==[t["source"],t["id"]]),None)
        if seen is None:
            seen=self.index[i]+1 if self.queue[i] else 0;self.queue[i].insert(seen,t)
        self.index[i]=seen;self.revisions[i]+=1
        if self.after_post:self.after_post()
        return httpx.Response(200,json={"session":self.snapshot(i)})
    def headers(self,i):
        return {"Origin":"https://panel.test","X-NAS-User-ID":self.users[i]["id"],"X-NAS-Service-Revision":str(self.user_revs[i]),"Cookie":auth.SESSION_COOKIE+"="+self.cookies[i]}
    async def request(self,path,body,i=0):
        return await self.panel.post("/api/services/"+self.sid+"/music-control/native/library/"+path,headers=self.headers(i),json=body)
    async def read(self,page=0,i=0):
        return (await self.request("search",{"q":"track","page":page},i)).json()
    async def args(self,page=0,slot=0):
        r=await self.read(page)
        return {"q":"track","page":page,"ref":r["rows"][slot]["ref"],"intentId":"a"*32}
    async def play(self,b,i=0):return (await self.request("play",b,i)).json()["state"]
    async def test_combined_grant_plays_current_account_only(self):
        uid=self.users[0]["id"];self.user_revs[0]=store.save_credentials(self.sid,uid,
            {"token":"unrelated-mcp","native_scoped_token":self.tokens[0],"native_scopes":"library,plugin"},uid,expected_revision=self.user_revs[0])
        q=await self.read();self.assertNotIn("favoriteRef",q["rows"][0])
        ref=await self.args(0,0);self.assertEqual(await self.play(ref,1),"target_changed");self.assertEqual(await self.play(ref),"applied")
        self.assertEqual(len(self.posts),1)

    async def test_paged_projection_click_empty_insert_and_existing(self):
        r=await self.read(1)
        self.assertEqual((r["account"],r["total"],r["more"],len(r["rows"])),("Native 0",61,False,11))
        self.assertNotIn("/private",str(r));self.assertNotIn("ypm_api",str(r));self.assertNotIn("https://",str(r))
        self.assertEqual(r["rows"][0]["artists"],["AC/DC"]);self.assertEqual((await self.read())["rows"][2]["title"],"未命名曲目")
        b=await self.args(1,3)
        self.assertEqual(await self.play(b,1),"target_changed");self.assertFalse(self.posts)
        self.assertEqual(await self.play(b),"applied");self.assertEqual(await self.play(b),"target_changed");self.assertEqual(len(self.posts),1)
        self.assertEqual(self.queue[0][0]["id"],self.catalog[53]["id"]);self.assertEqual(self.queue[1],[])
        b=await self.args(0,0);self.assertTrue((await self.request("play",b)).json()["inserted"])
        b=await self.args(1,3);self.assertFalse((await self.request("play",b)).json()["inserted"])
        self.assertEqual((len(self.queue[0]),self.index[0]),(2,0));self.assertEqual(self.queue[0][0]["id"],self.catalog[53]["id"])
    async def test_favorites_require_exact_separate_grant_account_and_index(self):
        q=await self.read();self.assertNotIn("favoriteRef",q["rows"][0]);self.assertFalse(any("favorites" in p for _,p,_ in self.calls))
        self.save(0,"native_local_favorite_token");self.save(1,"native_local_favorite_token")
        self.active=False
        q=await self.read(1);self.assertNotIn("/private",str(q));r=q["rows"][3]
        self.assertIs(r["liked"],False);self.assertNotIn("ref",r)
        b={"q":"track","page":1,"ref":r["favoriteRef"],"on":True}
        self.assertEqual((await self.request("favorite",b,1)).json()["state"],"target_changed")
        # Client can't turn a play ticket or path into an arbitrary favourite.
        self.assertEqual((await self.request("favorite",{**b,"path":"/tmp/x"})).json()["state"],"invalid_request")
        self.catalog[53].update(added="2026-12-23T02:01:03",artists=[{"name":"AC/DC","id":"ar:ac/dc","imageUrl":"file:///secret"}],
                                album={"name":"Cool Album","id":"al:ac/dc\x01cool album","artists":[{"name":"AC/DC","id":"ar:ac/dc"}]})
        self.assertEqual((await self.request("favorite",b)).json()["state"],"target_changed")
        r=(await self.read(1))["rows"][3];b["ref"]=r["favoriteRef"]
        self.assertEqual((await self.request("favorite",b)).json(),{"state":"favorite_saved","account":"Native 0","accountId":1,"title":"track 53","on":True})
        self.assertEqual((await self.request("favorite",b)).json()["state"],"target_changed")
        self.assertEqual(len(self.favorite_writes),1);track=self.likes[0]["local:"+self.catalog[53]["id"]];self.assertEqual(track["id"],self.catalog[53]["id"])
        self.assertNotIn("imageUrl",str(track));self.assertNotIn("secret.test",str(track));self.assertEqual(self.likes[1],{})
        self.assertEqual(track["artists"],[{"id":"ar:ac/dc","name":"AC/DC"}]);self.assertEqual(track["album"]["id"],"al:ac/dc\x01cool album")
        r=(await self.read(1))["rows"][3];self.assertTrue(r["liked"])
        first=dict(b);self.lose_favorite=True
        b.update(ref=r["favoriteRef"],on=False)
        self.assertEqual((await self.request("favorite",b)).json()["state"],"unknown")
        self.assertEqual(len(self.favorite_writes),2);self.assertFalse(self.likes[0])
        # Reusing an old add receipt after undo cannot apply an ABA replay.
        self.assertEqual((await self.request("favorite",first)).json()["state"],"target_changed");self.assertEqual(len(self.favorite_writes),2)
        self.save(0,"native_library_token")
        self.assertEqual((await self.request("favorite",b)).json()["state"],"not_configured")
    async def test_favorite_grant_must_be_verified_ordinary_and_never_sent_to_mcp(self):
        uid=self.users[0]["id"];new={"token":"mcp-other-account","native_local_favorite_token":self.tokens[0]}
        url="/api/services/"+self.sid+"/credentials"
        body=lambda:{"revision":self.user_revs[0],"credentials":new}
        raw=await self.panel.put(url,headers=self.headers(0),json=body());self.assertEqual(raw.json()["error"],"native_token_requires_verification")
        verify=AsyncMock(return_value="verified")
        async def update():return (await self.panel.post(url+"/verify-and-save",headers=self.headers(0),json=body())).json()
        with patch.object(runtime,"verify_draft_credentials",new=verify):
            self.admin=True;self.assertFalse((await update())["saved"]);self.admin=False
            self.assertTrue((await update())["saved"]);self.user_revs[0]=store.get_service(self.sid,uid)["revision"]
        self.assertEqual(verify.await_args.args[2],{"token":"mcp-other-account"})
        self.assertEqual(store.load_credentials(self.sid,uid),{"token":"mcp-other-account"})
        self.assertEqual(store.load_music_favorite_token(self.sid,uid,expected_revision=self.user_revs[0]),self.tokens[0])
    async def test_removed_favorite_token_during_readback_blocks_write(self):
        self.save(0,"native_local_favorite_token")
        q=await self.read(1);b={"q":"track","page":1,"ref":q["rows"][2]["favoriteRef"],"on":True}
        self.after_batch=lambda:self.save(0,"native_library_token")
        self.assertEqual((await self.request("favorite",b)).status_code,409)
        self.assertEqual(self.favorite_writes,[])

    async def test_favorite_failure_does_not_hide_library(self):
        self.save(0,"native_local_favorite_token"); self.batch_works=False
        q=await self.read();self.assertEqual(q["state"],"ready");self.assertTrue(q["favoritesUnavailable"])
        self.assertIn("ref",q["rows"][0]);self.assertNotIn("favoriteRef",q["rows"][0])
    async def test_ref_binds_location_offset_mtime_target_and_queue_revision(self):
        b=await self.args();b2=dict(b,page=1);self.assertEqual(await self.play(b2),"target_changed")
        self.assertEqual(await self.play(dict(b,q="alternate")),"target_changed")
        self.catalog.reverse();self.assertEqual(await self.play(b),"target_changed")
        b=await self.args();self.catalog[0]["added"]="2026-12-23T11:12:13Z";self.assertEqual(await self.play(b),"target_changed")
        b=await self.args();self.revisions[0]+=1;self.assertEqual(await self.play(b),"target_changed")
        self.assertFalse(self.posts)
    async def test_revision_race_after_lookup_upstream_rejects_and_no_retry(self):
        b=await self.args();self.after=lambda:self.revisions.__setitem__(0,self.revisions[0]+1)
        self.assertEqual(await self.play(b),"target_changed");self.assertEqual(len(self.posts),1);self.assertFalse(self.queue[0])
    async def test_draft_requires_explicit_grant_never_exported_to_mcp(self):
        self.save(0,"native_token");calls=len(self.calls);self.assertEqual((await self.read())["state"],"not_configured");self.assertEqual(len(self.calls),calls)
        uid=self.users[0]["id"];self.assertEqual(store.load_music_native_token(self.sid,uid,expected_revision=self.user_revs[0]),self.tokens[0]);self.assertIsNone(store.load_music_library_token(self.sid,uid,expected_revision=self.user_revs[0]))
        creds={"token":"mcp-of-a-different-account","native_library_token":self.tokens[1]}
        raw=await self.panel.put("/api/services/"+self.sid+"/credentials",headers=self.headers(0),json={"revision":self.user_revs[0],"credentials":creds})
        self.assertEqual(raw.json()["error"],"native_token_requires_verification")
        verify=AsyncMock(return_value="verified")
        async def update():
            return (await self.panel.post("/api/services/"+self.sid+"/credentials/verify-and-save",headers=self.headers(0),json={"revision":self.user_revs[0],"credentials":creds})).json()
        with patch.object(runtime,"verify_draft_credentials",new=verify):
            self.admin=True;self.assertFalse((await update())["saved"]);self.admin=False
            self.assertTrue((await update())["saved"]);self.user_revs[0]=store.get_service(self.sid,self.users[0]["id"])["revision"]
        self.assertEqual(verify.await_args.args[2],{"token":"mcp-of-a-different-account"})
        self.assertEqual(store.load_credentials(self.sid,uid),{"token":"mcp-of-a-different-account"});self.assertEqual((await self.read())["account"],"Native 1")
        self.save(0,"native_token");self.assertEqual((await self.read())["state"],"not_configured")
    async def test_only_indexed_local_track_no_arbitrary_path_metadata_or_generic_action(self):
        b=await self.args()
        for field,value in (("path","/not/chosen.mp3"),("action","clearQueue"),("track",{}),("source","plugin")):
            self.assertEqual(await self.play(dict(b,**{field:value})),"invalid_request")
        for bad in ({"source":"plugin"},{"id":"https://media.example/test.mp3"},{"id":"/music/../etc/file.flac"},{"id":"/music/not-audio.txt"},{"added":"unknown"}):
            original=self.catalog[0].copy();self.catalog[0].update(bad)
            self.assertIn((await self.read())["state"],("unavailable","unsupported_source"));self.catalog[0]=original
        self.catalog[1]=dict(self.catalog[0]);self.assertEqual((await self.read())["state"],"ambiguous_track");self.assertFalse(self.posts)
    async def test_readonly_old_no_renderer_and_ambiguous_or_stale_queue(self):
        for active,version,state in [(False,2,"no_player"),(True,1,"unsupported")]:
            self.active,self.version=active,version;r=await self.read();self.assertEqual(r["playerState"],state);self.assertNotIn("ref",r["rows"][0])
        self.active,self.version=True,2
        self.queue[0]=[dict(self.catalog[0]),dict(self.catalog[0])]
        self.assertEqual(await self.play(await self.args()),"ambiguous_track");self.queue[0].pop();self.queue[0][0].pop("added")
        self.assertEqual(await self.play(await self.args()),"target_changed");self.assertFalse(self.posts)
    async def test_unknown_receipt_or_network_error_and_same_stable_intent(self):
        b=await self.args();self.lost=True
        self.assertEqual(await self.play(b),"unknown");self.assertEqual(len(self.posts),1)
        self.assertEqual(await self.play(b),"unknown");self.assertEqual(self.posts[0],self.posts[1])
        self.lost=False;self.after_post=lambda:self.queue[0][0].update(added="2026-12-24T01:02:03Z")
        self.assertEqual(await self.play(b),"unknown");self.assertEqual(len(self.posts),3)
    async def test_revoke_during_search_or_write_no_result_leak(self):
        b=await self.args();self.after=lambda:self.save(0,"native_token")
        r=await self.request("play",b);self.assertEqual((r.status_code,r.json()),(409,{"error":"service_changed"}));self.assertFalse(self.posts)
        self.after=None;self.save(0,"native_library_token");b=await self.args();self.after_post=lambda:self.save(0,"native_token")
        r=await self.request("play",b);self.assertEqual(r.status_code,409);self.assertNotIn("track",r.text);self.assertEqual(len(self.posts),1)
    async def test_bounded_queries_blank_source_and_empty_page(self):
        for q,page in (("",0),(" "*3,0),("q",True),("q",200),("q",-1),("q"*81,0)):
            self.assertEqual((await self.request("search",{"q":q,"page":page})).json()["state"],"invalid_request")
        self.assertFalse(self.calls)
        self.catalog=[];r=await self.read()
        self.assertEqual((r["state"],r["rows"],r["total"]),("ready",[],0));self.assertEqual((await self.read(1))["state"],"target_changed")

    async def test_other_queue_entries_preserved_and_malformed_unseen_id_fails_closed(self):
        self.queue[0]=[dict(self.catalog[k]) for k in (6,7,8)]
        b=await self.args();self.after_post=lambda:self.queue[0][0].update(id="/invented-path.mp3")
        self.assertEqual(await self.play(b),"unknown");self.assertEqual(len(self.posts),1)
        self.after_post=None
        self.queue[0]=[dict(self.catalog[0]) for _ in range(45)];self.queue[0][44]={"source":"local"}
        b=await self.args(0,3)
        self.assertEqual(await self.play(b),"unavailable");self.assertEqual(len(self.posts),1)
