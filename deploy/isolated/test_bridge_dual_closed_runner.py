"""Local orchestration/guard invariants. No Docker or real root proof here."""
import copy
from contextlib import redirect_stdout
from io import StringIO
import unittest
from pathlib import Path
from unittest.mock import Mock,patch

import run_bridge_dual_closed as runner


class DualRunnerTests(unittest.TestCase):
    def spec(self):
        nets={"haproxy":{"fixture","app","qb-app"},"authelia":{"fixture"},"panel":{"fixture","qb-app"},
              "webmusic":{"app","egress"},"qbittorrent":{"qb-app","qb-egress"}}
        r={}
        for name,n in nets.items():
            r[name]={"networks":{k:{} for k in n},"cap_drop":["CAP_NET_RAW","CAP_NET_ADMIN"],
                     "security_opt":["no-new-privileges:true"],"volumes":[{"target":"/fixture/data"}]}
        return {"services":r}

    def test_effective_compose_rejects_extra_role_net_port_and_root_binding(self):
        p=self.spec();runner.validate_compose(p,qbit_egress=True)
        for alter in ("role","net","port","mount","caps"):
            x=copy.deepcopy(p);sv=x["services"]
            if alter=="role":sv["witness"]={}
            elif alter=="net":sv["authelia"]["networks"]["qb-app"]={}
            elif alter=="port":sv["qbittorrent"]["ports"]=[8443]
            elif alter=="mount":sv["panel"]["volumes"].append({"target":"/run/nas-panel-native-admission"})
            else:sv["haproxy"]["cap_drop"]=[]
            with self.subTest(alter=alter),self.assertRaises(RuntimeError):
                runner.validate_compose(x,qbit_egress=True)

    def test_counter_is_exact_actual_read_only_query_shape(self):
        e=Mock();policy={"candidates":[{"service_id":"a"*32},{"service_id":"b"*32}]}
        a,b="be_nasp_"+"a"*32,"be_nasp_"+"b"*32
        e.master.return_value=f"# pxname,svname,stot\n{a},application,3\n{b},application,4\n{b},BACKEND,9\n"
        self.assertEqual(runner.application_counts(e,42,policy),{a:3,b:4})
        e.master.assert_called_once_with("@!42 show stat")
        for bad in (f"# pxname,svname,stot\n{a},application,3\n",
                    f"# pxname,svname,stot\n{a},application,3\n{b},application,4\n{a},application,5\n"):
            e.master.return_value=bad
            with self.assertRaises(RuntimeError):runner.application_counts(e,42,policy)

    def test_actual_closed_stage_never_accepts_unchanged_worker_or_changed_original_pin(self):
        from app import enrollment_host as h
        p={"candidates":[{"adapter_id":"webmusic","service_id":"a"*32},{"adapter_id":"qbittorrent","service_id":"b"*32}]}
        a,b="a"*32,"b"*32
        plan={"bindings":{a:{"config_revision":1},b:{"config_revision":3}}}
        manifest={"key":"c"*64,"desired_generation":3,"plan_sha256":h.digest(plan)}
        installed={"state":"dual_closed_installed","generation":3,"active":False,"production_enable":False}
        previous={"worker":[1,2],"idp":[3,4],"anchors":{"app":[5,6]},"lease_generation":1}
        current={"worker":[7,8],"idp":[9,10],"anchors":{"app":[5,6]},"lease_generation":2}
        art=Mock();art.plan.return_value=plan
        dual=Mock();dual.dual_cli.side_effect=[manifest,installed]
        with redirect_stdout(StringIO()),patch.object(runner,"prove_closed",return_value=current):
            got=runner.install_stage(Path("/run/source"),dual,Mock(),art,p,Path("/run/base"),previous,3,
                                     {"webmusic","qbittorrent"},(b,plan["bindings"][b]))
            self.assertEqual(got,(plan,current))
        args=[v.args[1:] for v in dual.dual_cli.call_args_list]
        self.assertEqual(args,[("runtime-dual-stage",Path("/run/base")),
            ("runtime-dual-install-closed",3,manifest["plan_sha256"],manifest["key"],"--maintenance")])
        for bad in (dict(current,worker=previous["worker"]),dict(current,idp=previous["idp"]),
                    dict(current,anchors={"app":[11,12]}),dict(current,lease_generation=1)):
            dual.dual_cli.side_effect=[manifest,installed]
            with redirect_stdout(StringIO()),patch.object(runner,"prove_closed",return_value=bad),self.assertRaises(RuntimeError):
                runner.install_stage(Path("/run/source"),dual,Mock(),art,p,Path("/run/base"),previous,3,
                                     {"webmusic","qbittorrent"},(b,plan["bindings"][b]))

if __name__=="__main__":unittest.main()
