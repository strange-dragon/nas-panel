"""Exercise the same session-protected game/detail/favorite API used by the dashboard."""
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from app import auth, config, main
from app.integrations import esde, store, runtime

XML = """<gameList>
<game><name>Alpha</name><path>./PRIVATE-ROM.zip</path><desc>A concise description</desc>
<rating>0.75</rating><genre>Puzzle</genre><developer>Studio</developer><publisher>Publisher</publisher>
<players>1-2</players><releasedate>19990303T000000</releasedate><playcount>7</playcount>
<playtime>3723</playtime><lastplayed>20261220T160000</lastplayed>
<altemulator>DO NOT EXPOSE</altemulator><manual>/private/HIDDEN.pdf</manual><favorite>true</favorite></game>
<game><name>Beta</name><path>beta.rom</path><lastplayed>20261221T113000</lastplayed>
<desc>file:///private/HIDDEN</desc><playtime>NaN</playtime></game>
<game><name>Gamma</name><lastplayed>20260231T000000</lastplayed><playcount>9</playcount></game>
<game><name>Zero</name><playtime>0</playtime><playcount>0</playcount></game></gameList>"""


class Games(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.xml = self.root / "gamelists" / "arcade" / "gamelist.xml"
        self.xml.parent.mkdir(parents=True); self.xml.write_text(XML)
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=self.root / "panel.db", ESDE_ROOT=str(self.root),
                                         SESSION_SECRET="s"*48, SERVICE_ENCRYPTION_KEY="k"*48, PANEL_PUBLIC_ORIGIN="https://panel.test"))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        await main.startup()
        self.addAsyncCleanup(main.stop_metric_history)
        self.users = [{"id":c*64,"role":"member" if c!="a" else "admin","groups":["family"] if c!="d" else []} for c in "abcd"]
        self.tokens = [auth.create_session(u,"") for u in self.users]
        self.h = [{"origin":config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID":u["id"],"cookie":f"{auth.SESSION_COOKIE}={t}"} for u,t in zip(self.users,self.tokens)]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url=config.PANEL_PUBLIC_ORIGIN)
        self.addAsyncCleanup(self.client.aclose)
        self.s = self.new_service("library"); self.url = "/api/services/"+self.s["id"]+"/games"

    def new_service(self,name):
        return store.create_service({"adapter_id":"es-de","name":name,"base_url":"","visibility":"groups",
                                     "allowed_groups":["family"]},self.users[0]["id"])

    async def page(self,i=1,params=None,url=None):
        r = await self.client.get(url or self.url,headers=self.h[i],params=params or {})
        self.assertEqual(r.status_code,200,r.text);return r.json()

    async def test_actual_runtime_cache_then_detail_and_recent_history_agree(self):
        user=self.users[1]
        service=store.get_service(self.s["id"],user["id"])
        before=await runtime.collect_service_data(service,user)
        self.assertEqual(before["last_played"]["title"],"Beta")
        rows=(await self.page())["games"]
        alpha=next(g for g in rows if g["title"]=="Alpha")
        self.xml.write_text(XML.replace("20261220T160000","20261222T170000").replace("<playcount>7<","<playcount>8<"))
        detail=await self.page(url=self.url+"/"+alpha["id"])
        self.assertEqual(detail["lastplayed"],"20261222T170000")
        self.assertEqual(detail["play_count"],8)
        recent=await self.page(params={"view":"recent"})
        self.assertEqual((recent["games"][0]["title"],recent["games"][0]["play_count"]),("Alpha",8))
        # Only the normal per-account service-sample cache needs to age out,
        # not ES-DE's 15-minute full-reconciliation deadline.
        key=(service["id"],user["id"])
        stamp,rev,data=runtime._CACHE[key]
        runtime._CACHE[key]=(stamp-runtime._CACHE_TTL-1,rev,data)
        fresh=await runtime.collect_service_data(service,user)
        self.assertEqual((fresh["last_played"]["id"],fresh["last_played"]["playcount"],fresh["last_played"]["lastplayed"]),
                         (alpha["id"],8,detail["lastplayed"]))

    async def test_metadata_detail_allowlist_and_genuine_history(self):
        page=await self.page(); rows=page["games"]
        self.assertFalse(rows[0]["favorite"])  # ES-DE favorite is NOT a panel user's favorite
        self.assertNotIn("description",rows[0])
        recent=await self.page(params={"view":"recent"})
        self.assertEqual([g["title"] for g in recent["games"]],["Beta","Alpha"])
        details=[]
        for g in rows:
            r=await self.client.get(self.url+"/"+g["id"],headers=self.h[1])
            self.assertEqual(r.status_code,200);self.assertIn("no-store",r.headers["cache-control"])
            for needle in ("PRIVATE-ROM","HIDDEN","DO NOT EXPOSE",str(self.root),"beta.rom"):
                self.assertNotIn(needle,r.text)
            details.append(r.json())
        a,b,c,z=details
        self.assertEqual((a["rating"],a["genre"],a["description"],a["releasedate"],a["developer"],a["players"]),
                         (.75,"Puzzle","A concise description","19990303","Studio","1-2"))
        self.assertEqual((a["playtime_seconds"],a["play_count"],a["lastplayed"]),(3723,7,"20261220T160000"))
        self.assertIsNone(b["description"]);self.assertIsNone(b["playtime_seconds"]);self.assertIsNone(b["play_count"])
        self.assertIsNone(c["lastplayed"]);self.assertIsNone(c["playtime_seconds"]);self.assertEqual(c["play_count"],9)
        self.assertEqual((z["play_count"],z["playtime_seconds"]),(0,0))
        self.assertEqual(self.xml.read_text(),XML)

    async def test_favorites_idempotent_account_service_root_isolated_and_restart(self):
        page=await self.page(); g=page["games"][0]; url=self.url+"/"+g["id"]+"/favorite"
        h={**self.h[1],"X-Game-Source":page["source"]}
        for _ in range(2):
            self.assertTrue((await self.client.put(url,headers=h)).json()["favorite"])
        self.assertEqual((await self.page(params={"view":"favorites"}))["matched"],1)
        for i in (0,2):
            self.assertEqual((await self.page(i,params={"view":"favorites"}))["matched"],0)
        other=self.new_service("other")
        self.assertEqual((await self.page(url="/api/services/"+other["id"]+"/games",params={"view":"favorites"}))["matched"],0)
        with TemporaryDirectory() as folder, patch.object(config,"ESDE_ROOT",folder):
            xml=Path(folder)/"gamelists"/"arcade"/"gamelist.xml";xml.parent.mkdir(parents=True);xml.write_text(XML)
            self.assertEqual((await self.page(params={"view":"favorites"}))["matched"],0)
            self.assertEqual((await self.client.delete(url,headers=h)).status_code,409)
        await main.stop_metric_history(); await main.startup()
        self.assertTrue((await self.page(params={"view":"favorites"}))["games"][0]["favorite"])
        self.assertFalse((await self.client.delete(url,headers=h)).json()["favorite"])
        self.assertEqual((await self.page(params={"view":"favorites"}))["matched"],0)
        self.assertEqual(self.xml.read_text(),XML)

    async def test_revoke_during_read_or_mutation_and_no_cross_owner_or_cross_origin(self):
        page=await self.page();gid=page["games"][0]["id"];url=self.url+"/"+gid; h={**self.h[1],"X-Game-Source":page["source"]}
        with patch.object(esde,"game_detail",side_effect=AssertionError("denied request scanned")):
            self.assertEqual((await self.client.get(url,headers=self.h[3])).status_code,404)
            self.assertEqual((await self.client.put(url+"/favorite",headers={**h,"origin":"https://other.test"})).status_code,403)
            self.assertEqual((await self.client.put(url+"/favorite",headers={**h,"X-NAS-User-ID":self.users[2]["id"]})).status_code,409)
        self.assertEqual((await self.client.put(url+"/favorite",headers={**h,"X-Game-Source":"old"})).status_code,409)
        def revoked(*args,**kwargs):
            auth.revoke_session(self.tokens[1]);return {"id":gid,"title":"secret_game"}
        with patch.object(esde,"game_detail",side_effect=revoked):
            r=await self.client.put(url+"/favorite",headers=h);self.assertEqual(r.status_code,401);self.assertNotIn("secret_game",r.text)
        db=sqlite3.connect(config.AUTH_DB_PATH)
        try:self.assertEqual(db.execute("SELECT count(*) FROM panel_game_favorites").fetchone()[0],0)
        finally:db.close()
        def removed(*args,**kwargs):
            store.delete_service(self.s["id"],self.users[0]["id"]); return {"id":gid,"title":"secret_game"}
        with patch.object(esde,"game_detail",side_effect=removed):
            r=await self.client.get(url,headers=self.h[2]);self.assertEqual(r.status_code,404);self.assertNotIn("secret_game",r.text)
