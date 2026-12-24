"""Real Panel ASGI middleware, sessions, encrypted per-user storage; synthetic upstream only."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch, AsyncMock

import httpx
from app import auth, config, main, music_native_queue as n
from app.integrations import store, runtime
from app.rate_limit import SlidingWindowLimiter

class NativeQueueContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=self.root/"panel.db",SESSION_SECRET="test"*12,
                              SERVICE_ENCRYPTION_KEY="not-a-real-key"*4,PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth,"is_configured",return_value=True))
        self.enterContext(patch.object(main,"_REQUEST_LIMITER",new=SlidingWindowLimiter()))
        await main.startup()
        self.users=[{"id":c*64,"role":"member","groups":[]} for c in "ab"]
        self.cookies=[auth.create_session(user,"") for user in self.users]
        self.admin={"id":"d"*64,"role":"admin","groups":[]}
        self.svc=store.create_service({"name":"music","adapter_id":"webmusic","base_url":"https://music.test","public_url":"https://music.test","visibility":"members"},self.admin["id"])
        self.sid=self.svc["id"];self.user_revs=[self.svc["revision"]]*2
        self.tokens=["ypm_api_"+c*43 for c in "ab"]; self.rows=[{"source":"local","id":"https://media.invalid/"+str(i),"name":"track "+str(i),"url":"https://secret.test/stream.mp3?token=noexport"} for i in range(97)]
        self.rows[51]["name"]="https://private.test/hidden.mp3"
        self.post=[]; self.calls=[];self.version=2;self.revision=100;self.index=55;self.shuffle=False
        self.authz=True;self.member=True;self.after=None;self.ambiguous=False
        self.device_rows=[{"id":"unused-device","name":"Do not expose","platform":"web"},
                          {"id":"device00","name":"Fixture renderer","platform":"web","createdAt":0,"lastSeenAt":0}]
        self.fail_devices=False
        self.panel=httpx.AsyncClient(base_url="https://panel.test",transport=httpx.ASGITransport(app=main.app))
        self.addAsyncCleanup(self.panel.aclose)
        async def client(base,**kwargs):
            self.assertEqual(base,"https://music.test");self.assertIn(kwargs["limit"],{8192,n.MAX_BODY})
            self.assertTrue(kwargs["credentials"])
            return httpx.AsyncClient(transport=httpx.MockTransport(lambda request:self.upstream(request)),follow_redirects=False)
        self.enterContext(patch.object(n,"upstream_client",new=client))
        for i in range(2): self.save(i,{"token":"mcp-of-other-"+str(i),"native_token":self.tokens[i]})
    def save(self,i,creds):
        uid=self.users[i]["id"]
        self.assertTrue(store.save_credentials(self.sid,uid,creds,uid,expected_revision=self.user_revs[i]))
        self.user_revs[i]=store.get_service(self.sid,uid)["revision"]
    def session(self):
        return {"authorityVersion":self.version,"activeDeviceId":"device00","revision":self.revision,
                "leaseExpiresAt":int(time.time()*1000)+20000,"snapshot":{"index":self.index,"tracks":self.rows,"shuffle":self.shuffle}}
    def upstream(self,req):
        token=req.headers["authorization"].removeprefix("Bearer ");i=self.tokens.index(token)
        route=req.url.path;self.calls.append((route,i))
        self.assertNotIn("cookie",req.headers);self.assertEqual(req.url.host,"music.test")
        if route=="/api/v1/me":
            self.assertEqual(req.method,"GET")
            if not self.authz:return httpx.Response(401)
            return httpx.Response(200,json={"user":{"id":i+1,"name":"native-"+str(i),"isAdmin":not self.member}},
                                  headers={"Set-Cookie":"ypm_session=never_forward; Path=/"})
        self.assertEqual(req.headers["x-ypm-account"],str(i+1))
        if route=="/api/v1/playback/session":
            self.assertEqual(req.method,"GET");r=self.session()
            if self.after:self.after(route)
            return httpx.Response(200,json={"session":r})
        if route=="/api/v1/playback/devices":
            self.assertEqual(req.method,"GET")
            if self.after:self.after(route)
            if self.fail_devices:return httpx.Response(503)
            return httpx.Response(200,json={"devices":self.device_rows})
        self.assertEqual((route,req.method),("/api/v1/playback/authority/intent","POST"))
        body=json.loads(req.content);self.post.append(body)
        self.assertEqual(set(body),{"action","payload","expectedRevision","intentId"})
        self.assertEqual(self.revision,body["expectedRevision"])
        self.assertNotIn("deviceId",body)
        if self.ambiguous:raise httpx.ReadTimeout("synthetic",request=req)
        self.revision+=1
        if body["action"]=="playQueueAt":self.index=body["payload"]["index"]
        else:self.shuffle=body["payload"]["enabled"]
        if self.after:self.after(route)
        return httpx.Response(200,json={"session":self.session(),"transition":{"seek":False}})
    async def req(self,route="queue",body=None,i=0,rev=None):
        url="/api/services/"+self.sid+"/music-control/native/"+route
        headers={"Cookie":auth.SESSION_COOKIE+"="+self.cookies[i],"Origin":"https://panel.test",
                 "X-NAS-User-ID":self.users[i]["id"],"X-NAS-Service-Revision":str(self.user_revs[i] if rev is None else rev)}
        return await (self.panel.post(url,headers=headers,json=body) if body is not None else self.panel.get(url,headers=headers))
    def intent(self,q,**kw):
        return {"intentId":"a"*32,"ticket":q["ticket"],"action":"playQueueAt","index":56,**kw}
    async def test_long_queue_current_page_bounds_identity_and_projection(self):
        r=await self.req();q=r.json()
        self.assertEqual(r.status_code,200);self.assertEqual(q["account"],"native-0")
        self.assertEqual((q["index"],q["page"],q["count"],len(q["rows"])),(55,1,97,40))
        self.assertEqual(q["rows"][11]["title"],"未命名曲目");self.assertNotIn("https:",r.text);self.assertNotIn("ypm_api",r.text)
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.assertEqual((await self.req("queue?page=2")).json()["rows"][-1]["index"],96)
        for route in ("queue?page=-1","queue?page=250","queue?url=anything","queue?page=0&page=1"):
            self.assertEqual((await self.req(route)).status_code,400)
        for index in (-1,0,39,80,True,"50"):
            self.assertEqual((await self.req("intent",self.intent(q,index=index))).json()["state"],"invalid_control")
        self.assertFalse(self.post)
        b=self.intent(q)
        self.assertEqual((await self.req("intent",b,1)).json()["state"],"target_changed")
        self.assertEqual((await self.req("intent",b)).json()["state"],"applied")
        self.assertEqual((await self.req("intent",b)).json()["state"],"target_changed");self.assertEqual(len(self.post),1)
        q=(await self.req()).json()
        self.assertEqual((await self.req("intent",{"ticket":q["ticket"],"action":"setShuffle","enabled":True,"intentId":"b"*32})).json()["state"],"applied")
        self.assertTrue(self.shuffle);self.assertEqual(len(self.post),2)
    async def test_41s_idle_renews_same_target_not_same_display_name(self):
        first=(await self.req()).json()
        with patch("time.time",return_value=time.time()+41):
            self.assertEqual((await self.req("intent",self.intent(first))).json()["state"],"target_changed")
            again=(await self.req()).json()
            self.assertEqual(again["targetKey"],first["targetKey"])
            self.assertNotEqual(again["ticket"],first["ticket"])
            self.rows[self.index]["id"]="same title but another internal ID"
            changed=(await self.req()).json()
            self.assertEqual(changed["currentTitle"],first["currentTitle"])
            self.assertNotEqual(changed["targetKey"],first["targetKey"])
            self.assertEqual((await self.req("intent",self.intent(again))).json()["state"],"target_changed")
            self.assertFalse(self.post)
            self.assertEqual((await self.req("intent",self.intent(changed))).json()["state"],"applied")
            self.assertEqual(len(self.post),1)

    async def test_active_device_is_same_native_account_and_no_private_identifiers(self):
        self.rows=[]  # An active registered client does not require a queued song.
        r=await self.req("device");data=r.json()
        self.assertEqual(r.status_code,200);self.assertEqual(r.headers["cache-control"],"no-store")
        self.assertEqual(data,{"state":"ready","account":"native-0","accountId":1,
                      "device":{"name":"Fixture renderer","platform":"web"},"validForMs":15000})
        self.assertEqual(self.calls,[("/api/v1/me",0),("/api/v1/playback/session",0),
                                    ("/api/v1/playback/devices",0),("/api/v1/playback/session",0)])
        for secret in ("device00","unused-device","Do not expose","ypm_api", "lastSeenAt"):
            self.assertNotIn(secret,r.text)
        self.calls.clear()
        self.device_rows[1]["name"]="Account B client"
        b=(await self.req("device",i=1)).json()
        self.assertEqual((b["accountId"],b["device"]["name"]),(2,"Account B client"))
        self.assertTrue(all(i==1 for _,i in self.calls))
        self.assertFalse(self.post)

    async def test_device_selection_rechecks_revision_lease_and_user(self):
        self.after=lambda route:setattr(self,"revision",self.revision+1) if route.endswith("/devices") else None
        self.assertEqual((await self.req("device")).json()["state"],"target_changed")
        self.after=None
        original=self.session
        self.session=lambda:{**original(),"leaseExpiresAt":int(time.time()*1000)-20}
        self.assertEqual((await self.req("device")).json()["state"],"no_player")
        self.session=original
        self.device_rows.append(dict(self.device_rows[1]))
        self.assertEqual((await self.req("device")).json()["state"],"unavailable");self.device_rows.pop()
        self.device_rows[1]["name"]="file:///private/device"
        self.assertEqual((await self.req("device")).json()["state"],"unavailable")
        self.device_rows[1]["name"]="Fixture renderer"
        self.after=lambda route:self.save(0,{"token":"only-mcp"}) if route.endswith("/devices") else None
        r=await self.req("device");self.assertEqual((r.status_code,r.json()),(409,{"error":"service_changed"}))
        self.assertNotIn("Fixture renderer",r.text)
        self.assertFalse(self.post)

    async def test_optional_device_endpoint_error_never_impacts_queue(self):
        self.fail_devices=True
        self.assertEqual((await self.req("device")).json(),{"state":"unavailable"})
        before=len(self.calls)
        self.assertEqual((await self.req("queue")).json()["state"],"ready")
        self.assertNotIn(("/api/v1/playback/devices",0),self.calls[before:])
        self.member=False
        self.assertEqual((await self.req("device")).json(),{"state":"not_authorized"})
        self.member=True
        self.assertEqual((await self.req("device?other=anything")).status_code,400)
        self.assertEqual((await self.req("device",rev=self.user_revs[0]+1)).status_code,409)
        self.assertFalse(self.post)

    async def test_projection_and_library_grant_use_only_verified_native_principal(self):
        self.session_original=self.session
        self.session=lambda: {**self.session_original(), "observedPlaying":True}
        q=(await self.req("queue?page=0")).json()
        self.assertEqual((q["account"],q["currentTitle"],q["playing"],q["libraryGranted"]),("native-0","track 55",True,False))
        self.assertTrue(all(i==0 for _,i in self.calls))
        self.index=51
        self.assertEqual((await self.req()).json()["currentTitle"],"未命名曲目")
        self.rows[51]["name"]="/private-NAS-path/secret-song.flac"
        self.assertNotIn("private-NAS-path",(await self.req()).text)
        self.rows=[]
        self.save(0,{"token":"mcp-of-other","native_library_token":self.tokens[0]})
        self.assertEqual((await self.req()).json(),{"state":"empty","accountId":1,"account":"native-0","libraryGranted":True})
        self.member=False
        self.assertEqual((await self.req()).json(),{"state":"not_authorized"})

    async def test_same_revision_different_track_identity_or_stale_revision(self):
        q=(await self.req()).json();self.rows[56]["id"]="different"
        self.assertEqual((await self.req("intent",self.intent(q))).json()["state"],"target_changed")
        q=(await self.req()).json();self.revision+=1
        self.assertEqual((await self.req("intent",self.intent(q))).json()["state"],"target_changed")
        self.assertFalse(self.post)
    async def test_not_configured_invalid_admin_old_empty_oversize_no_downgrade(self):
        self.member=False;self.assertEqual((await self.req()).json()["state"],"not_authorized");self.member=True
        self.authz=False;self.assertEqual((await self.req()).json()["state"],"invalid_credentials");self.authz=True
        self.version=1;self.assertEqual((await self.req()).json()["state"],"unsupported")
        self.version=2;self.rows=[];self.assertEqual((await self.req()).json()["state"],"empty")
        self.rows=[{}]*10001;self.assertEqual((await self.req()).json()["state"],"too_large")
        self.save(0,{"token":"only-mcp"});calls=len(self.calls)
        self.assertEqual((await self.req()).json()["state"],"not_configured")
        self.assertEqual(calls,len(self.calls));self.assertFalse(self.post)
    async def test_ambiguous_response_one_post_stable_id_no_automatic_retry(self):
        q=(await self.req()).json();b=self.intent(q);self.ambiguous=True
        self.assertEqual((await self.req("intent",b)).json()["state"],"unknown");self.assertEqual(len(self.post),1)
        self.assertEqual((await self.req("intent",b)).json()["state"],"unknown");self.assertEqual(len(self.post),2)
        self.assertEqual(self.post[0],self.post[1]);self.assertNotEqual(self.post[0]["intentId"],b["intentId"])
    async def test_revoke_before_and_after_write_blocks_data_and_no_retry(self):
        q=(await self.req()).json()
        self.after=lambda route:self.save(0,{"token":"mcp"}) if route.endswith("/session") else None
        self.assertEqual((await self.req("intent",self.intent(q))).status_code,409);self.assertFalse(self.post)
        self.save(0,{"token":"mcp","native_token":self.tokens[0]});self.after=None
        q=(await self.req()).json()
        self.after=lambda route:self.save(0,{"token":"mcp"}) if route.endswith("/intent") else None
        r=await self.req("intent",self.intent(q))
        self.assertEqual((r.status_code,r.json()),(409,{"error":"service_changed"}));self.assertEqual(len(self.post),1)
    async def test_mcp_and_secret_storage_separation_verified_optin(self):
        uid=self.users[0]["id"];self.assertEqual(store.load_credentials(self.sid,uid),{"token":"mcp-of-other-0"})
        self.assertNotIn(self.tokens[0].encode(),(self.root/"panel.db").read_bytes())
        for bad in ({"token":self.tokens[0]},{"token":"mcp","native_token":"mcp"},{"native_token":self.tokens[0]}):
            with self.assertRaises(ValueError):store.validate_draft_credentials("webmusic",bad)
        method=AsyncMock(return_value="verified")
        headers={"Cookie":auth.SESSION_COOKIE+"="+self.cookies[0],"Origin":"https://panel.test","X-NAS-User-ID":uid}
        creds={"token":"only-MCP","native_token":self.tokens[1]}
        refused=await self.panel.put("/api/services/"+self.sid+"/credentials",headers=headers,json={"revision":self.user_revs[0],"credentials":creds})
        self.assertEqual((refused.status_code,refused.json()["error"]),(400,"native_token_requires_verification"))
        self.assertNotIn(self.tokens[1],refused.text)
        self.member=False
        with patch.object(runtime,"verify_draft_credentials",new=method):
            denied=await self.panel.post("/api/services/"+self.sid+"/credentials/verify-and-save",headers=headers,json={"revision":self.user_revs[0],"credentials":creds})
        self.assertFalse(denied.json()["saved"]);self.assertEqual(store.get_service(self.sid,self.users[0]["id"])["revision"],self.user_revs[0])
        self.member=True
        with patch.object(runtime,"verify_draft_credentials",new=method):
            r=await self.panel.post("/api/services/"+self.sid+"/credentials/verify-and-save",headers=headers,json={"revision":self.user_revs[0],"credentials":creds})
        self.assertTrue(r.json()["saved"]);self.user_revs[0]=store.get_service(self.sid,self.users[0]["id"])["revision"];self.assertEqual(method.await_args.args[2],{"token":"only-MCP"})
        self.assertNotIn(self.tokens[1],r.text)
        self.assertEqual((await self.req()).json()["account"],"native-1")
        self.save(0,{"token":"only-MCP"});self.assertIsNone(store.load_music_native_token(self.sid,uid,expected_revision=self.user_revs[0]))

    async def test_scope_combinations_verify_once_never_expand_old_or_mcp_slots(self):
        uid=self.users[0]["id"];token=self.tokens[0]
        headers={"Cookie":auth.SESSION_COOKIE+"="+self.cookies[0],"Origin":"https://panel.test","X-NAS-User-ID":uid}
        endpoint="/api/services/"+self.sid+"/credentials"
        creds={"token":"independent-mcp","native_scoped_token":token,"native_scopes":"library,plugin,transport"}
        for invalid in ("favorite", "library,admin", "plugin,plugin", "library, plugin"):
            with self.assertRaises(ValueError):store.validate_draft_credentials("webmusic",{**creds,"native_scopes":invalid})
        with self.assertRaises(ValueError):store.validate_draft_credentials("webmusic",{**creds,"native_plugin_token":self.tokens[1]})
        body={"revision":self.user_revs[0],"credentials":creds}
        self.assertEqual((await self.panel.put(endpoint,headers=headers,json=body)).json()["error"],"native_token_requires_verification")
        old=(await self.req()).json()
        cmd={"action":"pause","ticket":old["ticket"],"intentId":"a"*32}
        self.assertEqual((await self.req("intent",cmd)).json()["state"],"not_granted")
        m=AsyncMock(return_value="verified")
        with patch.object(runtime,"verify_draft_credentials",new=m):
            self.assertTrue((await self.panel.post(endpoint+"/verify-and-save",headers=headers,json=body)).json()["saved"])
        self.assertEqual(m.await_args.args[2],{"token":"independent-mcp"})
        self.user_revs[0]=store.get_service(self.sid,uid)["revision"]
        self.assertEqual((await self.req("intent",cmd)).json()["state"],"target_changed")
        q=(await self.req()).json()
        self.assertTrue(q["libraryGranted"] and q["pluginGranted"])
        # No scope grants favorites incidentally. Other Panel principal remains queue-only.
        self.assertIsNone(store.load_music_favorite_token(self.sid,uid,expected_revision=self.user_revs[0]))
        self.assertNotIn("transport",(await self.req(i=1)).json())
        self.assertEqual(store.load_credentials(self.sid,uid),{"token":"independent-mcp"})
        self.save(0,{"token":"mcp","native_scoped_token":token,"native_scopes":"library,plugin"})
        self.assertEqual((await self.req("intent",{**cmd,"ticket":q["ticket"]})).json()["state"],"target_changed")
        self.assertEqual((await self.req("intent",{**cmd,"ticket":(await self.req()).json()["ticket"]})).json()["state"],"not_granted")
        self.assertFalse(self.post)

    async def test_native_transport_validates_target_fields_limits_and_receipt(self):
        self.save(0,{"token":"mcp","native_scoped_token":self.tokens[0],"native_scopes":"transport"})
        q=(await self.req()).json()
        def command(action,**fields):return {"ticket":q["ticket"],"intentId":"d"*32,"action":action,**fields}
        # No trustworthy authority fields → unavailable controls, no upstream write.
        self.assertEqual(q["transport"],{})
        self.assertEqual((await self.req("intent",command("play"))).json()["state"],"invalid_control")
        original=self.session
        def session():
            s=original();s["snapshot"].update(volumePercent=50,playing=False,positionMs=1)
            s["snapshot"]["tracks"][self.index]["duration"]=1000
            return s
        self.session=session
        q=(await self.req()).json();self.assertEqual(q["transport"],{"desiredPlaying":False,"volumePercent":50,"durationMs":1000,"positionMs":1})
        for cmd in (command("setVolume",volumePercent=True),command("seekTo",positionMs=1001),
                    command("pause",device="X"),command("prev",positionMs=0),command({"method":"play"})):
            self.assertEqual((await self.req("intent",cmd)).json()["state"],"invalid_control")
        self.assertFalse(self.post)
        target=self.upstream
        def mismatch(req):
            if req.method!="POST":return target(req)
            self.post.append(json.loads(req.content));self.revision+=1
            return httpx.Response(200,json={"session":session()})  # claims playing unchanged
        self.upstream=mismatch
        r=(await self.req("intent",command("play"))).json()
        self.assertEqual(r,{"state":"unknown"});self.assertEqual(len(self.post),1)
        q=(await self.req()).json();self.session=lambda:{**session(),"activeDeviceId":"other-device"}
        self.assertEqual((await self.req("intent",command("play"))).json()["state"],"target_changed")
        self.assertEqual(len(self.post),1)

    async def test_mismatched_success_receipt_never_confirms_other_track(self):
        q=(await self.req()).json()
        self.after=lambda route:self.rows[56].update(id="other-synthetic-track") if route.endswith("/intent") else None
        self.assertEqual((await self.req("intent",self.intent(q))).json(),{"state":"unknown"})
        self.assertEqual(len(self.post),1)

    async def test_plain_http_blocked_even_when_other_credentials_allowed(self):
        uid=self.users[0]["id"]
        with patch.object(store,"get_service",return_value={**self.svc,"base_url":"http://music.test","revision":self.user_revs[0]}):
            self.assertEqual((await self.req()).json(),{"state":"http_credentials_blocked"})
        self.assertEqual(await n.verify_native_token("http://music.test",self.tokens[0],lambda:None),"http_credentials_blocked")
        self.assertEqual(self.calls,[])
