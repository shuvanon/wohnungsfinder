"""
scraper/http.py — Shared HTTP identity and rate-limit handling.

Every request the scraper makes identifies itself honestly, with a version and
a link to the project, so a site operator can see who is calling and how to
reach the maintainer:

    wohnungsfinder/1.0.0 (+https://github.com/shuvanon/wohnungsfinder)

When a site answers "slow down" (HTTP 429, or 503 with a Retry-After header),
the caller raises RateLimited instead of retrying, and the main loop waits at
least as long as the site asked before the next cycle.
"""

import email.utils
import time

from version import PROJECT_URL, __version__

USER_AGENT = f"wohnungsfinder/{__version__} (+{PROJECT_URL})"

HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# Never honour a Retry-After longer than this (a misconfigured server could
# otherwise park the scraper for days).
MAX_RETRY_AFTER_SECONDS = 6 * 60 * 60


class RateLimited(Exception):
    """The site asked us to slow down. retry_after is in seconds, or None if unspecified."""

    def __init__(self, url: str, retry_after: int | None):
        self.url = url
        self.retry_after = retry_after
        wait = f"{retry_after}s" if retry_after is not None else "unspecified"
        super().__init__(f"rate limited by {url} (Retry-After: {wait})")


def retry_after_seconds(resp, now: float | None = None) -> int | None:
    """
    Parse a Retry-After header: either delay-seconds ("120") or an HTTP date.
    Returns whole seconds (capped), or None if absent or unparseable.
    """
    value = (resp.headers or {}).get("Retry-After")
    if value is None:
        return None
    value = str(value).strip()
    if value.isdigit():
        seconds = int(value)
    else:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when is None:
            return None
        seconds = int(when.timestamp() - (now if now is not None else time.time()))
    return max(0, min(seconds, MAX_RETRY_AFTER_SECONDS))


def raise_if_rate_limited(resp, url: str) -> None:
    """Raise RateLimited for 429, and for 503 that carries a Retry-After (planned downtime)."""
    if resp.status_code == 429:
        raise RateLimited(url, retry_after_seconds(resp))
    if resp.status_code == 503:
        seconds = retry_after_seconds(resp)
        if seconds is not None:
            raise RateLimited(url, seconds)
