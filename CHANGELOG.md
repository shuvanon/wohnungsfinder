# Changelog

All notable changes to this project. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/): a new major version (2.0.0) means
you may have to change your `settings.json` or setup; minor and patch
releases never do.

## [Unreleased]

## [1.0.0] - 2026-12-17

The first versioned release: the project is now meant to be self-hosted by
anyone, with Docker as the recommended way to run it.

### Added
- Docker image (non-root, healthcheck) and `docker-compose.yml` with optional
  profiles: `api` (read-only JSON API), `browse` (Datasette) and `llm` (local
  Ollama). Released images are published to
  `ghcr.io/shuvanon/wohnungsfinder` for amd64 and arm64.
- `main.py check`: tests the config, data folder, site, bot token, a Telegram
  test message to every chat and the LLM endpoint, and says what to fix.
- `main.py chat-id`: lists the chat IDs of people who messaged the bot, ready
  to paste. Replaces opening `getUpdates` in a browser.
- Breakage alerts: after 3 failed checks in a row the admin chat gets one
  alert, and one message when it works again (`telegram.admin_chat_id`,
  `telegram.alert_after_failures`).
- Config validation at startup with clear messages for every problem
  (unknown keys, wrong types, missing sections); exit code 2 means "fix your
  config" and systemd no longer restarts on it.
- Environment variables for secrets and paths: `TELEGRAM_BOT_TOKEN`,
  `TELEGRAM_CHAT_IDS`, `TELEGRAM_ADMIN_CHAT_ID`, `WOHNUNGSFINDER_CONFIG`,
  `WOHNUNGSFINDER_DATA_DIR`, `WF_BIND_HOST`.
- Heartbeat file and `scripts/healthcheck.py` so Docker can tell when the
  scraper stalls.
- `/health` in the API now reports the app version.
- CI on Python 3.10–3.14, Dependabot, and this changelog.

### Changed
- Polite scraping is enforced: `scraper.interval_minutes` has a minimum of 10
  and jitter a minimum of 2 (lower values are raised, with a log notice);
  failed cycles back off exponentially up to 1 hour; a `Retry-After` from the
  site is honoured; the User-Agent names the project and links to it.
- The API and Datasette bind to `127.0.0.1` by default. Set
  `WF_BIND_HOST=tailscale` to keep the old Tailscale behaviour.
- `setup.sh` installs into a virtual environment (`./venv`).
- Logging goes to stdout; a log file is written only when
  `scraper.log_file` is set.
- Dependencies are pinned with hashes in `requirements.txt`, compiled from
  `requirements.in`.

### Fixed
- The template's `YOUR_BOT_TOKEN` and `YOUR_CHAT_ID_HERE` placeholders are
  recognised as "not configured" instead of causing failed sends.
- Telegram rate limits (429) are waited out and retried once.
- The bot token no longer appears in logs when a Telegram request fails at
  the network level.

### Upgrading from an earlier checkout
- Your `settings.json` keeps working, but values below the new minimums are
  raised, and typos in key names are now reported as errors. Run
  `main.py check` after updating.
- If you used the API or Datasette over Tailscale, add
  `WF_BIND_HOST=tailscale` to `/etc/default/wohnungsfinder` when you copy the
  new systemd units.

[Unreleased]: https://github.com/shuvanon/wohnungsfinder/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/shuvanon/wohnungsfinder/releases/tag/v1.0.0
