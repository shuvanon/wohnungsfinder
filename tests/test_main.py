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
        outcome = self._run()
        self.assertEqual((outcome.ok, outcome.retry_after), (False, 600))
        self.assertIn("slow down", outcome.reason)

    @patch("main.parse_listings", side_effect=RateLimited("https://example.test/livewire", None))
    @patch("main.fetch_page", return_value=(MagicMock(), MagicMock(), "csrf"))
    def test_rate_limited_during_pagination(self, *_):
        outcome = self._run()
        self.assertEqual((outcome.ok, outcome.retry_after), (False, None))

    @patch("main.fetch_page", side_effect=ConnectionError("down"))
    def test_fetch_error_is_failure(self, _):
        outcome = self._run()
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, "Fetch failed: down")

    @patch("main.parse_listings", return_value=[])
    @patch("main.fetch_page", return_value=(MagicMock(), MagicMock(), "csrf"))
    def test_zero_listings_is_failure(self, *_):
        outcome = self._run()
        self.assertFalse(outcome.ok)
        self.assertIn("0 listings", outcome.reason)

    @patch("main.parse_listings", return_value=[{"url": "https://x.test/1"}])
    @patch("main.fetch_page", return_value=(MagicMock(), MagicMock(), "csrf"))
    def test_normal_cycle_ok(self, *_):
        cfg = {"scraper": {"url": "https://example.test/"}}
        store = MagicMock()
        store.find_new.return_value = []
        outcome = run_cycle(cfg, store, MagicMock(), MagicMock(), MagicMock(enabled=False), None)
        self.assertTrue(outcome.ok)



class TestHeartbeat(unittest.TestCase):

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "heartbeat.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_writes_state_with_timestamp(self):
        import json
        main.write_heartbeat(str(self.path), {"consecutive_failures": 2})
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["consecutive_failures"], 2)
        self.assertIn("updated_at", data)
        self.assertFalse(self.path.with_suffix(".tmp").exists())

    def test_unwritable_location_does_not_raise(self):
        main.write_heartbeat(str(Path(self._tmp.name) / "missing-dir" / "heartbeat.json"), {})


class TestHealthcheck(unittest.TestCase):

    def setUp(self):
        import json, os, tempfile
        self._tmp = tempfile.TemporaryDirectory()
        d = Path(self._tmp.name)
        cfg = json.loads((Path(__file__).parent.parent / "config" / "settings.json.example").read_text(encoding="utf-8"))
        (d / "settings.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.heartbeat = d / "heartbeat.json"
        self._env = patch.dict(os.environ, {"WOHNUNGSFINDER_CONFIG": str(d / "settings.json"),
                                            "WOHNUNGSFINDER_DATA_DIR": str(d)})
        self._env.start()
        sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
        import healthcheck
        self.hc = healthcheck

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_missing_heartbeat_is_unhealthy(self):
        self.assertEqual(self.hc.main(), 1)

    def test_fresh_heartbeat_is_healthy(self):
        main.write_heartbeat(str(self.heartbeat), {"consecutive_failures": 0})
        self.assertEqual(self.hc.main(), 0)

    def test_stale_heartbeat_is_unhealthy(self):
        import os, time
        main.write_heartbeat(str(self.heartbeat), {})
        old = time.time() - 3600
        os.utime(self.heartbeat, (old, old))
        self.assertEqual(self.hc.main(), 1)


if __name__ == "__main__":
    unittest.main()


class TestCommandLine(unittest.TestCase):

    @patch("main.run_forever")
    def test_no_command_runs_the_loop(self, run):
        main.main([])
        run.assert_called_once()

    @patch("main.run_forever")
    def test_run_command(self, run):
        main.main(["run"])
        run.assert_called_once()

    @patch("commands.check", return_value=1)
    def test_check_exit_code_and_flags(self, check):
        with self.assertRaises(SystemExit) as ctx:
            main.main(["check", "--skip-site"])
        self.assertEqual(ctx.exception.code, 1)
        check.assert_called_once_with(skip_site=True, skip_telegram=False)

    @patch("commands.chat_id", return_value=0)
    def test_chat_id_command(self, chat_id):
        with self.assertRaises(SystemExit) as ctx:
            main.main(["chat-id"])
        self.assertEqual(ctx.exception.code, 0)

    def test_unknown_command_is_usage_error(self):
        with patch("sys.stderr"), self.assertRaises(SystemExit) as ctx:
            main.main(["scrape"])
        self.assertEqual(ctx.exception.code, 2)

