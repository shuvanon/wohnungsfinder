# ADR-0001: Distribute Wohnungsfinder as a self-hosted Docker Compose app

**Status:** Proposed
**Date:** 2026-12-12
**Deciders:** Shuvanon (maintainer)

## Context

Wohnungsfinder works well for its author: a single Python process on an Ubuntu
server, run by systemd, configured by one `config/settings.json`, notifying a
fixed list of Telegram chats. The goal is now to let **other people run their
own instance** without the maintainer operating a service for them.

The target self-hoster is "comfortable following a README", not a sysadmin. They
own a Raspberry Pi, a NAS (Synology/Unraid), a cheap VPS, or a Windows/macOS
laptop with Docker Desktop.

### Requirements

| Kind | Requirement |
|---|---|
| Functional | Install → first Telegram notification in **≤ 15 minutes**, without reading code |
| Functional | Upgrade with one command and **never lose `listings.db`** or the config |
| Functional | Tell the user when it is broken (site layout change, blocked IP, bad token) |
| Non-functional | Runs on **arm64 and amd64**, 512 MB RAM, no GPU (LLM stays optional) |
| Non-functional | **Polite by construction**: each instance must stay gentle even if the user edits the config |
| Constraint | One maintainer, spare time. Every option must keep support load near zero |
| Constraint | No new heavyweight deps; Python ≥ 3.10 stays supported for the bare-metal path |

### Load estimate (why politeness must be enforced in code)

One instance does roughly 1 page fetch + ~24 Livewire page calls every ~12 min,
which is **≈ 3,000 requests/day**, plus detail fetches when enrichment is on.
Self-hosting means this cost is **multiplied by the number of installs**: 100
users ≈ 300k requests/day against inberlinwohnen.de. A README request ("please
don't lower the interval") does not survive that; a hard floor in code does.

### What the current code assumes (findings from review)

1. **Placeholder mismatch, a real bug for new users.** The template ships
   `"bot_token": "YOUR_BOT_TOKEN"`, but `notifier/telegram.py:32` checks for
   `"YOUR_BOT_TOKEN_HERE"`. An unedited config therefore builds a notifier that
   fails every send (HTTP 404) instead of falling back to stdout. The tests
   cover the wrong string too (`tests/test_telegram.py:42`).
2. **`setup.sh` breaks on Ubuntu 24.04**, which it claims to support:
   `python3 -m pip install` into the system interpreter is refused by PEP 668
   ("externally-managed-environment"). `run-tests.sh` says "setup.sh creates
   ./venv", but setup.sh never does.
3. **Paths are tied to the source tree.** `config/loader.py` reads only
   `config/settings.json` next to the code; `store_file`/`log_file` resolve
   against `BASE_DIR`. Containers need config and data on mounted volumes.
4. **The API and Datasette units hard-require Tailscale**
   (`Requires=tailscaled.service`, bind to `tailscale ip -4`). Most self-hosters
   don't run Tailscale, so the unit fails at start.
5. **Failure is silent.** "Parser returned 0 listings" and "Fetch failed" are
   log lines only. A self-hoster never reads logs; they just stop getting
   messages and assume the market is quiet.
6. **Telegram edge cases:** a 429 `retry_after` is not honoured; a 403 (user
   blocked the bot) is logged like any other error.
7. **Config is only checked for top-level keys.** A typo in a rule (`"feild"`,
   a string where a number belongs) fails at runtime, or silently never matches.
8. **The `User-Agent` impersonates Chrome 123.** That is fine for one personal
   instance; for publicly distributed software an honest, identifiable UA is
   more defensible.
9. **Dependencies are unpinned** (`>=`), so two installs a month apart can behave
   differently, with no CI to catch it (there is no `.github/` yet).

What is already right and should be kept: schema migrations via
`PRAGMA user_version` (safe in-place upgrades), silent seeding on first run (no
flood of 240 notifications), SIGTERM-aware shutdown, a fully mocked test suite,
and enrichment that is off by default.

## Decision

Ship Wohnungsfinder as a **versioned container image + `docker-compose.yml`**
as the primary install path. Keep a **repaired bare-metal path** (venv +
systemd) as the secondary path for existing users and people who avoid Docker.
Do **not** publish a PyPI package for now.

Around that, adopt these sub-decisions:

| # | Decision |
|---|---|
| D1 | **Config location by env var:** `WOHNUNGSFINDER_CONFIG` (default `config/settings.json`) and `WOHNUNGSFINDER_DATA_DIR` (default `data/`). In the image: `/config/settings.json` and `/data`. |
| D2 | **Secrets may come from env:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_IDS` (comma-separated) override the file; `LLM_API_KEY` already works this way. |
| D3 | **Strict config validation at startup** with pydantic models (already installed as a FastAPI dependency, so nothing new to install). Errors name the exact key path: `priority_scoring.rules[3].max: must be a number`. Add `"config_version": 1` to the template. |
| D4 | **CLI subcommands** on `main.py`: `run` (default), `check` (validate config, reach the site, send a Telegram test), `chat-id` (read `getUpdates` once and print the chat IDs of people who messaged the bot). This replaces the "open getUpdates in a browser" step. No long-running bot listener. |
| D5 | **Politeness floor in code:** `interval_minutes` is clamped to **≥ 10** and `jitter_minutes` to **≥ 2**, with a startup warning when clamped. Exponential backoff on 429/5xx honouring `Retry-After`. Honest UA: `wohnungsfinder/<version> (+https://github.com/<owner>/wohnungsfinder)`. |
| D6 | **Breakage alerts to an `admin_chat_id`** (defaults to the first chat ID). After **3 consecutive bad cycles** (fetch error or 0 listings), send one alert; send one "recovered" message when it works again. Write a heartbeat file each cycle for Docker's `HEALTHCHECK`. |
| D7 | **Optional services are opt-in:** the API and Datasette move to Compose *profiles* (`--profile api`), published on `127.0.0.1` only. The systemd units lose the hard Tailscale dependency (it becomes a documented option). |
| D8 | **Logs:** stdout by default (Docker/journald capture it); the file handler only runs when `log_file` is set. |
| D9 | **Releases:** SemVer git tags → GitHub Actions runs tests (Python 3.10–3.12) and builds a multi-arch (amd64 + arm64) image to GHCR, tagged `X.Y.Z`, `X.Y`, `X`, `latest`. Pinned dependencies, Dependabot for updates, `CHANGELOG.md` (as built: see the Phase 5 notes). |
| D10 | **Scope guard:** auto-apply tooling stays out of this repository. The public project only finds and notifies. |

### Target layout

```
 host                              container (ghcr.io/<owner>/wohnungsfinder:1)
 ─────────────────────────         ─────────────────────────────────────────────
 ./config/settings.json  ──ro──▶   /config/settings.json   (validated at start)
 ./data/                 ──rw──▶   /data/listings.db, /data/heartbeat
 .env (token, chat ids)  ──env─▶   TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_IDS

   scraper (always)  ── fetch ──▶ inberlinwohnen.de    (≥10 min, jitter, backoff)
        │            ── notify ─▶ Telegram  ── alerts ─▶ admin_chat_id
        │
        └─ /data/listings.db ◀── read-only ── api        (profile "api", 127.0.0.1:8002)
                             ◀── read-only ── datasette  (profile "browse", 127.0.0.1:8001)
                             ◀── optional  ── ollama     (profile "llm")
```

### Self-hoster's quick start (what the README will say)

```bash
mkdir wohnungsfinder && cd wohnungsfinder
curl -O https://raw.githubusercontent.com/<owner>/wohnungsfinder/main/docker-compose.yml
curl -o settings.json https://raw.githubusercontent.com/<owner>/wohnungsfinder/main/config/settings.json.example
docker compose run --rm wohnungsfinder chat-id     # after messaging your bot
docker compose run --rm wohnungsfinder check       # validates + sends a test message
docker compose up -d
```

## Options Considered

### Option A: Docker Compose image (chosen)

| Dimension | Assessment |
|---|---|
| Complexity | Medium: Dockerfile, compose file, CI image build |
| Cost | Free (GHCR + Actions for public repos) |
| Reach | High: Pi, NAS GUIs (Synology/Unraid/Portainer), VPS, Docker Desktop |
| Support load | Low: identical runtime everywhere, so "works on my machine" bugs mostly disappear |

**Pros:** one runtime for everyone; upgrade = `docker compose pull && up -d`;
volumes keep data separate from code; healthcheck and restart policy for free;
NAS users get a GUI install path.
**Cons:** Docker itself is a hurdle for some; image build/CI to maintain;
arm64 builds are slower (QEMU), though lxml ships arm64 wheels.

### Option B: Bare-metal only (improve `setup.sh` + systemd)

| Dimension | Assessment |
|---|---|
| Complexity | Low: fix the venv, templatize units |
| Cost | Free |
| Reach | Low: Debian/Ubuntu with systemd only; no Windows, macOS or NAS |
| Support load | High: every distro, Python version and PEP 668 variant becomes an issue report |

**Pros:** what exists today; no Docker; easy to debug for Linux people.
**Cons:** excludes most non-experts; upgrades via `git pull` mix code with local
state; each new OS release can break the script (as 24.04 already did).

### Option C: PyPI package (`pipx install wohnungsfinder`)

| Dimension | Assessment |
|---|---|
| Complexity | Medium: restructure into a package, entry points, user dirs |
| Cost | Free |
| Reach | Medium: needs Python ≥ 3.10 and pipx; still need the user to set up 24/7 running |
| Support load | Medium: Python environment issues persist |

**Pros:** clean upgrades; works on any OS with Python.
**Cons:** solves installation, not *running 24/7*. Users still need systemd,
launchd or Task Scheduler. Restructuring the flat modules (`scraper/`,
`filters/` …) into a package touches every import for little gain now.

### Option D: One-click PaaS templates (Railway/Fly/Render)

Rejected for now: these need persistent volumes for SQLite, have pricing and
free tiers that change often, and the egress IPs are shared datacenter ranges
that a site may block. Revisit once the image exists, since a template is then
cheap.

## Trade-off Analysis

- **Reach vs. maintenance:** Docker costs one Dockerfile and one CI workflow,
  and in return removes the biggest source of support load (environment drift).
  Option B looks cheaper but pays it back as issue reports, one distro at a
  time.
- **Keeping B as a secondary path** costs only the `setup.sh` venv fix and unit
  templating (finding 2 is a bug regardless), and it avoids breaking the
  maintainer's own running install.
- **Honest UA vs. not getting blocked:** an identifiable UA makes it easier for
  the site to rate-limit or block the tool. That is the point: it gives the site
  operator a visible, contactable source instead of anonymous Chrome traffic,
  which matters more once there are many installs. If the site objects, a
  public project should stop, not hide.
- **Clamping the interval vs. user freedom:** a power user may want 5 minutes.
  The floor protects the shared resource that every user depends on; the 10-min
  floor is still well inside typical listing lifetimes (hours to days).
- **pydantic validation vs. hand-written checks:** pydantic is already pulled in
  by FastAPI, so this adds no dependency; it adds a dependency *on* FastAPI's
  transitive set. If the API is ever split out, pin `pydantic` explicitly.
- **`chat-id` command vs. a live bot (`/start` handler):** a long-polling bot
  needs a second always-on loop and conflicts if the user reuses the bot token
  elsewhere. A one-shot command covers onboarding with no extra runtime.

## Consequences

**Easier**
- New users go from zero to first notification with five commands.
- Upgrades are a pull and restart; migrations already run automatically on
  start.
- Breakage is visible: the user gets a Telegram alert instead of silence.
- Bug reports are reproducible (one image, a known version via `check`).

**Harder**
- Two install paths to document and test (Compose primary, bare-metal
  secondary).
- Releases become a process: tag, CHANGELOG, image. Ad-hoc `git pull` on main
  is no longer the upgrade story for others.
- Config schema changes now need a `config_version` bump and a clear error or
  migration note.

**Revisit when**
- Many installs exist. Then politeness is better served by **one shared
  scraper** (the hosted option), and the inberlinwohnen.de operators should be
  contacted. The scrape → enrich → filter split already supports that.
- The site changes structure often. Then consider a remotely-updatable parser
  version check so users learn about a needed upgrade without reading GitHub.
- Someone asks for a non-Telegram channel. Then introduce a `Notifier` protocol
  (ntfy/email/Signal) rather than branching in `main.py`.

## Action Items

Ordered so each phase is shippable on its own.

**Phase 1: fixes that matter for any new user (small)** — done 2026-12-17. The systemd units now go through `scripts/run-service.sh` (venv + `WF_BIND_HOST`), and `.gitattributes` keeps `.sh`/`.service` files LF.
1. [x] Fix the token placeholder check (`notifier/telegram.py:32`) to treat any
       `YOUR_*` value as unset, plus the chat-ID placeholder; update the test.
2. [x] Honour Telegram 429 `retry_after`; log 403 as "recipient blocked the bot".
3. [x] `setup.sh`: create and use `./venv`; point the systemd `ExecStart` at the
       venv's python.
4. [x] Drop `Requires=tailscaled.service` from the API/Datasette units; default
       bind `127.0.0.1`, Tailscale documented as optional.
5. [x] Fix the template's `llm.base_url` placeholder (`http://base_url:8000/v1`
       → `http://localhost:8000/v1`, matching the README).

**Phase 2: config and safety** — done 2026-12-17. Notes: validation only checks the file (the dict passed on is unchanged); exit code 2 on a bad config, and the unit won't restart-loop on it; jitter is also capped at half the interval (a larger value allowed near-zero sleeps); backoff doubles per failed cycle up to 60 min; `version.py` holds `__version__ = "0.9.0"` until Phase 5 tags 1.0.0.
6. [x] `WOHNUNGSFINDER_CONFIG` / `WOHNUNGSFINDER_DATA_DIR` env vars; relative
       `store_file` resolves against the data dir.
7. [x] Env overrides for `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_IDS`.
8. [x] pydantic config models with path-precise errors; `config_version: 1`.
9. [x] Clamp interval ≥ 10 min / jitter ≥ 2 min; backoff with `Retry-After`;
       honest versioned User-Agent (one shared constant for both fetchers).
10. [x] Stdout-only logging unless `log_file` is set.

**Phase 3: container** — done 2026-12-17. Notes: the data volume is a named volume (avoids uid/ownership problems with bind mounts); the config bind mount uses `create_host_path: false` and the loader rejects a directory where the file should be; Datasette uses the official image pinned to 0.65.1 (the `metadata.json` format predates 1.0); the heartbeat half of item 15 was pulled forward because the healthcheck needs it.
11. [x] Multi-stage `Dockerfile` (python:3.12-slim, non-root user, `/config` +
        `/data` volumes, `HEALTHCHECK` on the heartbeat file's age).
12. [x] `docker-compose.yml` with `restart: unless-stopped`, profiles `api`,
        `browse`, `llm`; ports bound to `127.0.0.1`.
13. [x] `.dockerignore` (exclude `config/settings.json`, `data/`, `.env`).

**Phase 4: onboarding and alerts** — done 2026-12-17. Notes: `check` makes one page request (no pagination) and sends a test message to every chat plus a separate admin chat; it also tests the LLM endpoint via `/models`. `chat-id` needs only the bot token (it falls back to `TELEGRAM_BOT_TOKEN` when the rest of the config is unfinished) and calls `getUpdates` without `offset` or `allowed_updates`, so it neither consumes messages nor changes the bot's stored settings. The alert threshold is configurable (`telegram.alert_after_failures`, `0` = off); an undelivered alert is retried on the next failed cycle. Alert state is in memory, so a restart during an outage can send a second alert. Also fixed: `requests` error messages contain the API URL and so the bot token; everything logged or raised by the notifier is now redacted.
14. [x] `main.py chat-id`, `main.py check` subcommands (argparse, no new deps).
15. [x] Consecutive-failure tracking → admin alert + recovery message;
        heartbeat file.

**Phase 5: releases** — prepared 2026-12-17; the `v1.0.0` tag is not pushed yet. Notes: Dependabot only recognises pip-compile output that ends in `.txt` and is compiled from a `.in` file, so the planned `requirements.lock` became `requirements.in` (ranges, edited by hand) → `requirements.txt` (pinned with hashes). Everything installs the pinned file: the image (`--require-hashes`), `setup.sh` and CI. The lock is compiled on Python 3.10, the oldest supported version, so 3.10-only backports are included; it installs and passes on 3.10–3.14, and the matrix covers all five (3.10 is past end of life since October 2026 but is still Ubuntu 22.04's Python; revisit when dropping it). The base image is pinned by digest. Actions are pinned to commit SHAs because the release job can write packages. Images are amd64 + arm64 (no 32-bit ARM). Compose follows the `1` tag by default, so users get fixes but never a breaking major. The GHCR package must be made public once after the first push.
16. [x] `__version__` constant (used by the UA, `check` and `/health`).
17. [x] GitHub Actions: test matrix 3.10–3.14 on PRs; on tag `v*` build and push
        multi-arch image to GHCR.
18. [x] Pinned, hashed `requirements.txt` (pip-compile from `requirements.in`)
        used by the image; Dependabot for pip, Actions and Docker.
19. [ ] `CHANGELOG.md`, first release `v1.0.0` (changelog written and version
        set; tagging is the remaining step).

**Phase 6: docs and community**
20. [ ] README: quick start at the top (Compose), bare-metal moved to
        `INSTALL-bare-metal.md`, troubleshooting section, German quick start.
21. [ ] `SECURITY.md` (token handling, API exposure), issue templates that ask
        for the `check` output and version.
22. [ ] Before announcing publicly: re-read inberlinwohnen.de's terms; consider
        telling the operators the tool exists and how it paces itself.
