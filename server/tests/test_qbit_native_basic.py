import unittest
from unittest.mock import patch
import httpx
from app.integrations import browser_session as bs

BASE="https://qbit.fixture.test"
TOKEN="fixture-native-session-0123456789"

class NativeBasicTests(unittest.IsolatedAsyncioTestCase):
    async def test_basic_only_initial_request_native_cookie_and_no_form_login(self):
        requests=[]
        def handler(req):
            requests.append(req)
            self.assertEqual(req.url.path,"/api/v2/app/version")
            if len(requests)==1:
                self.assertNotIn("Authorization",req.headers)
                self.assertNotIn("Cookie",req.headers)
                return httpx.Response(401)
            if len(requests)==2:
                self.assertTrue(req.headers["Authorization"].startswith("Basic "))
                return httpx.Response(200,text="v5.2.0",headers={"Set-Cookie":"QBT_SID_8080="+TOKEN+"; Path=/; HttpOnly"})
            self.assertNotIn("Authorization",req.headers)
            self.assertEqual(req.headers["Cookie"],"QBT_SID_8080="+TOKEN)
            return httpx.Response(200,text="v5.2.0")
        async def client(*args,**kwargs):
            self.assertEqual(args,(BASE,));self.assertTrue(kwargs["credentials"])
            return httpx.AsyncClient(transport=httpx.MockTransport(handler),follow_redirects=False)
        with patch.object(bs,"upstream_client",side_effect=client):
            result=await bs.establish_qbit_native_basic(BASE,"fixture","synthetic",verified_version="5.2.0")
        self.assertEqual(len(requests),3);self.assertEqual(result.cookie_name,"QBT_SID_8080")

    async def test_old_unknown_version_no_dial_and_bypass_no_credentials(self):
        with patch.object(bs,"upstream_client") as call:
            for version in ("5.1.9","5.2.0-beta","unknown"):
                with self.assertRaises(bs.BrowserSessionError):
                    await bs.establish_qbit_native_basic(BASE,"fixture","synthetic",verified_version=version)
            call.assert_not_called()
        async def client(*args,**kwargs):
            def handler(req):
                self.assertNotIn("Authorization",req.headers)
                return httpx.Response(200,text="v5.2.0")
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(bs,"upstream_client",side_effect=client):
            with self.assertRaisesRegex(bs.BrowserSessionError,"upstream_auth_bypassed"):
                await bs.establish_qbit_native_basic(BASE,"fixture","synthetic",verified_version="5.2.0")

    async def test_changed_version_retires_issued_cookie_without_basic(self):
        paths=[]
        def handler(req):
            paths.append(req.url.path)
            if len(paths)==1:return httpx.Response(403)
            if len(paths)==2:return httpx.Response(200,text="v5.3.0",headers={"Set-Cookie":"QBT_SID_8080="+TOKEN+"; Path=/"})
            self.assertNotIn("Authorization",req.headers)
            self.assertEqual(req.headers["Cookie"],"QBT_SID_8080="+TOKEN)
            return httpx.Response(204)
        async def client(*args,**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(bs,"upstream_client",side_effect=client):
            with self.assertRaisesRegex(bs.BrowserSessionError,"session_unverified"):
                await bs.establish_qbit_native_basic(BASE,"fixture","synthetic",verified_version="5.2.0")
        self.assertEqual(paths,["/api/v2/app/version","/api/v2/app/version","/api/v2/auth/logout"])

    async def test_coordinator_uses_reviewed_native_priority_without_guessing(self):
        from unittest.mock import AsyncMock
        from app.integrations.bridge_coordinator import BridgeCoordinator
        service={"id":"fixture","adapter_id":"qbittorrent","base_url":BASE}
        with patch.object(bs,"establish_qbit_native_basic",new=AsyncMock(return_value="native")) as native, patch.object(bs,"establish_browser_session",new=AsyncMock(return_value="legacy")) as legacy:
            with self.assertRaisesRegex(bs.BrowserSessionError,"bridge_denied"):
                await BridgeCoordinator().native_login(service,"user","fixture")
            self.assertEqual(await BridgeCoordinator(qbit_versions={"fixture":"5.2.0"}).native_login(service,"user","fixture"),"native")
            self.assertEqual(await BridgeCoordinator(qbit_versions={"fixture":"5.1.4"}).native_login(service,"user","fixture"),"legacy")
            native.assert_awaited_once_with(BASE,"user","fixture",verified_version="5.2.0")
            legacy.assert_awaited_once_with("qbittorrent",BASE,"user","fixture",expected_qbit_version="5.1.4")

    async def test_explicit_credential_verification_observes_version_without_polling(self):
        from app.integrations import runtime,store
        paths=[]
        def handler(req):
            paths.append(req.url.path)
            if req.url.path.endswith("/login"):return httpx.Response(204)
            if req.url.path.endswith("/maindata"):return httpx.Response(200,json={"full_update":True,"torrents":{},"server_state":{}})
            return httpx.Response(200,text="v5.2.0")
        async def client(*args,**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        service={"id":"fixture","adapter_id":"qbittorrent","base_url":BASE}
        evidence={}
        creds={"username":"fixture","password":"synthetic"}
        with patch.object(runtime,"upstream_client",side_effect=client),patch.object(store,"can_access",return_value=True):
            self.assertEqual(await runtime.verify_draft_credentials(service,{"id":"admin"},creds,evidence=evidence),"verified")
            self.assertEqual(evidence,{"observed_version":"v5.2.0"})
            self.assertEqual(paths,["/api/v2/auth/login","/api/v2/sync/maindata","/api/v2/app/version"])
            paths.clear()
            await runtime._qbittorrent(service,"admin",creds,activity_sample=True)
            self.assertEqual(paths,["/api/v2/auth/login","/api/v2/sync/maindata"])
