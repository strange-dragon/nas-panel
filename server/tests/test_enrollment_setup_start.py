"""Real local review/model/journal + deterministic mock Docker start/inspection.
Actual root role launch and native hold checks belong to the disposable gate.
"""
import copy
import os
from pathlib import Path
import sqlite3
import subprocess
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from app import enrollment_host as h,enrollment_setup as setup,enrollment_setup_apply as create
from app import enrollment_setup_start as start,enrollment_transition as tr
import test_enrollment_setup_apply as cfx


class StartTests(unittest.TestCase):
    def setUp(self):
        self.create=cfx.CreateTests()
        self.create.setUp();self.addCleanup(self.create.doCleanups)
        self.d=self.create.d
        self.d.created.add("webmusic");self.d.running.add("webmusic")
        self.approved=self.create.plan();self.policy,_=self.create.execute(self.approved)
        self.stage=self.create.stage;self.public=self.stage/"runtime/control";self.public.mkdir(parents=True)
        self.create.files[str(self.stage/create.JOURNAL)]=(self.stage/create.JOURNAL).read_bytes()
        self.enterContext(patch.object(start,"STATE",self.stage))
        self.enterContext(patch.object(start,"_no_authority",lambda:None))
        self.source=[1,2,3];self.key="a"*64;self.art=SimpleNamespace(root=self.stage/"runtime")
        self.enterContext(patch.object(start,"_identity_inputs",lambda *a,**kw:self.source))
        self.seedpatch=self.enterContext(patch.object(start,"_seed",lambda *args:(self.art,{"key":self.key},{"generation":0})))
        self.proofs=[]
        self.enterContext(patch.object(start,"_prove_idp",self.idp))
        self.enterContext(patch.object(start,"_prove_closed",self.closed))
        self.actions=[];self.fail=None;self.shared=False;self.restart=set()
        self.orig={k:200+i for i,k in enumerate(sorted(self.d.cids))}
        self.run=lambda *a,**kw:self.driver(*a,**kw)

    def idp(self,*_):
        self.proofs.append("idp")
        if self.fail=="idp":raise RuntimeError("idp proof")

    def closed(self,*_):
        self.proofs.append("closed")
        if self.fail=="closed":raise ValueError("live gate uncertain")
        return {"worker":23,"public":"closed","private":"empty"}

    def driver(self,args,**kw):
        if args==["ps","--all","--no-trunc","--quiet"]:
            return "\n".join(self.d.cids[k] for k in sorted(self.d.created))
        if args[:3]==["inspect","--type","container"] and "len .Source" in args[4]:
            return "\n".join(cid+"|"+("+" if cid==self.d.cids["authelia"] or
                self.shared and cid==self.d.cids["panel"] else "") for cid in args[5:])
        if args[:5]==["inspect","--type","container","--format",start.INC]:
            k=next(k for k,v in self.d.cids.items() if v==args[-1])
            fields=["running","true",str(self.orig[k]),"2026-01-02T12:00:00.123456789Z"] if k in self.d.running else ["created","false","0",start.ZERO]
            return "|".join([args[-1],*fields,"1" if k in self.restart else "0"])
        if args[0]=="start":
            self.assertEqual(len(args),2);self.assertEqual(kw,{"output":False,"timeout":45})
            role=next(k for k,v in self.d.cids.items() if v==args[1])
            self.assertIn(role,start.ORDER);self.assertNotIn(role,self.d.running)
            self.assertEqual(self.journal()["stage"],"starting")
            self.assertEqual(self.journal()["current"],role)
            self.actions.append(role);self.d.running.add(role)
            if self.fail=="timeout":raise subprocess.TimeoutExpired("docker start",45)
            if self.fail=="other restart":self.orig["panel"]+=1
            if self.fail=="tamper":self.key="b"*64
            if self.fail=="role restart":self.restart.add(role)
            return ""
        return self.d(args,**kw)

    def journal(self):return h.decode((self.stage/start.JOURNAL).read_bytes())
    def plan(self):return start.start_plan(self.approved,self.policy,run=self.run)
    def apply(self,p):return start.start_closed(p,h.digest(p),run=self.run)

    def test_separate_digest_real_durable_intents_closed_only(self):
        p=self.plan();self.assertEqual(self.actions,[])
        with self.assertRaisesRegex(ValueError,"approval_digest"):start.start_closed(p,"0"*64,run=self.run)
        self.assertFalse((self.stage/start.JOURNAL).exists());out=self.apply(p)
        self.assertEqual(self.actions,list(start.ORDER));self.assertEqual(self.proofs,["idp","closed"])
        self.assertEqual(out["state"],"RUNNING_CLOSED");self.assertFalse(out["authorization_issued"])
        self.assertFalse(out["enrolled"]);self.assertEqual(self.journal()["stage"],"running_closed_not_enrolled")
        with self.assertRaisesRegex(ValueError,"prior_attempt"):self.apply(p)
        self.assertEqual(self.actions,list(start.ORDER))

    def test_edited_create_receipt_or_already_existing_gateway_never_started(self):
        self.approved["missing"]=["authelia"]
        with self.assertRaisesRegex(ValueError,"only_new"):self.plan()
        self.assertEqual(self.actions,[])

    def test_exact_source_and_incarnation_required_before_intent(self):
        p=self.plan();self.orig["webmusic"]+=1
        with self.assertRaisesRegex(ValueError,"approval_changed"):self.apply(p)
        self.assertFalse((self.stage/start.JOURNAL).exists())
        self.orig["webmusic"]-=1;self.key="b"*64
        with self.assertRaisesRegex(ValueError,"approval_changed"):self.apply(p)
        self.assertEqual(self.actions,[])

    def test_unknown_shared_data_mount_refused(self):
        self.shared=True
        with self.assertRaisesRegex(ValueError,"shared_idp_mount"):self.plan()
        self.assertEqual(self.actions,[])

    def test_partial_start_is_not_resumed(self):
        p=self.plan();self.fail="idp"
        with self.assertRaisesRegex(RuntimeError,"idp proof"):self.apply(p)
        self.assertEqual(self.actions,["authelia"]);self.assertEqual(self.journal()["stage"],"blocked")
        with self.assertRaisesRegex(ValueError,"prior_attempt"):self.apply(p)

    def test_timeout_is_not_guessed_or_retried(self):
        p=self.plan();self.fail="timeout"
        with self.assertRaises(subprocess.TimeoutExpired):self.apply(p)
        self.assertEqual(self.actions,["authelia"]);self.assertEqual(self.proofs,[])
        with self.assertRaisesRegex(ValueError,"prior_attempt"):self.apply(p)

    def test_stale_original_process_after_first_start_blocks_edge(self):
        p=self.plan();self.fail="other restart"
        with self.assertRaisesRegex(ValueError,"external_change"):self.apply(p)
        self.assertEqual(self.actions,["authelia"]);self.assertEqual(self.proofs,[])

    def test_native_restart_after_first_start_blocks_second(self):
        p=self.plan();self.fail="role restart"
        with self.assertRaisesRegex(ValueError,"unexpected_restart"):self.apply(p)
        self.assertEqual(self.actions,["authelia"])

    def test_seed_replaced_mid_start_blocks_second(self):
        p=self.plan();self.fail="tamper"
        with self.assertRaisesRegex(ValueError,"external_change"):self.apply(p)
        self.assertEqual(self.actions,["authelia"])

    def test_final_proof_failure_no_restart_no_rollback(self):
        p=self.plan();self.fail="closed"
        with self.assertRaisesRegex(ValueError,"uncertain"):self.apply(p)
        self.assertEqual(self.actions,list(start.ORDER));self.assertEqual(self.journal()["stage"],"blocked")
        with self.assertRaisesRegex(ValueError,"prior_attempt"):self.apply(p)

    def test_unfinished_journal_rejected_before_readback(self):
        p=self.plan();(self.stage/start.JOURNAL).write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError,"prior_attempt"):self.apply(p)
        self.assertEqual(self.actions,[])

    def test_original_setup_still_refuses_any_running_gateway(self):
        self.d.running.add("authelia")
        with self.assertRaisesRegex(ValueError,"existing_running_gateway"):setup.setup_plan(self.create.q,run=self.run)


class HostBoundaryTests(unittest.TestCase):
    def test_real_closed_seed_generation_bytes_and_extra_history(self):
        import tempfile
        from app.enrollment_files import directory,put
        from app import enrollment_runtime as rt
        fx=cfx.CreateTests();fx.setUp();self.addCleanup(fx.doCleanups)
        fx.d.created.add("webmusic");fx.d.running.add("webmusic")
        approved=fx.plan();p,_=fx.execute(approved)
        base=h.decode(fx.files[fx.q["files"]["idp_base"]]);uid=os.getuid()
        with tempfile.TemporaryDirectory() as d:
            state=Path(d);a=tr.Artifacts(state/"runtime",uid=uid)
            for n in tr.INPUTS:put(a.root/"edge/inputs"/n,("input:"+n).encode(),0o600)
            with sqlite3.connect(":memory:") as db:
                h.schema(db,p);m=a.build(h.render(db,p),p,base)
            k=m["key"];a.select("edge",k,"hold");a.select("idp",k,"idp")
            # Only root file ownership is substituted in this nonroot unit test.
            with patch.object(start,"STATE",state),patch.object(start,"directory",lambda path,_,mode:directory(path,uid,mode)),patch.object(start.tr,"Artifacts",lambda _:a):
                _,obs,plan=start._seed(fx.q,p,base)
                self.assertEqual(obs,m);self.assertEqual(plan["generation"],0)
                a.select("edge",k,"target")
                with self.assertRaisesRegex(ValueError,"initial_closed_selectors"):start._seed(fx.q,p,base)
                a.select("edge",k,"hold")
                (a.root/"edge/generations"/(k+"-hold")/"unknown").write_bytes(b"x")
                with self.assertRaisesRegex(ValueError,"unreviewed_seed_files"):start._seed(fx.q,p,base)
                (a.root/"manifest-unknown.json").write_bytes(b"{}")
                with self.assertRaisesRegex(ValueError,"generation_history"):start._seed(fx.q,p,base)

    def test_local_identity_data_restrictions_no_contents_read(self):
        import tempfile,stat
        q={"panel_origin":"https://panel.example.test"}
        base={"storage":{"encryption_key":"fixture","local":{"path":"/config/db.sqlite3"}},
              "notifier":{"filesystem":{"filename":"/config/notification.txt"}},"session":{},
              "authentication_backend":{"password_change":{"disable":True},"password_reset":{"disable":True},
                                        "file":{"path":"/config/users.yml"}},
              "identity_providers":{"oidc":{"clients":[{"public":False,"require_pkce":True,
                "grant_types":["authorization_code"],"authorization_policy":"two_factor",
                "redirect_uris":[q["panel_origin"]+"/api/auth/callback"]}]}}}
        with tempfile.TemporaryDirectory() as d:
            q["idp_data_dir"]=d;root=Path(d);(root/"users.yml").write_bytes(b"unread");(root/"users.yml").chmod(0o600)
            # Root owner comparison only; all actual basic type/link/permission/
            # metadata checks use lstat, never read the user file or DB data.
            real=Path.lstat
            def ls(path):
                out=real(path)
                return SimpleNamespace(st_mode=out.st_mode,st_uid=0,st_nlink=out.st_nlink,
                    st_dev=out.st_dev,st_ino=out.st_ino,st_size=out.st_size,st_ctime_ns=out.st_ctime_ns)
            with patch.object(Path,"lstat",ls):
                before=start._identity_inputs(q,base,before=True)
                (root/"db.sqlite3").touch(mode=0o600)
                with self.assertRaisesRegex(ValueError,"existing_idp_data"):start._identity_inputs(q,base,before=True)
                self.assertEqual(start._identity_inputs(q,base,before=False),before)
                (root/"db.sqlite3").unlink()
                (root/"db.sqlite3-wal").symlink_to(root/"users.yml")
                with self.assertRaisesRegex(ValueError,"existing_idp_data"):start._identity_inputs(q,base,before=False)
                (root/"db.sqlite3-wal").unlink()
                for key,value in (("storage",{"postgres":{}}),("session",{"redis":{}}),
                                  ("identity_providers",{"oidc":{"clients":[{},{}]}}),
                                  ("notifier",{"smtp":{}}),("authentication_backend",{"ldap":{}})):
                    with self.subTest(key=key),self.assertRaises(ValueError):
                        start._identity_inputs(q,{**base,key:value},before=True)


    def test_actual_lock_and_sqlite_first_enrollment_gate(self):
        import tempfile
        from app.enrollment_files import Host,put
        uid=os.getuid()
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);state=root/"state";pub=root/"public";inbox=root/"inbox"
            for path,mode in ((state,0o700),(pub,0o755),(inbox,0o700)):
                path.mkdir();path.chmod(mode)
            host=Host(state,pub,inbox,uid,uid);p={"policy":"fixture"}
            f=state/start.JOURNAL
            for stage in ("intent","starting","blocked","started"):
                put(f,h.data({"version":1,"stage":stage,"policy_sha256":h.digest(p)}),0o600)
                for arg in (None,p):
                    with self.assertRaisesRegex(ValueError,"startup_not_reconciled"):
                        with host.db(enrollment_policy=arg):pass
                    self.assertFalse((state/"authority.sqlite").exists())
            put(f,h.data({"version":1,"stage":"running_closed_not_enrolled","policy_sha256":h.digest(p)}),0o600)
            for wrong in (None,{"other":"revision"}):
                with self.assertRaisesRegex(ValueError,"startup_not_reconciled"):
                    with host.db(enrollment_policy=wrong):pass
            self.assertFalse((state/"authority.sqlite").exists())
            with host.db(enrollment_policy=p) as con:con.execute("CREATE TABLE fixture(ok INTEGER)")
            with host.db() as con:self.assertIsNotNone(con.execute("SELECT 1 FROM sqlite_master WHERE name='fixture'").fetchone())

if __name__=="__main__":unittest.main()
