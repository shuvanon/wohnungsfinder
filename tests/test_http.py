"""
tests/test_http.py — Tests for scraper/http.py and how the fetchers use it.

All HTTP is mocked.
"""

import email.utils
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent))

from scraper import detail_fetcher, fetcher
from scraper.http import (
    HEADERS, MAX_RETRY_AFTER_SECONDS, USER_AGENT, RateLimited,
    raise_if_rate_limited, retry_after_seconds,
)
from version import PROJECT_URL, __version__


def _resp(status=200, headers=None, text="<html></html>"):
    r = MagicMock()
    r.status_code = status
    r.headers = headers or {}
    r.text = text
    r.ok = status < 400
    if status >= 400:
        import requests
        r.raise_for_status.side_effect = requests.HTTPError(f"{status}")
    return r


class TestUserAgent(unittest.TestCase):

    def test_user_agent_is_honest_and_versioned(self):
        self.assertEqual(USER_AGENT, f"wohnungsfinder/{__version__} (+{PROJECT_URL})")
        self.assertNotIn("Mozilla", USER_AGENT)
        self.assertEqual(HEADERS["User-Agent"], USER_AGENT)

    @patch("scraper.fetcher.requests.Session.get")
    def test_fetch_page_sends_user_agent(self, mock_get):
        mock_get.return_value = _resp(200)
        _, session, _ = fetcher.fetch_page("https://example.test/")
        self.assertEqual(session.headers["User-Agent"], USER_AGENT)

    @patch("scraper.detail_fetcher.requests.get")
    def test_detail_fetch_sends_user_agent(self, mock_get):
        mock_get.return_value = _resp(200, text="<p>hi</p>")
        detail_fetcher.fetch_detail_text("https://landlord.test/1")
        self.assertEqual(mock_get.call_args.kwargs["headers"]["User-Agent"], USER_AGENT)


class TestRetryAfter(unittest.TestCase):

    def test_seconds(self):
        self.assertEqual(retry_after_seconds(_resp(429, {"Retry-After": "120"})), 120)

    def test_http_date(self):
        now = 1_800_000_000
        date = email.utils.formatdate(now + 300, usegmt=True)
        self.assertEqual(retry_after_seconds(_resp(429, {"Retry-After": date}), now=now), 300)

    def test_past_date_is_zero(self):
        now = 1_800_000_000
        date = email.utils.formatdate(now - 300, usegmt=True)
        self.assertEqual(retry_after_seconds(_resp(429, {"Retry-After": date}), now=now), 0)

    def test_missing_or_garbage(self):
        self.assertIsNone(retry_after_seconds(_resp(429)))
        self.assertIsNone(retry_after_seconds(_resp(429, {"Retry-After": "soon"})))

    def test_capped(self):
        self.assertEqual(retry_after_seconds(_resp(429, {"Retry-After": "9999999"})), MAX_RETRY_AFTER_SECONDS)


class TestRaiseIfRateLimited(unittest.TestCase):

    def test_429_raises_with_retry_after(self):
        with self.assertRaises(RateLimited) as ctx:
            raise_if_rate_limited(_resp(429, {"Retry-After": "60"}), "https://x.test")
        self.assertEqual(ctx.exception.retry_after, 60)

    def test_429_without_header(self):
        with self.assertRaises(RateLimited) as ctx:
            raise_if_rate_limited(_resp(429), "https://x.test")
        self.assertIsNone(ctx.exception.retry_after)

    def test_503_with_retry_after_raises(self):
        with self.assertRaises(RateLimited):
            raise_if_rate_limited(_resp(503, {"Retry-After": "600"}), "https://x.test")

    def test_plain_503_and_200_do_not_raise(self):
        raise_if_rate_limited(_resp(503), "https://x.test")
        raise_if_rate_limited(_resp(200), "https://x.test")


class TestFetcherRateLimits(unittest.TestCase):

    @patch("scraper.fetcher.requests.Session.get")
    def test_fetch_page_raises_on_429(self, mock_get):
        mock_get.return_value = _resp(429, {"Retry-After": "90"})
        with self.assertRaises(RateLimited) as ctx:
            fetcher.fetch_page("https://example.test/")
        self.assertEqual(ctx.exception.retry_after, 90)

    @patch("scraper.fetcher.time.sleep")
    def test_livewire_429_stops_without_retrying(self, mock_sleep):
        session = MagicMock()
        session.post.return_value = _resp(429)
        with self.assertRaises(RateLimited):
            fetcher.fetch_livewire_page(session, "csrf", "id", "{}", "sum", page=2)
        session.post.assert_called_once()
        mock_sleep.assert_not_called()

    @patch("scraper.fetcher.time.sleep")
    def test_livewire_transient_error_still_retried(self, mock_sleep):
        import requests
        ok = _resp(200)
        ok.json.return_value = {"components": []}
        session = MagicMock()
        session.post.side_effect = [requests.ConnectionError("reset"), ok]
        self.assertEqual(fetcher.fetch_livewire_page(session, "csrf", "id", "{}", "sum", page=2), {"components": []})
        self.assertEqual(session.post.call_count, 2)

    @patch("scraper.detail_fetcher.requests.get")
    def test_detail_429_returns_empty_without_raising(self, mock_get):
        mock_get.return_value = _resp(429, {"Retry-After": "30"})
        self.assertEqual(detail_fetcher.fetch_detail_text("https://landlord.test/1"), "")


if __name__ == "__main__":
    unittest.main()
