import unittest
from app.integrations.bridge_proxy_plan import build_panel_gateway, build_preview
from app.integrations.browser_session import BrowserSessionError

class ProxyPlanTest(unittest.TestCase):
    def plan(self,adapter="webmusic",public="https://music.example.test",**kw):
        args={"authelia_backend":"be_auth","broker_backend":"be_broker","app_backend":"be_music",**kw}
        return build_preview({"id":"a"*32,"adapter_id":adapter,"public_url":public},"https://panel.example.test",**args)

    def test_two_auth_stages_are_separately_denied_and_no_secret_is_emitted(self):
        p=self.plan(); self.assertFalse(p["implemented"])
        lines=p["frontend_rules"];text="\n".join(lines+p["business_backend_response_rules"])
        first=next(i for i,l in enumerate(lines) if "lua.auth-intercept be_auth" in l)
        second=next(i for i,l in enumerate(lines) if "lua.auth-intercept be_broker" in l)
        replace=next(i for i,l in enumerate(lines) if "set-header Cookie" in l)
        self.assertLess(first,second);self.assertLess(second,replace)
        self.assertTrue(any("auth_response_successful" in l and "deny" in l for l in lines[first:second]))
        self.assertTrue(any("auth_response_successful" in l and "deny" in l for l in lines[second:replace]))
        self.assertIn("env(NASP_BRIDGE_GATEWAY_SECRET)",text)
        self.assertIn("req.cook_cnt(nas_panel_identity) eq 1",text)
        self.assertIn("req.hdr_cnt(X-Nasp-Upstream-Cookie) eq 1",text)
        self.assertTrue(any("del-header X-Nasp-Gateway-Secret" in l for l in lines[replace:]))
        self.assertIn("del-header Set-Cookie",text)
        self.assertIn("/internal/browser-bridge/authorize HEAD",text)
        self.assertIn("https://panel.example.test/bridge-launch/"+("a"*32),text)
        self.assertIn("req.hdr_cnt(Origin) eq 1",text)
        self.assertIn("req.hdr(Sec-Fetch-Site) -i same-origin",text)
        self.assertIn("req.hdr(Upgrade) -m found",text)
        self.assertIn("text/event-stream",text)
        self.assertIn("use_backend be_broker",text)

    def test_all_identity_subrequests_forward_only_origin_form_including_query(self):
        panel = build_panel_gateway("https://panel.example.test", authelia_backend="be_auth", broker_backend="be_broker")
        for lines in (panel, self.plan("webmusic")["frontend_rules"], self.plan("qbittorrent")["frontend_rules"]):
            forwarded = [line for line in lines if "set-header X-Forwarded-URI" in line]
            self.assertTrue(forwarded)
            for line in forwarded:
                self.assertTrue(line.startswith("http-request set-header X-Forwarded-URI %[pathq] if "))
                auth_rule = lines[lines.index(line) + 1]
                self.assertIn("lua.auth-intercept be_auth /api/authz/forward-auth HEAD", auth_rule)
                self.assertEqual(line.rsplit(" if ", 1)[-1], auth_rule.rsplit(" if ", 1)[-1])

    def test_native_login_block_and_logout_routing(self):
        for adapter,login,logout in (("webmusic","/api/login","/api/logout"),
                                     ("qbittorrent","/api/v2/auth/login","/api/v2/auth/logout")):
            text="\n".join(self.plan(adapter)["frontend_rules"])
            self.assertIn(login,text);self.assertIn(logout,text)
            self.assertIn("set-path /.nas-panel-bridge/logout",text)

    def test_injected_and_ambiguous_values_are_rejected(self):
        for kwargs in ({"public":"https://music.example.test/evil"},{"public":"https://panel.example.test"},
                       {"public":"http://music.example.test"},{"public":"https://music.other.test"},{"broker_backend":"be\nnew"},
                       {"idp_cookie_name":"cookie,other"},{"app_backend":"be_auth"}):
            with self.subTest(kwargs=kwargs),self.assertRaises(BrowserSessionError):
                self.plan(**kwargs)

    def test_qbit_canonical_host_only_after_authorization(self):
        q=self.plan("qbittorrent",public="https://qb.example.test:443")["frontend_rules"]
        cookie=next(i for i,l in enumerate(q) if "set-header Cookie" in l)
        rewrite=[(i,l) for i,l in enumerate(q) if l.startswith(("http-request set-header Host qb.example.test ","http-request set-header X-Forwarded-Host qb.example.test "))]
        self.assertEqual(len(rewrite),2)
        self.assertTrue(all(i>cookie and l.endswith(q[cookie].rsplit(" if ",1)[1]) for i,l in rewrite))
        self.assertFalse(any("set-header Origin" in l or "set-header Referer" in l for l in q))
        self.assertFalse(any("set-header Host" in l for l in self.plan()["frontend_rules"]))
