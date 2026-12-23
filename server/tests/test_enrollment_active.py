"""Exercise only negative publication. No test hook can mint a positive grant."""
import tempfile
import unittest
from pathlib import Path
import os
from unittest.mock import patch

from app import enrollment_active as active, enrollment_host as h
from app.enrollment_files import Host
from app.integrations import bridge_lease as lease
from app.integrations.bridge_http import COOKIE
import test_host_enrollment as host_fixture
import test_bridge_lease as bridge_fixture


class Withdraw(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.p=host_fixture.policy()
        paths=[root/x for x in ("state","catalog","inbox","active")]
        for i,(path,mode) in enumerate(zip(paths,(0o700,0o755,0o700,0o755))):
            path.mkdir(mode=mode); path.chmod(mode)
        self.host=Host(*paths[:3],os.getuid(),os.getuid())
        self.path=paths[3]
        self.head=self.path/"active.json"
        self.host.enroll(self.p)

    def withdraw(self):
        with self.host.db() as c:
            return active._withdraw_locked(c,self.p,self.path)

    def ledger(self):
        with self.host.db() as c:
            return c.execute("SELECT generation,state FROM active_lease_ledger").fetchone()

    def test_staged_candidate_and_restarts_can_only_emit_empty(self):
        with self.host.db() as c:
            receipt=h.process(c,self.p,host_fixture.req(1,gs=["admin","family"]))
        self.assertEqual(receipt["state"],"candidate_not_applied")
        p=self.withdraw()
        self.assertEqual((p["generation"],p["grants"],p["state"]),(1,0,"withdrawn"))
        self.assertEqual(h.decode(self.head.read_bytes())["services"],{})
        self.assertEqual(self.head.stat().st_mode&0o777,0o644)
        with patch.object(lease,"_read_head",self.head.read_bytes):
            self.assertEqual(lease.ActiveLease(self.p["deployment"]).inspect({"id":"c"*32}),("inactive",None))
        self.assertEqual(self.withdraw()["generation"],2)
        # Mimic /run cleanup. The next process cannot reissue generation 1/2.
        self.head.unlink()
        again=Host(self.host.state,self.host.public,self.host.inbox,os.getuid(),os.getuid())
        with again.db() as c:
            self.assertEqual(active._withdraw_locked(c,self.p,self.path)["generation"],3)
        self.assertEqual(self.ledger(),(3,"withdrawn"))

    def test_durable_reservation_before_atomic_write_and_recovery(self):
        self.withdraw()
        with patch.object(active,"put",side_effect=OSError("disk full")):
            with self.assertRaises(OSError): self.withdraw()
        self.assertFalse(self.head.exists())
        self.assertEqual(self.ledger(),(2,"withdrawn"))
        self.assertEqual(self.withdraw()["generation"],3)

    def test_unknown_projection_is_removed_not_imported_even_after_restart(self):
        self.head.write_bytes(h.data({"schema":1,"deployment":self.p["deployment"],"generation":999,
                  "services":{"c"*32:{"grant_epoch":998}}}));self.head.chmod(0o644)
        for expected in (1,2):
            with self.assertRaisesRegex(ValueError,"lineage_uncertain"):self.withdraw()
            self.assertFalse(self.head.exists())
            self.assertEqual(self.ledger(),(expected,"uncertain"))

    def test_symlink_receipt_and_non_root_denied_without_target_changes(self):
        target=self.path/"other";target.write_text("do not change")
        self.head.symlink_to(target)
        with self.assertRaisesRegex(ValueError,"lineage_uncertain"):self.withdraw()
        self.assertFalse(self.head.is_symlink());self.assertEqual(target.read_text(),"do not change")
        if os.geteuid()!=0:
            with self.assertRaisesRegex(ValueError,"root_required"):
                with self.host.db() as c:active.withdraw_for_policy(c,self.p)

    def test_backward_clock_is_denied_and_uncertain_persisted(self):
        boot,wall,elapsed=active._clock()
        with patch.object(active,"_clock",return_value=(boot,wall,elapsed)):
            self.withdraw()
        with patch.object(active,"_clock",return_value=(boot,wall-10_000_000_000,elapsed+1_000_000_000)):
            with self.assertRaisesRegex(ValueError,"lineage_uncertain"):self.withdraw()
        self.assertFalse(self.head.exists());self.assertEqual(self.ledger(),(2,"uncertain"))
        with self.assertRaisesRegex(ValueError,"lineage_uncertain"):self.withdraw()

    def test_changed_policy_after_reservation_leaves_file_absent(self):
        self.withdraw()
        # Demonstrate the post-commit readback boundary by a second actual
        # SQLite writer (not permitted under the host lock in real operation).
        orig=active._clock
        calls=0
        def clock():
            nonlocal calls
            calls+=1
            if calls==2:
                import sqlite3
                with sqlite3.connect(self.host.state/"authority.sqlite") as c:
                    c.execute("UPDATE authority SET generation=generation+1")
            return orig()
        with patch.object(active,"_clock",side_effect=clock):
            # The final boundary sees the independently changed committed row.
            with self.assertRaisesRegex(ValueError,"authority_uncertain"):self.withdraw()
        self.assertFalse(self.head.exists());self.assertEqual(self.ledger(),(2,"uncertain"))


class LiveRevocation(unittest.IsolatedAsyncioTestCase):
    headers=bridge_fixture.DynamicRoutes.headers
    bind=bridge_fixture.DynamicRoutes.bind
    peer=bridge_fixture.DynamicRoutes.peer
    stop_peer=bridge_fixture.DynamicRoutes.stop_peer
    ticket=bridge_fixture.DynamicRoutes.ticket
    redeem=bridge_fixture.DynamicRoutes.redeem
    authorize=bridge_fixture.DynamicRoutes.authorize

    async def asyncSetUp(self):
        await bridge_fixture.DynamicRoutes.asyncSetUp(self)

    async def test_actual_asgi_cookie_and_ticket_denied_after_removal_of_unknown_head(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        paths=[root/x for x in ("state","catalog","inbox","active")]
        for path,mode in zip(paths,(0o700,0o755,0o700,0o755)):
            path.mkdir(mode=mode);path.chmod(mode)
        p=host_fixture.policy();p["deployment"]=bridge_fixture.DEPLOYMENT
        host=Host(*paths[:3],os.getuid(),os.getuid());host.enroll(p)
        head=paths[3]/"active.json"
        # Test-only native application fixture owns this prior authorization.
        # It is deliberately NOT trusted by the operator's withdrawal engine.
        head.write_bytes(self.head.read());head.chmod(0o644)
        with patch.object(lease,"_read_head",head.read_bytes):
            self.assertEqual((await self.bind()).status_code,200)
            cookie=(await self.redeem(await self.ticket())).cookies[COOKIE]
            pending=await self.ticket()
            self.assertEqual((await self.authorize(cookie)).status_code,204)
            with host.db() as c,self.assertRaisesRegex(ValueError,"lineage_uncertain"):
                active._withdraw_locked(c,p,paths[3])
            self.assertFalse(head.exists())
            self.assertEqual((await self.authorize(cookie)).status_code,403)
            self.assertEqual((await self.redeem(pending)).status_code,403)
            self.assertEqual((await self.bind()).status_code,403)
