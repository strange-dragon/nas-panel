"""Aria2 observations may cover only a window of a changing list."""
class WindowSample(dict):
    def __init__(self, *, partial, forgotten):
        super().__init__()
        self.crossed = set()
        self.partial = partial
        self.forgotten = forgotten


class Baseline(dict):
    """Last unfinished observations and short-lived dedup for a split-bank read."""
    crossed = frozenset()
