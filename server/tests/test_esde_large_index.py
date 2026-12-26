"""Offline regression: no ROMs, audio or third-party metadata."""
import unittest
import os
import weakref
import gc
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

    def test_live_metadata_reindexes_only_changed_system_even_for_large_index(self):
        rows="".join(f"<game><name>合成 {i:04}</name><path>./{i}.zip</path>"
                     f"<desc>{'模拟资料'*100}</desc></game>" for i in range(8000))
        listing=self.write("large",rows)
        first=self.write("a","<game><name>First</name><path>./first.zip</path>"
                         "<playcount>1</playcount><lastplayed>20261220T160000</lastplayed></game>")
        self.assertGreater(listing.stat().st_size,8*1024*1024)
        before=esde.read_library()
        self.assertEqual(before["counts"]["games"],8001)
        index=esde._INDEX[self.root]
        self.assertTrue(index.watch.available, "Linux CI fixture should support inotify")
        with (patch.object(esde,"_lists",side_effect=AssertionError("not a topology change")),
              patch.object(esde,"_metadata_signature",wraps=esde._metadata_signature) as checked,
              patch.object(esde,"_gamelist",wraps=esde._gamelist) as parse):
            # Warm requests cannot enumerate directories or stat per-platform XML.
            for _ in range(3):
                self.assertEqual(esde.read_library()["last_played"]["playcount"],1)
                esde.catalogue_page({},"svc",1,"7999","large")
            checked.assert_not_called()
            parse.assert_not_called()
            # Atomic replacement with same size and mtime still changes identity.
            old_stat=first.stat()
            alternate=first.with_suffix(".new")
            alternate.write_text(first.read_text().replace(">1</playcount>",">2</playcount>").replace("20261220","20261221"))
            os.utime(alternate,ns=(old_stat.st_atime_ns,old_stat.st_mtime_ns))
            os.replace(alternate,first)
            self.assertEqual(first.stat().st_mtime_ns,old_stat.st_mtime_ns)
            after=esde.read_library()
            self.assertEqual(after["last_played"]["playcount"],2)
            self.assertEqual(after["last_played"]["lastplayed"],"20261221T160000")
            self.assertEqual(after["counts"],{"games":8001,"played":2})
            self.assertEqual([c.args[1] for c in checked.call_args_list],[first])
            self.assertEqual([c.args[1] for c in parse.call_args_list],[first])
            self.assertEqual(esde.catalogue_page({},"svc",1,"","",view="recent")["games"][0]["play_count"],2)
            self.assertEqual(esde._INDEX[self.root].checked,index.checked)
            self.assertIs(esde._INDEX[self.root].systems[listing],index.systems[listing])
            parse.assert_called_once()

    def test_missing_notifications_use_bounded_rotation_and_explicit_detail_sync(self):
        paths=[self.write(f"sys-{i}",f"<game><name>Game {i}</name><path>./{i}.zip</path>"
                          "<playcount>1</playcount><lastplayed>20261221T010000</lastplayed></game>") for i in range(5)]
        esde.read_library()
        esde._INDEX[self.root].watch.close()
        paths[-1].write_text(paths[-1].read_text().replace(">1</playcount>",">8</playcount>").replace("T010000","T020000"))
        with (patch.object(esde,"_FALLBACK_BATCH",2),
              patch.object(esde,"_lists",side_effect=AssertionError("fallback must not enumerate")),
              patch.object(esde,"_metadata_signature",wraps=esde._metadata_signature) as checked,
              patch.object(esde,"_gamelist",wraps=esde._gamelist) as parse):
            self.assertEqual(esde.read_library()["counts"]["played"],5)
            checked.assert_not_called()
            for i in range(3):
                esde._INDEX[self.root].fallback_checked -= esde._FALLBACK_INTERVAL+1
                self.assertEqual(esde.read_library()["counts"]["played"],5 if i<2 else 12)
                self.assertLessEqual(checked.call_count,2*(i+1))
            self.assertEqual([c.args[1] for c in parse.call_args_list],[paths[-1]])
            # A chosen detail must reconcile even before its next fallback slot.
            game_id=esde.read_library()["last_played"]["id"]
            paths[-1].write_text(paths[-1].read_text().replace(">8</playcount>",">9</playcount>"))
            self.assertEqual(esde.game_detail({},"svc",game_id)["play_count"],9)
            self.assertEqual(esde.read_library()["last_played"]["playcount"],9)

    def test_watch_link_write_escape_topology_and_restart(self):
        path=self.write("linked","<game><name>Linked game</name><playcount>1</playcount></game>")
        data=self.root/"metadata"/"linked.xml"
        data.parent.mkdir()
        path.rename(data)
        path.symlink_to(data)
        self.assertEqual(esde.read_library()["counts"]["played"],1)
        data.write_text(data.read_text().replace(">1<",">2<"))
        self.assertEqual(esde.read_library()["counts"]["played"],2)
        # Changing just the symlink cannot grant access to the new target.
        outside=Path(self.enterContext(TemporaryDirectory()))/"private.xml"
        outside.write_text("<gameList><game><name>Private</name></game></gameList>")
        path.unlink()
        path.symlink_to(outside)
        self.assertEqual(esde.read_library()["state"],"unavailable")
        path.unlink()
        path.symlink_to(data)
        self.assertEqual(esde.read_library()["counts"]["played"],2)
        new=self.write("new-system","<game><name>New game</name></game>")
        self.assertEqual(esde.read_library()["counts"]["games"],2)
        new.unlink()
        self.assertEqual(esde.read_library()["counts"]["games"],1)
        ref=weakref.ref(esde._INDEX[self.root].watch)
        esde._INDEX.pop(self.root)
        gc.collect()
        self.assertIsNone(ref(), "evicted index must release watch")
        self.assertEqual(esde.read_library()["counts"]["played"],2)
        self.assertNotIn(str(outside),str(esde.read_library()))

    def test_timezone_day_change_does_not_require_xml_or_metadata_rescan(self):
        import hashlib
        from datetime import datetime, timezone
        self.write("one","".join(f"<game><name>Game {i}</name><path>./{i}.zip</path>"
                               "<lastplayed>20261220T160000</lastplayed></game>" for i in range(12)))
        current=datetime(2026,12,20,18,30,tzinfo=timezone.utc)
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):
                return current.astimezone(tz)
        with patch.object(esde,"datetime",Clock):
            utc=esde.read_library({"timezone":"UTC"})
            with (patch.object(esde,"_gamelist",side_effect=AssertionError("timezone reparse")),
                  patch.object(esde,"_lists",side_effect=AssertionError("timezone enumerate")),
                  patch.object(esde,"_metadata_signature",side_effect=AssertionError("timezone stat"))):
                china=esde.read_library({"timezone":"Asia/Shanghai"})
            for result, day in ((utc,"2026-12-20"),(china,"2026-12-21")):
                expected=min(result["games"], key=lambda g:hashlib.sha256((day+g["id"]).encode()).digest())
                self.assertEqual(result["daily_pick"]["id"],expected["id"])
                self.assertEqual(result["last_played"]["lastplayed"],"20261220T160000")

    def test_notification_overflow_reconciles_without_reparsing_unchanged_files(self):
        self.write("sys","<game><name>Game</name></game>")
        self.assertEqual(esde.read_library()["counts"]["games"],1)
        watch=esde._INDEX[self.root].watch
        with (patch.object(watch,"changed",return_value=(True,set())),
              patch.object(esde,"_lists",wraps=esde._lists) as lists,
              patch.object(esde,"_gamelist",side_effect=AssertionError("unchanged file reparsed"))):
            self.assertEqual(esde.read_library()["counts"]["games"],1)
            lists.assert_called_once()
        self.assertIsNot(esde._INDEX[self.root].watch,watch)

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

    def test_visible_cover_add_replace_remove_does_not_parse_xml(self):
        listing=self.write("fixture","<game><path>./Game.zip</path><name>Cover test</name></game>")
        first=esde.read_library({},"svc")["games"][0]
        self.assertFalse(first["has_image"])
        index=esde._INDEX[self.root]
        if not index.art.watch.available:
            self.skipTest("Linux inotify unavailable")
        cover=self.root/"downloaded_media/fixture/covers/Game.png"
        with patch.object(esde,"_gamelist",side_effect=AssertionError("artwork must not reparse XML")):
            cover.parent.mkdir(parents=True)
            cover.write_bytes(b"\x89PNG\r\n\x1a\n"+"first".encode())
            created=esde.read_library({},"svc")["games"][0]
            self.assertTrue(created["has_image"])
            self.assertRegex(created["image_revision"],r"^[0-9a-f]{20}$")
            old=created["image_url"]
            temp=cover.with_suffix(".tmp")
            temp.write_bytes(b"\x89PNG\r\n\x1a\n"+"replacement".encode())
            temp.replace(cover)
            replaced=esde.read_library({},"svc")["games"][0]
            self.assertNotEqual(replaced["image_url"],old)
            cover.unlink()
            self.assertFalse(esde.read_library({},"svc")["games"][0]["has_image"])

    def test_visible_contained_cover_link_tracks_actual_destination(self):
        self.write("fixture","<game><name>Link</name><image>../../link.png</image></game>")
        target=self.root/"art/cover.png"
        target.parent.mkdir()
        target.write_bytes(b"fixture")
        (self.root/"link.png").symlink_to(target)
        first=esde.read_library({},"svc")["games"][0]
        if not esde._INDEX[self.root].art.watch.available:
            self.skipTest("Linux inotify unavailable")
        self.assertTrue(first["has_image"])
        with patch.object(esde,"_gamelist",side_effect=AssertionError("cover cannot trigger parse")):
            target.write_bytes(b"changed fixture data")
            self.assertNotEqual(esde.read_library({},"svc")["games"][0]["image_url"],first["image_url"])

    def test_derived_views_reuse_and_bound_effective_days(self):
        import hashlib
        listing=self.write("one","".join(
            f"<game><name>Game {i:03}</name><path>./{i}.zip</path>"
            f"<playcount>{i%3}</playcount><lastplayed>202612{i%24+1:02}T160000</lastplayed></game>"
            for i in range(160)))
        with patch.object(esde,"_daily_date",return_value="2026-12-20") as day:
            before=esde.read_library({}, "svc1")
            index=esde._INDEX[self.root]
            views=index.views
            expected=sorted(index.games,key=lambda g:(g["playcount"],g["lastplayed"]),reverse=True)[:100]
            self.assertEqual([g["id"] for g in before["games"]],[g["id"] for g in expected])
            old_summary=views._summary
            expected_recent=sorted(index.games,key=lambda g:g["lastplayed"],reverse=True)
            self.assertEqual([g["id"] for g in esde.catalogue_page({}, "svc1",1,"","",view="recent")["games"]],
                             [g["id"] for g in expected_recent[:24]])
            old_recent=views._recent
            picked=before["daily_pick"]["id"]
            with patch.object(esde,"nlargest",side_effect=AssertionError("repeat summary sorting")), \
                 patch.object(esde.hashlib,"sha256",side_effect=AssertionError("repeat daily hashing")):
                # No metadata change: identical data even with different service and favorites.
                after=esde.read_library({},"svc2")
                self.assertEqual(after["daily_pick"]["id"],picked)
                one=index.games[0]["id"]
                two=index.games[1]["id"]
                a=esde.catalogue_page({},"svc1",1,"","",view="favorites",favorites=frozenset({one}))
                b=esde.catalogue_page({},"svc2",1,"","",view="favorites",favorites=frozenset({two}))
                self.assertEqual([g["id"] for g in a["games"]],[one])
                self.assertEqual([g["id"] for g in b["games"]],[two])
                esde.catalogue_page({},"svc2",2,"","",view="recent")
                self.assertIs(views._recent,old_recent)
                self.expire()
                esde.read_library()
                self.assertIs(esde._INDEX[self.root].views,views)
                self.assertIs(views._summary,old_summary)
            for d in range(21,28):
                day.return_value=f"2026-12-{d}"
                answer=esde.read_library()
                expected=min(index.games,key=lambda g:hashlib.sha256((day.return_value+g["id"]).encode()).digest())
                self.assertEqual(answer["daily_pick"]["id"],expected["id"])
                self.assertLessEqual(len(views._daily),4)
            listing.write_text(listing.read_text().replace("<playcount>0</playcount>","<playcount>99</playcount>",1))
            self.expire()
            changed=esde.read_library()
            self.assertIsNot(esde._INDEX[self.root].views,views)
            self.assertEqual(changed["games"][0]["playcount"],99)
            self.assertEqual(changed["counts"]["played"],before["counts"]["played"]+99)
