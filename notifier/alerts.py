"""
notifier/alerts.py — Tell the admin when the scraper stops working.

The scraper fails quietly by nature: if the site changes its layout or blocks
us, no listings arrive and nothing looks wrong. FailureAlerter watches cycle
outcomes and sends one alert after `threshold` bad cycles in a row, then one
"recovered" message when a cycle works again. Nothing is sent in between, so
a long outage costs two messages, not one per cycle.
"""

import html
import logging
import time
from typing import Callable

from version import PROJECT_URL

logger = logging.getLogger(__name__)


class FailureAlerter:
    """
    Usage:
        alerter = FailureAlerter(notifier.send_admin, threshold=3)
        alerter.record(ok=False, reason="Fetch failed: ...")   # after each cycle

    `send` takes HTML text and returns True if it was delivered. With
    send=None (no Telegram) alerts are only logged. An alert that could not be
    delivered is retried after the next failed cycle.
    """

    def __init__(
        self,
        send: Callable[[str], bool] | None,
        threshold: int = 3,
        clock: Callable[[], float] = time.time,
    ):
        self._send = send
        self._threshold = threshold
        self._clock = clock
        self.failures = 0
        self.alerted = False
        self._since: float | None = None
        self._last_reason: str | None = None

    def record(self, ok: bool, reason: str | None = None) -> str | None:
        """Note one cycle's result. Returns "alerted", "recovered" or None."""
        if ok:
            event = None
            if self.alerted:
                self._deliver(self._recovery_text(), "Recovery message")
                event = "recovered"
            self.failures, self.alerted, self._since = 0, False, None
            return event

        self.failures += 1
        if self.failures == 1:
            self._since = self._clock()
        self._last_reason = reason or "unknown error"
        if self._threshold and not self.alerted and self.failures >= self._threshold:
            # A failed send leaves alerted False, so the next bad cycle retries.
            self.alerted = self._deliver(self._alert_text(), "Breakage alert")
            return "alerted" if self.alerted else None
        return None

    # ── Internal ───────────────────────────────────────────────────────────────

    def _deliver(self, text: str, what: str) -> bool:
        if self._send is None:
            logger.warning(f"{what} (Telegram not configured): {_plain(text)}")
            return True
        delivered = bool(self._send(text))
        if delivered:
            logger.info(f"{what} sent to the admin chat")
        else:
            logger.error(f"{what} could not be delivered")
        return delivered

    def _alert_text(self) -> str:
        return (
            "⚠️ <b>Wohnungsfinder is not working</b>\n"
            f"{self.failures} checks in a row failed (since {_fmt(self._since)}).\n"
            f"Last error: <code>{html.escape(self._last_reason[:300])}</code>\n\n"
            f"{_advice(self._last_reason)}\n"
            "It keeps trying with longer pauses. You will get one message when it works again."
        )

    def _recovery_text(self) -> str:
        return (
            "✅ <b>Wohnungsfinder works again</b>\n"
            f"Recovered after {self.failures} failed checks (down since {_fmt(self._since)})."
        )


def _advice(reason: str) -> str:
    text = reason.lower()
    if "0 listings" in text:
        return (
            "The page loaded but no listings were found: the site layout probably changed. "
            f"Check for an update: {PROJECT_URL}"
        )
    if "slow down" in text or "rate limit" in text:
        return "The site asked us to slow down. Consider a longer scraper.interval_minutes."
    return "The site may be down or unreachable from your server. Check the logs."


def _fmt(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(ts)) if ts else "unknown"


def _plain(text: str) -> str:
    """Strip the few tags we use, for log lines."""
    for tag in ("<b>", "</b>", "<code>", "</code>"):
        text = text.replace(tag, "")
    return html.unescape(text).replace("\n", " ")
