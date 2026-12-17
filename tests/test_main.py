"""
tests/test_main.py — Tests for the main loop's pacing and cycle outcomes.
"""

import random
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent))

import main
from main import MAX_BACKOFF_SECONDS, CycleOutcome, next_sleep_seconds, run_cycle
from scraper.http import RateLimited


class _NoJitter(random.Random):
    def randint(self, a, b):
        return 0


class TestNextSleep(unittest.TestCase):

    def test_normal_wait_is_interval(self):
        self.assertEqual(next_sleep_seconds(720, 180, 0, rng=_NoJitter()), 720)

    def test_jitter_stays_in_range(self):
        rng = random.Random(1)
        for _ in range(200):
            self.assertTrue(540 <= next_sleep_seconds(720, 180, 0, rng=rng) <= 900)

    def test_first_failure_keeps_normal_wait(self):
        self.assertEqual(next_sleep_seconds(720, 180, 1, rng=_NoJitter()), 720)

    def test_backoff_doubles(self):
        self.assertEqual(next_sleep_seconds(720, 180, 2, rng=_NoJitter()), 1440)
        self.assertEqual(next_sleep_seconds(720, 180, 3, rng=_NoJitter()), 2880)

    def test_backoff_capped(self):
        self.assertEqual(next_sleep_seconds(720, 180, 10, rng=_NoJitter()), MAX_BACKOFF_SECONDS)

    def test_retry_after_is_a_lower_bound(self):
        self.assertEqual(next_sleep_seconds(720, 180, 1, retry_after=7200, rng=_NoJitter()), 7200)
        self.assertEqual(next_sleep_seconds(720, 180, 1, retry_after=30, rng=_NoJitter()), 720)

    def test_never_below_a_minute(self):
        self.assertEqual(next_sleep_seconds(10, 0, 0, rng=_NoJitter()), 60)


class TestRunCycleOutcome(unittest.TestCase):

    def _run(self):
        cfg = {"scraper": {"url": "https://example.test/", "request_timeout": 5}}
        extractor = MagicMock(enabled=False)
        return run_cycle(cfg, MagicMock(), MagicMock(), MagicMock(), extractor, None)

    @patch("main.fetch_page", side_effect=RateLimited("https://example.test/", 600))
    def test_rate_limited(self, _):
        self.assertEqual(self._run(), CycleOutcome(ok=False, retry_after=600))

    @patch("main.parse_listings", side_effect=RateLimited("https://example.test/livewire", None))
    @patch("main.fetch_page", return_value=(MagicMock(), MagicMock(), "csrf"))
    def test_rate_limited_during_pagination(self, *_):
        self.assertEqual(self._run(), CycleOutcome(ok=False, retry_after=None))

    @patch("main.fetch_page", side_effect=ConnectionError("down"))
    def test_fetch_error_is_failure(self, _):
        self.assertFalse(self._run().ok)

    @patch("main.parse_listings", return_value=[])
    @patch("main.fetch_page", return_value=(MagicMock(), MagicMock(), "csrf"))
    def test_zero_listings_is_failure(self, *_):
        self.assertFalse(self._run().ok)

    @patch("main.parse_listings", return_value=[{"url": "https://x.test/1"}])
    @patch("main.fetch_page", return_value=(MagicMock(), MagicMock(), "csrf"))
    def test_normal_cycle_ok(self, *_):
        cfg = {"scraper": {"url": "https://example.test/"}}
        store = MagicMock()
        store.find_new.return_value = []
        outcome = run_cycle(cfg, store, MagicMock(), MagicMock(), MagicMock(enabled=False), None)
        self.assertTrue(outcome.ok)


if __name__ == "__main__":
    unittest.main()
