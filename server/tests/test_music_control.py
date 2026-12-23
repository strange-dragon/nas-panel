"""Real Panel routes and middleware; synthetic account and strictly bounded fake upstream."""
import json
import time
from contextlib import ExitStack
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from app import main, music_control as c
from app.rate_limit import SlidingWindowLimiter


class MusicControlTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user={"id":"user-a","role":"member"}
        self.svc={"id":"a","revision":9,"base_url":"https://music.example","adapter_id":"webmusic","credential_mode":"per-user"}
        self.creds={"token":"synthetic-upstream"}
        self.access=True
        self.seen=[]
        self.written={}
        self.override=None
        self.live=True
        self.ticket_target="w"*32
        self.stack=ExitStack(); self.addCleanup(self.stack.close)
        mock=lambda obj, name, **kw:self.stack.enter_context(patch.object(obj,name,**kw))
        mock(c.config,"SESSION_SECRET",new="test-scope-secret"*3)
        mock(c.config,"PANEL_PUBLIC_ORIGIN",new="https://panel.test")
        mock(c.auth,"is_configured",return_value=True)
        mock(c.auth,"session_user",side_effect=lambda token:self.user if self.live and token=="testing" else None)
        mock(c.store,"get_service",side_effect=lambda sid, uid:dict(self.svc,id=sid) if sid in {"a","b"} else None)
        mock(c.store,"can_access",side_effect=lambda *_:self.access)
        mock(c.store,"load_credentials",side_effect=lambda *a,**kw:self.creds)
        mock(main,"_REQUEST_LIMITER",new=SlidingWindowLimiter())
        async def client(base,**kwargs):
            self.assertTrue(kwargs["credentials"]);self.assertLessEqual(kwargs["limit"],8192)
            return httpx.AsyncClient(transport=httpx.MockTransport(self.upstream))
        mock(c,"upstream_client",new=client)
        self.panel=httpx.AsyncClient(base_url="https://panel.test",transport=httpx.ASGITransport(app=main.app),
                    cookies={c.auth.SESSION_COOKIE:"testing"})
        self.addAsyncCleanup(self.panel.aclose)
        self.headers={"origin":"https://panel.test","X-NAS-User-ID":"user-a","X-NAS-Service-Revision":"9"}
        self.intent=str(int(time.time()*1000))+"-"+"01"*16

    def upstream(self,req):
        self.assertEqual(req.headers["authorization"],"Bearer synthetic-upstream")
        self.seen.append((req.method,req.url.path))
        if self.override:
            return self.override(req)
        if req.url.path.endswith("/target"):
            return httpx.Response(200,json={"version":1,"state":"ready","target":self.ticket_target,"serverTimeMs":int(time.time()*1000),
              "actions":["play","pause","seekTo"],"player":"家庭播放器","durationMs":12000,"token":"must-not-leak"})
        if req.method=="POST":
            self.assertIn("trace",req.extensions)
            args=json.loads(req.content);self.assertEqual(args["target"],self.ticket_target)
            id=args["intentId"]
            if id in self.written and self.written[id]!=args:
                return httpx.Response(409,json={"code":"intent_conflict"})
            self.written[id]=args
            return httpx.Response(202,json={"version":1,"intentId":id,"status":"pending"})
        rid=req.url.path.split("/")[-1]
        return httpx.Response(200,json={"version":1,"intentId":rid,"status":"accepted_by_player","secret":"hidden"}) if rid in self.written else httpx.Response(404)

    async def request(self,op="target",*,body=None,sid="a",headers=None):
        url="/api/services/"+sid+"/music-control/"+op
        opts={"headers":self.headers if headers is None else headers}
        return await (self.panel.post(url,json=body,**opts) if body is not None else self.panel.get(url,**opts))

    async def args(self,action="seekTo"):
        self.target=(await self.request()).json()
        return {"intentId":self.intent,"action":action,"ticket":self.target["ticket"],**({"positionMs":1400} if action=="seekTo" else {})}

    async def test_new_absolute_controls_only_when_advertised_and_boundary_checked(self):
        legacy=(await self.request()).json()
        self.assertEqual((await self.request("commands",body={"intentId":self.intent,"ticket":legacy["ticket"],"action":"setVolume","volumePercent":30})).json()["state"],"target_changed")
        def upgraded(req):
            self.assertEqual(req.url.params.get("controlCapabilities"),"volume,repeat")
            self.assertEqual(req.url.params.get("controlAdjacent"),"1")
            return httpx.Response(200,json={"version":1,"state":"ready","target":self.ticket_target,"serverTimeMs":int(time.time()*1000),
              "actions":["play","pause","seekTo","setVolume","setRepeat","selectNext"],"player":"Fixture","durationMs":12000})
        self.override=upgraded
        target=(await self.request()).json()
        self.override=None
        for action, field, value in (("setVolume","volumePercent",30),("setRepeat","repeatMode","one")):
            intent=str(int(time.time()*1000))+"-"+("02"*16 if action=="setVolume" else "03"*16)
            payload={"intentId":intent,"action":action,"ticket":target["ticket"],field:value}
            self.assertEqual((await self.request("commands",body=payload)).json()["state"],"receipt")
            for invalid in (False,101,"invalid"):
                self.assertEqual((await self.request("commands",body={**payload,field:invalid})).json()["state"],"invalid_control")
        adjacent={"intentId":str(int(time.time()*1000))+"-"+"04"*16,"action":"selectNext","ticket":target["ticket"]}
        self.assertEqual((await self.request("commands",body={**adjacent,"index":22})).json()["state"],"invalid_control")
        self.assertEqual((await self.request("commands",body={**adjacent,"action":"selectPrevious"})).json()["state"],"target_changed")
        self.assertEqual((await self.request("commands",body=adjacent)).json()["state"],"receipt")
        self.assertEqual({r["action"] for r in self.written.values()},{"setVolume","setRepeat","selectNext"})

    async def test_roundtrip_scoped_idempotency_synthetic_and_receipt(self):
        args=await self.args()
        self.assertNotIn("must-not-leak",str(self.target));self.assertEqual(self.target["player"],"家庭播放器")
        for _ in range(2):
            ans=await self.request("commands",body=args)
            self.assertEqual(ans.json(),{"state":"receipt","intentId":self.intent,"status":"pending"})
        self.assertEqual(len(self.written),1)
        upstream_id=next(iter(self.written));self.assertNotEqual(upstream_id,self.intent)
        self.assertEqual(self.written[upstream_id]["positionMs"],1400)
        changed=(await self.request("commands",body={**args,"positionMs":100})).json()
        self.assertEqual(changed,{"state":"intent_conflict"})
        ans=await self.request("commands/"+self.intent)
        self.assertEqual(ans.json(),{"state":"receipt","intentId":self.intent,"status":"accepted_by_player"})
        self.assertEqual(ans.headers["cache-control"],"no-store")
        self.assertNotIn("hidden",ans.text)

    async def test_user_service_and_credential_revision_do_not_share_tickets_or_receipts(self):
        args=await self.args("pause");await self.request("commands",body=args)
        for who,sid,rev in (("user-b","a",9),("user-a","b",9),("user-a","a",10)):
            self.user={"id":who,"role":"member"};self.svc["revision"]=rev
            h={**self.headers,"X-NAS-User-ID":who,"X-NAS-Service-Revision":str(rev)}
            n=len(self.seen)
            self.assertEqual((await self.request("commands",body=args,sid=sid,headers=h)).json()["state"],"target_changed")
            self.assertEqual(len(self.seen),n)
            self.assertEqual((await self.request("commands/"+self.intent,sid=sid,headers=h)).json()["state"],"receipt_missing")

    async def test_security_middleware_auth_origin_acl_and_revision_before_upstream(self):
        args=await self.args("play");self.seen.clear()
        for h in ({**self.headers,"origin":"https://other.test"},{k:v for k,v in self.headers.items() if k!="origin"}):
            self.assertEqual((await self.request("commands",body=args,headers=h)).status_code,403)
        for h in ({**self.headers,"X-NAS-User-ID":"other"},{**self.headers,"X-NAS-Service-Revision":"8"}):
            self.assertEqual((await self.request("commands",body=args,headers=h)).status_code,409)
        self.access=False;self.assertEqual((await self.request("commands",body=args)).status_code,404)
        self.access=True;self.svc["credential_mode"]="shared"
        self.assertEqual((await self.request()).status_code,404)
        self.live=False;self.assertEqual((await self.request("commands",body=args)).status_code,401)
        self.assertFalse(self.seen)

    async def test_validation_never_forwards_unknown_tampered_or_expired_inputs(self):
        args=await self.args();self.seen.clear()
        for changed in ({"action":"next"},{"action":"shuffle"},{"positionMs":True},{"positionMs":12001},
                        {"url":"https://private.test"},{"intentId":"bad"},{"ticket":"x.y"}):
            data=(await self.request("commands",body={**args,**changed})).json()
            self.assertIn(data["state"],("invalid_control","target_changed"))
        with patch.object(c,"TICKET_TTL",-1):bad=await self.args("play")
        self.seen.clear()
        self.assertEqual((await self.request("commands",body=bad)).json()["state"],"target_changed")
        self.assertEqual((await self.request("commands",body={**args,"huge":"x"*3000})).status_code,413)
        self.assertFalse(self.seen)

    async def test_old_upstream_opt_in_and_malformed_states(self):
        for status,payload,state in ((404,{},"unsupported"),(403,{},"not_authorized"),(401,{},"invalid_credentials"),
            (200,{"version":1,"state":"no_capable_active_player","actions":[]},"no_player"),
            (200,{"version":1,"state":"ready","target":"abc","actions":["next"]},"unavailable")):
            self.override=lambda _,st=status,obj=payload:httpx.Response(st,json=obj)
            self.assertEqual((await self.request()).json(),{"state":state})
        self.creds.clear();n=len(self.seen)
        self.assertEqual((await self.request()).json(),{"state":"credentials_required"});self.assertEqual(n,len(self.seen))

    async def test_ambiguous_post_is_never_replayed_and_revoke_at_response_blocks_leak(self):
        args=await self.args("play");self.seen.clear()
        def lost(req): raise httpx.ReadTimeout("lost after send",request=req)
        self.override=lost
        self.assertEqual((await self.request("commands",body=args)).json()["state"],"unknown")
        self.assertEqual(self.seen,[("POST","/api/mcp/playback/v1/commands")])
        def revoked(req):
            self.svc["revision"]=10
            return httpx.Response(202,json={"version":1,"intentId":json.loads(req.content)["intentId"],"status":"pending"})
        self.override=revoked
        self.assertEqual((await self.request("commands",body=args)).status_code,409)
        self.assertEqual(len(self.seen),2)

    async def test_unsupported_replies_are_not_claimed_as_success(self):
        args=await self.args("pause")
        for o in ({"version":1,"intentId":self.intent,"status":"accepted_by_player"},{"ok":True},[],{"status":"completed"}):
            self.override=lambda _,payload=o:httpx.Response(200,json=payload)
            self.assertEqual((await self.request("commands",body=args)).json(),{"state":"unknown"})
