import unittest
from collections import OrderedDict
from unittest.mock import patch
from app.integrations import media_index as m


class MediaIndexTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_scopes_pages_absolute_expiry_and_unfinished_rotation(self):
        clock=100
        with patch.object(m,"_indices",OrderedDict()),patch.object(m,"monotonic",side_effect=lambda:clock),patch.multiple(m,SCOPES=2,PAGE_LIMIT=2,GLOBAL_PAGES=3,TTL=15,REFRESH_AFTER=10):
            calls=[]
            async def read(offsets):
                calls.extend(offsets)
                return {n:({str(n)},n<900,1) for n in offsets if n<=900}
            checks=[]
            def check():checks.append(1)
            def fingerprint(s):return s.encode()
            x=m.enter("scope-x")
            self.assertIsNone(m.enter("scope-x"))
            await m.refresh("scope-x",x,read,fingerprint,check,page_size=100)
            self.assertEqual(calls,[0,100,200,300])
            self.assertEqual(list(x.pages),[200,300]);self.assertEqual(x.next_offset,400)
            self.assertEqual(m.candidate(x,{b"200":1}),(200,b"200",1))
            x.busy=False
            y=m.enter("scope-y")
            await m.refresh("scope-y",y,read,fingerprint,check,page_size=100)
            self.assertEqual(sum(len(i.pages) for i in m._indices.values()),3)
            self.assertEqual(x.next_offset,400)
            self.assertEqual(m.candidate(y,{b"300":1}),(300,b"300",1))
            # Merely touching candidate does not extend its age.
            clock+=14;self.assertIsNotNone(m.candidate(y,{b"300":1}))
            clock+=1;self.assertIsNone(m.candidate(y,{b"300":1}))
            y.busy=False
            x=m.enter("scope-x")
            await m.refresh("scope-x",x,read,fingerprint,check,page_size=100)
            self.assertEqual(calls[-4:],[400,500,600,700])
            self.assertEqual(x.next_offset,800)
            x.busy=False
            x=m.enter("scope-x")
            await m.refresh("scope-x",x,read,fingerprint,check,page_size=100)
            self.assertEqual(x.next_offset,0);self.assertIsNotNone(x.finished)
            before=list(calls)
            await m.refresh("scope-x",x,read,fingerprint,check,page_size=100)
            self.assertEqual(before,calls)
            x.busy=False
            z=m.enter("scope-z")
            self.assertEqual(set(m._indices),{"scope-x","scope-z"})
            self.assertFalse(z.pages)

    async def test_scope_auth_failure_and_repeated_bad_page_do_not_create_evidence_or_starve_tail(self):
        with patch.object(m,"_indices",OrderedDict()):
            idx=m.enter("scope")
            async def read(offsets):
                return {n:({str(n)},True,1) for n in offsets}
            def check():pass
            def fp(s):return s.encode()
            await m.refresh("scope",idx,read,fp,check,page_size=100)
            self.assertTrue(idx.pages);self.assertEqual(idx.next_offset,400)
            async def denied(offsets):raise m.ScopeUnavailable()
            await m.refresh("scope",idx,denied,fp,check,page_size=100)
            self.assertFalse(idx.pages);self.assertEqual(idx.next_offset,0)
            async def failed(offsets):return {}
            await m.refresh("scope",idx,failed,fp,check,page_size=100)
            self.assertEqual(idx.next_offset,0)
            await m.refresh("scope",idx,failed,fp,check,page_size=100)
            self.assertEqual(idx.next_offset,100)
            await m.refresh("scope",idx,read,fp,check,page_size=100)
            self.assertIn(100,idx.pages)
            self.assertIsNone(m.candidate(idx,{b"0":0}))

    async def test_fresh_foreground_page_fences_overlapping_stale_index_response(self):
        with patch.object(m,"_indices",OrderedDict()):
            idx=m.enter("scope")
            def fp(path):return path.encode()
            async def initial(offsets):
                return {off:({"old"},True,1) for off in offsets}
            def check():pass
            await m.refresh("scope",idx,initial,fp,check,page_size=100)
            idx.next_offset=0
            async def stale(offsets):
                m.foreground_pages("scope",m.foreground_ticket("scope"),{0:({"new"},True,1)},fp)
                return {off:({"old"},True,1) for off in offsets}
            await m.refresh("scope",idx,stale,fp,check,page_size=100)
            self.assertEqual(idx.pages[0][1],{b"new"})
            self.assertEqual(m.candidate(idx,{b"new":1}),(0,b"new",1))
            self.assertEqual(idx.next_offset,0)  # refresh retries rather than skipping
            older=m.foreground_ticket("scope");newer=m.foreground_ticket("scope")
            m.foreground_pages("scope",newer,{0:({"newest"},True,1)},fp)
            m.foreground_pages("scope",older,{0:({"oldest"},True,1)},fp)
            self.assertEqual(idx.pages[0][1],{b"newest"})
