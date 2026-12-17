"""
tests/test_config.py — Tests for config/loader.py

Each test writes a settings.json into a temp directory, so the real config is
never read. Environment variables are patched per test.
"""

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent))

from config import loader
from config.loader import ConfigError, load_config

EXAMPLE = Path(__file__).parent.parent / "config" / "settings.json.example"

_ENV_KEYS = ("WOHNUNGSFINDER_CONFIG", "WOHNUNGSFINDER_DATA_DIR", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_IDS",
             "TELEGRAM_ADMIN_CHAT_ID")


def _minimal() -> dict:
    return {
        "telegram": {"bot_token": "123:abc", "chat_ids": ["111"]},
        "hard_filters": {"max_total_rent": 1100},
        "priority_scoring": {
            "rules": [{"name": "Cheap", "field": "total_rent", "max": 900, "points": 20}],
            "thresholds": {"high": 50, "medium": 25},
        },
        "scraper": {"interval_minutes": 12, "jitter_minutes": 3},
    }


class _Base(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        env = {k: v for k, v in os.environ.items() if k not in _ENV_KEYS}
        self._env = patch.dict(os.environ, env, clear=True)
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def write(self, cfg, name="settings.json") -> Path:
        path = self.dir / name
        text = cfg if isinstance(cfg, str) else json.dumps(cfg)
        path.write_text(text, encoding="utf-8")
        return path

    def load(self, cfg) -> dict:
        return load_config(self.write(cfg))

    def assertConfigError(self, cfg, *fragments):
        with self.assertRaises(ConfigError) as ctx:
            self.load(cfg)
        for fragment in fragments:
            self.assertIn(fragment, str(ctx.exception))
        return str(ctx.exception)


class TestValidConfigs(_Base):

    def test_shipped_template_is_valid(self):
        cfg = load_config(EXAMPLE)
        self.assertIn("store_path", cfg["scraper"])

    def test_minimal_config_loads(self):
        cfg = self.load(_minimal())
        self.assertEqual(cfg["hard_filters"]["max_total_rent"], 1100)
        self.assertEqual(cfg["_notices"], [])

    def test_returns_file_content_unchanged(self):
        """Validation only checks — values reach the code exactly as written."""
        raw = _minimal()
        cfg = self.load(copy.deepcopy(raw))
        self.assertEqual(cfg["priority_scoring"], raw["priority_scoring"])
        self.assertEqual(cfg["telegram"], raw["telegram"])

    def test_comment_keys_allowed_everywhere(self):
        raw = _minimal()
        raw["_comment"] = "top"
        raw["hard_filters"]["_note"] = "section"
        raw["priority_scoring"]["rules"][0]["_why"] = "rule"
        self.load(raw)

    def test_telegram_section_optional(self):
        raw = _minimal()
        del raw["telegram"]
        self.load(raw)

    def test_single_string_chat_id(self):
        raw = _minimal()
        raw["telegram"]["chat_ids"] = "111"
        self.load(raw)

    def test_scraper_url_defaulted(self):
        cfg = self.load(_minimal())
        self.assertEqual(cfg["scraper"]["url"], loader.DEFAULT_SCRAPER_URL)


class TestFileErrors(_Base):

    def test_missing_file(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config(self.dir / "nope.json")
        self.assertIn("settings.json.example", str(ctx.exception))

    def test_invalid_json_reports_line(self):
        text = '{\n  "scraper": {\n    "interval_minutes": 12\n    "jitter_minutes": 3\n  }\n}'
        self.assertConfigError(text, "line 4", "missing comma")

    def test_directory_instead_of_file(self):
        """What Docker leaves behind when the bind-mounted file was missing."""
        folder = self.dir / "settings.json"
        folder.mkdir()
        with self.assertRaises(ConfigError) as ctx:
            load_config(folder)
        self.assertIn("is a directory", str(ctx.exception))

    def test_top_level_must_be_object(self):
        self.assertConfigError("[1, 2]", "JSON object")

    def test_config_path_from_env(self):
        path = self.write(_minimal(), name="elsewhere.json")
        with patch.dict(os.environ, {"WOHNUNGSFINDER_CONFIG": str(path)}):
            cfg = load_config()
        self.assertEqual(cfg["hard_filters"]["max_total_rent"], 1100)


class TestValidationErrors(_Base):

    def test_unknown_key_is_reported_with_path(self):
        raw = _minimal()
        raw["hard_filters"]["max_total_rnt"] = 900
        self.assertConfigError(raw, "hard_filters.max_total_rnt", "unknown setting")

    def test_string_number_rejected(self):
        raw = _minimal()
        raw["hard_filters"]["max_total_rent"] = "900"
        self.assertConfigError(raw, "hard_filters.max_total_rent", "valid number")

    def test_bool_must_be_bool(self):
        raw = _minimal()
        raw["hard_filters"]["block_if_wbs_required"] = "yes"
        self.assertConfigError(raw, "hard_filters.block_if_wbs_required")

    def test_rule_error_names_index_and_rule(self):
        raw = _minimal()
        raw["priority_scoring"]["rules"][0]["max"] = "900"
        self.assertConfigError(raw, "priority_scoring.rules[0].max", 'rule "Cheap"')

    def test_rule_with_two_match_kinds_rejected(self):
        raw = _minimal()
        raw["priority_scoring"]["rules"][0]["contains"] = "x"
        self.assertConfigError(raw, "rules[0]", "pick exactly one")

    def test_rule_without_match_kind_rejected(self):
        raw = _minimal()
        raw["priority_scoring"]["rules"] = [{"name": "Empty", "field": "rooms", "points": 5}]
        self.assertConfigError(raw, "needs one of")

    def test_rule_min_above_max_rejected(self):
        raw = _minimal()
        raw["priority_scoring"]["rules"][0]["min"] = 1000
        self.assertConfigError(raw, "min is larger than max")

    def test_thresholds_order(self):
        raw = _minimal()
        raw["priority_scoring"]["thresholds"] = {"high": 10, "medium": 25}
        self.assertConfigError(raw, "high must be at least medium")

    def test_missing_required_section(self):
        raw = _minimal()
        del raw["hard_filters"]
        self.assertConfigError(raw, "hard_filters", "required setting is missing")

    def test_bad_enrich_scope(self):
        raw = _minimal()
        raw["llm"] = {"enabled": False, "enrich_scope": "everything"}
        self.assertConfigError(raw, "llm.enrich_scope")

    def test_bad_log_level(self):
        raw = _minimal()
        raw["scraper"]["log_level"] = "LOUD"
        self.assertConfigError(raw, "scraper.log_level")

    def test_all_problems_reported_at_once(self):
        raw = _minimal()
        raw["hard_filters"]["max_total_rent"] = "x"
        raw["scraper"]["log_level"] = "LOUD"
        message = self.assertConfigError(raw, "2 problems")
        self.assertIn("max_total_rent", message)
        self.assertIn("log_level", message)

    def test_newer_config_version_rejected(self):
        raw = _minimal()
        raw["config_version"] = loader.CONFIG_VERSION + 1
        self.assertConfigError(raw, "Upgrade wohnungsfinder")


class TestEnvOverrides(_Base):

    def test_token_and_chat_ids_from_env(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "999:env", "TELEGRAM_CHAT_IDS": " 1, 2 ,,3 "}):
            cfg = self.load(_minimal())
        self.assertEqual(cfg["telegram"]["bot_token"], "999:env")
        self.assertEqual(cfg["telegram"]["chat_ids"], ["1", "2", "3"])
        self.assertEqual(len(cfg["_notices"]), 2)

    def test_env_creates_missing_telegram_section(self):
        raw = _minimal()
        del raw["telegram"]
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "999:env"}):
            cfg = self.load(raw)
        self.assertEqual(cfg["telegram"]["bot_token"], "999:env")

    def test_admin_chat_id_from_env(self):
        with patch.dict(os.environ, {"TELEGRAM_ADMIN_CHAT_ID": "777"}):
            cfg = self.load(_minimal())
        self.assertEqual(cfg["telegram"]["admin_chat_id"], "777")

    def test_notice_never_contains_token(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "999:secret"}):
            cfg = self.load(_minimal())
        self.assertFalse(any("secret" in n for n in cfg["_notices"]))


class TestPolitenessFloor(_Base):

    def _scraper(self, **values):
        raw = _minimal()
        raw["scraper"].update(values)
        return self.load(raw)

    def test_interval_below_floor_is_clamped(self):
        cfg = self._scraper(interval_minutes=2)
        self.assertEqual(cfg["scraper"]["interval_minutes"], loader.MIN_INTERVAL_MINUTES)
        self.assertTrue(any("interval_minutes" in n for n in cfg["_notices"]))

    def test_jitter_below_floor_is_clamped(self):
        cfg = self._scraper(jitter_minutes=0)
        self.assertEqual(cfg["scraper"]["jitter_minutes"], loader.MIN_JITTER_MINUTES)

    def test_jitter_capped_at_half_interval(self):
        cfg = self._scraper(interval_minutes=12, jitter_minutes=20)
        self.assertEqual(cfg["scraper"]["jitter_minutes"], 6)

    def test_defaults_applied_when_absent(self):
        raw = _minimal()
        raw["scraper"] = {}
        cfg = self.load(raw)
        self.assertEqual(cfg["scraper"]["interval_minutes"], 12)
        self.assertEqual(cfg["scraper"]["jitter_minutes"], 3)

    def test_negative_interval_rejected(self):
        raw = _minimal()
        raw["scraper"]["interval_minutes"] = -5
        self.assertConfigError(raw, "must not be negative")


class TestPaths(_Base):

    def _store(self, store_file=None, data_dir=None):
        raw = _minimal()
        if store_file is not None:
            raw["scraper"]["store_file"] = store_file
        env = {"WOHNUNGSFINDER_DATA_DIR": str(data_dir)} if data_dir else {}
        with patch.dict(os.environ, env):
            return Path(self.load(raw)["scraper"]["store_path"])

    def test_default_store_in_project_data_dir(self):
        self.assertEqual(self._store(), loader.DEFAULT_DATA_DIR / "listings.db")

    def test_legacy_data_prefix_same_place(self):
        self.assertEqual(self._store("data/listings.db"), loader.DEFAULT_DATA_DIR / "listings.db")

    def test_data_dir_env(self):
        self.assertEqual(self._store("listings.db", self.dir), self.dir / "listings.db")

    def test_data_dir_env_with_legacy_prefix(self):
        self.assertEqual(self._store("data/listings.db", self.dir), self.dir / "listings.db")

    def test_absolute_store_path_kept(self):
        target = self.dir / "abs" / "x.db"
        self.assertEqual(self._store(str(target), "/ignored"), target)

    def test_no_log_file_means_stdout_only(self):
        self.assertIsNone(self.load(_minimal())["scraper"]["log_path"])

    def test_relative_log_file_resolves_to_project(self):
        raw = _minimal()
        raw["scraper"]["log_file"] = "logs/scraper.log"
        cfg = self.load(raw)
        self.assertEqual(Path(cfg["scraper"]["log_path"]), loader.BASE_DIR / "logs" / "scraper.log")


class TestNotices(_Base):

    def test_unknown_rule_field_is_a_notice_not_an_error(self):
        raw = _minimal()
        raw["priority_scoring"]["rules"][0]["field"] = "totl_rent"
        cfg = self.load(raw)
        self.assertTrue(any("totl_rent" in n for n in cfg["_notices"]))


if __name__ == "__main__":
    unittest.main()


class TestAlertSettings(_Base):

    def test_admin_and_threshold_accepted(self):
        raw = _minimal()
        raw["telegram"].update(admin_chat_id=999, alert_after_failures=0)
        cfg = self.load(raw)
        self.assertEqual(cfg["telegram"]["alert_after_failures"], 0)

    def test_negative_threshold_rejected(self):
        raw = _minimal()
        raw["telegram"]["alert_after_failures"] = -1
        self.assertConfigError(raw, "telegram.alert_after_failures", "0 turns alerts off")

    def test_admin_list_rejected(self):
        raw = _minimal()
        raw["telegram"]["admin_chat_id"] = ["1", "2"]
        self.assertConfigError(raw, "telegram.admin_chat_id", "single chat ID")

