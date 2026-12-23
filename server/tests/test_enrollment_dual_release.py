"""Dual positive authorization contract tests; no fake live proof issuance."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import enrollment_dual_release as d, enrollment_dual_runtime as runtime
from app import enrollment_active as deny, enrollment_release as single, enrollment_host as h
from app import enrollment_preflight as pf, enrollment_dual as dual, enrollment_private as private
from app.enrollment_files import Host
import test_enrollment_dual_closed as fixture

class ReleaseContract(unittest.TestCase):
    def test_exact_all_staged_groups_versions_and_inactive_omission(self):
        p=fixture.policy()
        plan=fixture.plan(p)
        records=d._records(p,plan,100)
        music,qbit=(c["service_id"] for c in p["candidates"])
        self.assertEqual(set(records),{music,qbit})
        self.assertEqual(records[music]["edge_groups"],["admin","family"])
        self.assertEqual(records[qbit]["edge_groups"],["admin"])
        self.assertEqual(records[music]["qbit_version"],None)
        self.assertEqual(records[qbit]["qbit_version"],"5.2.4")
        self.assertEqual({v["grant_epoch"] for v in records.values()},{100})
        qonly=fixture.plan(p,music=False)
        self.assertEqual(set(d._records(p,qonly,101)),{qbit})
        self.assertFalse(d._private_required(p,qonly))
        self.assertTrue(d._private_required(p,plan))
        bad=copy.deepcopy(plan);bad["bindings"][qbit]["edge_groups"]=["admin","family"]
        with self.assertRaises(ValueError):d._records(p,bad,100)
        bad=copy.deepcopy(plan);bad["bindings"][qbit]["qbit_version"]="5.3.0"
        with self.assertRaises(ValueError):d._records(p,bad,100)

    def test_closed_observer_and_caller_object_cannot_publish_positive(self):
        with self.assertRaisesRegex(ValueError,"dual_concrete_proof_required"):
            d._publish(None,None,None,None,object(),1,"a"*64,2,private_active=False)
        fake=object.__new__(runtime.DualRuntimeProof)
        with self.assertRaisesRegex(ValueError,"dual_concrete_proof_required"):
            d._publish(None,None,None,None,fake,1,"a"*64,2,private_active=False)
        fake=object.__new__(d.DualAdmissionProof)
        with self.assertRaisesRegex(ValueError,"root_runtime_required"):
            single._publish(None,None,None,None,fake,1,"a"*64,2)

    def test_active_prior_full_map_and_qbit_only_no_music_key_assumption(self):
        # Actual SQLite highwater reservation, artificial volatile records only
        # for denial regression. NO real positive producer is invoked.
        for music in (True,False):
            with self.subTest(music=music),tempfile.TemporaryDirectory() as tmp:
                p=fixture.policy();t=Path(tmp)
                dirs=[t/n for n in ("state","public","inbox","active","private")]
                for x in dirs:x.mkdir(mode=0o700)
                dirs[1].chmod(0o755)
                host=Host(*dirs[:3],os.getuid(),os.getuid());host.enroll(p)
                from test_host_enrollment import req
                with host.db() as c:
                    if music:h.process(c,p,req(1,gs=["admin","family"]))
                    h.process(c,p,req(2,cand="b",gs=["admin"]))
                    plan=h.render(c,p);m={"key":"a"*64}
                    deny._withdraw_locked(c,p,dirs[3])
                    b=single._reserve(c,p,plan,m,"b"*64,deny._clock())
                    boot,wall,elapsed=deny._clock();now=wall//10**9
                    head,marker=dirs[3]/"active.json",dirs[4]/"current.json"
                    raw=d._public_body(p,plan,b,b["start"],now)
                    state={"phase":"ready","block_sha256":h.digest(b),"generation":b["start"],"head_sha256":d.sha(raw),
                           "boot":boot,"wall_ns":wall,"elapsed_ns":elapsed,"expires_at":now+d.TTL}
                    def read(path,mode):return path.read_bytes()
                    with patch.multiple(single,HEAD=head,CURRENT=marker),patch.object(single,"_read",side_effect=read):
                        head.write_bytes(raw);marker.write_bytes(h.data(state))
                        self.assertEqual(d._previous(b,p,plan),(state,raw)) # pure metadata validation
                        qbit=p["candidates"][1]["service_id"]
                        for change in ({"grant_epoch":b["epoch"]+1},{"edge_groups":["admin","family"]},{"qbit_version":"5.3.0"}):
                            obj=h.decode(raw);obj["services"][qbit].update(change);bad=h.data(obj)
                            head.write_bytes(bad);marker.write_bytes(h.data(state|{"head_sha256":d.sha(bad)}))
                            with self.assertRaisesRegex(ValueError,"dual_active_head_changed"):d._previous(b,p,plan)
                        obj=h.decode(raw);obj["services"].pop(qbit);bad=h.data(obj)
                        head.write_bytes(bad);marker.write_bytes(h.data(state|{"head_sha256":d.sha(bad)}))
                        with self.assertRaisesRegex(ValueError,"dual_active_head_changed"):d._previous(b,p,plan)
                        head.write_bytes(raw);marker.write_bytes(h.data(state|{"phase":"pending"}))
                        with self.assertRaises(ValueError):d._previous(b,p,plan)
                        marker.write_bytes(h.data(state))
                        with patch.object(deny,"_clock",return_value=(boot,(now+d.TTL)*10**9,elapsed+d.TTL*10**9)):
                            with self.assertRaisesRegex(ValueError,"lease_gap_or_clock"):d._previous(b,p,plan)

    def test_shared_private_scope_requires_exact_dual_type_and_own_marker(self):
        p=fixture.policy();qonly=fixture.plan(p,music=False);both=fixture.plan(p)
        with patch.object(private,"scope",return_value=None):
            self.assertFalse(d._private_expected(None,p,qonly))
            self.assertTrue(d._private_expected(None,p,both))
        with patch.object(private,"scope",return_value={"phase":"ready"}):self.assertTrue(d._private_expected(None,p,qonly))
        with patch.object(private,"scope",return_value={"phase":"disabled"}):self.assertFalse(d._private_expected(None,p,qonly))
        with self.assertRaisesRegex(ValueError,"dual_concrete_proof_required"):
            d._private_scope(None,p,object())
        with self.assertRaisesRegex(ValueError,"root_runtime_required"):
            private.open_with_proof(None,None,None,None,object.__new__(d.DualAdmissionProof),1,b"")

    def test_combined_role_network_reads_are_not_cached_between_proofs(self):
        # Fake typed inspect bytes only verify the fresh local adapter parses
        # both per-role formats without creating a reusable positive receipt.
        p=fixture.policy();f=fixture.Inspect(p);x=object.__new__(d.DualAdmissionProof)
        x.p=p;x.roles=f.roles;x.pids={}
        actual=[];order=sorted(x.roles);ids=[x.roles[n]["cid"] for n in order]
        netids=sorted(set().union(*(set(n) for n in f.expected.values())))
        def dk(args):
            actual.append(args)
            if args[:4]==["inspect","--type","container","--format"] and args[4]==d._ROLE_FMT+"|"+pf.RELAY_SHAPE_FMT:
                self.assertEqual(args[5:],ids)
                return "\n".join(f(["inspect","--type","container","--format",pf.FMT,i])+"|"+str(k+40)+"|"+
                    f(["inspect","--type","container","--format",pf.RELAY_SHAPE_FMT,i]) for k,i in enumerate(ids))
            if args[:4]==["network","inspect","--format",pf.RELAY_NET_FMT]:
                self.assertEqual(args[4:],netids)
                return "\n".join(f(["network","inspect","--format",pf.RELAY_NET_FMT,n]) for n in netids)
            return f(args)
        x.dk=dk
        real=dual.readback
        with patch.object(d,"process",side_effect=lambda pid:[pid,pid+100]),patch.object(dual,"readback",side_effect=lambda p,run:real(p,run=run,cert_check=f.cert)):
            self.assertEqual(len(x.role_snapshot()),5)
            self.assertEqual(len(x.role_snapshot()),5)
        self.assertEqual(sum(a[:4]==["inspect","--type","container","--format"] and a[4]==d._ROLE_FMT+"|"+pf.RELAY_SHAPE_FMT for a in actual),2)
        self.assertEqual(sum(a[:4]==["network","inspect","--format",pf.RELAY_NET_FMT] for a in actual),2)

    def test_manual_dual_scheduler_is_no_auto_boot_and_same_bound(self):
        root=Path(__file__).resolve().parents[2]/"deploy/enrollment/systemd"
        service=(root/"nas-panel-sso-dual-renew@.service").read_text()
        timer=(root/"nas-panel-sso-dual-renew@.timer").read_text()
        self.assertIn("enrollment_dual_admin.py --panel-uid %i runtime-dual-renew",service)
        self.assertIn("ConditionPathExists=|/run/nas-panel-active-state/current.json",service)
        self.assertIn("ConditionPathExists=|/run/nas-panel-native-admission/current.json",service)
        self.assertIn("Restart=no",service)
        self.assertIn("OnUnitInactiveSec=15s",timer)
        self.assertIn("Conflicts=nas-panel-sso-renew@%i.timer nas-panel-sso-auto@%i.timer",timer)
        self.assertNotIn("[Install]",service+timer)
        self.assertNotIn("OnBootSec",timer)
        self.assertLess(30+15+1,d.TTL)

if __name__=="__main__":unittest.main()
