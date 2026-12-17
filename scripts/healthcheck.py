"""
scripts/healthcheck.py — Liveness check for the scraper (used by Docker's HEALTHCHECK).

Exit 0 when the scraper's heartbeat file was updated recently, else exit 1.
The scraper rewrites heartbeat.json (next to the database) at startup, after
every cycle and once a minute while sleeping, so a stale file means the loop
is stuck or the process is gone.

    python scripts/healthcheck.py               # max age 1800 s
    WF_HEALTH_MAX_AGE=600 python scripts/healthcheck.py

This checks that the loop is alive, not that scraping succeeds: a site outage
shows up as consecutive_failures in the file (printed below), not as unhealthy.
"""

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.loader import ConfigError, load_config  # noqa: E402

DEFAULT_MAX_AGE = 30 * 60  # longest normal cycle (pagination + enrichment budget) plus margin


def main() -> int:
    try:
        cfg = load_config()
    except ConfigError as e:
        print(f"unhealthy: configuration error: {e}")
        return 1

    path = Path(cfg["scraper"]["heartbeat_path"])
    max_age = int(os.environ.get("WF_HEALTH_MAX_AGE", DEFAULT_MAX_AGE))
    try:
        age = time.time() - path.stat().st_mtime
    except FileNotFoundError:
        print(f"unhealthy: no heartbeat at {path} (scraper not started?)")
        return 1

    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}

    if age > max_age:
        print(f"unhealthy: heartbeat is {int(age)}s old (limit {max_age}s)")
        return 1

    print(
        f"healthy: heartbeat {int(age)}s ago, "
        f"consecutive_failures={state.get('consecutive_failures', '?')}, "
        f"last_ok_at={state.get('last_ok_at')}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
