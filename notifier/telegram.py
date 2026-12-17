"""
notifier/telegram.py — Telegram notification delivery.

Supports sending to one or multiple recipients. In settings.json,
chat_ids accepts either a single string or a list of strings:

    "chat_ids": "123456789"                          # one person
    "chat_ids": ["123456789", "987654321"]           # two people

A failure delivering to one recipient is logged but does not prevent
delivery to the others, and never crashes the main loop.
"""

import logging
import time

import requests

logger = logging.getLogger(__name__)

_API_BASE = "https://api.telegram.org/bot{token}/sendMessage"

# Template values in settings.json.example all start with this prefix
# ("YOUR_BOT_TOKEN", "YOUR_CHAT_ID_HERE"). Any value that still does is unset.
_PLACEHOLDER_PREFIX = "YOUR_"

# Upper bound on a single 429 back-off, so one rate-limit reply can never
# stall the scrape loop for long.
_MAX_RETRY_AFTER = 60


def _is_placeholder(value) -> bool:
    text = str(value or "").strip()
    return not text or text.upper().startswith(_PLACEHOLDER_PREFIX)


class TelegramNotifier:
    """
    Sends HTML-formatted messages to one or more Telegram chats.

    Usage:
        notifier = TelegramNotifier(bot_token="...", chat_ids=["123", "456"])
        notifier.send("Hello <b>world</b>")
    """

    def __init__(self, bot_token: str, chat_ids: list[str] | str, timeout: int = 15):
        if _is_placeholder(bot_token):
            raise ValueError(
                "Telegram bot_token is not configured. "
                "Edit config/settings.json and set your bot token."
            )

        # Accept both a bare string and a list for flexibility
        if isinstance(chat_ids, (str, int)):
            chat_ids = [chat_ids]
        chat_ids = [str(c).strip() for c in (chat_ids or [])]

        placeholders = [c for c in chat_ids if _is_placeholder(c)]
        if placeholders:
            logger.warning(f"Ignoring {len(placeholders)} unset chat_id placeholder(s)")
        self._chat_ids = [c for c in chat_ids if not _is_placeholder(c)]

        if not self._chat_ids:
            raise ValueError(
                "No Telegram chat_ids configured. "
                "Edit config/settings.json and add at least one chat ID."
            )

        self._url     = _API_BASE.format(token=bot_token)
        self._timeout = timeout
        logger.info(f"TelegramNotifier ready — {len(self._chat_ids)} recipient(s)")

    def send(self, text: str) -> bool:
        """
        Send `text` to all configured recipients.

        Attempts delivery to every chat_id regardless of individual failures.
        Returns True only if all deliveries succeeded.
        """
        results = [self._send_one(chat_id, text) for chat_id in self._chat_ids]
        return all(results)

    # ── Internal ───────────────────────────────────────────────────────────────

    def _send_one(self, chat_id: str, text: str) -> bool:
        """
        Deliver one message to one chat_id. Logs but never raises on failure.

        On HTTP 429 (rate limited) waits Telegram's `retry_after` once and
        retries, so a burst of new listings is delayed rather than dropped.
        """
        payload = {
            "chat_id":                  chat_id,
            "text":                     text,
            "parse_mode":               "HTML",
            "disable_web_page_preview": True,
        }
        try:
            resp = requests.post(self._url, json=payload, timeout=self._timeout)
            if resp.status_code == 429:
                wait = _retry_after(resp)
                logger.warning(f"Telegram rate limit for chat_id {chat_id} — retrying in {wait}s")
                time.sleep(wait)
                resp = requests.post(self._url, json=payload, timeout=self._timeout)

            if resp.ok:
                logger.debug(f"Message delivered to chat_id {chat_id}")
                return True

            logger.error(
                f"Telegram API error for chat_id {chat_id}: "
                f"{resp.status_code} {resp.text[:200]}{_hint(resp)}"
            )
            return False
        except requests.RequestException as e:
            logger.error(f"Telegram request failed for chat_id {chat_id}: {e}")
            return False


def _retry_after(resp) -> int:
    """Seconds to wait from a 429 body ({"parameters": {"retry_after": N}}), capped."""
    try:
        seconds = int(resp.json()["parameters"]["retry_after"])
    except (ValueError, KeyError, TypeError):
        seconds = 5
    return max(1, min(seconds, _MAX_RETRY_AFTER))


def _hint(resp) -> str:
    """A plain-language next step for the errors new users actually hit."""
    if resp.status_code == 403:
        return " — this recipient blocked the bot or never started it (they must open the bot and press Start)"
    if resp.status_code == 400 and "chat not found" in str(resp.text).lower():
        return " — wrong chat ID, or the recipient has not messaged the bot yet"
    if resp.status_code in (401, 404):
        return " — the bot_token is invalid; copy it again from @BotFather"
    return ""
