"""On-demand coordination for one ASGI event loop. No poller or extra process."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from . import config


class Busy(Exception):
    """Work was not admitted; never a valid empty measurement."""


@dataclass(frozen=True, slots=True)
class Observation:
    state: Literal["fresh", "stale", "unavailable", "disabled", "restricted"]
    data: Any = None
    last_success: str | None = None

    def metadata(self) -> dict[str, str | None]:
        return {"state": self.state, "last_success": self.last_success}


@dataclass(frozen=True, slots=True)
class _ObservedSample:
    data: Any
    tick: float
    captured_at: str


class Coordinator:
    def __init__(self):
        self.generations: dict[str, int] = {}
        self.samples: dict[str, tuple[float, Any]] = {}
        self.observed_samples: dict[str, _ObservedSample] = {}
        self.observed_retries: dict[str, float] = {}
        self.host_jobs: dict[tuple, asyncio.Task] = {}
        self.personal_jobs: dict[tuple, asyncio.Task] = {}
        self.adapter_jobs: dict[tuple, asyncio.Task] = {}
        # Coalesce concurrent dashboard builds (for multiple tabs/listeners) without retaining ACL-sensitive data.
        self.dashboard_jobs: dict[tuple, asyncio.Task] = {}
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

    def adapter_pending(self, service_id: str, user_id: str, revision: int, adapter: str) -> bool:
        """Only report a live flight for this exact current source and account."""
        generation = self.generations.get("local-" + adapter, 0)
        task = self.adapter_jobs.get((service_id, user_id, revision, generation))
        return task is not None and not task.done()

    def invalidate_sample(self, name: str) -> None:
        self.generations[name] = self.generations.get(name, 0) + 1
        self.samples.pop(name, None)
        self.observed_samples.pop(name, None)
        self.observed_retries.pop(name, None)

    async def sample(self, name: str, read: Callable, ttl: float, default: Any, *,
                     user_id: str = "", retain_slot: bool = False):
        """Only fixed host fields are retained; personal calls coalesce by UID in flight only."""
        clock = asyncio.get_running_loop().time
        generation = self.generations.get(name, 0)
        cached = None if user_id else self.samples.get(name)
        if cached is not None and clock() - cached[0] < ttl:
            return cached[1]

        async def run():
            value = await asyncio.to_thread(read)
            if not user_id and self.generations.get(name, 0) == generation:
                self.samples[name] = (clock(), value)
            return value

        try:
            jobs = self.personal_jobs if user_id else self.host_jobs
            task = self.flight(jobs, (name, user_id, generation), run, 8)
            if retain_slot:  # Docker: the adapter permit follows the actual socket work.
                return await asyncio.shield(task)
            return await asyncio.wait_for(asyncio.shield(task), config.PANEL_COLLECTION_BUDGET)
        except Exception:
            # One failed source cannot discard the rest of a dashboard.
            # CancelledError (BaseException) still propagates to disconnected callers.
            return cached[1] if cached is not None else default

    async def observe(self, name: str, read: Callable, ttl: float, *, stale_for: float,
                      enabled: bool = True) -> Observation:
        """Serve data only in its freshness window; keep stale timestamp briefly."""
        generation = self.generations.get(name, 0)
        if not enabled:
            if name in self.observed_samples or name in self.observed_retries or ("observation", name, generation) in self.host_jobs:
                self.invalidate_sample(name)
            return Observation("disabled")
        clock = asyncio.get_running_loop().time

        def current() -> Observation:
            sample = self.observed_samples.get(name)
            if sample is not None:
                age = clock() - sample.tick
                if age < ttl:
                    return Observation("fresh", sample.data, sample.captured_at)
                if age < ttl + stale_for:
                    return Observation("stale", last_success=sample.captured_at)
                self.observed_samples.pop(name, None)
            return Observation("unavailable")

        state = current()
        if state.state == "fresh" or clock() < self.observed_retries.get(name, 0):
            return state

        async def read_once():
            try:
                value = await asyncio.to_thread(read)
            except Exception:
                value = None
            # A previous location (including its negative-cache retry) cannot
            # publish over a newer config after a late or timed-out network read.
            if self.generations.get(name, 0) != generation:
                return
            if value is None:
                self.observed_retries[name] = clock() + min(ttl, 30)
                return
            self.observed_retries.pop(name, None)
            self.observed_samples[name] = _ObservedSample(value, clock(), datetime.now(timezone.utc).isoformat())

        try:
            task = self.flight(self.host_jobs, ("observation", name, generation), read_once, 8)
            await asyncio.wait_for(asyncio.shield(task), config.PANEL_COLLECTION_BUDGET)
        except (Busy, TimeoutError):
            pass
        return current()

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
