"""Small in-process sliding-window limiter for expensive control-plane requests.

The panel intentionally remains single-worker and dependency-light. This limiter is
bounded, fail-closed for the selected routes, and only protects request starts; it
does not replace upstream timeouts or authorization checks.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import time
from typing import Hashable


@dataclass(frozen=True)
class LimitResult:
    allowed: bool
    retry_after: int = 0


class SlidingWindowLimiter:
    def __init__(self, *, max_keys: int = 4096, window_seconds: int = 60) -> None:
        self.max_keys = max(128, max_keys)
        self.window_seconds = max(1, window_seconds)
        self._events: dict[Hashable, deque[float]] = {}

    def allow(self, key: Hashable, limit: int, *, now: float | None = None) -> LimitResult:
        current = time.monotonic() if now is None else now
        limit = max(1, limit)
        cutoff = current - self.window_seconds
        # Remove expired keys and enforce a hard bound even if a client rotates IDs.
        expired = [stored for stored, values in self._events.items()
                   if not values or values[-1] <= cutoff]
        for stored in expired:
            self._events.pop(stored, None)
        if key not in self._events and len(self._events) >= self.max_keys:
            oldest = min(self._events, key=lambda stored: self._events[stored][-1])
            self._events.pop(oldest, None)
        events = self._events.setdefault(key, deque())
        while events and events[0] <= cutoff:
            events.popleft()
        if len(events) >= limit:
            return LimitResult(False, max(1, int(events[0] + self.window_seconds - current + 0.999)))
        events.append(current)
        return LimitResult(True)
