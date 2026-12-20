import unittest

from app.rate_limit import SlidingWindowLimiter


class SlidingWindowLimiterTests(unittest.TestCase):
    def test_allows_limit_then_returns_retry_after(self):
        limiter = SlidingWindowLimiter(max_keys=4, window_seconds=10)
        self.assertTrue(limiter.allow("user", 2, now=0).allowed)
        self.assertTrue(limiter.allow("user", 2, now=1).allowed)
        blocked = limiter.allow("user", 2, now=2)
        self.assertFalse(blocked.allowed)
        self.assertGreaterEqual(blocked.retry_after, 8)

    def test_expired_events_are_reusable_and_keys_are_bounded(self):
        limiter = SlidingWindowLimiter(max_keys=2, window_seconds=10)
        limiter.allow("a", 1, now=0)
        limiter.allow("b", 1, now=0)
        limiter.allow("c", 1, now=1)
        self.assertLessEqual(len(limiter._events), 2)
        self.assertTrue(limiter.allow("a", 1, now=11).allowed)

    def test_limits_are_independent_per_key(self):
        limiter = SlidingWindowLimiter(max_keys=4, window_seconds=10)
        self.assertTrue(limiter.allow("a", 1, now=0).allowed)
        self.assertTrue(limiter.allow("b", 1, now=0).allowed)
        self.assertFalse(limiter.allow("a", 1, now=1).allowed)
        self.assertTrue(limiter.allow("b", 1, now=10).allowed)


if __name__ == "__main__":
    unittest.main()
