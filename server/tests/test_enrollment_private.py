"""Negative-only local tests; actual positive writes require real HAProxy."""
import unittest
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch
from app import enrollment_host as h
import test_host_enrollment as fixture
from app import enrollment_private as n, enrollment_runtime as rt, enrollment_active as neg

HEADER=f"# table: {rt.RELAY_TABLE}, type: string, size:1, used:"
ROw="0xabcde: key=reviewed use=0 exp=54999 shard=0 gpt0=1790000000 gpc0=1"

class TableTest(unittest.TestCase):
    def test_real_shape_with_optional_numeric_shard(self):
        self.assertIsNone(n.parse_table(HEADER+"0\n"))
        want={"use":0,"exp":54999,"shard":0,"gpt0":1790000000,"gpc0":1}
        self.assertEqual(n.parse_table(HEADER+"1\n"+ROw+"\n"),want)
        self.assertEqual(n.parse_table(HEADER+"1\n"+ROw.replace(" shard=0","")),{k:v for k,v in want.items() if k!="shard"})

    def test_invalid_or_unbounded_table_cannot_be_used(self):
        for bad in ("",HEADER+"1",HEADER+"0\n"+ROw,
                    HEADER+"1\n"+ROw.replace("exp=54999","exp=55001"),
                    HEADER+"1\n"+ROw.replace("gpc0=1","gpc0=2"),
                    HEADER+"1\n"+ROw.replace("gpt0=1790000000","gpt0=4294967296"),
                    HEADER+"1\n"+ROw.replace("key=reviewed","key=else"),
                    HEADER+"1\n"+ROw+" exp=1",
                    HEADER+"1\n"+ROw+"\n"+ROw,
                    HEADER.replace("size:1","size:2")+"1\n"+ROw):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError,"private_table_readback"):n.parse_table(bad)

    def test_strict_no_caller_supplied_positive_authority(self):
        with self.assertRaisesRegex(ValueError,"root_runtime_required"):
            n.open_with_proof(None,None,None,None,object(),1,b"")

class AutoLineageTest(unittest.TestCase):
    def test_pending_expired_changed_or_disarmed_scope_cannot_continue(self):
        # Synthetic read-only metadata is NEVER a positive runtime proof.
        # It exercises only the pre-poll guard; no worker or issuance call.
        with sqlite3.connect(":memory:") as con, TemporaryDirectory() as tmp:
            p=fixture.policy();h.schema(con,p)
            boot,wall,elapsed=neg._clock()
            s={"phase":"ready","policy_sha256":h.digest(p),"deployment":p["deployment"],"boot":boot,
               "desired_generation":0,"plan_sha256":"a"*64,"runtime_key":"b"*64,
               "manifest_sha256":"c"*64,"runtime_pin":"d"*64}
            cursor=Path(tmp)/"current.json"
            state={"phase":"ready","scope_sha256":h.digest(s),"boot":boot,"wall_ns":wall,
                   "elapsed_ns":elapsed,"expires_at":wall//10**9+55}
            n._save(con,s)
            def read(path,uid,mode,limit):
                self.assertEqual(path,cursor)
                return cursor.read_bytes()
            with patch.object(n,"CURRENT",cursor),patch.object(n,"file_bytes",side_effect=read):
                cursor.write_bytes(h.data(state))
                self.assertEqual(n.lineage(con,p),(s,state))
                for change in ({"phase":"pending"},{"scope_sha256":"e"*64},{"expires_at":wall//10**9}):
                    cursor.write_bytes(h.data(state|change))
                    with self.assertRaises(ValueError):n.lineage(con,p)
                cursor.write_bytes(h.data(state))
                n._save(con,s|{"phase":"disabled"})
                with self.assertRaises(ValueError):n.lineage(con,p)
                n._save(con,s)
                with con:con.execute("UPDATE authority SET generation=1")
                with self.assertRaises(ValueError):n.lineage(con,p)

if __name__=="__main__":unittest.main()
