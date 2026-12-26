"""Aria2 observations may cover only a window of a changing list."""
import math
class WindowSample(dict):
    def __init__(self, *, partial, forgotten):
        super().__init__()
        self.crossed = set()
        self.partial = partial
        self.forgotten = forgotten


class Baseline(dict):
    """Last unfinished observations and short-lived dedup for a split-bank read."""
    crossed = frozenset()


def progress_percent(ratio):
    """Render byte progress without reporting completion from rounding."""
    if not math.isfinite(ratio):
        raise ValueError("non-finite progress")
    if ratio >= 1:
        return 100
    if ratio <= 0:
        return 0
    return min(99.9, round(ratio * 100, 1))
