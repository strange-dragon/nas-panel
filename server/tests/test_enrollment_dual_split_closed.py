"""Closed candidate tests. Never connect to any application, host or IdP."""
import copy
import http.client
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

from app import enrollment_dual as old
import enrollment_dual_split_closed as split
from app import enrollment_host as h, enrollment_runtime as rt
import test_enrollment_dual_closed as fixture


class SplitClosed(unittest.TestCase):
    def test_exact_old_profile_unchanged_and_no_installable_output(self):
        for relay in (True,False):
            for music in (True,False):
                p=fixture.policy(relay=relay);plan=fixture.plan(p,music=music)
                previous=copy.deepcopy((p,plan))
                native=old.render_closed(plan,p,fixture.base(p),runtime_inputs=fixture.inputs(p))
                out=split.render(plan,p,fixture.base(p),runtime_inputs=fixture.inputs(p))
                self.assertEqual((p,plan),previous)
                self.assertEqual(out["profile"],split.PROFILE)
                self.assertFalse(out["installable"]);self.assertFalse(out["production_enable"])
                self.assertEqual(out["configuration.json"],native["configuration.json"])
                self.assertNotEqual(out["source_sha256"],native["source_sha256"])
                keys={"release","split_shared",*["split_app_"+c["service_id"] for c in p["candidates"]]}
                self.assertEqual(set(out["closed.map"].decode().splitlines()),{k+" closed" for k in keys|({"split_native"} if relay else set())})
                for phase in ("hold","target"):
                    s=out[phase+".cfg"].decode()
                    first=s.index("acl nasp_split_shared")
                    self.assertLess(first,s.index("acl nasp_release"))
                    self.assertLess(s.index("review_only if nasp_managed"),s.index("http-request lua.auth-intercept"))
                    self.assertIn("review_only if nasp_panel nasp_bridge",s)
                    self.assertNotIn(native[phase+"_marker"],s)
                    self.assertIn(out[phase+"_marker"],s)
                    for c in p["candidates"]:
                        self.assertIn("path -m str /bridge-launch/"+c["service_id"]+" /api/browser-bridge/status/"+c["service_id"],s)
                    if relay:
                        pr=s.split("frontend "+rt.RELAY_FRONTEND+"\n",1)[1]
                        self.assertLess(pr.index("http-request deny unless nasp_relay_panel or nasp_relay_probe"),
                                        pr.index("acl nasp_split_private_open"))
                        self.assertLess(pr.index("X-Nasp-Split-Review review_only"),pr.index("acl nasp_native_flag"))
                    else:self.assertNotIn("nasp_split_private_open",s)
                with self.assertRaises(ValueError):old.validate(p|{"managed_profile":out["profile"]})

    def test_unknown_candidate_policy_or_plan_rejected(self):
        p=fixture.policy();plan=fixture.plan(p)
        for modified in (p|{"managed_profile":split.PROFILE},p|{"candidates":p["candidates"][:1]}):
            with self.assertRaises(ValueError):split.render(plan,modified,fixture.base(p),runtime_inputs=fixture.inputs(p))
        bad=copy.deepcopy(plan);bad["bindings"]["f"*32]=copy.deepcopy(next(iter(plan["bindings"].values())))
        with self.assertRaises(ValueError):split.render(bad,p,fixture.base(p),runtime_inputs=fixture.inputs(p))


HAPROXY=os.environ.get("NASP_TEST_HAPROXY")

@unittest.skipUnless(HAPROXY,"set NASP_TEST_HAPROXY to the supported HAProxy fixture binary")
class SplitProxy(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"),"ephemeral syntax-only TLS certificate")
    def test_official_parser_of_entire_candidate_configuration(self):
        # Native parser only; no process listening/forwarding. Lua action is
        # a parser stub; it is never executed and is not the real auth implementation.
        p=fixture.policy()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);inputs=root/"inputs";inputs.mkdir();current=root/"current";current.mkdir()
            cert,key=root/"cert.pem",root/"key.pem"
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                    "-subj","/CN=syntax-fixture.test","-keyout",str(key),"-out",str(cert)],
                    check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            combined=root/"syntax-only.pem";combined.write_bytes(key.read_bytes()+cert.read_bytes())
            (inputs/"auth-request.lua").write_text('core.register_action("auth-intercept", {"http-req"}, function(txn, a,b,c,d,e,f) txn:done() end, 6)\n')
            for name in old.CA_FILES.values():(inputs/name).write_bytes(cert.read_bytes())
            for relay in (True,False):
                p=fixture.policy(relay=relay)
                out=split.render(fixture.plan(p),p,fixture.base(p),runtime_inputs=fixture.inputs(p))
                (current/"closed.map").write_bytes(out["closed.map"])
                for phase in ("target","hold"):
                    with self.subTest(relay=relay,phase=phase):
                        cfg=root/"haproxy.cfg"
                        raw=out[phase+".cfg"].decode().replace(rt.ROOT,str(root)).replace(rt.EDGE,str(combined)).replace(rt.RELAY_CERT,str(combined))
                        cfg.write_text(raw)
                        r=subprocess.run([HAPROXY,"-c","-f",str(cfg)],capture_output=True,text=True,timeout=10)
                        self.assertEqual(r.returncode,0,r.stderr[-3500:])

    def test_exact_fence_rules_at_loopback_stay_closed_even_if_all_example_maps_open(self):
        # Actual gate block from reviewed policy, no TLS needed for local
        # marker exercise and no real backend/default_backend/auth action.
        p=fixture.policy();marker="nasp-review-mock-fixture";cs=p["candidates"]
        rows=[{"split_shared":"closed"},{"split_shared":"open","split_app_"+cs[1]["service_id"]:"open"},
              {"split_shared":"open","split_app_"+cs[0]["service_id"]:"open","split_native":"open"},
              {"split_shared":"open","split_native":"open",**{"split_app_"+c["service_id"]:"open" for c in cs}}]
        ph=h.origin(p["panel_origin"]);hosts=" ".join(v for c in cs for v in (h.origin(c["public_url"]),h.origin(c["public_url"])+":443"))
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);mp=root/"fixture.map";cfg=root/"fixture.cfg"
            for i,states in enumerate(rows):
                with self.subTest(i=i):
                    mp.write_text("release open\n"+"".join(k+" "+v+"\n" for k,v in states.items()))
                    with socket.socket() as s1,socket.socket() as s2:
                        s1.bind(("127.0.0.1",0));s2.bind(("127.0.0.1",0))
                        port,private=s1.getsockname()[1],s2.getsockname()[1]
                    raw=(f"""global
    nbthread 1
defaults
    mode http
    timeout connect 1s
    timeout client 1s
    timeout server 1s
frontend public_fixture
    bind 127.0.0.1:{port}
    acl nasp_panel hdr(host) -i {ph}
    acl nasp_managed hdr(host) -i {hosts}
    acl nasp_bridge path_beg -i /api/browser-bridge /internal/browser-bridge /bridge-launch
"""+split._public_fences(p,marker)+f"""
    http-request return status 404
frontend private_fixture
    bind 127.0.0.1:{private}
"""+split._private_fences(marker)).replace(rt.MAP,str(mp))
                    cfg.write_text(raw)
                    with subprocess.Popen([HAPROXY,"-db","-f",str(cfg)],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE) as proc:
                        try:
                            def request(port,host,path):
                                if proc.poll() is not None:self.fail("fixture proxy exited")
                                c=http.client.HTTPConnection("127.0.0.1",port,timeout=.5)
                                try:
                                    c.request("GET",path,headers={"Host":host});r=c.getresponse()
                                    return r.status,r.getheader("X-Nasp-Split-Review")
                                finally:c.close()
                            for _ in range(100):
                                try:request(port,ph,"/");break
                                except (OSError,http.client.HTTPException):time.sleep(.02)
                            else:self.fail("fixture proxy did not start")
                            for c in cs:
                                reason="shared_closed" if i==0 else "review_only" if states.get("split_app_"+c["service_id"])=="open" else "app_closed"
                                self.assertEqual(request(port,h.origin(c["public_url"]),"/"),(503,reason))
                                self.assertEqual(request(port,h.origin(c["public_url"]).upper()+":443","/"),(503,reason))
                                for path in ("/bridge-launch/","/api/browser-bridge/status/"):
                                    self.assertEqual(request(port,ph,path+c["service_id"]),(503,reason))
                            self.assertEqual(request(port,ph,"/api/browser-bridge/start"),(503,"shared_closed" if i==0 else "review_only"))
                            self.assertEqual(request(private,ph,"/api/me"),(503,["shared_closed","private_closed","review_only","review_only"][i]))
                            self.assertEqual(request(port,ph,"/api/health"),(404,None))
                        finally:
                            proc.terminate()
                            try:proc.wait(timeout=3)
                            except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=3)


if __name__=="__main__":unittest.main()
