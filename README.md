# Wohnungsfinder Scraper

Monitors [inberlinwohnen.de](https://www.inberlinwohnen.de/wohnungsfinder) — the joint listings portal of Berlin's state-owned housing companies — and sends a Telegram notification for each new apartment that matches your criteria.

- **Hard filters** drop listings you can't or don't want (WBS requirement, rent cap, room range, blocked keywords).
- **Priority scoring** labels the rest 🔴 HIGH / 🟡 MEDIUM / ⚪ LOW from your own rules.
- **Optional LLM enrichment** opens each listing's detail page on the landlord's own site and re-reads the whole datasheet, correcting frequently-wrong list data (a rent shown as 600 € that is really 1100 €, a hidden WBS requirement, …).
- **Read-only HTTP API** (FastAPI) so other tools can consume the listings.
- **Datasette config** for browsing and querying the database in a browser.
- Notifies one or several recipients at once.

## How it works

Each scrape cycle:
1. Fetches the Wohnungsfinder page and paginates through all listings via the Livewire API
2. Finds listings not seen before
3. Marks them as seen in a local SQLite database
4. Runs each new listing through hard filters — blocked listings are dropped
5. **(optional)** For survivors, fetches the listing's own detail page and uses an LLM to re-extract the **whole datasheet** from it; those values overwrite the list data (the detail page is authoritative), then re-applies the hard filters
6. Scores remaining listings by your priority rules
7. Sends a Telegram notification to all configured recipients

The list view is shallow and **frequently wrong** — a total rent shown as 600 €
can really be 1100 € on the listing's own page, and a WBS requirement is often
hidden there too. Each listing links out to the housing company's own site
(degewo, howoge, gewobag, wbm, gesobau, …), where the real detail lives. Since
every provider's page is structured differently, the optional enrichment step
(5) hands the page text to an LLM to normalize it into structured fields rather
than maintaining a parser per provider. **The detail page wins:** every field
the LLM extracts overwrites the list value; the list value is kept only where
the page doesn't yield that field. The LLM only fills fields — your config
rules still decide pass/fail, now on the corrected datasheet.

Because a self-hosted LLM is a single stream and new listings arrive in bursts
(0 for an hour, then 30 at once), discovery and enrichment are decoupled: each
cycle marks all new listings seen, then drains a **budgeted slice** of the
pending queue (`max_enrich_per_cycle` / `max_enrich_seconds`). Bursts drain
across cycles; idle stretches let the queue catch up; a crash mid-drain just
leaves listings pending for the next cycle. The `enrich_scope` setting controls
how much gets enriched: `"survivors"` (default) runs the cheap filters on list
data first so obvious nos never cost a detail fetch; `"all"` enriches every new
listing and lets the (often-wrong) list data decide nothing. Enrichment is
**off by default**; enable it in the `llm` config section (see below).

On the **first run**, all current listings are silently saved as "seen" — no notifications are sent. From the second run onwards, only genuinely new listings trigger notifications.

## Project structure

```
wohnungsfinder/
├── main.py                        # Entry point: scrape loop + `check` / `chat-id` commands
├── commands.py                    # The `check` and `chat-id` setup commands
├── version.py                     # Version + project URL (used in the User-Agent)
├── CHANGELOG.md                   # What changed in each release
├── requirements.in                # Direct dependencies (version ranges) — edit this
├── requirements.txt               # Pinned + hashed, compiled from requirements.in
├── .github/
│   ├── workflows/ci.yml           # Tests on Python 3.10–3.14, image + Compose stack smoke tests
│   ├── ci/compose.smoke.yml       # Compose override for those tests (example config, no network)
│   ├── workflows/release.yml      # On a v* tag: multi-arch image to GHCR + GitHub release
│   └── dependabot.yml             # Weekly dependency, action and image updates
├── Dockerfile                     # Container image (non-root, healthcheck)
├── docker-compose.yml             # Scraper + optional api / browse / llm profiles
├── .env.example                   # Template for .env (Telegram token + chat IDs)
├── setup.sh                       # One-command Ubuntu server setup (without Docker)
├── wohnungsfinder.service         # systemd unit for 24/7 operation
├── wohnungsfinder.target          # groups scraper + API under one handle
├── scripts/
│   ├── run-service.sh             # launcher used by the systemd units (venv + bind address)
│   └── healthcheck.py             # liveness check (heartbeat age), used by Docker
├── README.md
├── config/
│   ├── loader.py                  # Config loading, env overrides, validation, path resolution
│   ├── settings.json.example      # Config template (tracked)
│   └── settings.json              # Your real config — gitignored, created from the template
├── scraper/
│   ├── fetcher.py                 # HTTP fetching + Livewire pagination
│   ├── http.py                    # Shared User-Agent + rate-limit (429/Retry-After) handling
│   ├── parser.py                  # Livewire snapshots → listing dicts
│   ├── detail_fetcher.py          # Fetch + clean a listing's detail page
│   └── store.py                   # SQLite store (listings + filter audit log)
├── enrich/
│   └── llm.py                     # LLM extraction (OpenAI-compatible endpoint)
├── filters/
│   ├── hard_filter.py             # Block unwanted listings
│   └── priority.py                # Score and label remaining listings
├── notifier/
│   ├── telegram.py                # Multi-recipient Telegram delivery + Bot API helper
│   ├── alerts.py                  # Breakage alert / recovery message to the admin chat
│   └── formatter.py               # Build notification message text
├── api/
│   ├── queries.py                 # Read-only DB queries
│   ├── server.py                  # FastAPI read-only HTTP API
│   └── wohnungsfinder-api.service # systemd unit for the API
├── analysis/
│   ├── metadata.json              # Datasette canned queries + facets
│   └── datasette.service          # systemd unit for the data browser
├── data/                          # default data dir (override: WOHNUNGSFINDER_DATA_DIR)
│   ├── berlin_postcodes.json      # Postcode → Bezirk mapping
│   └── listings.db                # SQLite database (auto-created on first run)
└── tests/
    ├── fixtures.py                # Shared test listing dicts
    ├── test_parser.py             # 41 tests
    ├── test_hard_filter.py        # 24 tests
    ├── test_priority.py           # 18 tests
    ├── test_store.py              # 29 tests
    ├── test_formatter.py          # 14 tests
    ├── test_detail_fetcher.py     # 7 tests
    ├── test_llm.py                # 28 tests
    ├── test_api.py                # 10 tests
    ├── test_config.py             # 45 tests
    ├── test_http.py               # 16 tests
    ├── test_main.py               # 22 tests
    ├── test_alerts.py             # 11 tests
    ├── test_commands.py           # 18 tests
    └── test_telegram.py           # 41 tests
```

## Run with Docker (recommended)

Works anywhere Docker runs: a Linux server, a Raspberry Pi (arm64), a NAS, or
Docker Desktop on Windows/macOS.

```bash
git clone https://github.com/shuvanon/wohnungsfinder.git
cd wohnungsfinder
cp config/settings.json.example config/settings.json   # your filters — see Configuration reference
cp .env.example .env                                   # put TELEGRAM_BOT_TOKEN in it
docker compose pull                                    # the released image (amd64 + arm64)

# Send your bot any message in Telegram, then:
docker compose run --rm wohnungsfinder chat-id         # prints your chat ID → TELEGRAM_CHAT_IDS in .env
docker compose run --rm wohnungsfinder check           # tests everything, sends a test message

docker compose up -d
docker compose logs -f wohnungsfinder
```

To create the bot, see [step 2 below](#2-set-up-telegram). What `check` and
`chat-id` do is described under [Setup commands](#setup-commands). The first
cycle saves the current listings silently; notifications start with the next
new listing.

| Task | Command |
|---|---|
| Status and health | `docker compose ps` (shows `healthy` once the loop is running) |
| Test the setup | `docker compose run --rm wohnungsfinder check` |
| Follow logs | `docker compose logs -f wohnungsfinder` |
| Apply a config change | `docker compose restart wohnungsfinder` |
| Update | `git pull && docker compose pull && docker compose up -d` (the database migrates itself) |
| Stay on one release | set `WF_IMAGE_TAG=1.0.0` in `.env` (default `1` follows every 1.x release) |
| Build from this checkout instead | `docker compose up -d --build` |
| Back up the database | `docker compose cp wohnungsfinder:/data/listings.db ./listings-backup.db` |
| Stop | `docker compose down` (data stays in the `wohnungsfinder-data` volume) |

Optional extras are Compose *profiles*. Each is published on `127.0.0.1` only:

```bash
docker compose --profile api up -d      # read-only JSON API → http://127.0.0.1:8002/docs
docker compose --profile browse up -d   # Datasette browser  → http://127.0.0.1:8001
docker compose --profile llm up -d      # local Ollama for detail-page enrichment
```

For the `llm` profile, set `"base_url": "http://ollama:11434/v1"` and a model
(e.g. `"gemma2:2b"`) in the `llm` section, pull it once with
`docker compose exec ollama ollama pull gemma2:2b`, then restart the scraper.

Notes:
- The database lives in the named volume `wohnungsfinder-data`, not in
  `./data`, so file ownership never gets in the way. The container runs as an
  unprivileged user (uid and gid 10001).
- If `config/settings.json` is invalid, the container stops with exit code 2 and
  Docker keeps restarting it; `docker compose logs wohnungsfinder` lists every
  problem. It never contacts the site with a broken config.
- If you forget to create `config/settings.json`, `docker compose up` fails
  with "bind source path does not exist" rather than starting with no config.

## Deployment without Docker (Ubuntu server)

### 1. Copy the project to your server

```bash
scp -r wohnungsfinder/ youruser@your-server-ip:~/services/wohnungsfinder
```

Or clone from git:

```bash
git clone https://github.com/youruser/wohnungsfinder.git ~/services/wohnungsfinder
```

### 2. Set up Telegram

**Create the bot** (you do this once):

1. Open Telegram → search `@BotFather` → send `/newbot`
2. Follow the prompts and copy the token it gives you

**Get each recipient's chat ID:**

1. Each person searches for your bot by username and sends it any message
   (for a group: add the bot to the group and send a message there).
2. Run `main.py chat-id` (Docker: `docker compose run --rm wohnungsfinder chat-id`;
   without Docker, after step 4: `venv/bin/python main.py chat-id`). It lists
   everyone who messaged the bot in the last 24 hours, ready to paste.

Before the project is installed you can also open
`https://api.telegram.org/botYOUR_TOKEN/getUpdates` in a browser and look for
`"chat": {"id": 123456789}`.

### 3. Configure

Create your config from the template, then edit it:

```bash
cd ~/services/wohnungsfinder
cp config/settings.json.example config/settings.json
nano config/settings.json
```

`config/settings.json` is **gitignored**, so your real token and per-machine
values stay local and `git pull` never touches them. Configuration changes in
the repo land in `settings.json.example` — copy across anything you want.

Fill in your credentials:

```json
"telegram": {
    "bot_token": "7291038475:AAFx3mK9z2QpLzVjHbNwEuI8dYcXeT1rAoQ",
    "chat_ids": [
        "123456789",
        "987654321"
    ]
}
```

Use a list for multiple recipients, or a single string for one person.
Then tune `hard_filters` and `priority_scoring` to your preferences — see **Configuration reference** below.

### 4. Run setup

```bash
cd ~/services/wohnungsfinder
chmod +x setup.sh
sudo ./setup.sh
```

The script checks the Python version, creates a virtual environment in `./venv` and installs the dependencies into it (Ubuntu 24.04+ refuses system-wide `pip install`), validates your config, runs all 324 tests, and offers to install the systemd service. `sudo` is only needed for that last step; everything else runs as your own user, so `venv/`, `data/` and `logs/` stay owned by you. If venv creation fails, install it with `sudo apt install python3-venv` and re-run. When asked `Install as a systemd service? [y/N]` → type `y`.

### 5. Verify

```bash
venv/bin/python main.py check          # config, data folder, site, Telegram test message, LLM
sudo systemctl status wohnungsfinder
sudo journalctl -u wohnungsfinder -f
```

You should see the scraper start, paginate through ~240 listings across ~24 pages, and go to sleep for ~12 minutes.

## Setup commands

`main.py` runs the scraper loop by default. Two extra commands help with setup;
both use the same config and environment variables as the loop.

| Command | What it does |
|---|---|
| `main.py check` | Tests each part once and says what to fix: the config is valid, the data folder is writable, the site answers with listings (one page request), the bot token works, a test message reaches every chat ID (and the admin chat), and the LLM endpoint answers. |
| `main.py check --skip-site` / `--skip-telegram` | The same without contacting the site or Telegram. |
| `main.py chat-id` | Lists the chats that messaged your bot in the last 24 hours, with a line to paste into `.env` or `settings.json`. Needs only the bot token, so it works before the rest of the config is done. It does not mark the messages as read, so you can run it again. |
| `main.py --version` | Prints the version. |

Exit codes: `0` all good, `1` something needs attention (the output says what),
`2` the config is invalid. With Docker, prefix the command:
`docker compose run --rm wohnungsfinder check`.

## Useful commands

```bash
# Restart after changing settings.json
sudo systemctl restart wohnungsfinder

# View last 100 log lines
sudo journalctl -u wohnungsfinder -n 100

# Query the database directly
sqlite3 ~/services/wohnungsfinder/data/listings.db

# How many listings seen total?
# SELECT COUNT(*) FROM listings;

# Recent HIGH priority listings that passed filters:
# SELECT address, cold_rent, total_rent, seen_at FROM listings
#   JOIN filter_results USING(url)
#   WHERE passed=1 AND priority='🔴 HIGH'
#   ORDER BY seen_at DESC LIMIT 20;

# Why were listings blocked?
# SELECT block_reason, COUNT(*) FROM filter_results
#   WHERE passed=0 GROUP BY block_reason ORDER BY 2 DESC;

# Score breakdown for a specific listing:
# SELECT reasons FROM filter_results WHERE url='https://...' ORDER BY seen_at DESC LIMIT 1;
```

## Configuration reference

All settings live in `config/settings.json`. Restart the service after any change.

The file is **checked at startup**. Typos in key names, text where a number
belongs (`"900"` instead of `900`), a scoring rule with two match types, and
similar mistakes stop the scraper with a list of every problem and its location,
for example:

```
config/settings.json has 2 problems:
  - hard_filters.max_total_rnt: unknown setting (typo?)
  - priority_scoring.rules[3].max (rule "Large: 3+ rooms"): Input should be a valid number
```

The scraper then exits with code 2, and the systemd unit does not restart it in
a loop. Fix the file and `sudo systemctl restart wohnungsfinder`. Keys starting
with `_` (e.g. `"_comment": "..."`) are ignored, so you can annotate the file.
`config_version` (currently `1`) marks the file format; leave it as shipped.

### Environment variables

| Variable | Effect |
|---|---|
| `WOHNUNGSFINDER_CONFIG` | Path to the settings file (default `config/settings.json`) |
| `WOHNUNGSFINDER_DATA_DIR` | Directory for the database (default `data/`) |
| `TELEGRAM_BOT_TOKEN` | Overrides `telegram.bot_token` |
| `TELEGRAM_CHAT_IDS` | Overrides `telegram.chat_ids` (comma-separated: `111,222`) |
| `TELEGRAM_ADMIN_CHAT_ID` | Overrides `telegram.admin_chat_id` |
| `LLM_API_KEY` | API key for the LLM endpoint (name set by `llm.api_key_env`) |

With systemd, put these in `/etc/default/wohnungsfinder` (read by all units),
which keeps the bot token out of `settings.json`. Make that file readable by
root only: `sudo chmod 600 /etc/default/wohnungsfinder`.

### `telegram`

| Key | Type | Description |
|---|---|---|
| `bot_token` | string | Token from @BotFather (or set `TELEGRAM_BOT_TOKEN`) |
| `chat_ids` | string or list | One chat ID or a list of chat IDs (or set `TELEGRAM_CHAT_IDS`) |
| `admin_chat_id` | string | Where breakage alerts go. Empty (default) = the first chat ID |
| `alert_after_failures` | integer | Alert after this many failed checks in a row (default `3`; `0` turns alerts off) |

The whole `telegram` section is optional when both environment variables are set.

**Breakage alerts.** A scraper fails quietly: if the site changes its layout or
blocks requests, no listings arrive and nothing looks wrong. So after
`alert_after_failures` failed checks in a row (the site is unreachable, asks us
to slow down, or the page yields 0 listings), the admin chat gets one message
with the last error and a hint. When a check works again it gets one "works
again" message. Nothing is sent in between, however long the outage. Without
Telegram the alert is written to the log instead.

### `hard_filters`

Listings matching any hard filter are dropped entirely and never scored or notified.

| Key | Type | Description |
|---|---|---|
| `max_total_rent` | number or null | Block listings above this total rent / Warmmiete (€) |
| `min_rooms` | number or null | Block listings with fewer rooms |
| `max_rooms` | number or null | Block listings with more rooms |
| `block_if_wbs_required` | bool | Block all WBS-required listings (set `true` if you don't hold a WBS) |
| `block_wbs_categories` | list | Block specific WBS categories e.g. `["WBS 100"]`. Matched against title, address, and — once enriched — the detail text / `wbs_tier`. |
| `block_keywords` | list | Block listings whose text contains any of these strings (case-insensitive). Searches title + address, plus the detail text / description once enriched (so markers buried in the listing body are caught). Without enrichment, only the title/address are available. |

### `priority_scoring`

Each rule adds points if the listing matches. Final score determines the label: 🔴 HIGH, 🟡 MEDIUM, or ⚪ LOW.

```json
"rules": [
    { "name": "No WBS required",  "field": "wbs",        "match": "nicht erforderlich", "points": 30 },
    { "name": "Total rent <€900", "field": "total_rent",  "max": 900,                    "points": 25 },
    { "name": "Total rent <€1100","field": "total_rent",  "min": 900, "max": 1100,       "points": 15 },
    { "name": "Has balcony",      "field": "features",    "contains": "Balkon",           "points": 10 },
    { "name": "District: Mitte",  "field": "district",    "contains": "Mitte",            "points": 15 }
],
"thresholds": {
    "high":   50,
    "medium": 25
}
```

Rule match types:

| Type | Example | Matches when |
|---|---|---|
| `match` | `"match": "nicht erforderlich"` | Field equals this value exactly |
| `contains` | `"contains": "Balkon"` | Field contains this substring |
| `min` | `"min": 3` | Numeric field ≥ value |
| `max` | `"max": 900` | Numeric field ≤ value |
| `min` + `max` | `"min": 900, "max": 1100` | Numeric field is within range |

**Available fields:**

| Field | Type | Description |
|---|---|---|
| `cold_rent` | number | Base rent (Kaltmiete) in € |
| `total_rent` | number | Total rent incl. extras (Warmmiete) in € — recommended for scoring |
| `rooms` | number | Number of rooms |
| `size_m2` | number | Living area in m² |
| `year_built` | number | Year of construction |
| `wbs` | text | `"nicht erforderlich"` or `"erforderlich"` |
| `district` | text | Berlin Bezirk e.g. `"Pankow"`, `"Mitte"` |
| `address` | text | Full address string |
| `title` | text | Listing title |
| `features` | list | `"Balkon"`, `"Loggia"`, `"Aufzug"`, `"Keller"`, `"Garten"`, `"Barrierefrei"`, `"Rollstuhlgerecht"`, `"Einbauküche"`, `"Badewanne"`, `"Dusche"`, `"Gäste WC"`, `"Parkett"`, `"Stellplatz"`, `"Tiefgarage"`, `"Möbliert"` |

> **Note on cold rent vs total rent:** `cold_rent` is the base rent shown prominently on each listing card. `total_rent` includes additional costs (Nebenkosten) and is what you actually pay each month. Using `total_rent` for scoring is more accurate since Nebenkosten vary significantly between buildings.

### `scraper`

| Key | Default | Description |
|---|---|---|
| `interval_minutes` | `12` | How often to check for new listings. **Minimum 10**: lower values are raised to 10 with a warning |
| `jitter_minutes` | `3` | Random ± added to interval (avoids fixed schedule). Minimum 2, at most half the interval |
| `request_timeout` | `30` | HTTP timeout in seconds |
| `store_file` | `listings.db` | SQLite database. Relative paths are inside the data dir (`WOHNUNGSFINDER_DATA_DIR`, default `data/`); the older spelling `data/listings.db` means the same file |
| `log_file` | *(unset)* | Optional extra log file, relative to the project folder. Unset = log to stdout only (journald / Docker capture it) |
| `log_level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, or `ERROR` |

**Pacing when things go wrong.** If a cycle fails (site unreachable, or 0
listings parsed), the next wait doubles each time it fails again (12 → 24 → 48
min, capped at 60 min) and returns to normal after a good cycle. If the site
answers *429 Too Many Requests* (or 503 with a `Retry-After`), the cycle stops
immediately and the next one waits at least as long as the site asked. Requests
identify themselves as `wohnungsfinder/<version> (+https://github.com/shuvanon/wohnungsfinder)`.

### `llm` (optional detail-page enrichment)

When enabled, each listing that passes the cheap hard filters has its **detail
page** fetched and run through an LLM that extracts structured fields the list
view misses (see **How it works**, step 5). The backend is any
**OpenAI-compatible** `/v1/chat/completions` endpoint — a self-hosted server on
your own machine, a local runtime like Ollama, or a cheap cloud API. Switching
backends is a config change, not a code change.

| Key | Default | Description |
|---|---|---|
| `enabled` | `false` | Master switch. When `false`, the pipeline runs on list-view data only (unchanged behaviour). |
| `base_url` | `http://localhost:8000/v1` | Base URL of the OpenAI-compatible endpoint (no trailing `/chat/completions`). |
| `model` | `gemma-2-2b-it` | Model name to request. |
| `api_key_env` | `LLM_API_KEY` | Name of the **environment variable** holding the API key. Leave the variable unset for a local server that needs no key. |
| `timeout` | `60` | Per-request timeout in seconds. |
| `max_detail_chars` | `8000` | Cap on detail-page text sent to the model (bounds prompt size / latency). Most rent/WBS/energy facts are early on the page; 5000 is a good value for a CPU server. |
| `max_tokens` | `512` | Cap on the model's output. The extraction JSON is small, so this is ample — it exists to bound the worst case (an uncapped model can run away and generate until it fills the context, blowing the timeout). |
| `disable_thinking` | `true` | Sends `chat_template_kwargs: {enable_thinking: false}`. **Required for reasoning models** (e.g. gemma "thinking" variants) — otherwise the model spends the whole `max_tokens` budget on chain-of-thought and returns an empty/truncated answer ("unparseable JSON"). Honoured by llama.cpp and most OpenAI-compatible servers; harmless if ignored. Set `false` only if your backend rejects the field. |
| `enrich_scope` | `survivors` | `survivors` = cheap-filter on list data first, only enrich passers; `all` = enrich every new listing (detail page is the sole authority). |
| `max_enrich_per_cycle` | `15` | Max listings enriched per cycle. Leftovers stay pending and drain next cycle. |
| `max_enrich_seconds` | `480` | Wall-clock cap on the enrichment phase per cycle (`0` = no cap). Keeps a burst from overrunning the scrape interval. |

The extractor re-reads the **whole datasheet** from the detail page and those
values overwrite the list data. It returns:

- **Datasheet fields** (overwrite the list value): `total_rent`, `cold_rent`,
  `rooms`, `size_m2`, `wbs`, `year_built`, `available`, `features`.
- **Detail-only fields** (not in the list view): `wbs_tier`, `heizkosten`,
  `deposit`, `energy_class`, `heating_type`, `pets_allowed`,
  `description_summary`.

All are stored on the listing and usable as `field` values in `hard_filters` /
`priority_scoring`. The merge is **detail-wins**: each field the LLM returns
overwrites the list value; a field the page doesn't yield keeps the list value.
The LLM never makes the pass/fail decision itself — it only fills fields; your
rules still decide, now on the corrected datasheet. If the endpoint is
unreachable or returns bad output, enrichment degrades gracefully and the
listing is processed on list-view data alone.

The raw detail-page text and a `detail_fetched_at` timestamp are also stored,
so extraction can be re-run after a prompt/model change without re-fetching.

## Viewing the data

The SQLite database at `data/listings.db` contains two tables:

**`listings`** — every apartment ever seen, with all parsed (and, when enrichment is on, detail-corrected) fields. `detail_fetched_at` shows when the detail page was enriched; `processed_at IS NULL` marks listings still queued for enrichment.

**`filter_results`** — one row per new listing per cycle, recording whether it passed filters, why it was blocked, its priority label, score, and score breakdown.

You can query it directly on the server with `sqlite3`, or copy it to your local machine and open it in a GUI like [TablePlus](https://tableplus.com/) or [DBeaver](https://dbeaver.io/).

### Browse & analyse with Datasette (recommended)

[Datasette](https://datasette.io/) gives an instant read-only web UI over the
database — per-listing views, one-click facets (district, WBS, energy class,
heating type), a SQL console, and CSV/JSON export. It opens the DB read-only, so
it runs safely alongside the scraper.

```bash
cd ~/services/wohnungsfinder
venv/bin/pip install datasette datasette-vega   # datasette-vega adds simple charts
scripts/run-service.sh datasette                # binds 127.0.0.1:8001 by default
```

Then open `http://127.0.0.1:8001/` on the same machine. To reach it from other
devices, choose the bind address with `WF_BIND_HOST` (see
[Bind address for the API and Datasette](#bind-address-for-the-api-and-datasette)).
`analysis/metadata.json`
ships a set of canned queries (passed-by-score, cheapest, stats by district,
block reasons, WBS/energy breakdowns, enrichment coverage) and facet config.

To run it 24/7, install the bundled unit:

```bash
sudo cp analysis/datasette.service /etc/systemd/system/   # (edit User/Group/WorkingDirectory)
sudo systemctl daemon-reload && sudo systemctl enable --now datasette
```

A few ready-made queries for the SQL console (also available as canned queries):

```sql
-- Passed listings, best score first (latest decision per URL)
SELECT f.priority, f.score, l.total_rent, l.rooms, l.size_m2, l.district, l.wbs, l.url
FROM listings l JOIN filter_results f ON f.url = l.url
WHERE f.id = (SELECT MAX(id) FROM filter_results WHERE url = l.url) AND f.passed = 1
ORDER BY f.score DESC, l.total_rent ASC;

-- Why listings were blocked
SELECT block_reason, COUNT(*) AS n FROM filter_results
WHERE passed = 0 GROUP BY block_reason ORDER BY n DESC;
```

> **Datasette 1.0+:** canned queries and facets moved from `metadata.json` into a
> separate `datasette.yaml` config file. If you're on 1.0+, the UI still works;
> move the `queries`/`facets` blocks per the current Datasette docs, or just
> paste the SQL above into the SQL console.

## HTTP API (read-only)

A small **FastAPI** service exposes the listings as JSON so other tools (e.g. an
auto-applier) can consume them over the network without touching the SQLite file.
It opens the DB read-only (`PRAGMA query_only`), safe alongside the scraper.

```bash
cd ~/services/wohnungsfinder
scripts/run-service.sh api      # binds 127.0.0.1:8002 by default
```

FastAPI and uvicorn are already in `requirements.txt`, so `setup.sh` installed
them. Interactive docs are auto-generated at `/docs`. To serve other devices,
see [Bind address for the API and Datasette](#bind-address-for-the-api-and-datasette).

| Endpoint | Description |
|---|---|
| `GET /health` | Status, listing count, schema version |
| `GET /listings` | All listings (datasheet without `detail_text`), newest first. Filters: `limit`, `offset`, `district`, `min_rent`, `max_rent`, `wbs` |
| `GET /listing?url=<urlencoded>` | One listing's full datasheet (incl. `detail_text`) |
| `GET /candidates` | **Passed** listings + `priority`/`score`, newest first. `since=<ISO seen_at>` for incremental polling; `limit`/`offset` |

Configure the local bind host/port in the `api` block of `settings.json` (used by
`python3 -m api.server` for dev). To run it 24/7, install the bundled unit:

```bash
sudo cp api/wohnungsfinder-api.service /etc/systemd/system/   # (edit User/Group/WorkingDirectory)
sudo systemctl daemon-reload && sudo systemctl enable --now wohnungsfinder-api
```

Example — poll for new candidates:

```bash
curl "http://127.0.0.1:8002/candidates?limit=20"
```

### Bind address for the API and Datasette

Both services listen on **`127.0.0.1` (this machine only)** by default. Neither
has authentication, so choose deliberately. The systemd units read optional
settings from `/etc/default/wohnungsfinder`:

```bash
# /etc/default/wohnungsfinder
WF_BIND_HOST=tailscale      # 127.0.0.1 (default) | tailscale | any IP of this host
WF_API_PORT=8002            # optional
WF_DATASETTE_PORT=8001      # optional
# LLM_API_KEY=...           # optional, for a cloud LLM endpoint
```

`WF_BIND_HOST=tailscale` waits for Tailscale to come up and binds to this host's
tailnet IP, so the service is reachable from your other Tailscale devices and
nowhere else. Tailscale is **optional**; without it, keep the default or use a
LAN IP behind your router's firewall. Never use `0.0.0.0` on a machine reachable
from the internet. After editing the file: `sudo systemctl restart wohnungsfinder-api datasette`.

### Running the scraper + API together

The scraper and the API are **separate services** (independent failure — an API
crash can't take down the scraper). `wohnungsfinder.target` groups them under one
handle: the target `Wants=` both, and each service is `PartOf=` the target, so
`stop`/`restart` on the target propagates to both.

```bash
sudo cp wohnungsfinder.service     /etc/systemd/system/   # (edit User/WorkingDirectory)
sudo cp api/wohnungsfinder-api.service /etc/systemd/system/   # (edit User/Group/WorkingDirectory)
sudo cp wohnungsfinder.target      /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wohnungsfinder.target         # starts both, and at boot

# grouped control
sudo systemctl restart wohnungsfinder.target              # restarts both
sudo systemctl stop    wohnungsfinder.target              # stops both
systemctl list-dependencies wohnungsfinder.target         # see the group

# individual control still works
sudo systemctl restart wohnungsfinder-api
```

The target's `Wants=` starts both even if the individual services aren't
separately enabled, so you can manage everything through the target alone
(optionally `systemctl disable wohnungsfinder wohnungsfinder-api` so only the
target autostarts them).

## Running tests

```bash
./run-tests.sh           # activates venv if present, prefers pytest, falls back to unittest
./run-tests.sh -v        # extra args pass through (verbose)
```

Or run a runner directly:

```bash
python3 -m pytest tests/ -v
python3 -m unittest discover -s tests -v   # no extra dependency
```

Safe to run anytime, including on the deployment server — every test mocks HTTP and uses in-memory SQLite, so it never touches `settings.json`, the live database, or sends Telegram messages.

324 tests covering parser, hard filter, priority scorer, store, detail fetcher, LLM extraction, API, formatter, Telegram notifier, breakage alerts, the `check` and `chat-id` commands, config loader, HTTP rate-limit handling, and the main loop's pacing, heartbeat and command line.

### Python versions

CI runs the tests on Python 3.10, 3.11, 3.12, 3.13 and 3.14; the Docker image
uses 3.12. `setup.sh` needs 3.10 or newer.

## Versions and releases

Releases follow [semantic versioning](https://semver.org/) and are listed in
[CHANGELOG.md](CHANGELOG.md) and on the GitHub releases page. A new major
version (2.0.0) means you may have to change `settings.json` or your setup; the
changelog says what to do. Minor and patch releases never need changes. That is
why the Compose file follows the `1` image tag by default: you get every 1.x
fix with `docker compose pull`, never a breaking 2.0. `main.py --version` and
the API's `/health` show the running version.

### For maintainers

**Dependencies.** Edit `requirements.in` (direct dependencies, minimum
versions), then regenerate the pinned `requirements.txt` with the *oldest*
supported Python, so packages that only old Pythons need are included:

```bash
docker run --rm -v "$PWD:/src" -w /src python:3.10-slim sh -c \
  "pip install -q pip-tools && pip-compile --generate-hashes --strip-extras --allow-unsafe -o requirements.txt requirements.in"
```

Dependabot opens weekly grouped PRs for Python packages, GitHub Actions (pinned
to commit SHAs) and the Docker images; CI runs on each. If a Dependabot PR
fails only on Python 3.10, it dropped a 3.10-only package: re-run the command
above on that branch.

**Making a release.**
1. Move the `[Unreleased]` notes in `CHANGELOG.md` under a new version heading.
2. Set the same version in `version.py` (it is in the User-Agent, `--version`
   and `/health`).
3. Commit, then tag and push: `git tag v1.1.0 && git push origin main v1.1.0`.

The release workflow re-runs CI, refuses a tag that does not match
`version.py` or has no changelog section, pushes the image to
`ghcr.io/shuvanon/wohnungsfinder` as `1.1.0`, `1.1`, `1` and `latest` for amd64
and arm64, and creates the GitHub release from the changelog. A tag like
`v1.1.0-rc.1` becomes a pre-release and does not move `1` or `latest`. After
the very first release, make the package public once under GitHub →
Packages → wohnungsfinder → Package settings, or `docker compose pull` will
ask for a login.

## Updating the code

```bash
cd ~/services/wohnungsfinder
git pull
venv/bin/pip install -r requirements.txt    # pick up any new dependencies
sudo systemctl restart wohnungsfinder
```

The database schema migrates itself on start. If the update changed a
`.service` file, copy it to `/etc/systemd/system/` again and run
`sudo systemctl daemon-reload`.

> **Upgrading from an install made before `scripts/run-service.sh` existed:**
> the API and Datasette units used to bind to the Tailscale IP automatically.
> They now default to `127.0.0.1`. When you copy the new units, add
> `WF_BIND_HOST=tailscale` to `/etc/default/wohnungsfinder` to keep the old
> behaviour. Your old units keep working until you replace them.

## Responsible use

This is a personal tool, published for reference and for personal use. If you run it:

- **Be polite to the sites you scrape.** The defaults are deliberately gentle —
  one pass every ~12 minutes with random jitter, and detail-page fetches are
  naturally spaced by the enrichment step. The code enforces a 10-minute
  minimum, backs off after failures, honours `Retry-After`, and sends an honest
  User-Agent. Please don't patch these out: every copy of this tool hits the
  same site.
- **Check the Terms of Use** of inberlinwohnen.de and of each landlord's site
  before running it, and comply with them. How you use this tool is your
  responsibility.
- **Keep the API private.** It has no authentication: it defaults to `127.0.0.1`
  and is meant to be bound to a private address (e.g. a VPN/tailnet IP). Binding
  it to `0.0.0.0` exposes your listings database, read-only, to the network.
- **Never commit your config.** `config/settings.json` holds your Telegram bot
  token and is gitignored — use `config/settings.json.example` as the template.
- This project is **not affiliated with, endorsed by, or associated with**
  inberlinwohnen.de or any of the Berlin housing companies.

## License

[MIT](LICENSE) © 2026 Shuvanon Razik
