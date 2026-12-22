import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import httpx
from app import config
from app.integrations import runtime, store
BASE="https://fixture.test"
SVC={"id":"fixture","revision":1,"adapter_id":"rest-http","base_url":BASE,
     "settings":{"access_mode":"bearer","path":"/api/metrics","mapping":{"online":"$.online","echo":"$.echo","nested":"$.nested"}}}

class RestAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_bearer_is_per_user_scalar_and_never_echoed(self):
        seen=[]
        def reply(req):
            self.assertEqual(str(req.url),BASE+"/api/metrics")
            self.assertEqual(req.method,"GET")
            seen.append(req.headers["Authorization"])
            return httpx.Response(200,json={"online":False,"echo":req.headers["Authorization"],"nested":["private"],"title":"unmapped"})
        async def client(*a,**kw):
            self.assertTrue(kw["credentials"])
            return httpx.AsyncClient(transport=httpx.MockTransport(reply),follow_redirects=False)
        with patch.object(runtime,"upstream_client",side_effect=client),patch.object(store,"load_credentials",side_effect=lambda sid,uid,**kw:{"token":"token-"+uid}):
            for user in ("alice","bob"):
                data=await runtime._collect_rest_http(SVC,user,1)
                self.assertEqual(data["data"],{"online":False,"nested":None})
                self.assertNotIn("title",data)
                self.assertNotIn("token-",str(data))
        self.assertEqual(seen,["Bearer token-alice","Bearer token-bob"])

    async def test_no_credentials_wrong_mode_and_plaintext_fail_without_request(self):
        with patch.object(runtime,"upstream_client") as call,patch.object(store,"load_credentials",return_value={}):
            self.assertEqual((await runtime._collect_rest_http(SVC,"user",1))["state"],"credentials_required")
            self.assertEqual((await runtime._rest_http(SVC,"user",{"token":"bad\nheader"}))["state"],"credentials_required")
            self.assertEqual((await runtime._rest_http(SVC,"user",{"username":"a","password":"x"}))["state"],"credentials_required")
            with patch.object(runtime,"credentials_blocked",return_value=True):
                self.assertEqual((await runtime._rest_http(SVC,"user",{"token":"fixture"}))["state"],"http_credentials_blocked")
            call.assert_not_called()

    async def test_basic_verify_refuses_public_and_validates_private_api(self):
        service={**SVC,"settings":{**SVC["settings"],"access_mode":"basic"}}
        for anonymous_status in (200,401):
            seen=[]
            def reply(req):
                seen.append(req.headers.get("Authorization"))
                return httpx.Response(200,json={"online":True}) if req.headers.get("Authorization") else httpx.Response(anonymous_status)
            async def client(*a,**kw):
                return httpx.AsyncClient(transport=httpx.MockTransport(reply),follow_redirects=False)
            with patch.object(runtime,"upstream_client",side_effect=client),patch.object(store,"can_access",return_value=True):
                result=await runtime.verify_draft_credentials(service,{"id":"admin"},{"username":"fixture","password":"synthetic"})
            self.assertEqual(result,"unsupported" if anonymous_status==200 else "verified")
            self.assertEqual(len(seen),1 if anonymous_status==200 else 2)
            self.assertIsNone(seen[0])
            if anonymous_status==401:self.assertTrue(seen[1].startswith("Basic "))

    async def test_mode_and_protected_path_change_require_explicit_credential_reset(self):
        with TemporaryDirectory() as root, patch.multiple(config,AUTH_DB_PATH=Path(root)/"auth.db",SERVICE_ENCRYPTION_KEY="fixture"+"x"*48):
            store.initialize_store()
            created=store.create_service({"name":"Fixture","adapter_id":"rest-http","base_url":BASE,"settings":SVC["settings"]},"admin")
            store.save_credentials(created["id"],"alice",{"token":"fixture"},"alice")
            current=store.get_service(created["id"])
            patch_data={"settings":{**SVC["settings"],"path":"/other"},"revision":current["revision"]}
            with self.assertRaises(store.CredentialResetRequired):
                store.update_service(created["id"],patch_data,"admin")
            store.update_service(created["id"],{**patch_data,"confirm_credentials_reset":True},"admin")
            self.assertEqual(store.load_credentials(created["id"],"alice"),{})
