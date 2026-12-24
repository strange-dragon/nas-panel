"""Real ASGI middleware/session cookies/ACL/encrypted SQLite; only Jellyfin is synthetic."""
from collections import OrderedDict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from app import auth, config, main, jellyfin_resume as jr
from app.integrations import store

S, I = "9"*32, "8"*32


class JellyfinResume(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=root/"db",SESSION_SECRET="s"*48,
            SERVICE_ENCRYPTION_KEY="k"*48,PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth,"is_configured",return_value=True))
        self.enterContext(patch.object(main,"_REQUEST_LIMITER",main.SlidingWindowLimiter()))
        self.enterContext(patch.object(jr,"_tickets",OrderedDict()))
        await main.startup()
        self.users={c:{"id":c*64,"role":"admin" if c=="a" else "member","groups":["family"] if c=="b" else []} for c in "abc"}
        self.cookies={c:auth.create_session(u,"") for c,u in self.users.items()}
        self.svc=store.create_service({"name":"jelly","adapter_id":"jellyfin","visibility":"groups",
            "allowed_groups":["family"],"public_url":"https://watch.test","base_url":"https://j.test/prefix"},self.users["a"]["id"])
        self.sid=self.svc["id"]; self.base="/api/services/"+self.sid
        for c in "ab":
            store.save_credentials(self.sid,self.users[c]["id"],{"resume_token":"personal-"+c},self.users[c]["id"])
        self.panel=httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="https://panel.test")
        self.addAsyncCleanup(self.panel.aclose);self.posts=[];self.reads=[];self.version="12.1.0";self.policy_admin=False
        self.ticks=18987432134;self.played=False;self.empty=False;self.me_server=S;self.device=True;self.session_owner=None
        self.on_sessions=None;self.lost=False;self.caps=True;self.dup=False;self.shared=False;self.foreign=False;self.swap=False
        async def client(base,**kw):
            self.assertEqual(base,"https://j.test/prefix");self.assertTrue(kw["credentials"]);self.assertLessEqual(kw["limit"],512*1024)
            return httpx.AsyncClient(transport=httpx.MockTransport(self.upstream))
        self.enterContext(patch.object(jr,"upstream_client",side_effect=client))

    def fixture_session(self,c):
        return {"ServerId":S,"UserId":(self.session_owner or c)*32,"Id":("1" if c=="a" else "2")*32,
            "DeviceId":"raw-device-"+c,"DeviceName":getattr(self,"device_label","客厅电视") if c=="a" else "书房电脑",
            "AdditionalUsers":[] if not self.shared else [{"UserId":"e"*32}],"IsActive":True,"SupportsMediaControl":True,
            "SupportsRemoteControl":self.caps,"PlayableMediaTypes":["Video"], "RemoteEndPoint":"https://secret.internal",
            "NowPlayingItem":None}

    def upstream(self,req):
        path=req.url.path.removeprefix("/prefix")
        if path=="/System/Info/Public":
            self.assertNotIn("authorization",req.headers)
            return httpx.Response(200,json={"Version":self.version,"ProductName":"Jellyfin Server","Id":S})
        self.assertNotIn("x-emby-token",req.headers);self.assertNotIn("personal-",str(req.url))
        token=req.headers["authorization"].removeprefix('MediaBrowser Client="NAS Panel", Token="').removesuffix('"')
        self.assertIn(token,("personal-a","personal-b","api-key"))
        c=token[-1]; q=req.url.params
        if req.method=="POST":
            self.assertIn("trace",req.extensions);self.assertTrue(path.endswith("/Playing"))
            self.assertEqual(dict(q),{"playCommand":"PlayNow","itemIds":I,"startPositionTicks":str(self.ticks)})
            self.assertEqual(path,"/Sessions/"+self.fixture_session(c)["Id"]+"/Playing")
            self.posts.append(c)
            if self.lost: raise httpx.ReadTimeout("response lost", request=req)
            return httpx.Response(204)
        self.reads.append((c,path))
        if path=="/Users/Me":
            if token=="api-key": return httpx.Response(400)
            return httpx.Response(200,json={"ServerId":self.me_server,"Id":("e" if self.swap else c)*32,
                "Policy":{"IsAdministrator":self.policy_admin,"EnableMediaPlayback":True,"IsDisabled":False}})
        if path=="/UserItems/Resume":
            self.assertEqual(q["userId"],("e" if self.swap else c)*32)
            return httpx.Response(200,json={"Items":[] if self.empty else [{"Id":I,"Type":"Movie","RunTimeTicks":899999999999,
                    "UserData":{"Played":self.played,"PlaybackPositionTicks":self.ticks},"Path":"/private/media"}]})
        self.assertEqual(path,"/Sessions");self.assertEqual(q["controllableByUserId"],("e" if self.swap else c)*32)
        self.assertEqual(q["activeWithinSeconds"],"180")
        own=self.fixture_session(c);other=self.fixture_session("b" if c=="a" else "a")
        rows=[other,own] if self.device else []
        if self.dup: rows.append(dict(own,Id="4"*32))
        if self.on_sessions:self.on_sessions()
        return httpx.Response(200,json=rows)

    def hdr(self,c,rev=None):
        return {"Origin":"https://panel.test","Cookie":auth.SESSION_COOKIE+"="+self.cookies[c],"X-NAS-User-ID":self.users[c]["id"],
                "X-NAS-Service-Revision":str(rev if rev is not None else store.get_service(self.sid,self.users[c]["id"])["revision"])}
    async def targets(self,c="a",item=I):
        return await self.panel.get(self.base+"/jellyfin-resume/"+S+"/"+item+"/targets",headers=self.hdr(c))
    async def post(self,t,c="a",headers=None,extra=None):
        return await self.panel.post(self.base+"/jellyfin-resume/submit",json={"ticket":t,**(extra or {})},headers=headers or self.hdr(c))
    async def ticket(self,c="a"):
        response=await self.targets(c);self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()["state"],"ready",response.text);self.assertEqual(len(response.json()["devices"]),1)
        self.assertEqual(response.json()["devices"][0]["name"],self.fixture_session(c)["DeviceName"])
        self.assertEqual(response.headers["cache-control"],"no-store")
        for private in ("personal-",S,I,"raw-device","secret.internal","/private",self.fixture_session(c)["Id"]):
            self.assertNotIn(private,response.text)
        return response.json()["devices"][0]["ticket"]

    async def test_scope_exact_position_duplicate_submit_and_other_accounts(self):
        t=await self.ticket()
        self.assertEqual((await self.post(t,"b")).json(),{"state":"changed"})
        self.assertEqual((await self.post(t)).json(),{"state":"sent"})
        self.assertEqual((await self.post(t)).json(),{"state":"changed"})
        self.assertEqual((await self.post(await self.ticket("b"),"b")).json(),{"state":"sent"})
        self.assertEqual(self.posts,["a","b"])
        n=len(self.reads);self.assertEqual((await self.targets("c")).status_code,404);self.assertEqual(len(self.reads),n)

    async def test_personal_rotation_preserves_other_users_ticket_and_inflight_read(self):
        ta = await self.ticket("a")
        tb = await self.ticket("b")
        old = self.hdr("b")
        uid = self.users["b"]["id"]
        def rotate():
            self.on_sessions = None
            store.save_credentials(self.sid, uid, {"resume_token":"personal-b"}, uid)
        self.on_sessions = rotate
        self.assertEqual((await self.post(ta,"a")).json()["state"],"sent")
        self.assertEqual((await self.post(tb,"b",headers=old)).status_code,409)
        self.assertEqual((await self.post(tb,"b")).json()["state"],"changed")
        self.assertEqual(self.posts,["a"])
        store.delete_credentials(self.sid,uid,uid)
        store.save_credentials(self.sid,uid,{"resume_token":"personal-b"},uid)
        self.assertEqual((await self.post(tb,"b",headers=old)).status_code,409)
        self.assertEqual((await self.post(tb,"b")).json()["state"],"changed")

    async def test_progress_item_identity_target_and_revoke(self):
        t=await self.ticket();self.ticks+=1;self.assertEqual((await self.post(t)).json()["state"],"changed")
        t=await self.ticket();self.played=True;self.assertEqual((await self.post(t)).json()["state"],"changed");self.played=False
        t=await self.ticket();self.empty=True;self.assertEqual((await self.post(t)).json()["state"],"changed");self.empty=False
        t=await self.ticket();self.swap=True;self.assertEqual((await self.post(t)).json()["state"],"changed");self.swap=False
        t=await self.ticket();self.session_owner="d";self.assertEqual((await self.post(t)).json()["state"],"changed");self.session_owner=None
        t=await self.ticket();self.on_sessions=lambda:auth.revoke_session(self.cookies["a"])
        self.assertEqual((await self.post(t)).status_code,401);self.assertFalse(self.posts)

    async def test_device_labels_with_normal_punctuation_and_hidden_or_sensitive_text(self):
        for label in ("TV 1.0", "TV: Living Room", "客厅：电视"):
            self.device_label=label
            self.assertEqual((await self.post(await self.ticket())).json(),{"state":"sent"})
        for label in ("Bad\u202ename", "Tab\tTV", "personal-a TV", "raw-device-a", "/private/path"):
            self.device_label=label
            self.assertEqual((await self.targets()).json(),{"state":"no_device"})

    async def test_unsafe_versions_privilege_and_empty_devices(self):
        for self.version in ("10.11.15","12.0.0","12.0","12.0-rc.5","12.5.0","13.0","",True):
            self.assertEqual((await self.targets()).json()["state"],"unsupported")
        for self.version in ("12.1.0","12.2.0","12.3.0","12.4.0"):
            self.assertEqual((await self.targets()).json()["state"],"ready")
        self.me_server="4"*32;self.assertEqual((await self.targets()).json()["state"],"not_authorized");self.me_server=S
        self.policy_admin=True
        self.assertEqual((await self.targets()).json()["state"],"not_authorized");self.policy_admin=False
        for key in ("shared","dup"):
            setattr(self,key,True);self.assertEqual((await self.targets()).json()["state"],"no_device");setattr(self,key,False)
        self.caps=False;self.assertEqual((await self.targets()).json()["state"],"no_device");self.caps=True
        self.device=False;self.assertEqual((await self.targets()).json()["state"],"no_device");self.assertFalse(self.posts)

    async def test_canonical_patch_version_bounds(self):
        for self.version in ("12.0.1","12.1.00","12.4.01","12.4.2-rc1","12.4.2+dev","12.4.65535","12.4.１"):
            self.assertEqual((await self.targets()).json(),{"state":"unsupported"})
        for self.version in ("12.1.14","12.4.2"):
            self.assertEqual((await self.targets()).json()["state"],"ready")
        self.assertFalse(self.posts)

    async def test_patch_line_uses_live_contract_and_invalidates_choice_on_upgrade(self):
        self.version="12.4.1"  # Synthetic patch, not a claim that an upstream release exists.
        self.assertEqual((await self.post(await self.ticket())).json(),{"state":"sent"})
        old=await self.ticket()
        self.version="12.4.2"
        self.assertEqual((await self.post(old)).json(),{"state":"changed"})
        current=await self.ticket()
        self.caps=False
        self.assertEqual((await self.post(current)).json(),{"state":"changed"})
        self.assertEqual(self.posts,["a"])

    async def test_ambiguous_replay_expiry_and_payload_shape(self):
        t=await self.ticket()
        self.assertEqual((await self.post(t,extra={"sessionId":"2"*32})).status_code,400)
        self.assertEqual((await self.post(t,headers={**self.hdr("a"),"Origin":"https://another.test"})).status_code,403)
        self.lost=True;self.assertEqual((await self.post(t)).json(),{"state":"unknown"})
        self.assertEqual((await self.post(t)).json(),{"state":"changed"});self.assertEqual(self.posts,["a"])
        with patch.object(jr,"TTL",-1): t=await self.ticket()
        self.assertEqual((await self.post(t)).json()["state"],"changed")

    async def test_credentials_grant_and_revision(self):
        t=await self.ticket(); rev=store.get_service(self.sid,self.users["a"]["id"])["revision"];u=self.users["a"]["id"]
        store.save_credentials(self.sid,u,{"token":"personal-a"},u)
        self.assertEqual((await self.post(t,headers=self.hdr("a",rev))).status_code,409)
        self.assertEqual((await self.targets()).json()["state"],"not_configured")
        async def save(token,verify=True):
            h=self.hdr("a");body={"revision":int(h["X-NAS-Service-Revision"]),"credentials":{"resume_token":token}}
            return await (self.panel.post(self.base+"/credentials/verify-and-save",json=body,headers=h)
                if verify else self.panel.put(self.base+"/credentials",json=body,headers=h))
        self.assertEqual((await save("personal-a",False)).status_code,400)
        self.assertFalse((await save("api-key")).json()["saved"])
        self.policy_admin=True;self.assertFalse((await save("personal-a")).json()["saved"]);self.policy_admin=False
        self.assertTrue((await save("personal-a")).json()["saved"]);self.assertEqual(store.load_credentials(self.sid,u),{"token":"personal-a"})
        t=await self.ticket();self.on_sessions=lambda:store.delete_credentials(self.sid,u,u)
        self.assertEqual((await self.post(t)).status_code,409);self.assertFalse(self.posts)
