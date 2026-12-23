import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock,patch
import httpx
from app import auth,config,main
from app.integrations import bridge_activation,browser_binding,store
from app.integrations.bridge_coordinator import BridgeCoordinator,VerifiedPrincipal
from app.integrations.browser_session import BrowserSession,BrowserSessionError

ISSUER="https://auth.example.test"
PANEL="https://panel.example.test"
APP="https://music.example.test"
URL="/api/me/browser-bindings"


class LocalRevoke(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=tmp/"auth.db",SESSION_SECRET="s"*44,
            SERVICE_ENCRYPTION_KEY="b"*44,OIDC_ISSUER_URL=ISSUER,PANEL_PUBLIC_ORIGIN=PANEL))
        self.enterContext(patch.object(auth,"is_configured",return_value=True))
        auth.initialize_store();store.initialize_store()
        self.users={}
        for name in ("alice","bob"):
            claims={"iss":ISSUER,"sub":name,"preferred_username":name}
            u=auth.build_user(claims); token=auth.create_session(u,"synthetic-idtoken",
                        verified_bridge_identity=auth.bridge_identity_from_verified_claims(claims))
            self.users[name]=(u,token,VerifiedPrincipal(ISSUER,name,name))
        self.s=store.create_service({"name":"private music","adapter_id":"webmusic","base_url":"https://music.internal.test",
                                     "public_url":APP,"visibility":"members"},"admin")
        self.db=store._connect();self.addCleanup(self.db.close)
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url=PANEL)
        self.addAsyncCleanup(self.client.aclose)
        self.a=self.bind("alice");self.b=self.bind("bob")
    def headers(self,name):
        u,token,_=self.users[name]
        return {"X-NAS-User-ID":u["id"],"Cookie":f"{auth.SESSION_COOKIE}={token}","Origin":PANEL}
    def native(self,name):
        return BrowserSession("webmusic","ypm_session",name+"-synthetic-cookie-123456789",name+"-account","per-user")
    def bind(self,name,previous=None):
        return browser_binding.save_verified_binding(self.s["id"],self.users[name][0],expected_service_revision=self.s["revision"],
               expected_binding_revision=previous,username=name,password="private-password",verified=self.native(name))
    async def items(self,name,offset=0):
        r=await self.client.get(URL,headers=self.headers(name),params={"offset":offset})
        self.assertEqual(r.status_code,200,r.text);return r.json()
    async def remove(self,name,row,**overrides):
        h=self.headers(name)|overrides
        return await self.client.post(URL+"/revoke",headers=h,json={k:row[k] for k in ("ref","revision")})

    async def test_offline_revoke_stale_and_other_owner(self):
        self.assertIsNone(bridge_activation.ACTIVE)
        self.assertIn((await self.client.post("/api/browser-bridge/bind",headers=self.headers("alice"),json={})).status_code,(404,405))
        c=BridgeCoordinator()
        cookies={}
        for name in self.users:
            _,token,principal=self.users[name];ticket,origin=c.issue(token,principal,self.s["id"])
            with patch.object(c,"native_login",AsyncMock(return_value=self.native(name))):
                cookies[name]=await c.redeem(ticket,principal,origin)
        a=(await self.items("alice"))["items"][0]
        b=(await self.items("bob"))["items"][0]
        self.assertEqual(a["label"],"private music")
        self.assertNotEqual(a["ref"],b["ref"])
        self.assertEqual((await self.remove("alice",b)).status_code,409)
        self.assertEqual((await self.remove("alice",a,Origin="https://other.test")).status_code,403)
        self.assertEqual((await self.remove("alice",a,**{"X-NAS-User-ID":self.users["bob"][0]["id"]})).status_code,409)
        with patch.object(browser_binding,"_box",side_effect=AssertionError),patch.object(c,"native_login",side_effect=AssertionError):
            self.assertEqual((await self.remove("alice",a)).json(),{"revoked":True})
            self.assertEqual((await self.remove("alice",a)).status_code,409)
            with self.assertRaises(BrowserSessionError): c.authorize(cookies["alice"],self.users["alice"][2],APP)
            self.assertEqual(c.authorize(cookies["bob"],self.users["bob"][2],APP).account_id,"bob-account")
            self.assertFalse((await self.items("alice"))["items"]);self.assertEqual((await self.items("bob"))["items"],[b])
    async def test_acl_loss_inactive_review_no_secret_or_bystander_metadata(self):
        self.db.execute("UPDATE services SET name='concealed-name',visibility='admin',revision=revision+1 WHERE id=?",(self.s["id"],))
        self.db.commit()
        with patch.object(browser_binding,"_box",side_effect=AssertionError):
            a=(await self.items("alice"))["items"][0]
            self.assertEqual(set(a),{"ref","revision","label"})
            self.assertIsNone(a["label"])
            self.assertNotIn(self.s["id"],str(a));self.assertNotIn("concealed-name",str(a))
            self.assertEqual((await self.remove("alice",a)).status_code,200)
            self.assertEqual((await self.items("bob"))["items"][0]["revision"],str(self.b))
    async def test_stale_tab_and_contended_replacement_compare_and_swap(self):
        old=(await self.items("alice"))["items"][0]
        new=self.bind("alice",self.a)
        self.assertEqual((await self.remove("alice",old)).status_code,409)
        row=(await self.items("alice"))["items"][0];self.assertEqual(row["revision"],str(new))
        def replace():
            try: return self.bind("alice",new)
            except BrowserSessionError as e:
                self.assertEqual(str(e),"binding_changed");return None
        r,winner=await asyncio.gather(self.remove("alice",row),asyncio.to_thread(replace))
        rows=(await self.items("alice"))["items"]
        if winner is None:
            self.assertEqual(r.status_code,200);self.assertEqual(rows,[])
        else:
            self.assertEqual(r.status_code,409);self.assertEqual(rows[0]["revision"],str(winner))
    async def test_pages_and_expired_session(self):
        uid=self.users["alice"][0]["id"]
        # Synthetic remaining inaccessible legacy binding rows; no secret needed.
        for i in range(35):
            self.db.execute("INSERT INTO browser_service_bindings(service_id,user_id,target_hash,revision,ciphertext) VALUES(?,?,?,?,?)",
                    (f"{i:032x}",uid,"opaque",i+1,"unreadable"))
        self.db.commit()
        one=await self.items("alice");two=await self.items("alice",one["next_offset"])
        self.assertEqual(len(one["items"]),32);self.assertEqual(len(two["items"]),4);self.assertIsNone(two["next_offset"])
        self.assertEqual(len({r["ref"] for r in one["items"]+two["items"]}),36)
        auth.revoke_session(self.users["alice"][1])
        self.assertEqual((await self.remove("alice",one["items"][0])).status_code,401)
