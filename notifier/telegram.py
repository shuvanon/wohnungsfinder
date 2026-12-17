"""
notifier/telegram.py — Telegram notification delivery.

Supports sending to one or multiple recipients. In settings.json,
chat_ids accepts either a single string or a list of strings:

    "chat_ids": "123456789"                          # one person
    "chat_ids": ["123456789", "987654321"]           # two people

A failure delivering to one recipient is logged but does not prevent
delivery to the others, and never crashes the main loop.

Breakage alerts go to one admin chat (telegram.admin_chat_id, default: the
first chat ID). `call_api()` is the small Bot API helper the `check` and
`chat-id` commands use.

The bot token is part of every API URL, and `requests` puts the URL into its
error messages, so anything logged or raised here is passed through
`redact()` first.
"""

import logging
import time

import requests

logger = logging.getLogger(__name__)

_API_ROOT = "https://api.telegram.org/bot{token}/{method}"

# Template values in settings.json.example all start with this prefix
# ("YOUR_BOT_TOKEN", "YOUR_CHAT_ID_HERE"). Any value that still does is unset.
_PLACEHOLDER_PREFIX = "YOUR_"

# Upper bound on a single 429 back-off, so one rate-limit reply can never
# stall the scrape loop for long.
_MAX_RETRY_AFTER = 60


def _is_placeholder(value) -> bool:
    text = str(value or "").strip()
    return not text or text.upper().startswith(_PLACEHOLDER_PREFIX)


def redact(text: str, token: str) -> str:
    """Replace the bot token in `text`, so errors and logs never carry it."""
    text = str(text)
    # Real tokens are ~46 characters; a very short value would only garble
    # ordinary words without protecting anything.
    if token and len(token) >= 8 and not _is_placeholder(token):
        text = text.replace(token, "<bot-token>")
    return text


class TelegramError(Exception):
    """A Bot API call failed. The message is user-facing and has no token in it."""


def call_api(bot_token: str, method: str, params: dict | None = None, timeout: int = 15):
    """
    Call one Bot API method and return its `result`. Raises TelegramError with
    a plain-language hint on network errors and API errors.
    """
    url = _API_ROOT.format(token=bot_token, method=method)
    try:
        resp = requests.post(url, json=params or {}, timeout=timeout)
    except requests.RequestException as e:
        raise TelegramError(f"could not reach Telegram: {redact(e, bot_token)}") from None
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.ok and isinstance(body, dict) and body.get("ok"):
        return body.get("result")
    description = body.get("description") if isinstance(body, dict) else None
    detail = redact(description or resp.text[:200], bot_token)
    raise TelegramError(f"{resp.status_code} {detail}{_hint(resp)}")


class TelegramNotifier:
    """
    Sends HTML-formatted messages to one or more Telegram chats.

    Usage:
        notifier = TelegramNotifier(bot_token="...", chat_ids=["123", "456"])
        notifier.send("Hello <b>world</b>")
    """

    def __init__(
        self,
        bot_token: str,
        chat_ids: list[str] | str,
        timeout: int = 15,
        admin_chat_id: str | int | None = None,
    ):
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

        self._token   = bot_token
        self._url     = _API_ROOT.format(token=bot_token, method="sendMessage")
        self._timeout = timeout
        self._admin   = (
            self._chat_ids[0] if _is_placeholder(admin_chat_id) else str(admin_chat_id).strip()
        )
        logger.info(f"TelegramNotifier ready — {len(self._chat_ids)} recipient(s)")

    @classmethod
    def from_config(cls, tg_cfg: dict | None) -> "TelegramNotifier":
        """Build from the "telegram" config section. Raises ValueError if unset."""
        tg_cfg = tg_cfg or {}
        return cls(
            bot_token=tg_cfg.get("bot_token", ""),
            chat_ids=tg_cfg.get("chat_ids", []),
            admin_chat_id=tg_cfg.get("admin_chat_id"),
        )

    @property
    def chat_ids(self) -> list[str]:
        return list(self._chat_ids)

    @property
    def admin_chat_id(self) -> str:
        return self._admin

    def send(self, text: str) -> bool:
        """
        Send `text` to all configured recipients.

        Attempts delivery to every chat_id regardless of individual failures.
        Returns True only if all deliveries succeeded.
        """
        results = [self._send_one(chat_id, text) for chat_id in self._chat_ids]
        return all(results)

    def send_admin(self, text: str) -> bool:
        """Send an operational message (breakage alert, recovery) to the admin chat."""
        return self._send_one(self._admin, text)

    def send_each(self, text: str, chat_ids: list[str] | None = None) -> dict[str, str | None]:
        """
        Send `text` to each chat and report per chat: None on success, else a
        user-facing error. Used by `main.py check`.
        """
        return {c: self._deliver(c, text) for c in (chat_ids or self._chat_ids)}

    # ── Internal ───────────────────────────────────────────────────────────────

    def _send_one(self, chat_id: str, text: str) -> bool:
        """Deliver one message to one chat_id. Logs but never raises on failure."""
        error = self._deliver(chat_id, text)
        if error:
            logger.error(f"Telegram delivery to chat_id {chat_id} failed: {error}")
            return False
        logger.debug(f"Message delivered to chat_id {chat_id}")
        return True

    def _deliver(self, chat_id: str, text: str) -> str | None:
        """
        Deliver one message; return None on success or the error text.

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
                return None
            detail = redact(resp.text[:200], self._token)
            return f"{resp.status_code} {detail}{_hint(resp)}"
        except requests.RequestException as e:
            return f"request failed: {redact(e, self._token)}"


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
    if resp.status_code == 409:
        return " — this bot has a webhook set or another program is polling it; getUpdates only works without one"
    return ""
