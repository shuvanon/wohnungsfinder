"""
config/loader.py — Central config loader.

Loads settings.json once, applies environment overrides, validates every
section, enforces the politeness floor and resolves file paths. Import this
instead of doing raw json.load() anywhere in the codebase.

Usage:
    from config.loader import load_config, ConfigError
    cfg = load_config()

Environment variables:
    WOHNUNGSFINDER_CONFIG    path to settings.json   (default: config/settings.json)
    WOHNUNGSFINDER_DATA_DIR  directory for the DB    (default: data/)
    TELEGRAM_BOT_TOKEN       overrides telegram.bot_token
    TELEGRAM_CHAT_IDS        overrides telegram.chat_ids (comma-separated)
    TELEGRAM_ADMIN_CHAT_ID   overrides telegram.admin_chat_id

Validation only *checks* the file: the dict returned is the file's own content
(plus the overrides and derived keys below), so the rest of the code keeps
reading it exactly as before. Derived keys added under "scraper":
    store_path      absolute path of the SQLite database
    heartbeat_path  heartbeat.json next to the database (liveness, see main.py)
    log_path        absolute path of the log file, or None (stdout only)
Messages worth logging (clamped values, env overrides, unknown rule fields)
are collected in cfg["_notices"] because logging is not set up yet when the
config is loaded.
"""

import json
import os
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

BASE_DIR = Path(__file__).resolve().parent.parent

CONFIG_ENV   = "WOHNUNGSFINDER_CONFIG"
DATA_DIR_ENV = "WOHNUNGSFINDER_DATA_DIR"
DEFAULT_CONFIG_PATH = BASE_DIR / "config" / "settings.json"
DEFAULT_DATA_DIR    = BASE_DIR / "data"

# Bump when settings.json changes incompatibly; configs without the key are v1.
CONFIG_VERSION = 1

# Politeness floor. Every self-hosted copy scrapes the same site, so these are
# enforced here rather than only asked for in the README.
MIN_INTERVAL_MINUTES = 10
MIN_JITTER_MINUTES   = 2

DEFAULT_SCRAPER_URL = "https://www.inberlinwohnen.de/wohnungsfinder"

# Fields a priority rule can usefully reference (list view + LLM enrichment).
# Anything else is allowed but reported, since it will probably never match.
KNOWN_LISTING_FIELDS = {
    "url", "title", "address", "district", "rooms", "size_m2", "cold_rent",
    "total_rent", "wbs", "available", "posted", "floor", "year_built",
    "features", "wbs_required", "wbs_tier", "heizkosten", "deposit",
    "energy_class", "heating_type", "pets_allowed", "description_summary",
}


class ConfigError(ValueError):
    """settings.json is missing, unreadable or invalid. The message is user-facing."""


# ── Schema ─────────────────────────────────────────────────────────────────────

class _Section(BaseModel):
    # strict: "900" is not a number and 1 is not a boolean, because the rest of
    # the code uses the raw values. extra="forbid": catches typos in key names.
    model_config = ConfigDict(strict=True, extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _ignore_comment_keys(cls, data):
        # JSON has no comments; allow "_comment"-style keys anywhere.
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if not str(k).startswith("_")}
        return data


class TelegramConfig(_Section):
    bot_token: str = ""
    chat_ids: Any = []
    # Where breakage alerts go; empty = the first chat ID.
    admin_chat_id: Any = ""
    # Alert after this many failed cycles in a row; 0 turns alerts off.
    alert_after_failures: int = 3

    @field_validator("chat_ids")
    @classmethod
    def _chat_ids_shape(cls, v):
        items = v if isinstance(v, list) else [v]
        for item in items:
            if isinstance(item, bool) or not isinstance(item, (str, int)):
                raise ValueError("must be a chat ID (text or number) or a list of them")
        return v

    @field_validator("admin_chat_id")
    @classmethod
    def _admin_shape(cls, v):
        if isinstance(v, bool) or not isinstance(v, (str, int)):
            raise ValueError("must be a single chat ID (text or number)")
        return v

    @field_validator("alert_after_failures")
    @classmethod
    def _alert_not_negative(cls, v):
        if v < 0:
            raise ValueError("must not be negative (0 turns alerts off)")
        return v


class HardFiltersConfig(_Section):
    max_total_rent: Optional[float] = None
    min_rooms: Optional[float] = None
    max_rooms: Optional[float] = None
    block_if_wbs_required: bool = False
    block_wbs_categories: list[str] = []
    block_keywords: list[str] = []

    @model_validator(mode="after")
    def _room_range(self):
        if self.min_rooms is not None and self.max_rooms is not None and self.min_rooms > self.max_rooms:
            raise ValueError("min_rooms is larger than max_rooms")
        return self


class RuleConfig(_Section):
    name: str
    field: str
    points: float
    match: Optional[str] = None
    contains: Optional[str] = None
    min: Optional[float] = None
    max: Optional[float] = None

    @model_validator(mode="after")
    def _one_kind_of_match(self):
        kinds = [
            k for k, present in (
                ("match", self.match is not None),
                ("contains", self.contains is not None),
                ("min/max", self.min is not None or self.max is not None),
            ) if present
        ]
        if not kinds:
            raise ValueError("needs one of: match, contains, min/max")
        if len(kinds) > 1:
            raise ValueError(f"uses {' and '.join(kinds)} — pick exactly one (only the first would apply)")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min is larger than max")
        return self


class ThresholdsConfig(_Section):
    high: float = 50
    medium: float = 25

    @model_validator(mode="after")
    def _ordered(self):
        if self.high < self.medium:
            raise ValueError("high must be at least medium")
        return self


class PriorityScoringConfig(_Section):
    rules: list[RuleConfig] = []
    thresholds: ThresholdsConfig = ThresholdsConfig()


class LLMConfig(_Section):
    enabled: bool = False
    base_url: str = ""
    model: str = ""
    api_key_env: Optional[str] = "LLM_API_KEY"
    timeout: float = 60
    max_detail_chars: int = 8000
    max_tokens: int = 512
    disable_thinking: bool = True
    enrich_scope: Literal["survivors", "all"] = "survivors"
    max_enrich_per_cycle: int = 15
    max_enrich_seconds: float = 480


class ScraperConfig(_Section):
    url: str = DEFAULT_SCRAPER_URL
    interval_minutes: float = 12
    jitter_minutes: float = 3
    request_timeout: float = 30
    store_file: str = "listings.db"
    log_file: Optional[str] = None
    log_level: str = "INFO"

    @field_validator("log_level")
    @classmethod
    def _level(cls, v):
        if v.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValueError("must be DEBUG, INFO, WARNING or ERROR")
        return v

    @field_validator("interval_minutes", "jitter_minutes", "request_timeout")
    @classmethod
    def _not_negative(cls, v):
        if v < 0:
            raise ValueError("must not be negative")
        return v


class APIConfig(_Section):
    host: str = "127.0.0.1"
    port: int = 8002


class AppConfig(_Section):
    config_version: int = CONFIG_VERSION
    telegram: Optional[TelegramConfig] = None
    hard_filters: HardFiltersConfig
    priority_scoring: PriorityScoringConfig
    scraper: ScraperConfig
    llm: Optional[LLMConfig] = None
    api: Optional[APIConfig] = None


# ── Public API ─────────────────────────────────────────────────────────────────

def load_config(path: Path | str | None = None) -> dict:
    """
    Load, validate and return the settings dict.

    `path` defaults to $WOHNUNGSFINDER_CONFIG, then config/settings.json.

    Raises:
        ConfigError — file missing, invalid JSON, or invalid settings. The
                      message lists every problem with its key path.
    """
    path = Path(path or os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG_PATH)
    notices: list[str] = []

    cfg = _read_json(path)
    _apply_env_overrides(cfg, notices)

    version = cfg.get("config_version", CONFIG_VERSION)
    if isinstance(version, int) and not isinstance(version, bool) and version > CONFIG_VERSION:
        raise ConfigError(
            f"{path} has config_version {version}, but this version of wohnungsfinder "
            f"only understands up to {CONFIG_VERSION}. Upgrade wohnungsfinder."
        )

    try:
        AppConfig.model_validate(cfg)
    except ValidationError as e:
        raise ConfigError(_format_errors(path, cfg, e)) from None

    scraper = cfg["scraper"]
    scraper.setdefault("url", DEFAULT_SCRAPER_URL)
    _enforce_politeness(scraper, notices)
    _warn_unknown_rule_fields(cfg, notices)

    store_path = _resolve_store_path(scraper.get("store_file", "listings.db"))
    scraper["store_path"] = str(store_path)
    scraper["heartbeat_path"] = str(store_path.with_name("heartbeat.json"))
    log_file = scraper.get("log_file")
    scraper["log_path"] = str(_resolve(log_file, BASE_DIR)) if log_file else None

    cfg["_notices"] = notices
    return cfg


# ── Steps ──────────────────────────────────────────────────────────────────────

def _read_json(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(
            f"Config file not found: {path}\n"
            f"Copy config/settings.json.example to config/settings.json and fill in your values"
            f" (or point {CONFIG_ENV} at your file)."
        )
    if path.is_dir():
        # Docker creates an empty directory when a bind-mounted file is missing.
        raise ConfigError(
            f"{path} is a directory, not a file. This happens when Docker mounts a "
            f"settings.json that did not exist yet. Delete that directory, copy "
            f"config/settings.json.example to config/settings.json, and start again."
        )
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except json.JSONDecodeError as e:
        raise ConfigError(
            f"{path} is not valid JSON — line {e.lineno}, column {e.colno}: {e.msg}. "
            f"Look for a missing comma or quote just before that spot."
        ) from None
    if not isinstance(cfg, dict):
        raise ConfigError(f"{path} must contain a JSON object ({{ ... }}) at the top level.")
    return cfg


def _apply_env_overrides(cfg: dict, notices: list[str]) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_ids = os.environ.get("TELEGRAM_CHAT_IDS", "").strip()
    admin = os.environ.get("TELEGRAM_ADMIN_CHAT_ID", "").strip()
    if not (token or chat_ids or admin):
        return
    telegram = cfg.get("telegram")
    if not isinstance(telegram, dict):
        telegram = cfg["telegram"] = {}
    if token:
        telegram["bot_token"] = token
        notices.append("telegram.bot_token taken from TELEGRAM_BOT_TOKEN")
    if chat_ids:
        telegram["chat_ids"] = [c.strip() for c in chat_ids.split(",") if c.strip()]
        notices.append("telegram.chat_ids taken from TELEGRAM_CHAT_IDS")
    if admin:
        telegram["admin_chat_id"] = admin
        notices.append("telegram.admin_chat_id taken from TELEGRAM_ADMIN_CHAT_ID")


def _enforce_politeness(scraper: dict, notices: list[str]) -> None:
    interval = scraper.get("interval_minutes", 12)
    if interval < MIN_INTERVAL_MINUTES:
        notices.append(
            f"scraper.interval_minutes={interval} is below the minimum of "
            f"{MIN_INTERVAL_MINUTES} — using {MIN_INTERVAL_MINUTES}"
        )
        interval = MIN_INTERVAL_MINUTES
    scraper["interval_minutes"] = interval

    jitter = scraper.get("jitter_minutes", 3)
    if jitter < MIN_JITTER_MINUTES:
        notices.append(
            f"scraper.jitter_minutes={jitter} is below the minimum of "
            f"{MIN_JITTER_MINUTES} — using {MIN_JITTER_MINUTES}"
        )
        jitter = MIN_JITTER_MINUTES
    # Jitter is applied as ±jitter; more than half the interval would allow
    # near-zero sleeps between cycles.
    max_jitter = interval / 2
    if jitter > max_jitter:
        notices.append(
            f"scraper.jitter_minutes={jitter} is more than half the interval — using {max_jitter:g}"
        )
        jitter = max_jitter
    scraper["jitter_minutes"] = jitter


def _warn_unknown_rule_fields(cfg: dict, notices: list[str]) -> None:
    for rule in cfg["priority_scoring"].get("rules", []):
        if rule["field"] not in KNOWN_LISTING_FIELDS:
            notices.append(
                f"priority rule \"{rule['name']}\" uses field \"{rule['field']}\", "
                f"which listings don't have — it will never match"
            )


def _resolve_store_path(store_file: str) -> Path:
    """
    Absolute paths are used as-is. Relative paths live in the data directory
    ($WOHNUNGSFINDER_DATA_DIR, default data/). A leading "data/" — how older
    configs spelled it ("data/listings.db") — is dropped so both spellings land
    in the same place.
    """
    p = Path(store_file)
    if p.is_absolute():
        return p
    if p.parts and p.parts[0] == "data":
        p = Path(*p.parts[1:]) if len(p.parts) > 1 else Path("listings.db")
    data_dir = Path(os.environ.get(DATA_DIR_ENV) or DEFAULT_DATA_DIR)
    return _resolve(p, data_dir)


def _resolve(p: Path | str, base: Path) -> Path:
    p = Path(p)
    return p if p.is_absolute() else (base / p)


def _format_errors(path: Path, cfg: dict, err: ValidationError) -> str:
    lines = []
    for e in err.errors():
        loc = _format_loc(e["loc"])
        hint = _rule_name(cfg, e["loc"])
        msg = e["msg"].removeprefix("Value error, ")
        if e["type"] == "extra_forbidden":
            msg = "unknown setting (typo?)"
        elif e["type"] == "missing":
            msg = "required setting is missing"
        lines.append(f"  - {loc}{hint}: {msg}")
    count = len(lines)
    return f"{path} has {count} problem{'s' if count != 1 else ''}:\n" + "\n".join(lines)


def _format_loc(loc: tuple) -> str:
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out or "(top level)"


def _rule_name(cfg: dict, loc: tuple) -> str:
    """For errors inside priority_scoring.rules[i], name the rule — easier to find."""
    if len(loc) >= 3 and loc[0] == "priority_scoring" and loc[1] == "rules" and isinstance(loc[2], int):
        try:
            name = cfg["priority_scoring"]["rules"][loc[2]].get("name")
        except (KeyError, IndexError, TypeError, AttributeError):
            return ""
        if name:
            return f' (rule "{name}")'
    return ""
