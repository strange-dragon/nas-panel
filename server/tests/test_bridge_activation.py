from unittest import TestCase
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app import config
from app.integrations import bridge_activation as policy, store

SVC="a"*32
ENV={"NASP_BRIDGE_ENABLED":"1","NASP_BRIDGE_GATEWAY_SECRET":"synthetic-secret-"+"x"*32,
     "NASP_BRIDGE_TRUSTED_PEERS":"10.20.0.5/32",
     "NASP_BRIDGE_REVIEWED_REVISIONS":'{"'+SVC+'":2}',
     "NASP_BRIDGE_QBIT_VERSIONS":'{"'+SVC+'":"5.2.0"}'}
SERVICE={"id":SVC,"revision":2,"adapter_id":"webmusic",
         "public_url":"https://music.example.test","base_url":"https://music.internal.test"}
USER={"id":"alice","role":"member"}

class ActivationTest(TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(config,PANEL_PUBLIC_ORIGIN="https://panel.example.test",SESSION_COOKIE_SECURE=True))
        self.enterContext(patch.object(store,"can_access",return_value=True))

    def test_default_is_unmounted_and_bad_configuration_cannot_activate(self):
        for env in ({}, {**ENV,"NASP_BRIDGE_ENABLED":"0"}, {**ENV,"NASP_BRIDGE_GATEWAY_SECRET":"short"},
                    {**ENV,"NASP_BRIDGE_TRUSTED_PEERS":"10.0.0.0/8"}, {**ENV,"NASP_BRIDGE_REVIEWED_REVISIONS":"[]"}, {**ENV,"NASP_BRIDGE_QBIT_VERSIONS":'{"'+SVC+'":"unknown"}'},
                    {**ENV,"NASP_BRIDGE_REVIEWED_REVISIONS":'{"'+SVC+'":2,"'+SVC+'":3}'}):
            with self.subTest(env=list(env)):
                self.assertIsNone(policy.read_activation(env))
        with patch.object(policy,"ACTIVE",None):
            self.assertIsNone(policy.launch_path(SERVICE,USER))
        a=FastAPI()
        self.assertFalse(policy.install_router(a,None))
        self.assertEqual(TestClient(a).get("/internal/browser-bridge/authorize").status_code,404)

    def test_opt_in_composes_exact_routes_and_only_reviewed_current_users_get_local_url(self):
        active=policy.read_activation(ENV)
        self.assertIsNotNone(active)
        self.assertNotIn(ENV["NASP_BRIDGE_GATEWAY_SECRET"],repr(active))
        with patch.object(policy,"ACTIVE",active):
            self.assertEqual(policy.launch_path(SERVICE,USER),"/bridge-launch/"+SVC)
            self.assertIsNone(policy.launch_path({**SERVICE,"revision":3},USER))
            self.assertIsNone(policy.launch_path({**SERVICE,"public_url":"https://evil.other.test"},USER))
            self.assertIsNone(policy.launch_path({**SERVICE,"adapter_id":"qbittorrent"},USER))
            self.assertEqual(policy.launch_path({**SERVICE,"adapter_id":"qbittorrent"},{**USER,"role":"admin"}),"/bridge-launch/"+SVC)
            with patch.object(store,"can_access",return_value=False):
                self.assertIsNone(policy.launch_path(SERVICE,USER))
        a=FastAPI()
        self.assertTrue(policy.install_router(a,active))
        response=TestClient(a).get("/internal/browser-bridge/authorize")
        self.assertEqual(response.status_code,403)
        self.assertNotIn("X-Nasp-Upstream-Cookie", response.headers)
