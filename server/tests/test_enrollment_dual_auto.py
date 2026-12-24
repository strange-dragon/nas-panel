"""Real Host SQLite, queue, renderer and durable outer orchestration.

Only concrete external native operations are modeled in these fault/sequence
tests. No synthetic proof is accepted by production dual issuer. Actual
Docker/IdP/browser acceptance is a separate fixture.
"""
from contextlib import ExitStack
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import enrollment_dual_auto as a, enrollment_host as h, enrollment_dual as dual
from app.enrollment_files import Host,file_bytes,put
import test_enrollment_dual_closed as fixture
from test_host_enrollment import req
from test_enrollment_runtime import base

class DualAutoTest(unittest.TestCase):
    def setUp(self):
        self.tmp=self.enterContext(tempfile.TemporaryDirectory());self.r=Path(self.tmp);self.p=fixture.policy()
        for c in self.p["candidates"]:c["allow_reenroll"]=True
        self.uid=os.getuid() or 9912
        dirs=[self.r/n for n in ("state","public","inbox")]
        for path,mode in zip(dirs,(0o700,0o755,0o700)):
            path.mkdir(mode=mode);path.chmod(mode)
        self.real=Host(*dirs,os.getuid(),os.getuid());self.real.enroll(self.p)
        self.host=SimpleNamespace(uid=0,panel_uid=self.uid,state=dirs[0],public=dirs[1],
                                  db=self.real.db,poll_locked=self.real.poll_locked)
        self.art=a.runtime.DualArtifacts(dirs[0]/"runtime",os.getuid())
        for name in dual.INPUTS:
            raw=fixture.music_ca() if name==dual.CA_FILES["webmusic"] else fixture.qbit_ca() if name==dual.CA_FILES["qbittorrent"] else name.encode()
            f=self.art.root/"edge/inputs"/name;f.write_bytes(raw);f.chmod(0o600)
        self.base=self.r/"idp-base.json";self.base.write_bytes(h.data(base(self.p)));self.base.chmod(0o600)
        with self.real.db() as con:
            m=self.art.build(h.render(con,self.p),self.p,base(self.p))
        self.art.select("edge",m["key"],"hold");self.art.select("idp",m["key"],"idp")
        self.journal("dual_seed_verified",m["key"])
        self.b=None;self.q=None;self.cursor=False;self.epoch=100;self.events=[];self.fail_private=False
        self.clock="11111111-1111-4111-8111-111111111111"
        self.stack=self.enterContext(ExitStack())
        def mock(mod,k,v):return self.stack.enter_context(patch.object(mod,k,v))
        mock(a.deny,"root_context",lambda con:None)
        mock(a.deny,"_clock",lambda:(self.clock,1,1))
        mock(a,"_release_pin",lambda:"a"*64)
        mock(a,"secure_parents",lambda path:None)
        mock(a,"file_bytes",lambda path,uid,mode,limit:file_bytes(path,os.getuid(),mode,limit))
        mock(a,"PUBLIC",self.real.public)
        mock(a.runtime,"DualArtifacts",lambda path:self.art)
        mock(a.runtime,"prove_closed",self.prove_seed)
        mock(a.runtime,"apply_closed",self.install)
        mock(a.release,"context",lambda c,p,art,uid:None)
        mock(a.release,"activate",self.activate)
        mock(a.release,"private_enable",self.private_enable)
        mock(a.release,"withdraw_for_transition",self.transition_withdraw)
        mock(a.release,"withdraw",self.withdraw)
        mock(a.release,"require_continuous",self.continuous)
        mock(a.release,"renew",self.renew)
        mock(a.single,"block",lambda c:self.b)
        mock(a.private,"scope",lambda c:self.q)
        mock(a.private,"has_cursor",lambda:self.cursor)
        mock(a.private,"lineage",self.private_lineage)
        mock(a.private,"invalidate",self.invalidate)
        mock(a.deny,"withdraw_for_policy",self.negative)
        self.assertEqual(a.enable(self.host,self.uid,self.base,enable_private=True)["state"],"dual_automatic_ready")
        self.events.clear()

    def journal(self,stage,key):
        put(self.art.root/"transition.json",h.data({"version":1,"profile":dual.PROFILE,"stage":stage,
            "target":key,"worker":9,"idp_pid":10,"active":stage=="dual_active_admission"}),0o600)

    def prove_seed(self,con,p,art,uid):
        self.events.append("seed_proof");return {"state":"dual_closed_proved","worker":9,"idp_pid":10}
    def negative(self,con,p):
        self.events.append("deny");self.b=None;return {"state":"withdrawn"}
    def invalidate(self,con,*args,**kw):
        if self.q is not None:self.q=self.q|{"phase":"disabled" if kw.get("disabled") else "uncertain"}
        self.cursor=False;return True
    def active_private(self,gen,plan_sha,key):
        self.q={"phase":"ready","desired_generation":gen,"plan_sha256":plan_sha,"runtime_key":key}
        self.cursor=True
    def continuous(self,con,p,art,uid,b):
        self.assertEqual(b,self.b);self.events.append("continuous")
        return {"generation":b["epoch"]}
    def private_lineage(self,con,p):
        self.events.append("private_continuous")
        if self.fail_private or not self.cursor:raise ValueError("private_expired")
        return self.q,{"lease":"modeled current only"}

    def transition_withdraw(self,con,p,art,uid,prior):
        self.events.append("global_withdraw")
        self.assertEqual(prior["public"][0] if prior["public"] is not None else None,self.b)
        self.assertIsNotNone(prior["private"])
        return self.withdraw(con,p,art,uid,stop_private=True)

    def withdraw(self,con,p,art,uid,*,stop_private=False):
        self.events.append("withdraw");self.negative(con,p)
        if stop_private:self.invalidate(con,disabled=True)
        key,var=art.current("edge");self.journal("dual_closed_installed",key)
        return {"state":"dual_withdrawn","physical_gate":"closed","private_revoked":stop_private}

    def install(self,con,p,art,gen,plan_sha,key,uid):
        self.events.append("install")
        self.assertIsNone(self.b);self.assertFalse(self.cursor)
        self.assertEqual(h.digest(h.render(con,p)),plan_sha)
        art.select("edge",key,"target");art.select("idp",key,"idp")
        self.journal("dual_closed_installed",key)
        return {"state":"dual_closed_installed","generation":gen,"active":False}

    def activate(self,con,p,art,gen,plan_sha,key,uid,*,enable_private=False):
        self.events.append("activate")
        self.assertEqual(h.decode((art.root/"transition.json").read_bytes())["stage"],"dual_closed_installed")
        self.assertEqual(h.digest(h.render(con,p)),plan_sha);self.assertTrue(enable_private)
        self.epoch+=10
        self.b={"desired_generation":gen,"plan_sha256":plan_sha,"runtime_key":key,"epoch":self.epoch}
        self.active_private(gen,plan_sha,key)
        self.journal("dual_active_admission",key)
        return {"state":"dual_active_admission","epoch":self.epoch,"active_services":len(h.render(con,p)["bindings"]),"private_active":True}

    def private_enable(self,con,p,art,gen,plan_sha,key,uid):
        self.events.append("private_enable")
        self.assertIsNone(self.b);self.active_private(gen,plan_sha,key)
        return {"state":"dual_private_active"}

    def renew(self,con,p,art,uid):
        self.events.append("renew")
        return {"state":"dual_active_admission" if self.b else "dual_private_active"}

    def post(self,r):
        path=self.real.inbox/(r["request_id"]+".json");path.write_bytes(h.data(r));path.chmod(0o600)
        return path

    def step(self,r):
        self.post(r);return a.reconcile(self.host,self.uid)

    def view(self):
        return h.decode((self.real.public/a.STATUS).read_bytes())

    def job(self):
        with self.host.db() as c:return a._job(c,self.p)

    def run_renew(self):
        with self.host.db() as c:return a.renew_if_allowed(c,self.p,self.art,self.uid)

    def test_one_proposal_per_attempt_dual_epoch_and_both_retire_private(self):
        self.post(req(1,gs=["admin","family"]));self.post(req(2,cand="b",gs=["admin"]))
        self.assertEqual(a.reconcile(self.host,self.uid)["state"],"applied")
        self.assertEqual([r["state"] for r in self.view()["items"]],["applied","ready"])
        self.assertEqual(self.job()["generation"],1)
        self.assertEqual(len(list(self.real.inbox.glob("*.json"))),1)
        self.assertEqual(a.reconcile(self.host,self.uid)["state"],"applied")
        rows=self.view()["items"]
        self.assertEqual([r["state"] for r in rows],["applied","applied"])
        first=rows[0]["epoch"];self.assertEqual(rows[1]["epoch"],first)
        self.assertEqual(self.run_renew()["state"],"dual_active_admission")
        self.assertEqual(self.step(req(3,verb="update",rev=1,gs=["admin"]))["state"],"applied")
        rows=self.view()["items"];self.assertEqual(rows[1]["revision"],1)
        self.assertGreater(rows[0]["epoch"],first);self.assertEqual(rows[0]["epoch"],rows[1]["epoch"])
        self.assertEqual(self.step(req(4,verb="retire",rev=2,gs=[]))["state"],"applied")
        self.assertEqual([r["state"] for r in self.view()["items"]],["retired_closed","applied"])
        self.assertTrue(self.job()["private_active"])
        self.assertEqual(self.step(req(5,cand="b",verb="retire",rev=1,gs=[]))["state"],"retired_closed")
        self.assertEqual([r["state"] for r in self.view()["items"]],["retired_closed","retired_closed"])
        self.assertIsNone(self.b);self.assertTrue(self.cursor)
        self.assertEqual(self.run_renew()["state"],"dual_private_active")
        self.assertEqual(a.reconcile(self.host,self.uid)["state"],"retired_closed")
        self.assertIn("global_withdraw",self.events);self.assertIn("private_enable",self.events)

    def test_reenroll_each_after_confirmed_retirement_not_old_create_or_replay(self):
        self.step(req(1,gs=["admin","family"]));self.step(req(2,cand="b"))
        first=self.job()["epoch"];self.step(req(3,verb="retire",rev=1,gs=[]))
        # WebMusic is retired; qBit and the separately approved private reader are live.
        before=self.job()
        for k,rev,verb,groups in ((4,2,"create",["admin"]),(5,1,"reenroll",["admin"]),(6,2,"reenroll",["outside"])):
            self.events.clear();self.step(req(k,verb=verb,rev=rev,gs=groups))
            self.assertEqual(self.job(),before);self.assertNotIn("install",self.events)
        self.step(req(7,verb="reenroll",rev=2,gs=["admin"]))
        self.assertGreater(self.job()["epoch"],first)
        self.assertEqual([r["groups"] for r in self.job()["desired"]],[["admin"],["admin"]])
        self.step(req(8,cand="b",verb="retire",rev=1,gs=[]))
        self.step(req(9,verb="retire",rev=3,gs=[]))
        self.assertIsNone(self.b);self.assertTrue(self.cursor)
        closed=self.job()
        self.step(req(10,cand="b",verb="reenroll",rev=2,gs=["admin","family"]))
        self.assertEqual(self.job(),closed)
        q=req(11,cand="b",verb="reenroll",rev=2,gs=["admin"])
        self.step(q);self.assertEqual([r["state"] for r in self.view()["items"]],["retired_closed","applied"])
        reopened=self.job();self.assertGreater(reopened["epoch"],first)
        self.assertTrue(self.cursor);self.assertTrue(reopened["private_active"])
        self.events.clear();self.step(q);self.assertEqual(self.job(),reopened)
        self.assertNotIn("install",self.events);self.assertNotIn("activate",self.events)

    def test_real_queue_commit_before_intent_failure_blocks_no_repeat(self):
        self.post(req(1,gs=["admin","family"]))
        with patch.object(a,"_record",side_effect=RuntimeError("interrupted before durable intent")):
            with self.assertRaises(RuntimeError):a.reconcile(self.host,self.uid)
        self.assertNotIn("install",self.events)
        self.assertEqual([r["state"] for r in self.view()["items"]],["blocked","blocked"])
        self.assertEqual(a.reconcile(self.host,self.uid)["state"],"disabled")
        with self.host.db() as c:self.assertTrue(a.configured(c))
        with self.assertRaises(ValueError):self.run_renew()
        self.assertNotIn("renew",self.events)

    def test_inner_positive_returned_outer_terminal_failure_denies_both(self):
        real=a._record
        def fail(*args,**kw):
            if args[3]=="applied":raise RuntimeError("interrupted terminal")
            return real(*args,**kw)
        self.post(req(1,gs=["admin","family"]))
        with patch.object(a,"_record",side_effect=fail):
            with self.assertRaises(RuntimeError):a.reconcile(self.host,self.uid)
        self.assertEqual(self.events.count("activate"),1)
        self.assertIsNone(self.b);self.assertFalse(self.cursor);self.assertEqual(self.job()["phase"],"blocked")
        self.assertEqual(a.reconcile(self.host,self.uid)["state"],"blocked")
        with self.assertRaises(ValueError):self.run_renew()
        self.assertEqual(self.events.count("activate"),1)
        self.assertNotIn("renew",self.events)

    def assert_stopped_role_fences_both(self,name):
        # Real desired catalog/SQLite, exact typed role parser and actual outer
        # denial path; use synthetic Docker bytes/volatile stores, never a
        # positive proof object or a request to any real service or socket.
        self.step(req(1,gs=["admin","family"]));self.step(req(2,cand="b",gs=["admin"]))
        previous=self.job()
        self.assertEqual([r["state"] for r in self.view()["items"]],["applied","applied"])
        self.assertTrue(self.cursor);self.assertIsNotNone(self.b)
        f=fixture.Inspect(self.p)
        proof=object.__new__(a.release.DualAdmissionProof);proof.p=self.p;proof.roles=f.roles
        def inspect_rows(args):
            order=sorted(f.roles)
            self.assertEqual(args,["inspect","--type","container","--format",
                a.release._ROLE_FMT+"|"+fixture.pf.RELAY_SHAPE_FMT,*[f.roles[k]["cid"] for k in order]])
            lines=[]
            for i,k in enumerate(order):
                cid=f.roles[k]["cid"]
                identity=f(["inspect","--type","container","--format",fixture.pf.FMT,cid]).split("|")
                if k==name:identity[4]="false"
                shape=f(["inspect","--type","container","--format",fixture.pf.RELAY_SHAPE_FMT,cid])
                lines.append("|".join([*identity,str(i+40),shape]))
            return "\n".join(lines)
        proof.dk=inspect_rows
        def renew(*args):
            proof.role_snapshot()
            self.fail("must not proceed past a stopped reviewed role")
        self.events.clear()
        with patch.object(a.release,"renew",side_effect=renew),patch.object(a.release,"process",side_effect=lambda pid:[pid,pid+100]):
            with self.assertRaisesRegex(ValueError,"dual_role_changed"):self.run_renew()
        self.assertIsNone(self.b);self.assertFalse(self.cursor)
        self.assertEqual(self.job()["phase"],"blocked")
        self.assertEqual(self.job()["desired"],previous["desired"])
        self.assertEqual([(r["state"],r["epoch"]) for r in self.view()["items"]],[("blocked",None)]*2)
        self.assertEqual(a.reconcile(self.host,self.uid)["state"],"blocked")
        self.assertNotIn("install",self.events);self.assertNotIn("activate",self.events)

    def test_qbit_down_fences_both_on_shared_profile(self):
        self.assert_stopped_role_fences_both("qbittorrent")

    def test_music_down_fences_both_on_shared_profile(self):
        self.assert_stopped_role_fences_both("webmusic")

    def test_shared_proxy_down_fences_both_on_shared_profile(self):
        self.assert_stopped_role_fences_both("haproxy")

    def test_expired_independent_private_stops_before_consuming_new_proposal(self):
        self.step(req(1,gs=["admin","family"]))
        self.fail_private=True;path=self.post(req(2,cand="b",gs=["admin"]))
        self.events.clear()
        with self.assertRaisesRegex(ValueError,"private_expired"):a.reconcile(self.host,self.uid)
        self.assertTrue(path.exists())
        self.assertEqual(self.job()["phase"],"blocked");self.assertIsNone(self.b)
        self.assertNotIn("install",self.events);self.assertNotIn("activate",self.events)

    def test_uncertain_prior_attempt_never_replays_or_renews(self):
        self.step(req(1,gs=["admin","family"]))
        # Model power loss after outer intent / partial actual work. The
        # current state must not be promoted from an uncommitted receipt.
        with self.host.db() as c:
            j=a._job(c,self.p)
            a._write(c,a.JOB,j|{"phase":"activating","epoch":None,"private_active":False})
        path=self.post(req(2,cand="b",gs=["admin"]));self.events.clear()
        with self.assertRaises(ValueError):self.run_renew()
        self.assertEqual(self.job()["phase"],"blocked")
        self.assertEqual(a.reconcile(self.host,self.uid)["state"],"blocked")
        self.assertTrue(path.exists())
        self.assertIsNone(self.b);self.assertFalse(self.cursor)
        self.assertNotIn("renew",self.events);self.assertNotIn("activate",self.events);self.assertNotIn("install",self.events)

    def test_explicit_stop_persists_disabled_and_no_manual_fallback(self):
        self.step(req(1,gs=["admin","family"]))
        with self.host.db() as c:
            self.assertEqual(a.stop(c,self.p,self.art,self.uid)["physical_gate"],"closed")
            self.assertTrue(a.configured(c));self.assertFalse(a._row(c,a.SCOPE)["enabled"])
        self.assertEqual([r["state"] for r in self.view()["items"]],["disabled","disabled"])
        self.assertEqual(self.q["phase"],"disabled")
        self.events.clear()
        for _ in range(2):
            with self.assertRaisesRegex(ValueError,"dual_auto_disabled"):self.run_renew()
            self.assertEqual(self.q["phase"],"disabled")
            self.assertFalse(self.cursor);self.assertIsNone(self.b)
        self.assertEqual(self.events,["deny","deny"])
        self.assertEqual([r["state"] for r in self.view()["items"]],["disabled","disabled"])

    def test_disabled_outer_does_not_upgrade_uncertain_private_scope(self):
        self.step(req(1,gs=["admin","family"]))
        with self.host.db() as c:
            a._write(c,a.SCOPE,a._row(c,a.SCOPE)|{"enabled":False})
        self.q=self.q|{"phase":"uncertain"}
        self.events.clear()
        with self.assertRaisesRegex(ValueError,"dual_auto_disabled"):self.run_renew()
        self.assertEqual(self.q["phase"],"uncertain")
        self.assertFalse(self.cursor);self.assertIsNone(self.b)
        self.assertEqual(self.events,["deny"])

    def test_disabled_outer_scope_read_error_still_denies_both(self):
        self.step(req(1,gs=["admin","family"]))
        with self.host.db() as c:
            a._write(c,a.SCOPE,a._row(c,a.SCOPE)|{"enabled":False})
        self.events.clear()
        with patch.object(a.private,"scope",side_effect=ValueError("scope unreadable")):
            with self.assertRaisesRegex(ValueError,"scope unreadable"):self.run_renew()
        self.assertEqual(self.q["phase"],"uncertain")
        self.assertFalse(self.cursor);self.assertIsNone(self.b)
        self.assertEqual(self.events,["deny"])

if __name__=="__main__":unittest.main()
