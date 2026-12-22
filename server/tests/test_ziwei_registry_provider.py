"""Registered personal chart provider: exact user consent, no endpoint fallback."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, AsyncMock

import httpx
from app import auth,config,main,profile
from app.collectors import ziwei
from app.integrations import store,detector
from app.integrations import upstream

ORIGIN="https://panel.example.test"
FIELDS={"date":"2000-2-29","hour":4,"gender":"女","sihua":"feixing"}

class ZiweiRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_profile_explicit_consent_and_revision_invalidation(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=root/"auth.db",SESSION_SECRET="x"*40,
            SERVICE_ENCRYPTION_KEY="y"*40,PANEL_PUBLIC_ORIGIN=ORIGIN,ZIWEI_API="",WEATHER_ENABLE=False,PANEL_COLLECTION_BUDGET=10))
        self.enterContext(patch.object(auth,"is_configured",return_value=True))
        self.enterContext(patch.object(profile,"BASE",root/"profiles"))
        self.enterContext(patch.object(ziwei,"_cache",{}))
        await main.startup()
        admin={"id":"a"*64,"role":"admin","groups":["admin"]}
        member={"id":"b"*64,"role":"member","groups":[]}
        other={"id":"c"*64,"role":"member","groups":[]}
        def headers(u):
            return {"Cookie":f"{auth.SESSION_COOKIE}={auth.create_session(u,'fixture')}","Origin":ORIGIN,"X-NAS-User-ID":u["id"]}
        h,h2=headers(member),headers(other)
        svc=store.create_service({"adapter_id":"ziwei","name":"Chart A","base_url":"https://chart-a.internal.test",
            "visibility":"members"},admin["id"])
        hidden=store.create_service({"adapter_id":"ziwei","name":"Private chart","base_url":"https://hidden.internal.test",
            "visibility":"admin"},admin["id"])
        for bad in ({"base_url":"http://chart.internal.test"},{"base_url":"https://chart.internal.test","public_url":"https://chart.example.test"}):
            with self.assertRaises(ValueError):store.create_service({"adapter_id":"ziwei","name":"bad",**bad},admin["id"])
        seen=[]
        mutate=False
        def transport(req):
            seen.append(req)
            self.assertEqual(req.url.host,"chart-a.internal.test")
            self.assertEqual(req.url.path,"/api/daily")
            self.assertEqual({k:req.url.params[k] for k in FIELDS},{k:str(v) for k,v in FIELDS.items()})
            if mutate:
                store.update_service(svc["id"],{"name":"Chart changed"},admin["id"])
            return httpx.Response(200,json={"ok":True,"data":{"chart":{"target_date":req.url.params["targetDate"]},
                "daily":{"sign":"fixture-chart"},"meta":{"limitations":["fixture-only"]}}})
        async def bound_client(base,**kw):
            self.assertEqual(base,"https://chart-a.internal.test")
            self.assertIs(kw["credentials"],True)
            return httpx.AsyncClient(transport=httpx.MockTransport(transport),follow_redirects=False)
        self.enterContext(patch.object(upstream,"upstream_client",side_effect=bound_client))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url=ORIGIN) as c:
            r=await c.get("/api/profile/ziwei-providers",headers=h)
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json(),{"providers":[{"id":svc["id"],"name":"Chart A","revision":svc["revision"]}],"deployment_available":False})
            self.assertNotIn("internal.test",r.text)
            p="/api/profile/birth"
            self.assertEqual((await c.put(p,headers=h,json=FIELDS)).status_code,200)
            from app.sampling import coordinator
            state=coordinator()
            self.assertEqual(await ziwei.read_for_user(member,state),("provider_required",None))
            self.assertEqual(seen,[])
            for bad in ({**FIELDS,"provider_mode":"registered","provider_id":hidden["id"],"provider_revision":hidden["revision"]},
                        {**FIELDS,"provider_mode":"registered","provider_id":svc["id"],"provider_revision":svc["revision"]+1},
                        {**FIELDS,"provider_id":svc["id"],"provider_revision":svc["revision"]}):
                self.assertEqual((await c.put(p,headers=h,json=bad)).status_code,400)
            draft={**FIELDS,"provider_mode":"registered","provider_id":svc["id"],"provider_revision":svc["revision"]}
            self.assertEqual((await c.put(p,headers={**h2,"X-NAS-User-ID":member["id"]},json=draft)).status_code,409)
            self.assertEqual((await c.put(p,headers=h,json=draft)).status_code,200)
            self.assertEqual(await ziwei.read_for_user(other,state),("profile_required",None))
            a=await ziwei.read_for_user(member,state);self.assertEqual(a[0],"fresh")
            self.assertEqual(a[1]["sign"],"fixture-chart")
            self.assertEqual(await ziwei.read_for_user(member,state),a)
            with patch.object(detector,"probe_service",new=AsyncMock(return_value={"health_state":"healthy","status_code":200})):
                panel=await c.get("/api/panel",headers=h)
                self.assertEqual(panel.status_code,200,panel.text)
                self.assertEqual(panel.json()["ziwei"]["sign"],"fixture-chart")
                self.assertEqual(panel.json()["sourceStatus"]["ziwei"]["state"],"fresh")
                self.assertNotIn("chart-a.internal.test",panel.text)
                other_panel=await c.get("/api/panel",headers=h2)
                self.assertEqual(other_panel.status_code,200,other_panel.text)
                self.assertIsNone(other_panel.json()["ziwei"])
                self.assertEqual(other_panel.json()["sourceStatus"]["ziwei"]["state"],"profile_required")
            self.assertEqual(len(seen),1)
            self.assertEqual((await c.put(p,headers=h,json=FIELDS)).status_code,200)
            self.assertEqual(profile.load(member["id"])["provider_id"],svc["id"])
            # Simulated race: registered provider changes while a fetch is in
            # flight. Prior response must not publish or cache.
            ziwei._cache.clear();mutate=True
            self.assertEqual(await ziwei.read_for_user(member,state),("provider_required",None))
            self.assertNotIn(member["id"],ziwei._cache)
            with patch.object(config,"ZIWEI_API","https://fallback.example.test"):
                self.assertEqual(await ziwei.read_for_user(member,state),("provider_required",None))
            self.assertEqual(len(seen),2)
