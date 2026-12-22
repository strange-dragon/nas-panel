"""Fixed China-standard civil day, request/cache fencing and per-account consent.
The upstream HTTP is synthetic. No user birth information or real provider is used.
"""
import asyncio
import threading
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import httpx
from app import sampling
from app.collectors import ziwei
from app.integrations import store, upstream

# Jan 1 boundary in the chart calendar while a UTC host is still in December.
BEFORE = datetime(2026, 12, 31, 15, 59, 59, 999999, tzinfo=timezone.utc)
AFTER = datetime(2026, 12, 31, 16, 0, tzinfo=timezone.utc)
BASE = 'https://chart.internal.test'
PROFILE = {'date': '2001-3-4', 'hour': 4, 'gender': '女', 'sihua': 'feixing', 'configured': True}


class ChartDayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = BEFORE
        self.cache = {}
        self.enterContext(patch.object(ziwei, '_cache', self.cache))
        clock = self.enterContext(patch.object(ziwei, 'datetime'))
        # Deliberately return the UTC-host day if the collector forgets to
        # request the chart timezone. No dependence on the real runner clock.
        clock.now.side_effect = lambda tz=None: self.now.astimezone(tz) if tz else self.now.replace(tzinfo=None)
        self.profiles = {'a': dict(PROFILE), 'b': {**PROFILE, 'date': '2002-4-5'}}
        self.enterContext(patch.object(ziwei.profile, 'load', side_effect=lambda uid: dict(self.profiles[uid])))
        self.requests = []
        self.cross_midnight = False
        self.reply_day = None
        self.state = sampling.Coordinator()
        self.enterContext(patch.object(ziwei.config, 'PANEL_COLLECTION_BUDGET', 10))

    def reply(self, request):
        self.assertEqual(request.url.path, '/api/daily')
        params = request.url.params
        self.requests.append((params['date'], params['targetDate']))
        if self.cross_midnight:
            self.now = AFTER
        return httpx.Response(200, json={'ok':True, 'data':{
            'chart':{'target_date':self.reply_day or params['targetDate']}, 'daily':{'sign':'fixture'},
            'meta':{'limitations':['synthetic test only']}}})

    def setup_legacy(self):
        self.enterContext(patch.object(ziwei.config, 'ZIWEI_API', BASE))
        client = httpx.Client
        self.enterContext(patch.object(ziwei.httpx, 'Client',
                         side_effect=lambda **kw: client(transport=httpx.MockTransport(self.reply), **kw)))

    def setup_registry(self):
        self.enterContext(patch.object(ziwei.config, 'ZIWEI_API', ''))
        svc = {'id':'chart','revision':5,'adapter_id':'ziwei','base_url':BASE,'visibility':'members'}
        self.enterContext(patch.object(store, 'get_service', side_effect=lambda sid: svc if sid=='chart' else None))
        async def client(base, **kw):
            self.assertEqual(base,BASE);self.assertTrue(kw['credentials'])
            return httpx.AsyncClient(transport=httpx.MockTransport(self.reply),follow_redirects=False)
        self.enterContext(patch.object(upstream, 'upstream_client', side_effect=client))
        self.consent('a')

    def consent(self, uid):
        self.profiles[uid].update(provider_mode='registered',provider_id='chart',provider_revision=5)

    async def read(self,uid='a'):
        return await ziwei.read_for_user({'id':uid, 'role':'member'}, self.state, registered_available=True)

    async def test_offset_does_not_depend_on_host_timezone(self):
        self.assertEqual(ziwei._BEIJING.utcoffset(None), timedelta(hours=8))
        self.assertEqual(ziwei._chart_day(), '2026-12-31')
        self.now=AFTER
        self.assertEqual(ziwei._chart_day(), '2027-01-01')

    async def test_legacy_cache_expires_at_beijing_midnight_not_utc_midnight(self):
        self.setup_legacy()
        self.assertEqual((await self.read())[1]['date'],'2026-12-31')
        self.now=AFTER
        self.assertEqual((await self.read())[1]['date'],'2027-01-01')
        self.assertEqual((await self.read())[1]['date'],'2027-01-01')
        self.assertEqual([d for _,d in self.requests], ['2026-12-31','2027-01-01'])

    async def test_legacy_inflight_and_wrong_response_day_never_return_yesterday(self):
        self.setup_legacy();self.cross_midnight=True
        self.assertEqual(await self.read(), ('unavailable', None));self.assertNotIn('a',self.cache)
        self.cross_midnight=False;self.reply_day='2026-12-31'
        self.assertEqual(await self.read(), ('unavailable', None))
        self.assertEqual(self.cache['a']['result'], ('unavailable',None))

    async def test_registered_day_cache_two_users_and_explicit_consent(self):
        self.setup_registry()
        self.assertEqual(await self.read('b'), ('provider_required',None))
        self.assertFalse(self.requests)
        self.assertEqual((await self.read())[1]['date'],'2026-12-31')
        self.now=AFTER
        new=await self.read();self.assertEqual(new[1]['date'],'2027-01-01');self.assertEqual(await self.read(),new)
        self.assertEqual(await self.read('b'), ('provider_required',None))
        self.consent('b')
        self.assertEqual((await self.read('b'))[1]['date'],'2027-01-01')
        self.assertEqual(self.requests,[(PROFILE['date'],'2026-12-31'),(PROFILE['date'],'2027-01-01'),('2002-4-5','2027-01-01')])
        self.assertEqual(set(self.cache), {'a','b'})

    async def test_registered_midnight_inflight_is_not_loss_of_consent(self):
        self.setup_registry();self.cross_midnight=True
        self.assertEqual(await self.read(),('unavailable',None));self.assertNotIn('a',self.cache)
        self.cross_midnight=False
        self.assertEqual((await self.read())[1]['date'],'2027-01-01')
        self.assertEqual([d for _,d in self.requests],['2026-12-31','2027-01-01'])

    async def test_registered_wrong_provider_response_day_rejected(self):
        self.setup_registry();self.now=AFTER;self.reply_day='2026-12-31'
        self.assertEqual(await self.read(),('unavailable',None))
        self.assertEqual(self.cache['a']['result'], ('unavailable',None))

    async def test_new_day_reader_does_not_join_old_deployment_flight(self):
        entered, release = asyncio.Event(), threading.Event()
        loop, reply = asyncio.get_running_loop(), self.reply
        def delayed(req):
            if req.url.params['targetDate'] == '2026-12-31':
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(8):raise AssertionError('old-day read did not finish')
            return reply(req)
        self.reply = delayed
        self.setup_legacy()
        old = asyncio.create_task(self.read())
        try:
            await asyncio.wait_for(entered.wait(), 4)
            self.now = AFTER
            self.assertEqual((await asyncio.wait_for(self.read(), 4))[1]['date'], '2027-01-01')
        finally:
            release.set()
            previous = await old
        self.assertEqual(previous, ('unavailable', None))
        self.assertEqual(self.cache['a']['result'][1]['date'], '2027-01-01')

    async def check_cache_lock_boundary(self, registered):
        if registered: self.setup_registry()
        else: self.setup_legacy()
        real_lock = ziwei._cache_lock
        owner = self
        class MidnightAtLock:
            def __init__(self,n):self.remaining = n
            def __enter__(self):
                real_lock.acquire()
                self.remaining -= 1
                if self.remaining == 0:owner.now = AFTER
            def __exit__(self,*_):real_lock.release()
        async def collect():
            if registered:return await self.read()
            return await asyncio.to_thread(ziwei.read_ziwei, 'a')
        # Day changed while waiting to read an otherwise valid cached result.
        self.assertEqual((await collect())[1]['date'], '2026-12-31')
        with patch.object(ziwei, '_cache_lock', MidnightAtLock(1)):
            self.assertEqual(await collect(), ('unavailable',None))
        self.assertEqual((await collect())[1]['date'], '2027-01-01')
        # Day changed waiting to commit a just-validated upstream result.
        self.cache.clear();self.now = BEFORE
        with patch.object(ziwei, '_cache_lock', MidnightAtLock(2)):
            self.assertEqual(await collect(), ('unavailable',None))
        self.assertNotIn('a', self.cache)

    async def test_legacy_cache_hit_and_commit_held_until_midnight(self):
        await self.check_cache_lock_boundary(False)

    async def test_registered_cache_hit_and_commit_held_until_midnight(self):
        await self.check_cache_lock_boundary(True)
