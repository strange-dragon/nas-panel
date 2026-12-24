"""Local orchestration with real SQLite, artifact renderer, and queue.

Injected native operations are sequence/fault models, not Docker/TLS proof.
The production module imports concrete native functions; no caller proof seam.
"""
import copy
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

from app import enrollment_auto as a, enrollment_host as h
from app.enrollment_files import Host, file_bytes, put
from app.enrollment_transition import Artifacts, INPUTS
from test_host_enrollment import req, policy
from test_enrollment_runtime import p1, base, Harness


class AutoTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.r=Path(self.tmp.name);self.p=p1();self.uid=os.getuid() or 9912
        self.p["candidates"][0]["allow_reenroll"]=True
        for d,mode in (("state",0o700),("public",0o755),("inbox",0o700)):
            f=self.r/d;f.mkdir();f.chmod(mode)
        self.real=Host(self.r/"state",self.r/"public",self.r/"inbox",os.getuid(),os.getuid())
        self.real.enroll(self.p)
        self.art=Artifacts(self.real.state/"runtime",uid=os.getuid())
        for n in INPUTS:
            f=self.art.root/"edge/inputs"/n;f.write_bytes(n.encode());f.chmod(0o600)
        self.base=self.r/"base.json";self.base.write_bytes(h.data(base(self.p)));self.base.chmod(0o600)
        with self.real.db() as con:
            m=self.art.build(h.render(con,self.p),self.p,base(self.p))
            self.art.select("edge",m["key"],"hold");self.art.select("idp",m["key"],"idp")
        # Only tests adapt the host ownership to a nonroot isolated workspace.
        self.host=SimpleNamespace(uid=0,panel_uid=self.uid,state=self.real.state,public=self.real.public,
                                db=self.real.db,poll_locked=self.real.poll_locked)
        self.engine=Harness(self.art);self.b=None;self.events=[];self.epoch=10
        self.clock="a"*36;self.pin="b"*64
        self.mocks=ExitStack();self.addCleanup(self.mocks.close)
        def mock(mod,k,v,**kw):return self.mocks.enter_context(patch.object(mod,k,v,**kw))
        mock(a.deny,"root_context",lambda con:None)
        mock(a.deny,"_clock",lambda:(self.clock,1,1))
        mock(a,"_release_pin",lambda:self.pin)
        mock(a,"secure_parents",lambda p:None)
        mock(a,"file_bytes",lambda p,u,m,n:file_bytes(p,os.getuid(),m,n))
        mock(a,"Artifacts",lambda path:self.art)
        mock(a,"DockerEdge",lambda *args:self.engine)
        mock(a,"PUBLIC",self.real.public)
        mock(a.deny,"withdraw_for_policy",self.negative)
        mock(a.release,"block",lambda c:self.b)
        mock(a.release,"require_continuous",lambda c,p,b:self.events.append("continuity"),create=True)
        mock(a.release,"activate",self.activate)
        mock(a.release,"withdraw",self.withdraw)
        mock(a.release,"renew",self.renew)
        self.assertEqual(a.enable(self.host,self.uid,self.base)["state"],"automatic_ready")
        self.events.clear();self.engine.calls.clear()

    def negative(self,con,p):
        self.events.append("deny")
        self.b=None
        return {"state":"withdrawn"}

    def activate(self,con,p,art,gen,plan_sha,key,uid):
        self.events.append("activate")
        j=h.decode((art.root/"transition.json").read_bytes())
        assert j["stage"]=="closed_installed" and j["target"]==key
        assert h.digest(h.render(con,p))==plan_sha
        self.epoch+=10
        self.b={"desired_generation":gen,"plan_sha256":plan_sha,"runtime_key":key,"epoch":self.epoch}
        put(art.root/"transition.json",h.data({**j,"stage":"active_admission","active":True}),0o600)
        return {"state":"active_admission","epoch":self.epoch}

    def withdraw(self,con,p,art,uid):
        self.events.append("withdraw")
        self.negative(con,p)
        j=h.decode((art.root/"transition.json").read_bytes())
        put(art.root/"transition.json",h.data({**j,"stage":"closed_installed","active":False}),0o600)
        return {"state":"withdrawn","physical_gate":"closed"}

    def renew(self,con,p,art,uid):
        self.events.append("renew")
        return {"state":"active_admission"}

    def post(self,q):
        f=self.real.inbox/(q["request_id"]+".json");f.write_bytes(h.data(q));f.chmod(0o600)

    def step(self,q):
        self.post(q);return a.reconcile(self.host,self.uid)["state"]

    def status(self):
        return h.decode((self.real.public/a.STATUS).read_bytes())

    def test_create_update_retire_explicit_order_and_new_epoch(self):
        self.assertEqual(self.step(req(1,gs=["admin","family"])),"applied")
        self.assertEqual(self.status()["epoch"],20)
        self.assertEqual(self.events,["deny","deny","activate"])
        self.assertLess(self.engine.calls.index("reload-hold"),self.engine.calls.index("restart-idp"))
        self.assertLess(self.engine.calls.index("restart-idp"),self.engine.calls.index("reload-target"))
        self.events.clear()
        self.assertEqual(a.reconcile(self.host,self.uid)["state"],"idle")
        self.assertEqual(self.events,["continuity"])
        self.events.clear()
        self.assertEqual(self.step(req(2,verb="update",rev=1,gs=["admin"])),"applied")
        self.assertEqual(self.events,["continuity","withdraw","deny","deny","activate"])
        self.assertEqual(self.status()["epoch"],30)
        with self.real.db() as c:
            self.assertEqual(a.renew_if_allowed(c,self.p,self.art,self.uid)["state"],"active_admission")
        self.events.clear()
        self.assertEqual(self.step(req(3,verb="retire",rev=2,gs=[])),"retired_closed")
        self.assertNotIn("activate",self.events);self.assertIsNone(self.b)
        self.assertEqual(self.status()["state"],"retired_closed")
        with self.real.db() as c:self.assertEqual(h.render(c,self.p)["bindings"],{})
        self.events.clear()
        self.assertEqual(self.step(req(4,rev=3)),"retired_closed")
        self.assertEqual(self.events,[])

    def test_reenroll_after_committed_closed_uses_new_generation(self):
        self.step(req(1,gs=["admin","family"]));first=self.status()["epoch"]
        self.step(req(2,verb="retire",rev=1,gs=[]))
        with self.host.db() as con:
            self.assertEqual(a.renew_if_allowed(con,self.p,self.art,self.uid),{"state":"retired_closed","active":False})
        self.assertEqual(self.step(req(3,verb="reenroll",rev=2,gs=["admin"])),"applied")
        self.assertGreater(self.status()["epoch"],first)
        self.assertEqual(self.status()["revision"],3)
        with self.host.db() as con:
            c=h.catalog(con,self.p)["candidates"][0];self.assertEqual(c["groups"],["admin"])
            self.assertNotIn("retirement_receipt",c)
        self.events.clear()
        self.assertEqual(self.step(req(3,verb="reenroll",rev=2,gs=["admin"])),"idle")
        self.assertEqual(self.events,["continuity"])

    def test_interrupted_retirement_blocks_reenroll(self):
        self.step(req(1));self.step(req(2,verb="retire",rev=1,gs=[]))
        self.post(req(3,verb="reenroll",rev=2))
        path=self.art.root/"transition.json"
        j=h.decode(path.read_bytes());put(path,h.data(j|{"stage":"uncertain"}),0o600)
        self.events.clear()
        with self.assertRaisesRegex(ValueError,"retirement_not_installed"):a.reconcile(self.host,self.uid)
        self.assertEqual(self.status()["state"],"blocked")
        self.assertNotIn("activate",self.events)
        self.assertEqual(len(list(self.real.inbox.glob("*.json"))),1)

    def test_default_scope_and_dual_consumer_rejected(self):
        with self.assertRaisesRegex(ValueError,"automatic_requires_reconciliation"):self.real.poll()
        with self.assertRaisesRegex(ValueError,"automatic_already_configured"):a.enable(self.host,self.uid,self.base)
        self.assertEqual(self.step(req(1,gs=["family"])),"idle")
        self.assertEqual(self.events,[])

    def test_interrupted_native_install_never_retried(self):
        self.engine.fail="restart-idp"
        self.post(req(1))
        with self.assertRaises(Exception):a.reconcile(self.host,self.uid)
        self.assertEqual(self.status()["state"],"blocked")
        self.assertNotIn("activate",self.events)
        before=len(self.engine.calls)
        self.post(req(2,verb="update",rev=1,gs=["admin","family"]))
        self.assertEqual(a.reconcile(self.host,self.uid)["state"],"blocked")
        self.assertEqual(len(self.engine.calls),before)
        with self.real.db() as c:
            with self.assertRaises(ValueError):a.renew_if_allowed(c,self.p,self.art,self.uid)
        self.assertNotIn("renew",self.events)

    def test_positive_head_without_outer_commit_cannot_renew(self):
        self.assertEqual(self.step(req(1)),"applied")
        with self.real.db() as c:
            j=a._job(c,self.p["candidates"][0])
            a._write(c,a.JOB,{**j,"phase":"activating","epoch":None})
            before=list(self.events)
            with self.assertRaisesRegex(ValueError,"automatic_admission_not_committed"):
                a.renew_if_allowed(c,self.p,self.art,self.uid)
        self.assertEqual(self.events[len(before):],["deny"])
        self.assertIsNone(self.b)
        self.assertEqual(self.status()["state"],"blocked")

    def test_crash_between_poll_commit_and_attempt_blocks(self):
        self.post(req(1))
        with self.real.db() as con:self.real.poll_locked(con,self.p,limit=1)
        with self.assertRaisesRegex(ValueError,"automatic_desired_unreconciled"):a.reconcile(self.host,self.uid)
        self.assertNotIn("activate",self.events)
        self.assertEqual(self.status()["state"],"blocked")

    def test_failed_public_commit_revokes_before_any_renew(self):
        original=a._status
        def fail(public,c,revision,phase,epoch=None):
            if phase=="applied":raise OSError("simulated projection failure")
            return original(public,c,revision,phase,epoch)
        with patch.object(a,"_status",fail):
            with self.assertRaises(OSError):self.step(req(1))
        self.assertEqual(self.events[-2:],["activate","deny"])
        self.assertIsNone(self.b)
        self.assertEqual(self.status()["state"],"blocked")

    def test_scope_release_or_boot_drift(self):
        self.assertEqual(self.step(req(1)),"applied")
        self.pin="f"*64
        with self.real.db() as c:
            with self.assertRaisesRegex(ValueError,"automatic_scope_changed"):a.renew_if_allowed(c,self.p,self.art,self.uid)
        self.assertIsNone(self.b);self.assertEqual(self.status()["state"],"blocked")

    def test_explicit_stop_does_not_rearm(self):
        self.assertEqual(self.step(req(1)),"applied")
        with self.real.db() as c:a.withdraw(c,self.p,self.art,self.uid)
        self.assertEqual(self.status()["state"],"disabled")
        self.events.clear()
        self.post(req(2,verb="update",rev=1,gs=["admin","family"]))
        self.assertEqual(a.reconcile(self.host,self.uid)["state"],"disabled")
        self.assertEqual(self.events,[])

    def test_empty_or_replaced_scope_never_manual_fallback(self):
        self.step(req(1))
        with self.real.db() as c:
            with c:c.execute("DELETE FROM "+a.SCOPE)
            with self.assertRaises(ValueError):a.renew_if_allowed(c,self.p,self.art,self.uid)
        self.assertNotIn("renew",self.events)
        self.assertIsNone(self.b)

if __name__=="__main__":unittest.main()
