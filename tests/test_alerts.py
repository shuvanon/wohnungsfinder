"""
tests/test_alerts.py — Tests for notifier/alerts.py (breakage alerts).
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent))

from notifier.alerts import FailureAlerter


def _alerter(threshold=3, delivered=True):
    send = MagicMock(return_value=delivered)
    return FailureAlerter(send, threshold=threshold, clock=lambda: 1_700_000_000), send


class TestFailureAlerter(unittest.TestCase):

    def test_no_alert_below_threshold(self):
        a, send = _alerter()
        self.assertIsNone(a.record(False, "Fetch failed: x"))
        self.assertIsNone(a.record(False, "Fetch failed: x"))
        send.assert_not_called()

    def test_alert_once_at_threshold(self):
        a, send = _alerter()
        events = [a.record(False, "Fetch failed: x") for _ in range(6)]
        self.assertEqual(events, [None, None, "alerted", None, None, None])
        send.assert_called_once()
        self.assertIn("3 checks in a row failed", send.call_args.args[0])

    def test_recovery_message_after_alert(self):
        a, send = _alerter()
        for _ in range(4):
            a.record(False, "Fetch failed: x")
        self.assertEqual(a.record(True), "recovered")
        self.assertEqual(send.call_count, 2)
        self.assertIn("works again", send.call_args.args[0])
        self.assertIn("4 failed checks", send.call_args.args[0])

    def test_no_recovery_message_without_alert(self):
        a, send = _alerter()
        a.record(False, "x")
        self.assertIsNone(a.record(True))
        send.assert_not_called()

    def test_success_resets_the_count(self):
        a, send = _alerter()
        a.record(False, "x"); a.record(False, "x"); a.record(True)
        a.record(False, "x"); a.record(False, "x")
        send.assert_not_called()

    def test_failed_delivery_is_retried_next_cycle(self):
        a, send = _alerter(delivered=False)
        for _ in range(3):
            a.record(False, "x")
        self.assertFalse(a.alerted)
        send.return_value = True
        self.assertEqual(a.record(False, "x"), "alerted")
        self.assertEqual(send.call_count, 2)

    def test_threshold_zero_disables(self):
        a, send = _alerter(threshold=0)
        for _ in range(10):
            a.record(False, "x")
        send.assert_not_called()

    def test_without_telegram_only_logs(self):
        a = FailureAlerter(None, threshold=1)
        with self.assertLogs("notifier.alerts", level="WARNING") as logs:
            self.assertEqual(a.record(False, "Fetch failed: down"), "alerted")
        self.assertIn("Fetch failed: down", logs.output[0])
        self.assertNotIn("<b>", logs.output[0])

    def test_reason_is_html_escaped(self):
        a, send = _alerter(threshold=1)
        a.record(False, "Fetch failed: <html> & stuff")
        self.assertIn("&lt;html&gt; &amp; stuff", send.call_args.args[0])

    def test_advice_for_layout_change(self):
        a, send = _alerter(threshold=1)
        a.record(False, "Parser returned 0 listings")
        self.assertIn("layout probably changed", send.call_args.args[0])

    def test_advice_for_rate_limit(self):
        a, send = _alerter(threshold=1)
        a.record(False, "Site asked us to slow down — 429")
        self.assertIn("interval_minutes", send.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
