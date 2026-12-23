"""Local dual automatic fixture invariants only; never real CI evidence."""
from contextlib import nullcontext
import json
from pathlib import Path
import unittest
from unittest.mock import Mock,patch

import bridge_dual_auto_business as a


class AutomaticFixtureTests(unittest.TestCase):
    def setUp(self):
        self.p={"candidates":[{"adapter_id":"webmusic","service_id":"a"*32,"candidate_id":"1"*32},
                              {"adapter_id":"qbittorrent","service_id":"b"*32,"candidate_id":"2"*32}]}
        self.expected={"webmusic":(2,"applied",["admin","family"]),"qbittorrent":(1,"retired_closed",[])}

    def test_exact_paired_projection_and_global_epoch(self):
        rows=[{"candidate_id":"1"*32,"revision":2,"state":"applied","epoch":77},
              {"candidate_id":"2"*32,"revision":1,"state":"retired_closed","epoch":None}]
        result={"version":2,"maintenance_scope":"all_managed_routes","items":rows}
        with patch.object(a,"file_bytes",return_value=json.dumps(result).encode()):
            a.check_projection(self.p,self.expected,77)
        for wrong in (result|{"maintenance_scope":"single_route"},result|{"items":rows[:1]},
                      result|{"items":[rows[0]|{"epoch":76},rows[1]]},result|{"items":[rows[0],rows[1]|{"epoch":77}]}):
            with patch.object(a,"file_bytes",return_value=json.dumps(wrong).encode()),self.assertRaises(a.Failure):
                a.check_projection(self.p,self.expected,77)
        self.assertEqual(a.expected_binding_ids(self.p,self.expected),{"a"*32})

    def test_page_cannot_show_applied_without_live_grant_or_fabricate_retired_active(self):
        rows={ "1"*32:{"revision":2,"state":"staged","auto_apply":"applied","active":"active",
                         "service_available":True,"groups":["admin","family"],"last_proposal":None},
               "2"*32:{"revision":1,"state":"retired","auto_apply":"retired_closed","active":"unknown",
                         "service_available":True,"groups":[],"last_proposal":None}}
        with patch.object(a,"read_view",return_value=rows):a.assert_view(None,self.p,self.expected)
        for cid,bad in (("1"*32,{"active":"unknown"}),("2"*32,{"active":"active"}),("1"*32,{"auto_apply":"ready"})):
            v={k:r.copy() for k,r in rows.items()};v[cid].update(bad)
            with patch.object(a,"read_view",return_value=v),self.assertRaises(a.Failure):
                a.assert_view(None,self.p,self.expected)

    def test_real_preliminary_click_sequence_keeps_existing_revision_and_sibling(self):
        old={"webmusic":(1,"applied",["admin","family"]),"qbittorrent":(0,"ready",[])}
        c,q=self.p["candidates"]
        state={"lease_generation":12}
        owner=Mock();owner.state=state;owner.plan={"bindings":{"a"*32:{"exact":"old"}}}
        nxt=Mock();nxt.plan={"bindings":{"a"*32:{"exact":"old"},"b"*32:{"exact":"new"}}}
        art=Mock();art.current.return_value=("e"*64,"target")
        fake={"state":"applied","processed":1,"private_active":True}
        with patch.object(a,"submit",return_value="3"*32) as submitted,patch.object(a,"monitor_reconcile",return_value=fake),\
             patch.object(a,"check_receipt"),patch.object(a,"Observed",return_value=nxt) as readback,patch.object(a,"assert_view"):
            result,selected=a.transition(Path("/run/fixture"),art,self.p,Mock(),q,"create",["admin"],old,2,state,owner)
        self.assertEqual(result,old|{"qbittorrent":(1,"applied",["admin"])})
        self.assertIs(selected,nxt)
        self.assertEqual(owner.renew_before_transition.call_count,2)
        self.assertEqual(submitted.call_count,1)
        self.assertEqual(readback.call_args.args[-1],state)
        self.assertEqual(owner.activate.call_count,0)

    def test_monitor_requires_both_real_status_and_same_single_generation_marker(self):
        marker=b"nasp-"+b"a"*64
        headers={b"x-nasp-generation":[marker]}
        self.assertTrue(a.closed_pair([(503,headers),(503,headers)]))
        for bad in ([],[(503,headers)],[(403,headers),(503,headers)],
                    [(503,headers),(503,{b"x-nasp-generation":[b"nasp-"+b"b"*64]})],
                    [(503,headers),(503,{})],[(503,headers),(503,headers|{b"set-cookie":[b"synthetic"]})],
                    [(503,headers),(503,headers|{b"x-nasp-upstream-cookie":[b"synthetic"]})]):
            self.assertFalse(a.closed_pair(bad))

    def test_automatic_observer_cannot_call_manual_positive_controls(self):
        owner=object.__new__(a.Observed)
        for fn in (owner.activate,owner.withdraw,owner.private_renew):
            with self.assertRaises(a.Failure):fn()


if __name__=="__main__":unittest.main()
