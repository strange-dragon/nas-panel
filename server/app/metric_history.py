"""One background sampler for the supported single ASGI worker; optional bounded activity observation."""
from __future__ import annotations

import asyncio
from contextlib import closing
import logging
from pathlib import Path
import sqlite3
import time
from time import monotonic

from . import config, runtime_settings
from .collectors.system import RateCounters
from .collectors import host_file

PERIOD = 60
RETENTION = 7 * 86400
FLUSH_INTERVAL = 15 * 60
WINDOWS = {"1H": (3600, 60), "24H": (86400, 144), "7D": (RETENTION, 168)}
_SCHEMA = """CREATE TABLE IF NOT EXISTS host_metric_minutes (
    minute INTEGER PRIMARY KEY, at INTEGER NOT NULL, cpu INTEGER, down REAL)"""
Row = tuple[int, int | float | None, float | None]
log = logging.getLogger(__name__)


class MetricHistory:
    def __init__(self, path: Path, *, maintenance=None, observation=None):
        self.path = path
        self.host_path = config.HOST_METRICS_FILE
        self.scope = "host_snapshot" if self.host_path else "panel_runtime"
        self.table = "nas_host_snapshot_minutes" if self.host_path else "host_metric_minutes"
        self.maintenance = maintenance
        self.observation = observation
        self.rows: dict[int, Row] = {}
        self.pending: dict[int, Row] = {}
        self.cache = {}
        self.counters: RateCounters | None = None
        self.last_tick: float | None = None
        self.next_flush = monotonic() + FLUSH_INTERVAL
        self.next_restore = 0.0
        self.loaded = False
        self.durable = True
        self.prune_at: int | None = None
        self.last_wall: int | None = None
        self.stop = asyncio.Event()

    def _read(self, now: int):
        # Startup reading never initializes a table, changes schema, or touches other rows.
        uri = f"{self.path.absolute().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.25)) as db:
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (self.table,)).fetchone():
                return [], False
            bounds = ((now - RETENTION) // PERIOD, now // PERIOD)
            rows = db.execute(f"SELECT at,cpu,down FROM {self.table} WHERE minute BETWEEN ? AND ? "
                              "AND at BETWEEN ? AND ? ORDER BY minute LIMIT ?", (*bounds, now - RETENTION, now,
                                                                                  RETENTION // PERIOD + 1)).fetchall()
            stale = db.execute(f"SELECT 1 FROM {self.table} WHERE minute < ? OR minute > ? LIMIT 1",
                               bounds).fetchone() is not None
            return rows, stale

    async def restore(self, now: int):
        try:
            rows, stale = await asyncio.to_thread(self._read, now)
        except (OSError, sqlite3.Error):
            self.durable = False
            self.next_restore = monotonic() + FLUSH_INTERVAL
            log.warning("Metric history could not be read; continuing in memory")
            return
        self.rows = {**{r[0] // PERIOD: tuple(r) for r in rows}, **self.rows}
        self.cache.clear()
        self.loaded = True
        if not self.pending:
            self.durable = True
        self.prune_at = now if stale else (min((r[0] for r in rows), default=now) + RETENTION + 1 if rows else None)

    def record(self, now: int, cpu: int | float | None, down: float | None):
        if cpu is None and down is None:
            return
        row = (now, cpu, down)
        self.rows[now // PERIOD] = self.pending[now // PERIOD] = row
        self.cache.clear()

    def _trim(self, now: int):
        # Bound RAM even when the disk has been unavailable for weeks, or wall time jumps.
        if self.last_wall is not None and now < self.last_wall:
            self.prune_at = now
        if self.rows and (len(self.rows) > RETENTION // PERIOD + 1 or
                          self.last_wall is None or now < self.last_wall or
                          self.prune_at is not None and now >= self.prune_at):
            self.rows = {k: r for k, r in self.rows.items() if now - RETENTION <= r[0] <= now}
            self.pending = {k: r for k, r in self.pending.items() if k in self.rows}
            self.cache.clear()
        self.last_wall = now

    def _write(self, now: int, rows: list[Row]):
        with closing(sqlite3.connect(str(self.path), timeout=.25)) as db, db:
            db.execute(_SCHEMA.replace("host_metric_minutes",self.table))
            db.execute(f"DELETE FROM {self.table} WHERE minute < ? OR minute > ?",
                       ((now - RETENTION) // PERIOD, now // PERIOD))
            db.executemany(f"INSERT OR REPLACE INTO {self.table} VALUES (?,?,?,?)",
                           ((at // PERIOD, at, cpu, down) for at, cpu, down in rows))
            first = db.execute(f"SELECT at FROM {self.table} ORDER BY minute LIMIT 1").fetchone()
        return first[0] + RETENTION + PERIOD if first else None

    async def flush(self, now: int):
        self._trim(now)
        if not self.pending and (self.prune_at is None or self.prune_at > now):
            return
        batch = list(self.pending.values())
        try:
            self.prune_at = await asyncio.to_thread(self._write, now, batch)
        except (OSError, sqlite3.Error):
            self.durable = False
            log.warning("Metric history could not be saved; retaining bounded in-memory data")
            return
        # The sole writer awaits each flush before the next sample.
        self.pending.clear()
        self.durable = True

    @staticmethod
    def _sample(counters):
        cpu, net = counters.read_cpu(), counters.read_net()
        return cpu, net["down"] if net else None

    async def tick(self):
        tick, now = monotonic(), int(time.time())
        if not self.loaded and tick >= self.next_restore:
            await self.restore(now)
        wall_gap = now - self.last_wall if self.last_wall is not None else 0
        self._trim(now)
        if runtime_settings.get_bool("METRICS_HISTORY_ENABLE", config.METRICS_HISTORY_ENABLE):
            if self.host_path:
                doc=await asyncio.to_thread(host_file.read,self.host_path)
                # Export timestamps, not read timestamps. Do not duplicate a
                # sample or fill blocked collector minutes with local data.
                if doc is not None and 0<=now-doc["sampled_at"]<=180:
                    at=doc["sampled_at"]
                    prev=self.rows.get(at//PERIOD)
                    if not prev or prev[0]<at:
                        net=doc["network"]
                        self.record(at,doc["cpu"],net[0]/1048576 if net is not None else None)
            else:
                # First read and recovery after long suspension seed fresh baselines. Never assign
                # a multi-hour average to the instant when the machine woke.
                if (self.counters is None or self.last_tick is None or tick - self.last_tick > 1.6 * PERIOD
                        or not 0 <= wall_gap <= 1.6 * PERIOD):
                    self.counters = RateCounters()
                self.last_tick = tick
                cpu, net = await asyncio.to_thread(self._sample, self.counters)
                self.record(now, cpu, net)
        else:
            self.counters = self.last_tick = None
        if self.observation is not None:
            await self.observation()
        if tick >= self.next_flush:
            self.next_flush = tick + FLUSH_INTERVAL
            await self.flush(now)
            if self.maintenance is not None:
                await self.maintenance(now)

    async def run(self):
        # No catch-up loop after a suspend, missed interval or slow I/O.
        while not self.stop.is_set():
            await self.tick()
            try:
                await asyncio.wait_for(self.stop.wait(), PERIOD)
            except TimeoutError:
                pass
        now = int(time.time())
        await self.flush(now)
        if self.maintenance is not None:
            await self.maintenance(now)

    def query(self, window: str, now: int | None = None):
        seconds, count = WINDOWS[window]
        now = int(time.time()) if now is None else now
        key = (window, now, self.durable)
        if key in self.cache:
            return self.cache[key]
        rows = [row for row in self.rows.values() if now - seconds < row[0] <= now]
        width = seconds // count
        result = {"scope":self.scope,"window": window, "capturedAt": max((r[0] for r in rows), default=None),
                  "sampleCount": len(rows), "state": "fresh" if rows else "unavailable",
                  "bucketSeconds": width, "storageState": "ok" if self.durable else "memory_only",
                  "bins": {}, "stats": {}}
        for i, name in enumerate(("cpu", "net"), 1):
            sums, counts = [0.] * count, [0] * count
            total, peak, seen = 0., None, 0
            for row in rows:
                if (value := row[i]) is None:
                    continue
                index = count - 1 - (now - row[0]) // width
                sums[index] += value
                counts[index] += 1
                total += value
                peak = value if peak is None else max(peak, value)
                seen += 1
            bins = [round(s / n, 2) if n else None for s, n in zip(sums, counts)]
            result["bins"][name] = bins
            result[name] = [v for v in bins if v is not None]  # legacy clients
            result["stats"][name] = {"avg": round(total / seen, 2) if seen else None, "peak": peak}
        if len(self.cache) >= len(WINDOWS):
            self.cache.clear()
        self.cache[key] = result
        return result
