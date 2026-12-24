"""Synthetic fault matrices plus real loopback HAProxy *marker* gates.

No target application, credential, auth plugin, session, control socket, or
admin command is involved. The marker endpoints return only 204/503.
Optional isolated CI: set NASP_TEST_HAPROXY to the supported fixture binary.
"""
from dataclasses import replace
import http.client
import itertools
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
import unittest

import dual_route_isolation_candidate as m


def begin():
    return m.migrated(old_highwater=99,old_public_closed=True,old_private_closed=True,
                      old_authority_retired=True,host_reviewed=True)


def ready(i,cycle,*,closed=False,review=False,process=None):
    return m.Reading(m.ROLES[i],m.SCOPES[i],cycle,"verified",process or f"fixture-p{i}",
                     route_closed=closed,private_closed=closed and i==0,restart_reviewed=review)


def stop(i,cycle):
    return m.Reading(m.ROLES[i],m.SCOPES[i],cycle,"stopped",route_closed=True,private_closed=i==0)


def observe(cycle_arg,*readings,shared=True,**changes):
    return replace(m.Observation(cycle_arg,cycle_arg*5,m.SHARED,shared,readings),**changes)


def both():
    return m.expect(begin(),observe(1,ready(0,1,closed=True,review=True),ready(1,1,closed=True,review=True)))


class ModelAcceptance(unittest.TestCase):
    def test_closed_migration_required(self):
        args=dict(old_highwater=99,old_public_closed=True,old_private_closed=True,
                  old_authority_retired=True,host_reviewed=True)
        self.assertEqual(m.migrated(**args).epochs,(None,None))
        for name in args:
            with self.subTest(missing=name),self.assertRaises(ValueError):
                m.migrated(**(args|{name:False}))

    def test_each_known_stopped_app_loses_epoch_and_restarts_without_peer_change(self):
        for failed,healthy in ((0,1),(1,0)):
            with self.subTest(failed=failed):
                prior=both()
                read=[ready(i,2) if i==healthy else stop(i,2) for i in range(2)]
                degraded=m.expect(prior,observe(2,*read))
                self.assertFalse(degraded.fenced);self.assertIsNone(degraded.epochs[failed])
                self.assertEqual(degraded.epochs[healthy],prior.epochs[healthy])
                again=[ready(i,3) if i==healthy else ready(i,3,closed=True,process="restarted") for i in range(2)]
                pending=m.expect(degraded,observe(3,*again))
                self.assertEqual(pending.epochs,degraded.epochs) # no silent reapproval
                resumed=[ready(i,4) if i==healthy else ready(i,4,closed=True,review=True,process="restarted") for i in range(2)]
                new=m.expect(pending,observe(4,*resumed))
                self.assertGreater(new.epochs[failed],prior.epochs[failed])
                self.assertEqual(new.epochs[healthy],prior.epochs[healthy])

    def test_bounded_failure_matrix(self):
        # Any unknown shared issue, unverified physical fence, changed
        # approved identity, stale observation or missing private fence
        # must block both. No positive expectation derived from failure.
        states=("good","closed","unknown","unfenced","changed","stale","private_unfenced")
        for a,b,shared in itertools.product(states,states,(False,True)):
            def row(i,state):
                if state=="good":return ready(i,2)
                if state=="closed":return stop(i,2)
                v=stop(i,2)
                return {"unknown":replace(v,state="unknown"),"unfenced":replace(v,route_closed=False),
                        "changed":replace(v,scope="unreviewed"),"stale":replace(v,cycle=1),
                        "private_unfenced":replace(v,private_closed=False,route_closed=i==0)}[state]
            prior=both()
            with self.subTest(a=a,b=b,shared=shared):
                nxt=m.expect(prior,observe(2,row(0,a),row(1,b),shared=shared))
                safe=shared and a in ("good","closed") and b in ("good","closed")
                if not safe:
                    self.assertTrue(nxt.fenced);self.assertEqual(nxt.epochs,(None,None))
                else:self.assertEqual(nxt.epochs,tuple(prior.epochs[i] if s=="good" else None for i,s in enumerate((a,b))))

    def test_shared_identity_clock_rollback_expiry_interrupt_and_no_retry(self):
        prior=both()
        for changed in ({"common":"changed"},{"tick":5},{"tick":45},{"interrupted":True},{"cycle":1}):
            ambiguous=observe(2,ready(0,2),ready(1,2),**changed)
            denied=m.expect(prior,ambiguous)
            self.assertTrue(denied.fenced);self.assertEqual(denied.epochs,(None,None))
            repeated=m.expect(denied,observe(3,ready(0,3,closed=True,review=True),ready(1,3,closed=True,review=True)))
            self.assertTrue(repeated.fenced);self.assertEqual(repeated.epochs,(None,None))

    def test_unexpected_new_process_without_closed_route_never_renews(self):
        self.assertTrue(m.expect(both(),observe(2,ready(0,2,process="replacement",review=True),ready(1,2))).fenced)


class DurableFixture(unittest.TestCase):
    def setUp(self):
        self.tmp=self.enterContext(tempfile.TemporaryDirectory())
        self.db=Path(self.tmp)/"fixture-only.sqlite"
        self.con=sqlite3.connect(self.db)
        self.addCleanup(self.con.close)
        self.j=m.FixtureJournal(self.con)
        self.initial=self.j.initialize(old_highwater=99,old_public_closed=True,old_private_closed=True,
                                       old_authority_retired=True,host_reviewed=True)

    def reserve_both(self):
        return self.j.reserve(self.initial,observe(1,ready(0,1,closed=True,review=True),ready(1,1,closed=True,review=True)))

    def test_reserve_pending_burns_generation_and_interruption_never_retries(self):
        v=self.reserve_both()
        self.assertIsNone(self.j.current(tick=5))
        # Reopen actual SQLite file as if prior process died after reservation.
        with sqlite3.connect(self.db) as restarted:
            self.addCleanup(restarted.close)
            same=m.FixtureJournal(restarted)
            self.assertEqual(same.recover(),v.generation)
            self.assertIsNone(same.current(tick=6))
            with self.assertRaises(ValueError):same.finish(v,(204,204,204),tick=6)
            with self.assertRaises(ValueError):same.reserve(self.initial,observe(2,ready(0,2),ready(1,2)))

    def test_stale_writer_and_mismatched_physical_markers_fail_closed(self):
        prior=self.reserve_both()
        self.assertEqual(self.j.finish(prior,(204,204,204),tick=5),prior)
        with self.assertRaises(ValueError):self.j.reserve(self.initial,observe(2,stop(0,2),ready(1,2)))
        # The exact stopped app *and its private path* must be denied.
        nxt=self.j.reserve(prior,observe(2,stop(0,2),ready(1,2)))
        self.assertIsNone(self.j.current(tick=10))
        self.assertIsNone(self.j.finish(nxt,(503,204,204),tick=10))
        self.assertIsNone(self.j.current(tick=11))
        with self.assertRaises(ValueError):self.j.finish(nxt,(503,204,503),tick=11)

    def test_late_marker_observation_is_no_confirmation(self):
        nxt=self.reserve_both()
        self.assertIsNone(self.j.finish(nxt,(204,204,204),tick=8))
        self.assertIsNone(self.j.current(tick=8))
        with self.assertRaises(ValueError):self.j.finish(nxt,(204,204,204),tick=5)

    def test_mismatched_pending_record_never_reads_or_finishes(self):
        nxt=self.reserve_both()
        with self.con:
            self.con.execute("UPDATE isolated_expectation SET body=intent")
        with self.assertRaises(ValueError):self.j.current(tick=5)
        with self.assertRaises(ValueError):self.j.finish(nxt,(204,204,204),tick=5)

    def test_reinitializing_existing_lineage_is_not_a_migration(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.j.initialize(old_highwater=99,old_public_closed=True,old_private_closed=True,
                              old_authority_retired=True,host_reviewed=True)
        self.assertEqual(self.j.current(tick=0),self.initial)

HAPROXY=os.environ.get("NASP_TEST_HAPROXY") or shutil.which("haproxy")
@unittest.skipUnless(HAPROXY,"optional fixture HAProxy not installed")
class MarkerGates(unittest.TestCase):
    def probe(self,rows):
        # One actual proxy, exclusively ephemeral loopback synthetic status
        # paths. No reachable server/backend or admin interface in the file.
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);mp=root/"fixture.map";cfg=root/"fixture.cfg"
            mp.write_text("".join(f"{k} {v}\n" for k,v in rows.items()),encoding="ascii")
            with socket.socket() as s:s.bind(("127.0.0.1",0));port=s.getsockname()[1]
            cfg.write_text(f"""global
    nbthread 1
defaults
    mode http
    timeout connect 1s
    timeout client 1s
    timeout server 1s
frontend marker_fixture
    bind 127.0.0.1:{port}
    acl common str(common),map_str({mp},closed) -m str open
    acl a str(a),map_str({mp},closed) -m str open
    acl b str(b),map_str({mp},closed) -m str open
    acl a_private str(a_private),map_str({mp},closed) -m str open
    acl a_path path -m str /fixture/a
    acl b_path path -m str /fixture/b
    acl private_path path -m str /fixture/a-private
    http-request return status 503 hdr X-Isolation-Fixture denied unless common
    http-request return status 503 hdr X-Isolation-Fixture denied if a_path !a
    http-request return status 503 hdr X-Isolation-Fixture denied if a_path !a_private
    http-request return status 503 hdr X-Isolation-Fixture denied if private_path !a_private
    http-request return status 503 hdr X-Isolation-Fixture denied if b_path !b
    http-request return status 204 hdr X-Isolation-Fixture marker if a_path or b_path or private_path
    http-request return status 404
""",encoding="ascii")
            with subprocess.Popen([HAPROXY,"-db","-f",str(cfg)],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE) as proc:
                try:
                    def status(path):
                        if proc.poll() is not None:self.fail("fixture proxy exited")
                        c=http.client.HTTPConnection("127.0.0.1",port,timeout=.5)
                        try:
                            c.request("GET",path);res=c.getresponse();return res.status,res.getheader("X-Isolation-Fixture")
                        finally:c.close()
                    for _ in range(100):
                        try:status("/fixture/a");break
                        except (OSError,http.client.HTTPException):time.sleep(.02)
                    else:self.fail("fixture proxy did not start")
                    result=[]
                    for p in ("/fixture/a","/fixture/b","/fixture/a-private"):
                        st,marker=status(p);self.assertEqual(marker,"marker" if st==204 else "denied");result.append(st)
                    return tuple(result)
                finally:
                    proc.terminate()
                    try:proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=3)

    def test_durable_candidate_physical_marker_readback(self):
        # Actual marker gate evidence is combined only with the symbolic test
        # expectation and real SQLite CAS. No grant artifact is produced.
        with sqlite3.connect(":memory:") as con:
            j=m.FixtureJournal(con)
            initial=j.initialize(old_highwater=99,old_public_closed=True,old_private_closed=True,
                                 old_authority_retired=True,host_reviewed=True)
            old=j.reserve(initial,observe(1,ready(0,1,closed=True,review=True),ready(1,1,closed=True,review=True)))
            self.assertEqual(j.finish(old,self.probe({"common":"open","a":"open","b":"open","a_private":"open"}),tick=5),old)
            reduced=j.reserve(old,observe(2,stop(0,2),ready(1,2)))
            self.assertIsNone(j.current(tick=10)) # pending before exact readback
            self.assertEqual(j.finish(reduced,self.probe({"common":"open","a":"closed","b":"open","a_private":"closed"}),tick=10),reduced)
            now=j.current(tick=11)
            self.assertIsNone(now.epochs[0]);self.assertEqual(now.epochs[1],old.epochs[1])
            self.assertIsNone(j.current(tick=50)) # fixture deadline elapsed

    def test_actual_marker_routes_independently_deny_and_unknown_is_closed(self):
        cases=[
            ({},(503,503,503)),
            ({"common":"open","a":"open","b":"open","a_private":"open"},(204,204,204)),
            ({"common":"open","a":"closed","b":"open","a_private":"closed"},(503,204,503)),
            ({"common":"open","a":"open","b":"closed","a_private":"open"},(204,503,204)),
            ({"common":"open","a":"open","b":"open","a_private":"closed"},(503,204,503)),
            ({"common":"open","a":"closed","b":"open","a_private":"open"},(503,204,204)),
            ({"common":"closed","a":"open","b":"open","a_private":"open"},(503,503,503)),
            ({"common":"open","a":"open","b":"garbage"},(503,503,503)),
        ]
        # An empty map may not be accepted by all HAProxy releases; include
        # a harmless unused key to test the missing-key default.
        for rows,want in cases:
            with self.subTest(rows=rows):self.assertEqual(self.probe({"unused":"closed"}|rows),want)


if __name__=="__main__":unittest.main()
