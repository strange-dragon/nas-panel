"""Only deterministic renderer/local FS/transaction fault injection. Docker is separate."""
import copy
import os
from pathlib import Path
import tempfile
import unittest

from app import enrollment_host as h
from app import enrollment_runtime as rt
from app.enrollment_transition import Artifacts,INPUTS,apply_closed,DockerEdge,IDP_STATUS,PolicyMismatch
import subprocess
from app.enrollment_files import Host
from test_host_enrollment import policy,req

def p1():
    p=policy();p["candidates"]=p["candidates"][:1];p["candidates"][0]["upstream_tls_name"]="witness.r09.test";return p

def base(p):
    return {"server":{"address":"tcp://:9091/"},
            "access_control":{"default_policy":"deny","rules":[{"domain":h.origin(p["issuer_origin"]),"policy":"deny"}]},
            "session":{"secret":"operator-owned","cookies":[{"domain":h.origin(p["panel_origin"]).split(".",1)[1],
                          "name":"nas_panel_identity","authelia_url":p["issuer_origin"]}]},
            "storage":{"local":{"path":"/config/db.sqlite3"}}}

class Harness:
    """Injected operations only measure orchestration; not runtime proof."""
    def __init__(self,a,fail=""):
        self.a=a;self.calls=[];self.fail=fail;self.w=9;self.ip=11
    def call(self,x):
        self.calls.append(x)
        if self.fail==x:
            self.fail=""
            if x=="policy":raise PolicyMismatch("simulated definite contrary policy")
            raise subprocess.TimeoutExpired(x,1)
    def shape(self):self.call("shape");return 10,self.ip
    def observe_edge(self,m,var):
        self.call("observe-"+var)
        assert self.a.current("edge")==(m["key"],var)
        return self.w
    def native_hash(self,*args):self.call("native_hash")
    def native_validate_edge(self,k,var,m):self.call("check-"+var)
    def native_validate_idp(self,k,m):self.call("check-idp")
    idp="idp"
    def reload(self,m,var):
        self.call("reload-"+var);self.a.select("edge",m["key"],var);self.w+=1;return self.w
    def prove_idp_policy(self,p):self.call("policy")
    def run_health(self):self.call("idp-health")
    def verify_upstream(self):self.call("verify-upstream")
    def backend_ready(self,marker,sid):self.call("backend-ready");return self.w
    def restore(self,m):
        self.shape();self.reload(m,"hold");self.restart_idp(m);self.observe_edge(m,"hold")
    def restart_idp(self,m):
        self.call("restart-idp");self.a.select("idp",m["key"],"idp");self.ip+=1;return self.ip
    def identity(self,role):return self.ip
    def withdraw(self,c,p):
        self.call("withdraw")

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        t=Path(self.tmp.name);self.p=p1();self.base=base(self.p)
        paths=[t/x for x in ("state","public","inbox")]
        for p,m in zip(paths,[0o700,0o755,0o700]):p.mkdir();p.chmod(m)
        self.host=Host(*paths,os.getuid(),os.getuid());self.host.enroll(self.p)
        self.a=Artifacts(t/"runtime",uid=os.getuid())
        for n in INPUTS:
            f=self.a.root/"edge/inputs"/n;f.write_bytes(b"fixture-input:"+n.encode());f.chmod(0o600)
        with self.host.db() as c:
            self.initial=self.a.build(h.render(c,self.p),self.p,self.base)
            self.a.select("edge",self.initial["key"],"hold");self.a.select("idp",self.initial["key"],"idp")
            h.process(c,self.p,req(1,gs=["admin","family"]))
            self.plan=h.render(c,self.p)
            self.desired=self.a.build(self.plan,self.p,self.base)

    def test_complete_real_preview_and_hold_constraints(self):
        r=rt.render(self.plan,self.p,self.base)
        f=r["target.cfg"].decode();hold=r["hold.cfg"].decode()
        self.assertIn("strict-sni",f);self.assertIn("status 421",f)
        self.assertIn("lua.auth-intercept be_authelia /api/authz/forward-auth HEAD",f)
        self.assertIn("lua.auth-intercept be_nasp_broker /internal/browser-bridge/authorize HEAD",f)
        self.assertIn("verify required",f)
        self.assertIn("server application 172.21.0.5:8443 ssl verify required",f)
        self.assertIn("verifyhost witness.r09.test sni str(witness.r09.test) check check-sni witness.r09.test",f)
        self.assertNotIn("verifyhost 172.21.0.5",f)
        self.assertIn("if nasp_managed !nasp_release",f)
        self.assertNotIn("if nasp_managed\n",f);self.assertIn("if nasp_managed\n",hold)
        self.assertEqual(r["closed.map"],b"release closed\n")
        doc=h.decode(r["configuration.json"])
        self.assertEqual(doc["session"],self.base["session"])
        self.assertEqual(doc["storage"],self.base["storage"])
        self.assertEqual(doc["access_control"]["rules"][-2]["subject"],["group:admin","group:family"])
        self.assertEqual(doc["access_control"]["rules"][-1]["policy"],"deny")

    def test_reject_foreign_auth_rules_and_cookie_and_ip(self):
        for mutate in (lambda b:b["access_control"]["rules"].append({"domain":"*","policy":"bypass"}),
                       lambda b:b["session"]["cookies"][0].update(name="unrecognized"),
                       lambda b:b["server"].update(address="tcp://127.0.0.1:9091/")):
            bad=copy.deepcopy(self.base);mutate(bad)
            with self.assertRaises(ValueError):rt.render(self.plan,self.p,bad)
        p=policy()
        with self.assertRaises(ValueError):rt.render(self.plan,p,self.base)

    def test_desired_cas_and_immutable_artifacts(self):
        self.assertEqual(self.a.get(self.desired["key"],self.p),self.desired)
        with self.host.db() as c:
            h.process(c,self.p,req(2,verb="retire",rev=1,gs=[]))
            e=Harness(self.a)
            with self.assertRaisesRegex(ValueError,"desired_cas_changed"):apply_closed(c,self.p,self.a,self.desired,e,e.withdraw)
            self.assertEqual(e.calls,[])
            after=rt.render(h.render(c,self.p),self.p,self.base)
            self.assertIn("if nasp_managed\n",after["target.cfg"].decode())
            self.assertEqual(h.decode(after["configuration.json"])["access_control"]["rules"][-1]["policy"],"deny")
        f=self.a.root/"edge/inputs/http.lua";f.write_bytes(b"mutated")
        with self.assertRaisesRegex(ValueError,"generation_changed"):self.a.get(self.desired["key"],self.p)

    def test_transition_order_and_closed_recovery(self):
        e=Harness(self.a)
        with self.host.db() as c:
            result=apply_closed(c,self.p,self.a,self.desired,e,e.withdraw)
        self.assertEqual(result["stage"],"closed_installed");self.assertFalse(result["active"])
        calls=e.calls
        self.assertLess(calls.index("withdraw"),calls.index("reload-hold"))
        self.assertLess(calls.index("reload-hold"),calls.index("restart-idp"))
        self.assertLess(calls.index("restart-idp"),calls.index("policy"))
        self.assertLess(calls.index("policy"),calls.index("reload-target"))
        self.assertEqual(self.a.current("edge"),(self.desired["key"],"target"))
        self.assertEqual(self.a.current("idp"),(self.desired["key"],"idp"))
        e2=Harness(self.a,fail="policy")
        with self.host.db() as c:
            h.process(c,self.p,req(2,verb="retire",rev=1,gs=[]))
            d=self.a.build(h.render(c,self.p),self.p,self.base)
            with self.assertRaises(RuntimeError):apply_closed(c,self.p,self.a,d,e2,e2.withdraw)
            old=h.decode(self.a.read(self.a.root/"transition.json"))
            self.assertEqual(old["stage"],"uncertain");self.assertTrue(old["restored_closed"])
            self.assertEqual(self.a.current("edge"),(self.desired["key"],"hold"))
            self.assertEqual(self.a.current("idp"),(self.desired["key"],"idp"))
            with self.assertRaisesRegex(ValueError,"unreconciled_transition"):apply_closed(c,self.p,self.a,d,e2,e2.withdraw)

    def test_no_changes_when_revocation_fails(self):
        e=Harness(self.a,fail="withdraw")
        with self.host.db() as c:
            with self.assertRaises(subprocess.TimeoutExpired):apply_closed(c,self.p,self.a,self.desired,e,e.withdraw)
        self.assertFalse((self.a.root/"transition.json").exists())
        self.assertEqual(self.a.current("edge"),(self.initial["key"],"hold"))
        self.assertNotIn("reload-hold",e.calls)


    def test_ambiguous_reload_and_idp_stop_never_duplicate_mutations(self):
        for fault,phase,expect in [
                ("reload-hold","close_intent",["reload-hold"]),
                ("restart-idp","idp_restart_intent",["reload-hold","restart-idp"]),
                ("reload-target","target_reload_intent",["reload-hold","restart-idp","reload-target"])]:
            with self.subTest(fault=fault):
                # Separate authority/FS instance for each independent failure.
                self.setUp()
                e=Harness(self.a,fail=fault)
                with self.host.db() as c:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        apply_closed(c,self.p,self.a,self.desired,e,e.withdraw)
                    result=h.decode(self.a.read(self.a.root/"transition.json"))
                    self.assertEqual(result["stage"],"uncertain")
                    self.assertEqual(result["failed_phase"],phase)
                    self.assertEqual([x for x in e.calls if x.startswith(("reload","restart"))],expect)
                    with self.assertRaisesRegex(ValueError,"unreconciled_transition"):
                        apply_closed(c,self.p,self.a,self.desired,e,e.withdraw)
                    self.assertEqual([x for x in e.calls if x.startswith(("reload","restart"))],expect)

    def test_policy_recovery_requires_unchanged_closed_worker(self):
        class Drift(Harness):
            def prove_idp_policy(self,p):
                self.ip+=1
                raise PolicyMismatch("simulated mismatch with drift")
        e=Drift(self.a)
        with self.host.db() as c, self.assertRaises(PolicyMismatch):
            apply_closed(c,self.p,self.a,self.desired,e,e.withdraw)
        self.assertEqual([x for x in e.calls if x.startswith(("reload","restart"))],
                         ["reload-hold","restart-idp"])
        self.assertEqual(h.decode(self.a.read(self.a.root/"transition.json"))["stage"],"uncertain")

    def test_idp_native_argv_timeout_and_nonzero_exit_no_start(self):
        for mode in ("timeout","signal","oom","restart","generation","clean"):
            with self.subTest(mode=mode):
                events=[];stage=["initial"]
                a=self.a;p=self.p;cid=p["roles"]["authelia"]["cid"]
                stamp="2026-12-23T17:00:00.123Z";finish="2026-12-23T17:00:01.2Z"
                def run(argv,**kwargs):
                    events.append(argv)
                    if argv[0]=="info":return p["daemon_id"]
                    if argv[0]=="inspect":
                        if stage[0]=="initial":
                            return 'running|true|false|false|0|""|'+stamp+'|0001-01-01T00:00:00Z'
                        if stage[0]=="started":
                            return 'running|true|false|false|0|""|2026-12-23T17:00:03Z|'+finish
                        return "|".join(["exited","false","true" if mode=="restart" else "false",
                                         "true" if mode=="oom" else "false","137" if mode=="signal" else "0",'""',
                                         "2026-12-23T16:59:59Z" if mode=="generation" else stamp,finish])
                    if argv[0]=="stop":
                        self.assertEqual(argv,["stop","--signal","SIGTERM","--timeout=-1",cid])
                        stage[0]="stopped"
                        if mode=="timeout":raise subprocess.TimeoutExpired(argv,20)
                        return ""
                    if argv[0]=="start":stage[0]="started";return ""
                    self.fail(argv)
                class NativeSeam(DockerEdge):
                    def identity(self,role,running=True):
                        self_outer.assertEqual(role,"authelia")
                        self_outer.assertEqual(running,stage[0]!="stopped")
                        return 0 if not running else 12 if stage[0]=="started" else 11
                    def native_validate_idp(self,*args):pass
                    def native_hash(self,*args):pass
                    def shape(self):pass
                    def run_health(self):pass
                self_outer=self
                engine=NativeSeam(p,a,run=run)
                if mode=="clean":
                    self.assertEqual(engine.restart_idp(self.desired),12)
                    self.assertEqual([x for x in events if x[0]=="start"],[["start",cid]])
                else:
                    with self.assertRaises((ValueError,subprocess.TimeoutExpired)):engine.restart_idp(self.desired)
                    self.assertFalse(any(argv[0]=="start" for argv in events))
                self.assertEqual(sum(x[0]=="stop" for x in events),1)


    def test_managed_runtime_refuses_old_policy_without_dns(self):
        old=copy.deepcopy(self.p);del old["candidates"][0]["upstream_tls_name"]
        with self.assertRaisesRegex(ValueError,"upstream_dns_identity_required"):
            rt.render(self.plan,old,self.base)
        with self.host.db() as c:
            e=Harness(self.a)
            with self.assertRaisesRegex(ValueError,"upstream_dns_identity_required"):
                apply_closed(c,old,self.a,self.desired,e,e.withdraw)
            self.assertEqual(e.calls,[])

    def test_exact_worker_actual_backend_stat_parser(self):
        sid=self.p["candidates"][0]["service_id"]
        class Stats(DockerEdge):
            state="UP";check="L6OK";calls=0
            def worker(self,marker):
                self.calls+=1
                return 42
            def master(self,command):
                assert command=="@!42 show stat"
                return f"# pxname,svname,status,check_status,\nbe_nasp_{sid},application,{self.state},{self.check},\n"
        e=Stats(self.p,self.a)
        self.assertEqual(e.backend_ready("marker",sid),42)
        self.assertEqual(e.calls,2)
        for status,reason in [("DOWN","L6RSP"),("UP","L4OK"),("UP","INI")]:
            e.state=status;e.check=reason
            with self.assertRaisesRegex(ValueError,"proxy_upstream_tls_unready"):e.backend_ready("marker",sid)
