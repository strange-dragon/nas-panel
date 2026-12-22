import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch,AsyncMock
import httpx
from app import auth,config
from app.activity_observer import DownloadObserver
from app.integrations import store,runtime

class BackgroundActivityTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_page_needed_but_active_session_and_authorized_service_required(self):
        with TemporaryDirectory() as root, patch.multiple(config,AUTH_DB_PATH=Path(root)/"fixture.db",SERVICE_ENCRYPTION_KEY="x"*48,SESSION_SECRET="s"*48):
            auth.initialize_store();store.initialize_store()
            user={"id":"admin","role":"admin","groups":[],"username":"alice"}
            token=auth.create_session(user,"synthetic-id-token")
            service=store.create_service({"name":"fixture","adapter_id":"qbittorrent","base_url":"https://fixture.test","visibility":"admin"},"admin")
            store.save_credentials(service["id"],"admin",{"username":"fixture","password":"synthetic"},"admin")
            observed={"state":"downloading","progress":.3,"name":"private"}
            requests=[]
            revoke_on_sample=False
            def reply(req):
                requests.append(req.url.path)
                if req.url.path=="/api/v2/auth/login":return httpx.Response(204)
                if revoke_on_sample: auth.revoke_session(token)
                return httpx.Response(200,json={"full_update":True,"torrents":{"a"*40:dict(observed)},"server_state":{}})
            async def client(*a,**kw):
                return httpx.AsyncClient(transport=httpx.MockTransport(reply))
            observer=DownloadObserver()
            with patch.object(runtime,"upstream_client",side_effect=client),patch.object(observer,"enabled",return_value=False):
                await observer.tick()
                self.assertEqual(requests,[])
            with patch.object(runtime,"upstream_client",side_effect=client),patch.object(observer,"enabled",return_value=True):
                runtime._CACHE.clear();await observer.tick()
                self.assertFalse(any("下载完成" in e["title"] for e in store.collection_activity(user)))
                observed.update(state="uploading",progress=1)
                runtime._CACHE.clear();await observer.tick()
                self.assertEqual(sum("下载完成" in e["title"] for e in store.collection_activity(user)),1)
                # A second observed transition is revoked during the upstream
                # fetch; no late completion event may be recorded.
                observed.update(state="downloading",progress=.4)
                runtime._CACHE.clear();await observer.tick()
                observed.update(state="uploading",progress=1)
                revoke_on_sample=True
                runtime._CACHE.clear();await observer.tick()
                self.assertEqual(sum("下载完成" in e["title"] for e in store.collection_activity(user)),1)
                runtime._CACHE.clear();n=len(requests);await observer.tick()
                self.assertEqual(len(requests),n)

    async def test_round_robin_bounded_and_rechecks_permission_before_collection(self):
        observer=DownloadObserver()
        user={"id":"member","role":"member"}
        entries=[{"id":str(n),"adapter_id":"aria2","credentials_configured":True} for n in range(5)]
        reader=AsyncMock()
        with (patch.object(observer,"enabled",return_value=True),
              patch.object(auth,"activity_observer_sessions",return_value=[("digest",user)]),
              patch.object(auth,"activity_observer_session_valid",return_value=True),
              patch.object(store,"list_services",return_value=entries),
              patch.object(store,"get_service",side_effect=lambda id:{"id":id}),
              patch.object(store,"can_access",side_effect=lambda s,u:s["id"]!="1"),
              patch.object(runtime,"collect_service_data",reader)):
            await observer.tick(); self.assertEqual([c.args[0]["id"] for c in reader.await_args_list],["0"])
            await observer.tick(); self.assertEqual([c.args[0]["id"] for c in reader.await_args_list],["0","2","3"])
            await observer.tick(); self.assertEqual([c.args[0]["id"] for c in reader.await_args_list],["0","2","3","4","0"])
