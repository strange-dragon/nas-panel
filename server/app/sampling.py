"""On-demand coordination for one ASGI event loop. No poller or extra process."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from . import config


class Busy(Exception):
    """Work was not admitted; never a valid empty measurement."""


class Coordinator:
    def __init__(self):
        self.samples: dict[str, tuple[float, Any]] = {}
        self.host_jobs: dict[tuple, asyncio.Task] = {}
        self.personal_jobs: dict[tuple, asyncio.Task] = {}
        self.adapter_jobs: dict[tuple, asyncio.Task] = {}
        self.adapters = asyncio.Semaphore(3)
        self.http_slots = asyncio.Semaphore(config.UPSTREAM_CONCURRENCY)
        self.http_pacer = asyncio.Lock()
        self.http_outstanding = 0
        self.tokens = float(config.UPSTREAM_CONCURRENCY)
        self.last_refill = asyncio.get_running_loop().time()

    @staticmethod
    def flight(jobs: dict, key: tuple, start: Callable[[], Awaitable], capacity: int):
        task = jobs.get(key)
        if task is not None:
            if not task.done():
                return task
            # A caller can retry before the scheduled done callback runs.
            del jobs[key]
        if len(jobs) >= capacity:
            raise Busy
        task = asyncio.create_task(start())
        jobs[key] = task

        def done(finished):
            if jobs.get(key) is finished:
                del jobs[key]
            # A disconnected listener does not cancel another listener's work.
            if not finished.cancelled():
                finished.exception()
        task.add_done_callback(done)
        return task

    async def sample(self, name: str, read: Callable, ttl: float, default: Any, *,
                     user_id: str = "", retain_slot: bool = False):
        """Only fixed host fields are retained; personal calls coalesce by UID in flight only."""
        clock = asyncio.get_running_loop().time
        cached = None if user_id else self.samples.get(name)
        if cached is not None and clock() - cached[0] < ttl:
            return cached[1]

        async def run():
            value = await asyncio.to_thread(read)
            if not user_id:
                self.samples[name] = (clock(), value)
            return value

        try:
            jobs = self.personal_jobs if user_id else self.host_jobs
            task = self.flight(jobs, (name, user_id), run, 8)
            if retain_slot:  # Docker: the adapter permit follows the actual socket work.
                return await asyncio.shield(task)
            return await asyncio.wait_for(asyncio.shield(task), config.PANEL_COLLECTION_BUDGET)
        except Exception:
            # One failed source cannot discard the rest of a dashboard.
            # CancelledError (BaseException) still propagates to disconnected callers.
            return cached[1] if cached is not None else default

    @asynccontextmanager
    async def upstream(self):
        if self.http_outstanding >= config.UPSTREAM_CONCURRENCY + 24:
            raise Busy
        self.http_outstanding += 1
        try:
            async with self.http_slots:
                async with self.http_pacer:
                    clock = asyncio.get_running_loop().time
                    while True:
                        now = clock()
                        self.tokens = min(config.UPSTREAM_CONCURRENCY, self.tokens +
                                          (now - self.last_refill) * config.UPSTREAM_STARTS_PER_SECOND)
                        self.last_refill = now
                        if self.tokens >= 1:
                            self.tokens -= 1
                            break
                        await asyncio.sleep((1 - self.tokens) / config.UPSTREAM_STARTS_PER_SECOND)
                yield
        finally:
            self.http_outstanding -= 1


def coordinator() -> Coordinator:
    # Keep primitives with their owning loop (including isolated TestClient loops).
    # The loop and its state can be collected together at shutdown.
    loop = asyncio.get_running_loop()
    state = getattr(loop, "_nas_panel_sampling", None)
    if state is None:
        state = Coordinator()
        setattr(loop, "_nas_panel_sampling", state)
    return state
