"""Read-only old closure preflight tests; no live root socket/IdP/target."""
from contextlib import ExitStack
import hashlib
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import enrollment_host as h
import enrollment_dual_split_legacy_review as review
import test_enrollment_dual_closed as fixture


class LegacyEmpty(unittest.TestCase):
    def setUp(self):
        self.con=sqlite3.connect(":memory:");self.addCleanup(self.con.close)
        self.p=fixture.policy()
        self.data={"schema":2,"deployment":self.p["deployment"],"generation":45,
                   "issued_at":100,"expires_at":145,"services":{}}
        self.raw=h.data(self.data);self.boot="fixture-boot"
        self.con.execute("""CREATE TABLE active_lease_ledger(singleton INTEGER PRIMARY KEY,
            deployment TEXT,generation INTEGER,desired_generation INTEGER,boot_id TEXT,wall_ns INTEGER,
            elapsed_ns INTEGER,digest TEXT,state TEXT)""")
        self.con.execute("INSERT INTO active_lease_ledger VALUES(1,?,?,?,?,?,?,?,?)",
            (self.p["deployment"],45,7,self.boot,100_000_000_000,10_000_000_000,hashlib.sha256(self.raw).hexdigest(),"withdrawn"))
        self.stack=self.enterContext(ExitStack())
        self.stack.enter_context(patch.object(review.release,"_read",side_effect=lambda *_:self.raw))
        self.stack.enter_context(patch.object(review.os.path,"lexists",return_value=False))
        self.stack.enter_context(patch.object(review.deny,"_clock",return_value=(self.boot,110_000_000_000,20_000_000_000)))

    def old(self):
        return review._old_empty(self.con,self.p,7)

    def update_head(self,**changes):
        self.raw=h.data(self.data|changes)
        self.con.execute("UPDATE active_lease_ledger SET digest=?",(hashlib.sha256(self.raw).hexdigest(),))

    def test_actual_withdrawn_record_and_empty_head_match(self):
        self.assertEqual(self.old()[0][1],45)
        self.update_head(services={"unknown":{}})
        with self.assertRaises(ValueError):self.old()

    def test_durable_and_volatile_lineage_mismatch_never_accepted(self):
        for k,value in (("generation",44),("schema",True),("issued_at",99),("expires_at",300)):
            self.update_head(**{k:value})
            with self.subTest(k=k),self.assertRaises(ValueError):self.old()
        self.update_head()
        self.con.execute("UPDATE active_lease_ledger SET state='uncertain'")
        with self.assertRaises(ValueError):self.old()

    def test_cursors_and_armed_old_automation_refuse_readiness(self):
        for obj,k in ((review.release,"block"),(review.private,"has_cursor"),(review.os.path,"lexists")):
            with self.subTest(k=k),patch.object(obj,k,return_value=True),self.assertRaises(ValueError):self.old()
        with patch.object(review.automatic,"configured",return_value=True),patch.object(review.automatic,"_row",return_value={"enabled":True}):
            with self.assertRaises(ValueError):self.old()
        with patch.object(review.private,"scope",return_value={"phase":"ready"}):
            with self.assertRaises(ValueError):self.old()


class ReadOnlySequence(unittest.TestCase):
    def scenario(self,*,bad_worker=False,drift=False,gate_fail=False):
        p=fixture.policy();seen=[];a=object.__new__(review.runtime.DualArtifacts);a.root=review.deny._STATE/"runtime";a.uid=0
        plan=fixture.plan(p);manifest={"fixture":True};journal={"worker":3,"idp_pid":105}
        prior=(1,plan,manifest,journal,"withdrawn-fixture")
        stamps={"haproxy":[104,101],"authelia":[105,102],"panel":[106,103],"qbittorrent":[107,104]}
        static=(("webmusic",),("static-only",),{k:v[0] for k,v in stamps.items()})
        kernel=(stamps,{"fixture":123},{"qbittorrent":"shape-only"})
        class ClosedVerifier:
            def __init__(self,*args):
                seen.append("construct-closed")
                self.native=SimpleNamespace(prove_idp_policy=lambda plan:seen.append("idp-policy"))
            def _panel_shape(self):seen.append("panel-shape")
            def _files(self):seen.append("files");return "fixture-files"
            def worker(self,state):
                if state!="closed":raise AssertionError("review attempted non-closed worker")
                seen.append("closed-worker")
                return (4 if bad_worker else 3,"fixture-incarnation")
            def _table_empty(self,worker):seen.append("private-empty")
            def closed(self):
                seen.append("closed-routes")
                if gate_fail:raise ValueError("unproved fixture closure")
            def remaining(self):seen.append("deadline")
        with ExitStack() as stack:
            stack.enter_context(patch.object(review.os,"getresuid",return_value=(0,0,0)))
            stack.enter_context(patch.object(review,"_legacy_generation",side_effect=[prior,prior if not drift else ("drift",)]))
            stack.enter_context(patch.object(review.observe,"_one",return_value=static))
            stack.enter_context(patch.object(review.observe,"_kernel_shapes",return_value=kernel))
            stack.enter_context(patch.object(review.runtime,"DualRuntimeProof",ClosedVerifier))
            out=review.observe_closed_legacy(None,p,a,9912)
        return out,seen

    def test_exact_closed_legacy_read_only_sequence_no_positive_evidence(self):
        out,seen=self.scenario()
        self.assertEqual(out,{"profile":review.PROFILE,"state":"legacy_closed_review_only","installed":False,"active":False,
                              "observed_app_shapes":["qbittorrent"],"stopped_routes":["webmusic"]})
        self.assertEqual(seen,["construct-closed","panel-shape","files","closed-worker","private-empty","idp-policy",
                               "closed-routes","deadline","files","closed-worker","private-empty"])

    def test_unknown_worker_gate_or_interruption_never_yields_readiness(self):
        for option in ("bad_worker","gate_fail","drift"):
            with self.subTest(option=option),self.assertRaises(ValueError):self.scenario(**{option:True})


if __name__=="__main__":unittest.main()
