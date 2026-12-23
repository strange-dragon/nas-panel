import unittest
from unittest.mock import patch
from app.integrations import media_import as m

class MediaImport(unittest.TestCase):
    def test_paths_are_exact_lexical_and_media_only(self):
        mapping=m.validate_mapping({"jellyfin_id":"service-1","download_root":"/download","library_root":"/media"})
        for invalid in ("/downloaded/a.mp4","/download/../a.mp4","/download/note.txt","/download//a.mkv",
                        "/download/folder\\a.mkv","/download","/download/a.mkv\n"):
            self.assertIsNone(m.mapped_file(mapping,invalid))
        self.assertEqual(m.mapped_file(mapping,"/download/a.mkv"),"/media/a.mkv")
        self.assertEqual(m.qb_files(mapping,"/download/",[{"name":"foo/movie.mkv","progress":1},
            {"name":"same.mp4","progress":0.99},{"name":"/movie.mkv","progress":1}]),{"/media/foo/movie.mkv"})
        self.assertEqual(m.aria_files(mapping,{"status":"complete","files":[
            {"path":"/download/complete.mkv","length":"10","completedLength":"10","selected":"true"},
            {"path":"/download/partial.mkv","length":"10","completedLength":"9","selected":"true"},
            {"path":"/download/skip.mkv","length":"10","completedLength":"10","selected":"false"}]}),{"/media/complete.mkv"})
        self.assertFalse(m.aria_files(mapping,{"status":"active","files":[]}))
        for bad in ("/","/download/","/download/..","relative"):
            with self.assertRaises(ValueError):
                m.validate_mapping({**mapping,"download_root":bad})

    def test_cursor_memory_budget_and_fair_nondivisible_pages(self):
        from collections import Counter, OrderedDict
        with patch.object(m,"_CAPACITY",8), patch.object(m,"_cursors",OrderedDict()):
            candidates = [(i,f"row-{i}") for i in range(19)]
            counts = Counter()
            for _ in range(190):
                s=m.ImportScan("one",("s",0,20))
                s.select(candidates)
                counts.update(s.chosen)
            self.assertEqual(len(counts),19)
            self.assertEqual(set(counts.values()),{40})
            for i in range(1000):
                s=m.ImportScan(str(i),("s",0,20))
                s.select(candidates)
            self.assertEqual(len(m._cursors),8)
            self.assertTrue(all(len(k)==64 and type(v)==int for k,v in m._cursors.items()))
