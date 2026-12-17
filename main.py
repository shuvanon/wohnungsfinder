"""
main.py — Entry point.

Orchestrates the scrape → filter → score → notify loop.

    python main.py            run the loop (same as `python main.py run`)
    python main.py check      test the setup: config, data folder, site, Telegram, LLM
    python main.py chat-id    list the chat IDs of people who messaged your bot

Exit code 2 always means "fix your config".
"""

import argparse
import json
import logging
import os
import random
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from config.loader         import ConfigError, load_config
from scraper.fetcher       import fetch_page
from scraper.http          import RateLimited
from scraper.parser        import parse_listings
from scraper.detail_fetcher import fetch_detail_text
from scraper.store         import ListingStore
from filters.hard_filter   import HardFilter
from filters.priority      import PriorityScorer
from enrich.llm            import LLMExtractor
from notifier.alerts       import FailureAlerter
from notifier.telegram     import TelegramNotifier
from notifier.formatter    import format_notification
from version               import __version__

BASE_DIR = Path(__file__).parent

# After a failed cycle the next wait doubles (interval, 2×, 4×, …) up to this.
MAX_BACKOFF_SECONDS = 60 * 60


def setup_logging(log_path: str | None, level: str) -> None:
    """
    Log to stdout always (journald and Docker capture it). Also write a file
    only when scraper.log_file is set.
    """
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_path:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_path, encoding="utf-8"))

    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
        handlers=handlers,
    )


def write_heartbeat(path: str, state: dict) -> None:
    """
    Record that the loop is alive (scripts/healthcheck.py checks the file's
    age). Written atomically so a reader never sees half a file. Never raises:
    a full disk must not stop the scraper.
    """
    try:
        target = Path(path)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps({**state, "updated_at": _utc_iso()}), encoding="utf-8")
        os.replace(tmp, target)
    except OSError as e:
        logging.getLogger(__name__).warning(f"Could not write heartbeat {path}: {e}")


def _utc_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


@dataclass
class CycleOutcome:
    """What a cycle reports to the main loop, which decides how long to wait."""
    ok: bool
    retry_after: int | None = None   # seconds the site asked us to wait
    reason: str | None = None        # why it failed (shown in the admin alert)


def next_sleep_seconds(
    base: float,
    jitter: float,
    consecutive_failures: int,
    retry_after: int | None = None,
    rng: random.Random | None = None,
) -> int:
    """
    Seconds to sleep before the next cycle.

    Normal: base ± jitter. After failures in a row the base doubles each time
    (1 failure = normal wait, 2 = 2×, 3 = 4×, …) up to MAX_BACKOFF_SECONDS, so
    a broken site or a block is not hammered every interval. A Retry-After from
    the site is a lower bound.
    """
    rng = rng or random
    wait = base
    if consecutive_failures > 1:
        wait = min(base * 2 ** (consecutive_failures - 1), MAX_BACKOFF_SECONDS)
    wait += rng.randint(-int(jitter), int(jitter))
    if retry_after:
        wait = max(wait, retry_after)
    return int(max(wait, 60))


# ── Single scrape cycle ────────────────────────────────────────────────────────

def _apply_enrichment(listing: dict, extracted: dict) -> None:
    """
    Overwrite the listing's datasheet with detail-page values (detail wins).

    The list view is often partially or totally wrong, so each field the LLM
    extracted from the detail page replaces the list value. `extract()` only
    returns fields it could determine, so dict.update() keeps the list value
    for anything the detail page didn't yield.
    """
    listing.update(extracted)


def _finalize(
    listing:  dict,
    hfilter:  HardFilter,
    scorer:   PriorityScorer,
    notifier: TelegramNotifier | None,
    store:    ListingStore,
) -> str:
    """
    Run the authoritative hard filter, then score + notify if it passes.
    Logs the audit row either way. Returns "notified" or "blocked".
    """
    logger = logging.getLogger(__name__)

    filter_result = hfilter.check(listing)
    if not filter_result.passed:
        logger.info(f"  ⛔ BLOCKED ({filter_result.reason}): {listing.get('address', listing['url'])}")
        store.log_filter_result(listing, filter_result)
        return "blocked"

    priority = scorer.score(listing)
    logger.info(
        f"  ✅ NEW {priority.label} (score {priority.score}): "
        f"{listing.get('address', listing['url'])}"
    )
    store.log_filter_result(listing, filter_result, priority)

    message = format_notification(listing, priority)
    if notifier:
        notifier.send(message)
    else:
        # No Telegram configured — print to stdout (useful for local testing)
        print("\n" + "═" * 60)
        print(message)
    return "notified"


def run_cycle(
    cfg:       dict,
    store:     ListingStore,
    hfilter:   HardFilter,
    scorer:    PriorityScorer,
    extractor: LLMExtractor,
    notifier:  TelegramNotifier | None,
) -> CycleOutcome:
    logger = logging.getLogger(__name__)
    scraper_cfg = cfg["scraper"]

    # 1. Fetch + 2. Parse (passes session + csrf for Livewire pagination).
    #    A "slow down" from the site ends the cycle; the main loop waits at
    #    least as long as it asked.
    try:
        soup, session, csrf_token = fetch_page(scraper_cfg["url"], timeout=scraper_cfg.get("request_timeout", 30))
        listings = parse_listings(soup, session=session, csrf_token=csrf_token)
    except RateLimited as e:
        logger.warning(f"Site asked us to slow down — {e}")
        return CycleOutcome(ok=False, retry_after=e.retry_after, reason=f"Site asked us to slow down — {e}")
    except Exception as e:
        logger.error(f"Fetch failed: {e}")
        return CycleOutcome(ok=False, reason=f"Fetch failed: {e}")

    if not listings:
        logger.warning("Parser returned 0 listings — page structure may have changed")
        return CycleOutcome(ok=False, reason="Parser returned 0 listings")

    # 3. Discover new listings and mark them seen immediately (so a crash never
    #    re-notifies). New rows enter the queue as pending (processed_at NULL).
    new_listings = store.find_new(listings)
    logger.info(f"Found {len(new_listings)} new out of {len(listings)} total listings")
    store.mark_seen(new_listings)

    # 4a. No enrichment → process every new listing immediately, as before.
    if not extractor.enabled:
        notified = blocked = 0
        for listing in new_listings:
            if _finalize(listing, hfilter, scorer, notifier, store) == "notified":
                notified += 1
            else:
                blocked += 1
            store.mark_processed(listing["url"])
        logger.info(f"Cycle complete — {notified} notified, {blocked} blocked")
        return CycleOutcome(ok=True)

    # 4b. Enrichment on. The detail page is authoritative and the local LLM is a
    #     single stream, so we decouple discovery from a bounded drain: discover
    #     fast, then enrich a budgeted slice of the pending queue. Bursts drain
    #     across cycles; idle stretches let the queue catch up.
    llm_cfg       = cfg.get("llm", {})
    scope         = llm_cfg.get("enrich_scope", "survivors")
    max_per_cycle = llm_cfg.get("max_enrich_per_cycle", 15)
    max_seconds   = llm_cfg.get("max_enrich_seconds", 480)

    # In "survivors" mode, apply the cheap filter to list data at discovery so
    # obvious nos never consume detail-fetch / LLM budget. In "all" mode, every
    # new listing is enriched and the detail page decides.
    cheap_blocked = 0
    if scope == "survivors":
        for listing in new_listings:
            result = hfilter.check(listing)
            if not result.passed:
                logger.info(f"  ⛔ BLOCKED ({result.reason}): {listing.get('address', listing['url'])}")
                store.log_filter_result(listing, result)
                store.mark_processed(listing["url"])
                cheap_blocked += 1

    # Drain the pending queue under the per-cycle budget.
    pending = store.get_pending(max_per_cycle)
    notified = blocked = 0
    start = time.monotonic()
    for listing in pending:
        if max_seconds and (time.monotonic() - start) > max_seconds:
            logger.info("Enrichment time budget reached — remaining listings stay pending")
            break

        detail_text = fetch_detail_text(listing["url"], max_chars=extractor.max_detail_chars)
        extracted = extractor.extract(listing, detail_text)
        listing["detail_text"] = detail_text
        _apply_enrichment(listing, extracted)
        store.save_enrichment(listing)

        if _finalize(listing, hfilter, scorer, notifier, store) == "notified":
            notified += 1
        else:
            blocked += 1
        store.mark_processed(listing["url"])

    remaining = store.count_pending()
    logger.info(
        f"Cycle complete — {notified} notified, {blocked + cheap_blocked} blocked, "
        f"{remaining} pending"
    )
    return CycleOutcome(ok=True)


# ── Main loop ──────────────────────────────────────────────────────────────────

def load_config_or_exit() -> dict:
    try:
        return load_config()
    except ConfigError as e:
        # Exit code 2 = "fix your config"; the systemd unit does not restart on it.
        print(f"Configuration error: {e}", file=sys.stderr)
        sys.exit(2)


def run_forever() -> None:
    cfg = load_config_or_exit()
    scraper_cfg = cfg["scraper"]

    setup_logging(scraper_cfg["log_path"], scraper_cfg.get("log_level", "INFO"))
    logger = logging.getLogger(__name__)
    logger.info(f"Wohnungsfinder {__version__} starting up")
    for notice in cfg.get("_notices", []):
        logger.warning(f"Config: {notice}")
    logger.info(f"Database: {scraper_cfg['store_path']}")

    Path(scraper_cfg["store_path"]).parent.mkdir(parents=True, exist_ok=True)
    store     = ListingStore(Path(scraper_cfg["store_path"]))
    hfilter   = HardFilter(cfg["hard_filters"])
    scorer    = PriorityScorer(cfg["priority_scoring"])
    extractor = LLMExtractor(cfg.get("llm"))
    if extractor.enabled:
        logger.info(f"LLM enrichment ready ({extractor.model} @ {extractor.base_url})")
    else:
        logger.info("LLM enrichment disabled — running on list-view data only")

    # Set up Telegram (optional — falls back to stdout if not configured)
    notifier: TelegramNotifier | None = None
    tg_cfg = cfg.get("telegram") or {}
    try:
        notifier = TelegramNotifier.from_config(tg_cfg)
        logger.info("Telegram notifier ready")
    except ValueError as e:
        logger.warning(f"Telegram not configured: {str(e).rstrip('.')}. Notifications will print to stdout.")

    alerter = FailureAlerter(
        notifier.send_admin if notifier else None,
        threshold=tg_cfg.get("alert_after_failures", 3),
    )

    base_interval = scraper_cfg["interval_minutes"] * 60
    jitter        = scraper_cfg.get("jitter_minutes", 3) * 60

    # Graceful shutdown on SIGTERM (sent by Docker / systemd on stop)
    shutdown = False

    def _handle_sigterm(signum, frame):
        nonlocal shutdown
        logger.info("SIGTERM received — finishing current cycle then shutting down")
        shutdown = True

    signal.signal(signal.SIGTERM, _handle_sigterm)

    heartbeat_path = scraper_cfg["heartbeat_path"]
    state = {"version": __version__, "started_at": _utc_iso(), "last_cycle_at": None,
             "last_ok_at": None, "consecutive_failures": 0}
    write_heartbeat(heartbeat_path, state)

    failures = 0
    while not shutdown:
        outcome = run_cycle(cfg, store, hfilter, scorer, extractor, notifier)
        failures = 0 if outcome.ok else failures + 1
        alerter.record(outcome.ok, outcome.reason)
        state.update(last_cycle_at=_utc_iso(), consecutive_failures=failures)
        if outcome.ok:
            state["last_ok_at"] = state["last_cycle_at"]
        write_heartbeat(heartbeat_path, state)
        if shutdown:
            break
        sleep_secs = next_sleep_seconds(base_interval, jitter, failures, outcome.retry_after)
        if failures > 1:
            logger.warning(f"{failures} failed cycles in a row — backing off")
        logger.info(f"Sleeping {sleep_secs // 60}m {sleep_secs % 60}s until next check")
        # Interruptible sleep — wakes immediately on SIGTERM. The heartbeat is
        # refreshed every minute so a long back-off never looks like a hang.
        for second in range(sleep_secs):
            if shutdown:
                break
            if second and second % 60 == 0:
                write_heartbeat(heartbeat_path, state)
            time.sleep(1)

    logger.info("Shutting down cleanly")
    store.close()


# ── Command line ───────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Watch inberlinwohnen.de for new flats and send them to Telegram.",
    )
    parser.add_argument("--version", action="version", version=f"wohnungsfinder {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="{run,check,chat-id}")
    sub.add_parser("run", help="check for new listings in a loop (the default)")
    p_check = sub.add_parser("check", help="test the setup and send a Telegram test message")
    p_check.add_argument("--skip-site", action="store_true", help="do not contact inberlinwohnen.de")
    p_check.add_argument("--skip-telegram", action="store_true", help="do not contact Telegram")
    sub.add_parser("chat-id", help="list the chat IDs of people who recently messaged your bot")
    args = parser.parse_args(argv)

    if args.command == "check":
        import commands
        sys.exit(commands.check(skip_site=args.skip_site, skip_telegram=args.skip_telegram))
    if args.command == "chat-id":
        import commands
        sys.exit(commands.chat_id())
    run_forever()


if __name__ == "__main__":
    main()
