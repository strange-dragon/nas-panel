"""Isolated Panel API -> SQLite auth/ACL/credentials -> strict synthetic Jellyfin endpoint."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from app import auth, config, main
from app.integrations import jellyfin_recommendations as recs, store


class Recommendations(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root/"db", SESSION_SECRET="s"*40,
                                         SERVICE_ENCRYPTION_KEY="k"*40, PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.enterContext(patch.object(main, "_REQUEST_LIMITER", main.SlidingWindowLimiter()))
        self.enterContext(patch.object(recs, "_cache", recs.OrderedDict()))
        await main.startup()
        self.users = [{"id": c*64, "role":"admin" if c=="a" else "member",
                       "groups":["home"] if c=="b" else []} for c in "abc"]
        self.headers = [{"cookie":f"{auth.SESSION_COOKIE}={auth.create_session(u,'')}",
                         "X-NAS-User-ID":u["id"]} for u in self.users]
        self.panel = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test")
        self.addAsyncCleanup(self.panel.aclose)
        self.s = store.create_service({"name":"fixture","adapter_id":"jellyfin","visibility":"groups",
            "allowed_groups":["home"], "public_url":"https://ui.test", "base_url":"https://media.test/prefix"}, self.users[0]["id"])
        for i,tok in enumerate(["admin-token","member-token"]):
            store.save_credentials(self.s["id"],self.users[i]["id"],{"token":tok},self.users[i]["id"])
        self.url="/api/services/"+self.s["id"]+"/movie-recommendations"
        self.calls=[]; self.visible=True; self.mode="normal"; self.on_rank=None
        async def client(base,**kw):
            self.assertEqual(base,"https://media.test/prefix"); self.assertEqual(kw["limit"],262144);self.assertTrue(kw["credentials"])
            return httpx.AsyncClient(transport=httpx.MockTransport(self.upstream))
        self.enterContext(patch.object(recs,"upstream_client",side_effect=client))
        self.clock=100
        self.enterContext(patch.object(recs, "_clock", lambda:self.clock))

    async def get(self,i=1):
        return await self.panel.get(self.url,headers={**self.headers[i],"X-NAS-Service-Revision":str(store.get_service(self.s["id"],self.users[i]["id"])["revision"])})
    async def upstream(self,r):
        self.assertEqual(r.method,"GET"); self.assertEqual(r.url.host,"media.test")
        self.assertNotIn("token",str(r.url));token=r.headers["authorization"].removeprefix('MediaBrowser Client="NAS Panel", Token="').removesuffix('"')
        uid = ("b" if token=="member-token" else "a")*32
        iid = ("1" if token=="member-token" else "2")*32
        row = {"Id":iid,"Name":"member-choice" if token=="member-token" else "admin-choice","Type":"Movie",
               "Path":"/private/folder", "Overview":"movie", "ImageTags":{"Primary":"unused"}}
        self.calls.append((r.url.path,uid))
        if r.url.path == "/prefix/Users/Me":
            return httpx.Response(403) if self.mode=="denied" else httpx.Response(200,json={"Id":uid})
        if r.url.path == "/prefix/Movies/Recommendations":
            self.assertEqual(dict(r.url.params),{"userId":uid,"categoryLimit":"2","itemLimit":"3","fields":"Overview"})
            if self.on_rank: await self.on_rank()
            payload = {"normal":[{"Items":[row,row],"BaselineItemName":"do-not-export"}],
                       "empty":[], "bad":[{"Items":"fake"}], "partial":[{"Items":[row,{}]}],
                       "foreign":[{"Items":[{**row,"Type":"Trailer"}]}]}[self.mode]
            return httpx.Response(200,json=payload)
        self.assertEqual(r.url.path,"/prefix/Users/"+uid+"/Items")
        self.assertEqual(r.url.params["Ids"],iid)
        if self.mode=="wrong": row["Id"]="3"*32
        return httpx.Response(200,json={"Items":[row] if self.visible else []})

    async def test_real_recommendations_only_owner_and_visible_cache_reads(self):
        a=await self.get(); self.assertEqual(a.status_code,200)
        self.assertEqual(a.json()["state"],"ready")
        self.assertEqual(len(a.json()["items"]),1)
        self.assertEqual(a.json()["items"][0]["tag"],"Jellyfin 推荐")
        self.assertIn("member-choice",a.text)
        for secret in ("private","Baseline","do-not-export","member-token","admin-choice"):
            self.assertNotIn(secret,a.text)
        self.assertIn("no-store",a.headers["cache-control"])
        self.assertIn("admin-choice",(await self.get(0)).text)
        self.visible=False
        self.assertEqual((await self.get()).json(),{"state":"empty","items":[]})
        self.assertEqual(sum(p.endswith("Recommendations") for p,_ in self.calls),2)
        self.assertNotIn("choice",repr(recs._cache))  # ranking cache retains IDs only
        self.clock+=601; self.visible=True
        self.assertIn("member-choice",(await self.get()).text)
        self.assertEqual(sum(p.endswith("Recommendations") for p,_ in self.calls),3)

    async def test_empty_partial_unavailable_and_fail_closed_backoff(self):
        for mode,state in [("empty","empty"),("foreign","empty"),("partial","partial"),("bad","unavailable")]:
            with self.subTest(mode=mode):
                recs._cache.clear();self.mode=mode
                self.assertEqual((await self.get()).json()["state"],state)
        before=len(self.calls); self.mode="normal"
        self.assertEqual((await self.get()).json(),{"state":"unavailable"})
        self.assertEqual(len(self.calls),before)
        self.clock+=31
        self.assertEqual((await self.get()).json()["state"],"ready")
        self.mode="wrong"
        self.assertEqual((await self.get()).json(),{"state":"unavailable"})

    async def test_upstream_revocation_after_cache_never_returns_old_rows(self):
        self.assertEqual((await self.get()).json()["state"],"ready")
        self.mode="denied"
        self.assertEqual((await self.get()).json(), {"state":"auth_required"})
        self.assertEqual((await self.get()).json(), {"state":"auth_required"})

    async def test_auth_acl_fixed_query_and_shared_scope(self):
        self.assertEqual((await self.get(2)).status_code,404)
        self.assertEqual((await self.panel.get(self.url,headers={**self.headers[1],"X-NAS-User-ID":"other"})).status_code,409)
        self.assertEqual((await self.panel.get(self.url+"?userId=other",headers={**self.headers[1],"X-NAS-Service-Revision":str(store.get_service(self.s["id"],self.users[1]["id"])["revision"])})).status_code,400)
        self.assertEqual((await self.panel.get(self.url,headers={**self.headers[1],"X-NAS-Service-Revision":"old"})).status_code,409)
        self.assertFalse(self.calls)
        store.delete_credentials(self.s["id"],self.users[1]["id"],self.users[1]["id"])
        self.assertEqual((await self.get()).json(),{"state":"credentials_required"})
        store.update_service(self.s["id"],{"credential_mode":"shared","confirm_credentials_reset":True},self.users[0]["id"])
        self.assertEqual((await self.get()).json(),{"state":"personal_account_required"})
        self.assertFalse(self.calls)

    async def test_inflight_shared_and_revision_checked_after_upstream(self):
        started,release=asyncio.Event(),asyncio.Event()
        async def block():
            started.set(); await release.wait()
        self.on_rank=block
        pending=asyncio.create_task(self.get()); await asyncio.wait_for(started.wait(),5)
        second=asyncio.create_task(self.get()); await asyncio.sleep(.02);release.set()
        for r in await asyncio.gather(pending,second): self.assertIn("member-choice",r.text)
        self.assertEqual(sum(p.endswith("Recommendations") for p,_ in self.calls),1)
        recs._cache.clear()
        async def revoke():
            store.delete_credentials(self.s["id"],self.users[1]["id"],self.users[1]["id"])
        self.on_rank=revoke
        r=await self.get()
        self.assertEqual(r.status_code,404);self.assertNotIn("member-choice",r.text)
