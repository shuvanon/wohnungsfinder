"""
commands.py — The one-off setup commands behind `main.py check` and `main.py chat-id`.

Both print plain text for a person to read and return an exit code:
0 = fine, 1 = something needs attention, 2 = the config itself is invalid.
"""

import os
import sys
from pathlib import Path

import requests

from config.loader import CONFIG_ENV, DEFAULT_CONFIG_PATH, ConfigError, load_config
from notifier.telegram import TelegramError, TelegramNotifier, _is_placeholder, call_api
from scraper.http import RateLimited
from version import __version__

OK, WARN, FAIL, SKIP = "ok", "!!", "FAIL", "skip"

# Update types that carry a chat (see the Bot API "Update" object).
_UPDATE_KINDS = (
    "message", "edited_message", "channel_post", "edited_channel_post",
    "my_chat_member", "chat_member", "chat_join_request",
)


def _out(status: str, label: str, text: str) -> None:
    print(f"[{status:>4}] {label:<9} {text}")


def _note(text: str) -> None:
    print(f"{'':17}{text}")


def _safe_stdout() -> None:
    # Names in chats can be any Unicode; never crash on a non-UTF-8 console.
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass


# ── check ──────────────────────────────────────────────────────────────────────

def check(skip_site: bool = False, skip_telegram: bool = False) -> int:
    """Test every part of the setup once and say what to fix."""
    _safe_stdout()
    print(f"Wohnungsfinder {__version__}: checking your setup\n")
    failed = 0

    config_path = Path(os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG_PATH)
    try:
        cfg = load_config()
    except ConfigError as e:
        _out(FAIL, "Config", str(e).splitlines()[0])
        for line in str(e).splitlines()[1:]:
            _note(line.strip())
        return 2
    _out(OK, "Config", f"{config_path} is valid")
    for notice in cfg.get("_notices", []):
        _note(f"note: {notice}")

    failed += not _check_data_dir(Path(cfg["scraper"]["store_path"]))
    if skip_site:
        _out(SKIP, "Website", "skipped (--skip-site)")
    else:
        failed += not _check_site(cfg["scraper"])
    if skip_telegram:
        _out(SKIP, "Telegram", "skipped (--skip-telegram)")
    else:
        failed += not _check_telegram(cfg.get("telegram") or {})
    failed += not _check_llm(cfg.get("llm") or {})

    print()
    if failed:
        print(f"{failed} check(s) failed. Fix the lines marked FAIL and run this again.")
        return 1
    print("All checks passed.")
    return 0


def _check_data_dir(store_path: Path) -> bool:
    folder = store_path.parent
    probe = folder / ".write-test"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        _out(FAIL, "Data", f"cannot write to {folder}: {e}")
        return False
    state = "exists" if store_path.exists() else "will be created on first run"
    _out(OK, "Data", f"{folder} is writable (database {state})")
    return True


def _check_site(scraper_cfg: dict) -> bool:
    # One page request only: no pagination, no detail pages.
    from scraper.fetcher import fetch_page
    from scraper.parser import parse_listings

    url = scraper_cfg["url"]
    try:
        soup, _session, _csrf = fetch_page(url, timeout=scraper_cfg.get("request_timeout", 30))
        listings = parse_listings(soup)
    except RateLimited as e:
        _out(FAIL, "Website", f"the site asked us to slow down ({e}); try again later")
        return False
    except requests.ConnectionError as e:
        _out(FAIL, "Website", f"could not connect to {url}: no internet, DNS problem, or the site is down")
        _note(f"details: {str(e)[:160]}")
        return False
    except Exception as e:
        _out(FAIL, "Website", f"could not load {url}: {str(e)[:200]}")
        return False
    if not listings:
        _out(FAIL, "Website", "the page loaded but no listings were found; the site layout may have changed")
        return False
    _out(OK, "Website", f"{url} answered, {len(listings)} listings on the first page")
    return True


def _check_telegram(tg_cfg: dict) -> bool:
    token = tg_cfg.get("bot_token", "")
    if _is_placeholder(token):
        _out(WARN, "Telegram", "no bot token set: new listings only appear in the log")
        _note("Create a bot with @BotFather, then set telegram.bot_token or TELEGRAM_BOT_TOKEN.")
        return True
    try:
        me = call_api(token, "getMe")
    except TelegramError as e:
        _out(FAIL, "Telegram", f"bot token rejected: {e}")
        return False
    bot = f"@{me.get('username', '?')}"

    try:
        notifier = TelegramNotifier.from_config(tg_cfg)
    except ValueError:
        _out(WARN, "Telegram", f"bot {bot} works, but no chat IDs are set")
        _note("Message the bot, then run `main.py chat-id` to find your chat ID.")
        return True

    results = notifier.send_each(
        f"✅ Wohnungsfinder test message. New flats that match your filters will arrive here.\n"
        f"(sent by <code>main.py check</code>, version {__version__})"
    )
    admin = notifier.admin_chat_id
    if admin not in results:
        results.update(notifier.send_each(
            "✅ Wohnungsfinder test message. Breakage alerts will arrive here.", [admin]))

    ok = True
    for chat, error in results.items():
        role = "admin" if chat == admin and chat not in notifier.chat_ids else "chat"
        if error:
            _out(FAIL, "Telegram", f"{role} {chat}: {error}")
            ok = False
        else:
            _out(OK, "Telegram", f"test message sent to {role} {chat} via {bot}")
    threshold = tg_cfg.get("alert_after_failures", 3)
    if threshold:
        _note(f"Breakage alerts go to {admin} after {threshold} failed checks in a row.")
    else:
        _note("Breakage alerts are off (alert_after_failures is 0).")
    return ok


def _check_llm(llm_cfg: dict) -> bool:
    if not llm_cfg.get("enabled"):
        _out(SKIP, "LLM", "enrichment disabled")
        return True
    base_url = str(llm_cfg.get("base_url", "")).rstrip("/")
    model = llm_cfg.get("model", "")
    if not (base_url and model):
        _out(FAIL, "LLM", "enabled but llm.base_url or llm.model is not set")
        return False
    headers = {}
    key = os.environ.get(llm_cfg.get("api_key_env", "LLM_API_KEY") or "", "")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        resp = requests.get(f"{base_url}/models", headers=headers, timeout=10)
        resp.raise_for_status()
        ids = [m.get("id") for m in resp.json().get("data", []) if isinstance(m, dict)]
    except (requests.RequestException, ValueError, AttributeError) as e:
        _out(FAIL, "LLM", f"{base_url} did not answer: {e}")
        return False
    if ids and model not in ids:
        _out(WARN, "LLM", f"{base_url} answered, but model {model!r} is not in its list")
        _note(f"Available: {', '.join(map(str, ids[:8]))}. With Ollama: `ollama pull {model}`.")
        return True
    _out(OK, "LLM", f"{base_url} answered, model {model}")
    return True


# ── chat-id ────────────────────────────────────────────────────────────────────

def chat_id() -> int:
    """Print the chats that messaged the bot recently, ready to paste."""
    _safe_stdout()
    try:
        token = (load_config().get("telegram") or {}).get("bot_token", "")
    except ConfigError as e:
        # Finding the chat ID comes before finishing the config, so the token
        # from the environment is enough.
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            print(f"Configuration error: {e}", file=sys.stderr)
            return 2
    if _is_placeholder(token):
        print("No bot token set. Create a bot with @BotFather, then set "
              "telegram.bot_token in settings.json or TELEGRAM_BOT_TOKEN in .env.")
        return 2

    try:
        me = call_api(token, "getMe")
        # No offset: reading does not mark messages as handled, so this can
        # be run again. No allowed_updates: Telegram would store it as a setting.
        updates = call_api(token, "getUpdates", {"timeout": 0, "limit": 100})
    except TelegramError as e:
        print(f"Telegram error: {e}")
        return 1

    username = me.get("username", "")
    chats = _chats_from_updates(updates or [])
    print(f"Bot: @{username}\n")
    if not chats:
        print("Nobody has messaged this bot in the last 24 hours.")
        print(f"Open https://t.me/{username}, press Start (or send any message), then run this again.")
        print("For a group: add the bot to the group and send a message there.")
        return 1

    print("Chats that messaged the bot recently:")
    for cid, (kind, name) in chats.items():
        print(f"  {cid:<16} {kind:<11} {name}")
    ids = ",".join(chats)
    print("\nAdd the ones you want to notify, either in .env:")
    print(f"  TELEGRAM_CHAT_IDS={ids}")
    print("or in config/settings.json:")
    print('  "chat_ids": [' + ", ".join(f'"{c}"' for c in chats) + "]")
    print("\nThen run `main.py check` to send a test message.")
    return 0


def _chats_from_updates(updates: list) -> dict[str, tuple[str, str]]:
    """{chat_id: (type, display name)} in the order they first appear."""
    chats: dict[str, tuple[str, str]] = {}
    for update in updates:
        if not isinstance(update, dict):
            continue
        carriers = [update.get(kind) for kind in _UPDATE_KINDS]
        carriers.append((update.get("callback_query") or {}).get("message"))
        for item in carriers:
            chat = (item or {}).get("chat") if isinstance(item, dict) else None
            if not isinstance(chat, dict) or "id" not in chat:
                continue
            cid = str(chat["id"])
            if cid not in chats:
                chats[cid] = (chat.get("type", "?"), _chat_name(chat))
    return chats


def _chat_name(chat: dict) -> str:
    name = chat.get("title") or " ".join(
        p for p in (chat.get("first_name"), chat.get("last_name")) if p)
    if chat.get("username"):
        name = f"{name} (@{chat['username']})".strip()
    return name or "(no name)"
