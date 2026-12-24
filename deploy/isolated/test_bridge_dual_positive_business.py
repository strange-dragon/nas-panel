"""Local dual positive guard and API contract tests; no browser or native proof."""
import copy
import unittest
from pathlib import Path
import bridge_dual_positive_business as p
import smoke_browser as chrome

class Tests(unittest.TestCase):
    def test_resolver_only_fixed_dual_public_name(self):
        opts=chrome.webdriver_args(Path("/tmp/fixture"),"172.24.41.10:443",business=True,dual=True)
        rule=[v for v in opts["goog:chromeOptions"]["args"] if v.startswith("--host-resolver-rules=")]
        self.assertEqual(rule,["--host-resolver-rules=MAP auth.r09.test 172.24.41.10:443,MAP panel.r09.test 172.24.41.10:443,MAP music.r09.test 172.24.41.10:443,MAP qb.r09.test 172.24.41.10:443,MAP * ^NOTFOUND"])
        old=chrome.webdriver_args(Path("/tmp/fixture"),"172.24.41.10:443",business=True)
        self.assertNotIn("qb.r09.test",str(old))
        self.assertFalse(opts["acceptInsecureCerts"])
        with self.assertRaises(chrome.SmokeError):
            chrome.webdriver_args(Path("/tmp/fixture"),"127.0.0.1:54321",dual=True)
        with self.assertRaises(chrome.SmokeError):
            chrome.webdriver_args(Path("/tmp/fixture"),"8.8.8.8:443",business=True,dual=True)

    def test_actual_schema2_exact_dual_record_contract(self):
        rows={"a":{"config_revision":1,"binding_sha256":"d"*64,"qbit_version":None,"edge_groups":["a","admin"]},
              "b":{"config_revision":2,"binding_sha256":"e"*64,"qbit_version":"5.2.4","edge_groups":["admin"]}}
        plan={"bindings":copy.deepcopy(rows)}
        expected=p.expected_records(plan,22)
        self.assertEqual({sid:{**r,"grant_epoch":22} for sid,r in rows.items()},expected)
        self.assertEqual(plan["bindings"],rows)

    def test_real_cookie_name_boundary_requires_opaque_secure_http_only(self):
        from unittest.mock import Mock
        driver=Mock()
        driver.command.return_value=[{"name":"__Host-nasp_bridge","secure":True,"httpOnly":True,"value":"opaque"}]
        p.assert_qbit_cookie_boundary(driver)
        for raw in ([],[{"name":"SID","secure":True,"httpOnly":True}],
                    [{"name":"__Host-nasp_bridge","secure":True,"httpOnly":False}],
                    [{"name":"__Host-nasp_bridge","secure":True,"httpOnly":True},{"name":"QBT_SID","httpOnly":True}]):
            driver.command.return_value=raw
            with self.assertRaises(p.Failure):p.assert_qbit_cookie_boundary(driver)

    def test_qbit_failure_status_is_same_with_safe_endpoint_label_only(self):
        from unittest.mock import patch
        with patch("builtins.print") as out:
            self.assertEqual(p.qbit_probe_result("torrents:http-403"),"http-403")
            self.assertEqual(p.qbit_probe_result("version:http-403"),"http-403")
            self.assertEqual(p.qbit_probe_result("sync:http-403"),"http-403")
            self.assertEqual(p.qbit_probe_result("ok"),"ok")
            self.assertEqual(p.qbit_probe_result("unknown:raw-synthetic-value"),"unknown:raw-synthetic-value")
        self.assertEqual(out.call_count,3)
        self.assertNotIn("raw-synthetic-value",repr(out.call_args_list))

    def test_safe_cli_only_known_status_no_raw_secret(self):
        raw=b"Dual enrollment refused (dual_private_lineage/private_expired/closed). Check root policy and actual role/readback.\n"
        self.assertEqual(p.safe_cli(raw),"dual_private_lineage/private_expired/closed")
        self.assertEqual(p.safe_cli(raw+b"raw synthetic token"),"unclassified")

if __name__=="__main__":unittest.main()
