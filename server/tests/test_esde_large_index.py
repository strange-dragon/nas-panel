"""Offline regression: no ROMs, audio or third-party metadata."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from app.integrations import esde

class LargeIndex(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(esde.runtime_settings,"get_text",return_value=str(self.root)))
        self.addCleanup(esde._INDEX.pop,self.root,None)

    def write(self, name, rows):
        p=self.root/"gamelists"/name/"gamelist.xml"
        p.parent.mkdir(exist_ok=True,parents=True)
        p.write_text("<gameList>"+rows+"</gameList>",encoding="utf-8")
        return p

    def expire(self):
        esde._INDEX[self.root].checked-=esde._INDEX_TTL+1

    def test_8000_incremental_no_full_reparse_or_rescan(self):
        rows="".join(f"<game><name>模拟 {i:04}</name><path>./{i}.zip</path><playcount>5</playcount>"
                     f"<desc>{'合成资料'*100}</desc></game>" for i in range(8000))
        listing=self.write("fixture",rows)
        other=self.write("other","<game><name>Second</name></game>")
        (self.root/"downloaded_media/fixture/covers").mkdir(parents=True)
        self.assertGreater(listing.stat().st_size,8*1024*1024)
        with patch.object(esde,"_default_cover",wraps=esde._default_cover) as cover:
            result=esde.read_library({},"svc")
            self.assertEqual(result["state"],"healthy")
            self.assertEqual(result["counts"],{"games":8001,"played":40000})
            self.assertLessEqual(cover.call_count,102)
        with patch.object(esde,"_lists",side_effect=AssertionError("hot rescan")):
            pg=esde.catalogue_page({},"svc",1,"7999","fixture")
            self.assertEqual(pg["matched"],1)
            self.assertNotIn(str(self.root),str(pg))
        with patch.object(esde,"_gamelist",wraps=esde._gamelist) as parse:
            self.expire()
            self.assertEqual(esde.read_library()["counts"]["games"],8001)
            parse.assert_not_called()
            self.write("other","<game><name>Updated</name></game>")
            self.expire()
            self.assertEqual(esde.catalogue_page({},"svc",1,"Updated","")["matched"],1)
            self.assertEqual([c.args[1] for c in parse.call_args_list],[other])
            other.unlink()
            self.expire()
            self.assertEqual(esde.catalogue_page({},"svc",1,"Updated","")["matched"],0)
            self.assertEqual(parse.call_count,1)

    def test_partial_metadata_and_escape_do_not_create_false_counts(self):
        self.write("valid","<game><name>Visible</name></game>")
        malformed=self.write("malformed","<game><name>Truncated</name></game>")
        malformed.write_text("<!DOCTYPE gameList><gameList/>")
        other=self.enterContext(TemporaryDirectory())
        escaped=Path(other)/"outside"
        escaped.mkdir()
        (escaped/"gamelist.xml").write_text("<gameList><game><name>outside</name></game></gameList>")
        (self.root/"gamelists/out").symlink_to(escaped,target_is_directory=True)
        found=esde.read_library()
        self.assertEqual(found["state"],"partial")
        self.assertNotIn("counts",found)
        self.assertEqual([g["title"] for g in found["games"]],["Visible"])
        self.assertNotIn(other,str(found))
