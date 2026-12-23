"""Pure lineage and negative boundary tests. Positive opening is NEVER mocked.

Actual production RuntimeProof/issuer acceptance belongs to the isolated
root-owned Docker / real MFA / native webMusic suite.
"""
import copy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app import enrollment_active as neg, enrollment_host as h, enrollment_release as r
from app.enrollment_files import Host, file_bytes
from app.enrollment_release_runtime import RuntimeProof
import test_host_enrollment as fixture


class ReservationTest(unittest.TestCase):
    def setUp(self):
        t=Path(self.enterContext(tempfile.TemporaryDirectory()))
        dirs=[t/n for n in ("state","catalog","inbox","active","private")]
        for path,mode in zip(dirs,(0o700,0o755,0o700,0o755,0o700)):
            path.mkdir(mode=mode);path.chmod(mode)
        self.p=fixture.policy()
        self.p["candidates"]=self.p["candidates"][:1]
        self.p["candidates"][0]["upstream_tls_name"]="music.internal.test"
        self.host=Host(*dirs[:3],os.getuid(),os.getuid())
        self.host.enroll(self.p)
        self.active,self.private=dirs[-2:]
        self.head,self.cursor=self.active/"active.json",self.private/"current.json"
        self.enterContext(patch.multiple(r,HEAD=self.head,CURRENT=self.cursor,PRIVATE=self.private))
        self.enterContext(patch.object(r,"private_dir",return_value=None))
        self.enterContext(patch.object(r,"_read",side_effect=lambda path,mode:file_bytes(path,os.getuid(),mode,32768)))
        with self.host.db() as c:
            h.process(c,self.p,fixture.req(1,gs=["admin","family"]))
            self.plan=h.render(c,self.p)
            neg._withdraw_locked(c,self.p,self.active)
        self.manifest={"key":"a"*64}
        self.pin="b"*64

    def reserve(self,prior=None):
        with self.host.db() as c:
            return r._reserve(c,self.p,self.plan,self.manifest,self.pin,neg._clock(),prior=prior)

    def ledger(self):
        with self.host.db() as c:
            return c.execute("SELECT generation,state FROM active_lease_ledger").fetchone()

    def test_durable_highwater_burns_unused_generations_on_withdrawal(self):
        first=self.reserve()
        self.assertEqual(first["start"],2)
        self.assertEqual(self.ledger(),(1+r.BLOCK,"withdrawn"))
        with self.host.db() as c:
            r.retire_block(c,self.p)
            self.assertIsNone(r.block(c))
            negative=neg._withdraw_locked(c,self.p,self.active)
        self.assertEqual(negative["generation"],first["end"]+1)
        second=self.reserve()
        self.assertEqual(second["start"],first["end"]+2)
        self.assertGreater(second["epoch"],first["epoch"])

    def test_block_extension_keeps_epoch_but_never_reuses_number(self):
        first=self.reserve()
        second=self.reserve(first)
        self.assertEqual(second["start"],first["end"]+1)
        self.assertEqual(second["epoch"],first["epoch"])
        self.assertEqual(self.ledger()[0],second["end"])
        with self.assertRaises(ValueError):self.reserve(first)
        self.assertEqual(self.ledger()[0],second["end"])

    def _prior_fixture(self,b):
        # This test-only synthetic file exercises DENIAL of resume. Never
        # calls actual runtime proof or production positive publish.
        boot,wall,elapsed=neg._clock();now=wall//1_000_000_000
        data=h.data({"schema":2,"deployment":b["deployment"],"generation":b["start"],"issued_at":now,"expires_at":now+TTL,
                     "services":{self.p["candidates"][0]["service_id"]:{
                          "grant_epoch":b["epoch"],"edge_groups":self.plan["bindings"][self.p["candidates"][0]["service_id"]]["edge_groups"],
                          "binding_sha256":self.plan["bindings"][self.p["candidates"][0]["service_id"]]["binding_sha256"],
                          "config_revision":self.p["candidates"][0]["config_revision"],"qbit_version":None}}})
        s={"block_sha256":h.digest(b),"phase":"ready","generation":b["start"],"head_sha256":r.sha(data),
           "boot":boot,"wall_ns":wall,"elapsed_ns":elapsed,"expires_at":now+TTL}
        self.head.write_bytes(data);self.head.chmod(0o644)
        self.cursor.write_bytes(h.data(s));self.cursor.chmod(0o600)
        return s

    def test_pending_or_changed_cursor_and_head_cannot_resume(self):
        b=self.reserve();s=self._prior_fixture(b)
        self.assertEqual(r._previous(b,self.p)[0],s)
        for change in ({"phase":"pending"},{"generation":b["end"]+1},{"head_sha256":"c"*64},{"block_sha256":"d"*64}):
            self.cursor.write_bytes(h.data(s|change))
            with self.assertRaises(ValueError):r._previous(b,self.p)
        self.cursor.write_bytes(h.data(s));self.head.write_bytes(b"wrong")
        with self.assertRaises(ValueError):r._previous(b,self.p)
        with self.host.db() as c:r.retire_block(c,self.p)
        self.assertFalse(self.head.exists());self.assertFalse(self.cursor.exists())

    def test_legacy_positive_and_changed_approved_scope_never_continue(self):
        b=self.reserve();state=self._prior_fixture(b)
        data=h.decode(self.head.read_bytes())
        raw=self.head.read_bytes()
        r._same_grant(self.p,b,self.plan,raw)
        data["schema"]=1
        self.head.write_bytes(h.data(data))
        self.cursor.write_bytes(h.data(state|{"head_sha256":r.sha(self.head.read_bytes())}))
        with self.assertRaisesRegex(ValueError,"active_head_changed"):r._previous(b,self.p)
        data["schema"]=2
        data["services"][self.p["candidates"][0]["service_id"]]["edge_groups"]=["admin"]
        self.head.write_bytes(h.data(data))
        self.cursor.write_bytes(h.data(state|{"head_sha256":r.sha(self.head.read_bytes())}))
        with self.assertRaisesRegex(ValueError,"active_head_changed"):r._same_grant(self.p,b,self.plan,self.head.read_bytes())

    def test_gap_clock_rollback_and_reboot_reject_continuation(self):
        b=self.reserve();s=self._prior_fixture(b)
        boot,wall,elapsed=s["boot"],s["wall_ns"],s["elapsed_ns"]
        for now in ((boot,wall-1,elapsed),(boot,wall+1,elapsed-1),
                    (boot,s["expires_at"]*10**9,elapsed+TTL*10**9),
                    (boot,wall+1,elapsed+3*10**9),("different",wall+1,elapsed+1)):
            with self.assertRaises(ValueError):r._continuous(s,now)

    def test_uncommitted_desired_or_bad_pin_cannot_extend(self):
        b=self.reserve()
        self.pin="e"*64
        with self.assertRaises(ValueError):self.reserve(b)
        self.assertEqual(self.ledger()[0],b["end"])
        with self.host.db() as c:
            h.process(c,self.p,fixture.req(2,verb="retire",rev=1,gs=[]))
        with self.assertRaises(ValueError):self.reserve(b)
        self.assertEqual(self.ledger()[0],b["end"])

    def test_active_batch_requires_exact_durable_highwater_and_boot(self):
        b=self.reserve()
        with self.host.db() as c:
            r._valid_block(c,self.p,b,neg._clock())
            with c:c.execute("UPDATE active_lease_ledger SET generation=generation-1")
            with self.assertRaisesRegex(ValueError,"reserved_highwater_changed"):
                r._valid_block(c,self.p,b,neg._clock())

    def test_fake_proof_object_cannot_call_positive_publisher(self):
        with self.host.db() as c:
            with self.assertRaisesRegex(ValueError,"root_runtime_required"):
                r._publish(c,self.p,self.plan,{},object(),1,self.pin,2)
        if os.geteuid()!=0:
            with self.assertRaisesRegex(ValueError,"root_only"):
                RuntimeProof(self.p,None,self.manifest,10001,10)


TTL=r.TTL
