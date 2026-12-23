import unittest,sqlite3,copy
from pathlib import Path
from types import SimpleNamespace
import bridge_dual_closed_fixture as m
from app import enrollment_host as h,enrollment_dual as d
class Suite(unittest.TestCase):
    def fixture(self,egress):
        root=Path("/run/nasp-biz-dual-fixture")
        ips={"haproxy":"172.24.41.10","authelia":"172.24.41.11","panel":"172.24.41.12","webmusic":"172.25.42.11"}
        mn={"app":{"name":"music-app","id":"a"*64,"gateway":"172.25.42.1","edge":"172.25.42.10","native":"172.25.42.11"},
            "egress":{"name":"music-egress","id":"b"*64,"gateway":"172.26.43.1","edge":"172.26.43.10","native":"172.26.43.11"}}
        qn={"app":{"name":"qb-app","id":"c"*64,"gateway":"172.27.44.1","edge":"172.27.44.10","panel":"172.27.44.12","native":"172.27.44.11"}}
        if egress:qn["egress"]={"name":"qb-egress","id":"d"*64,"gateway":"172.28.45.1","edge":"172.28.45.10","panel":"172.28.45.12","native":"172.28.45.11"}
        env={"NASP_FIXTURE_DEPLOYMENT":"1"*32,"OIDC_CLIENT_SECRET":"synthetic","NASP_BRIDGE_GATEWAY_SECRET":"s"*96}
        bundle={"edge":root/"tls","qbit_native_mount":root/"qb/native-tls","panel_ca":root/"dual-ca.pem"}
        spec=m.compose_spec(root,root/"source","naspbiz1234","identity",ips,"panel-image","edge-image",
            "/fixture/ca.pem",root/"config",env,bundle,SimpleNamespace(root=root/"runtime"),mn,qn,root/"qb/state")
        ri={**ips,"qbittorrent":qn["app"]["native"]}
        roles={r:{"cid":str(i)*64,"image_id":"sha256:"+str(i+1)*64,
            "compose_project":"naspbiz1234","compose_service":r,"ip":ri[r]}
            for i,r in enumerate(("haproxy","authelia","panel","webmusic","qbittorrent"),1)}
        services={"webmusic":{"id":"1"*32,"config_revision":7},"qbittorrent":{"id":"2"*32,"config_revision":9}}
        pins={"edge":"1"*64,"music_leaf":"2"*64,"qbit_leaf":"3"*64,"music_ca":"4"*64,"qbit_ca":"5"*64}
        p=m.policy("9"*32,"12345678-1234-1234-1234-123456789012","e"*64,"172.24.41.0/24",
            roles,services,{"webmusic":"3"*32,"qbittorrent":"4"*32},ips,mn,qn,pins)
        return p,spec
    def test_five_roles_exact_three_management_links_and_no_sidecar(self):
        for egress in (False,True):
            p,spec=self.fixture(egress);sv=spec["services"]
            self.assertEqual(set(sv),{"haproxy","authelia","panel","webmusic","qbittorrent"})
            self.assertEqual(set(sv["haproxy"]["networks"]),{"fixture","app","qb-app"})
            self.assertEqual(set(sv["panel"]["networks"]),{"fixture","qb-app"})
            self.assertEqual(set(sv["authelia"]["networks"]),{"fixture"})
            self.assertEqual(set(sv["webmusic"]["networks"]),{"app","egress"})
            self.assertEqual(set(sv["qbittorrent"]["networks"]),{"qb-app","qb-egress"} if egress else {"qb-app"})
            self.assertEqual(sv["qbittorrent"]["entrypoint"],["/usr/bin/qbittorrent-nox"])
            self.assertEqual(sv["panel"]["environment"]["UPSTREAM_ALLOWED_CIDRS"],"172.24.41.10/32,172.27.44.11/32")
            for name,r in sv.items():
                self.assertFalse(r.get("ports"));self.assertFalse(r.get("network_mode"))
                self.assertTrue("ALL" in r["cap_drop"] or {"NET_RAW","NET_ADMIN"}<=set(r["cap_drop"]))
                self.assertEqual(r["security_opt"],["no-new-privileges:true"])
                self.assertFalse(any("witness" in v["target"] or "docker.sock" in v["target"] for v in r["volumes"]))
            netmap={"fixture":p["network_id"],"app":p["candidates"][0]["native_transport"]["app_network_id"],
                "egress":p["candidates"][0]["native_transport"]["egress"]["network_id"],"qb-app":p["candidates"][1]["direct_network"]["network_id"]}
            if egress:netmap["qb-egress"]=p["candidates"][1]["direct_network"]["egress"]["network_id"]
            all_roles=p["roles"]|{c["adapter_id"]:c["role"] for c in p["candidates"]}
            self.assertEqual(d.role_networks(p),{all_roles[k]["cid"]:{netmap[n]:v["ipv4_address"] for n,v in r["networks"].items()} for k,r in sv.items()})
    def test_closed_typed_global_update_and_retire(self):
        p,_=self.fixture(False);m_,q=p["candidates"]
        inputs={key:"6"*64 for key in d.INPUTS}
        for candidate in p["candidates"]:inputs[d.CA_FILES[candidate["adapter_id"]]]=candidate["upstream_ca_sha256"]
        base={"access_control":{"default_policy":"deny","rules":[{"domain":"auth.r09.test","policy":"deny"}]},
            "session":{"cookies":[{"name":"nas_panel_identity","domain":"r09.test","authelia_url":"https://auth.r09.test"}]},
            "server":{"address":"tcp://:9091/"}}
        def apply(db,cid,verb,rev,groups,request):
            h.process(db,p,{"version":1,"request_id":request*32,"candidate_id":cid,"verb":verb,"expected_revision":rev,"groups":groups})
            plan=h.render(db,p);out=d.render_closed(plan,p,base,runtime_inputs=inputs)
            self.assertFalse(out["production_enable"]);self.assertEqual(out["closed.map"],b"release closed\n")
            self.assertIn("if nasp_managed !nasp_release",out["target.cfg"].decode())
            return plan,out
        with sqlite3.connect(":memory:") as db:
            h.schema(db,p)
            apply(db,m_["candidate_id"],"create",0,m_["allowed_groups"],"a")
            plan,o=apply(db,q["candidate_id"],"create",0,q["allowed_groups"],"b")
            self.assertEqual(set(plan["bindings"]),{m_["service_id"],q["service_id"]})
            self.assertEqual(o["target.cfg"].decode().splitlines().count("backend be_authelia"),1)
            previous=plan["bindings"][q["service_id"]]
            plan,o=apply(db,m_["candidate_id"],"update",1,[m.ADMIN_GROUP,m.MUSIC_GROUPS[0]],"c")
            self.assertEqual(plan["bindings"][q["service_id"]],previous)
            plan,o=apply(db,q["candidate_id"],"retire",1,[],"d")
            self.assertEqual(set(plan["bindings"]),{m_["service_id"]})
            self.assertIn("acl nasp_dual_inactive hdr(host) -i qb.r09.test",o["target.cfg"].decode())
            self.assertIn("backend nasp_native_admission",o["target.cfg"].decode())
    def test_reject_distinct_app_role_and_CA_overlap(self):
        p,_=self.fixture(False)
        for action in ("wrong_group","same_leaf","same_cid","same_network"):
            v=copy.deepcopy(p);w,q=v["candidates"]
            if action=="wrong_group":q["allowed_groups"]=[m.ADMIN_GROUP,m.MUSIC_GROUPS[0]]
            elif action=="same_leaf":q["upstream_leaf_sha256"]=w["upstream_leaf_sha256"]
            elif action=="same_cid":q["role"]["cid"]=w["role"]["cid"]
            else:q["direct_network"]["network_id"]=w["native_transport"]["app_network_id"]
            with self.assertRaises(ValueError):h.validate(v)
if __name__=="__main__":unittest.main()

