"""Local dual automatic fixture invariants only; never real CI evidence."""
from contextlib import nullcontext
import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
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

    def stopped_sqlite(self):
        # Real SQLite readback, synthetic fixture values only. The actual
        # Docker runner uses the root-owned file with mode=ro/query_only.
        from app import enrollment_host as h
        c,q=self.p["candidates"]
        for row in (c,q):
            row.update(label=row["adapter_id"],allowed_groups=["admin"],config_revision=1)
        self.p.update(admin_groups=["admin"],deployment="d"*32)
        state={"webmusic":(3,"retired_closed",[]),"qbittorrent":(2,"retired_closed",[])}
        plan={"generation":5,"bindings":{}}
        manifest={"key":"e"*64,"plan_sha256":h.digest(plan)}
        owner=SimpleNamespace(p=self.p,plan=plan,m=manifest,pin="f"*64,last=SimpleNamespace(generation=44))
        con=sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.executescript("""CREATE TABLE authority(policy BLOB,generation INTEGER);
            CREATE TABLE desired(id TEXT,rev INTEGER,state TEXT,groups_json TEXT);
            CREATE TABLE dual_auto_scope(singleton INTEGER,body BLOB);
            CREATE TABLE dual_auto_job(singleton INTEGER,body BLOB);
            CREATE TABLE native_admission_scope(singleton INTEGER,body BLOB);
            CREATE TABLE active_lease_ledger(singleton INTEGER,deployment TEXT,generation INTEGER,
                desired_generation INTEGER,digest TEXT,state TEXT);""")
        con.execute("INSERT INTO authority VALUES(?,?)",(h.data(self.p),5))
        desired=[{"candidate_id":row["candidate_id"],"revision":state[row["adapter_id"]][0],
                  "state":"retired","groups":[]} for row in self.p["candidates"]]
        con.executemany("INSERT INTO desired VALUES(?,?,?,?)",[(row["candidate_id"],row["revision"],"retired","[]") for row in desired])
        auto={"enabled":False,"private_approved":True,"policy_sha256":h.digest(self.p)}
        job={"version":1,"candidate_id":c["candidate_id"],"revision":3,"request_id":"9"*32,"generation":5,
             "plan_sha256":h.digest(plan),"desired":desired,"phase":"retired_closed","runtime_key":manifest["key"],
             "epoch":None,"private_active":True}
        native={"phase":"disabled","policy_sha256":h.digest(self.p),"desired_generation":5,
                "plan_sha256":h.digest(plan),"runtime_key":manifest["key"],"manifest_sha256":h.digest(manifest),
                "runtime_pin":owner.pin}
        for name,row in (("dual_auto_scope",auto),("dual_auto_job",job),("native_admission_scope",native)):
            con.execute("INSERT INTO "+name+" VALUES(1,?)",(h.data(row),))
        raw=h.data({"schema":2,"deployment":self.p["deployment"],"generation":44,"issued_at":1,"expires_at":46,"services":{}})
        con.execute("INSERT INTO active_lease_ledger VALUES(1,?,?,5,?,'withdrawn')",
                    (self.p["deployment"],44,hashlib.sha256(raw).hexdigest()))
        con.commit()
        return con,owner,state,raw,native

    def test_stopped_ledger_accepts_historical_private_active_only_when_current_disabled(self):
        con,owner,state,raw,native=self.stopped_sqlite()
        con.execute("PRAGMA query_only=ON")
        before=list(con.iterdump())
        a.stopped_ledger(con,owner,state,raw)
        self.assertEqual(list(con.iterdump()),before)

    def test_stopped_ledger_refuses_regressed_uncertain_scope_or_nonempty_or_wrong_root_head(self):
        from app import enrollment_host as h
        con,owner,state,raw,native=self.stopped_sqlite()
        con.execute("UPDATE native_admission_scope SET body=?",(h.data(native|{"phase":"uncertain"}),))
        with self.assertRaisesRegex(a.Failure,"stopped private and public authority"):
            a.stopped_ledger(con,owner,state,raw)
        con.execute("UPDATE native_admission_scope SET body=?",(h.data(native),))
        con.execute("UPDATE active_lease_ledger SET digest=?",( "0"*64,))
        with self.assertRaisesRegex(a.Failure,"stopped empty-head ledger"):
            a.stopped_ledger(con,owner,state,raw)
        con.execute("UPDATE active_lease_ledger SET digest=?",(hashlib.sha256(raw).hexdigest(),))
        con.executescript("CREATE TABLE active_release_batch(singleton INTEGER,body BLOB);")
        con.execute("INSERT INTO active_release_batch VALUES(1,?)",(h.data({}),))
        with self.assertRaisesRegex(a.Failure,"stopped private and public authority"):
            a.stopped_ledger(con,owner,state,raw)

    def test_failure_diagnostics_aggregate_internal_authorize_only_and_no_cookie_material(self):
        raw=(b'INFO synthetic "HEAD /internal/browser-bridge/authorize HTTP/1.1" 204 No Content\n'
             b'INFO synthetic "HEAD /internal/browser-bridge/authorize HTTP/1.1" 403 Forbidden\n'
             b'INFO raw-query "GET /api/auth/callback?code=SECRET HTTP/1.1" 200 OK\n'
             b'INFO synthetic "HEAD /internal/browser-bridge/authorize HTTP/1.0" 500 Internal Error\n')
        self.assertEqual(a.broker_counts(raw),{"204":1,"401":0,"403":1,"429":0,"503":0,"other":1})
        driver=Mock()
        driver.command.return_value=[{"name":"__Host-nasp_bridge","value":"original-secret"},
                                      {"name":"nas_panel_identity","value":"identity-secret"}]
        before=a.cookie_snapshot(driver)
        driver.command.return_value=[{"name":"__Host-nasp_bridge","value":"different-secret"},
                                      {"name":"nas_panel_identity","value":"identity-secret"}]
        after=a.cookie_snapshot(driver)
        report=a.cookie_report(before,after,before)
        self.assertEqual(report,{"bridge_before":"single","bridge_after":"single","bridge_changed_during":True,
            "bridge_changed_since_success":True,"idp_before":"single","idp_after":"single","idp_changed_during":False,
            "idp_changed_since_success":False})
        self.assertNotIn("secret",json.dumps(report))

    def test_failed_native_probe_remains_failure_without_repeating_or_reauth(self):
        driver=Mock();owner=Mock();owner.counter.side_effect=[11,11]
        original=RuntimeError("synthetic business failure");operation=Mock(side_effect=original)
        previous={}
        with patch.object(a,"cookie_snapshot",return_value={}),patch.object(a,"broker_window",return_value={"204":0,"403":1}),\
             patch.object(a,"current_lease_report",return_value={"epoch_matches":True}),\
             patch.object(a,"registry_diagnostic",return_value="registry-advertised") as registry,patch("builtins.print") as out:
            with self.assertRaises(RuntimeError) as exc:
                a.observed_native_probe(driver,owner,"webmusic","a",200,previous,operation)
        self.assertIs(exc.exception,original)
        operation.assert_called_once_with();registry.assert_called_once_with(driver,owner,"a","webmusic")
        report=json.loads(out.call_args.args[0].split(": ",1)[1])
        self.assertEqual(report["public_native_counter_aggregate"],"unchanged")
        self.assertEqual(report["broker_authorize_status_aggregate"],{"204":0,"403":1})
        self.assertEqual(report["actor"],"a")
        self.assertEqual(previous,{})

    def test_success_does_not_run_failure_registry_or_log_probe(self):
        driver=Mock();owner=Mock();previous={}
        operation=Mock(return_value="existing-success")
        with patch.object(a,"cookie_snapshot",return_value={}),patch.object(a,"broker_window") as logs,\
             patch.object(a,"registry_diagnostic") as registry:
            result=a.observed_native_probe(driver,owner,"qbittorrent","admin_b",200,previous,operation)
        self.assertEqual(result,"existing-success");operation.assert_called_once_with()
        logs.assert_not_called();registry.assert_not_called()

    def test_automatic_observer_cannot_call_manual_positive_controls(self):
        owner=object.__new__(a.Observed)
        for fn in (owner.activate,owner.withdraw,owner.private_renew):
            with self.assertRaises(a.Failure):fn()


if __name__=="__main__":unittest.main()
