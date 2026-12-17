"""
tests/test_commands.py — Tests for `main.py check` and `main.py chat-id`.

Every network call is mocked: no site, Telegram or LLM is contacted.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent))

import commands
from notifier.telegram import TelegramError

_ENV_KEYS = ("WOHNUNGSFINDER_CONFIG", "WOHNUNGSFINDER_DATA_DIR", "TELEGRAM_BOT_TOKEN",
             "TELEGRAM_CHAT_IDS", "TELEGRAM_ADMIN_CHAT_ID", "LLM_API_KEY")


def _config(**telegram) -> dict:
    return {
        "telegram": {"bot_token": "123456:valid-token", "chat_ids": ["111"], **telegram},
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
        env["WOHNUNGSFINDER_DATA_DIR"] = str(self.dir / "data")
        self._env = patch.dict(os.environ, env, clear=True)
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def use_config(self, cfg) -> None:
        path = self.dir / "settings.json"
        path.write_text(cfg if isinstance(cfg, str) else json.dumps(cfg), encoding="utf-8")
        os.environ["WOHNUNGSFINDER_CONFIG"] = str(path)

    def run_cmd(self, fn, *args, **kwargs) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf), patch("sys.stderr", io.StringIO()):
            code = fn(*args, **kwargs)
        return code, buf.getvalue()


@patch("commands.call_api", return_value={"username": "flatbot"})
class TestCheck(_Base):

    def test_all_good(self, _api):
        self.use_config(_config())
        with patch("commands.TelegramNotifier.send_each", return_value={"111": None}):
            code, out = self.run_cmd(commands.check, skip_site=True)
        self.assertEqual(code, 0)
        self.assertIn("All checks passed", out)
        self.assertIn("test message sent to chat 111 via @flatbot", out)

    def test_invalid_config_is_exit_2(self, _api):
        self.use_config("{ not json")
        code, out = self.run_cmd(commands.check)
        self.assertEqual(code, 2)
        self.assertIn("FAIL", out)

    def test_failed_chat_is_exit_1(self, _api):
        self.use_config(_config())
        with patch("commands.TelegramNotifier.send_each",
                   return_value={"111": "400 chat not found — wrong chat ID"}):
            code, out = self.run_cmd(commands.check, skip_site=True)
        self.assertEqual(code, 1)
        self.assertIn("chat 111: 400 chat not found", out)

    def test_separate_admin_gets_its_own_test(self, _api):
        self.use_config(_config(admin_chat_id="999"))
        with patch("commands.TelegramNotifier.send_each",
                   side_effect=[{"111": None}, {"999": None}]) as send:
            code, out = self.run_cmd(commands.check, skip_site=True)
        self.assertEqual(code, 0)
        self.assertEqual(send.call_count, 2)
        self.assertIn("admin 999", out)

    def test_bad_token(self, api):
        api.side_effect = TelegramError("401 Unauthorized — the bot_token is invalid")
        self.use_config(_config())
        code, out = self.run_cmd(commands.check, skip_site=True)
        self.assertEqual(code, 1)
        self.assertIn("bot token rejected", out)

    def test_no_token_is_only_a_warning(self, api):
        self.use_config(_config(bot_token="YOUR_BOT_TOKEN"))
        code, out = self.run_cmd(commands.check, skip_site=True)
        self.assertEqual(code, 0)
        self.assertIn("no bot token set", out)
        api.assert_not_called()

    def test_skip_telegram(self, api):
        self.use_config(_config())
        code, out = self.run_cmd(commands.check, skip_site=True, skip_telegram=True)
        self.assertEqual(code, 0)
        api.assert_not_called()

    @patch("scraper.parser.parse_listings", return_value=[{"url": "u"}] * 10)
    @patch("scraper.fetcher.fetch_page", return_value=(MagicMock(), MagicMock(), "csrf"))
    def test_site_ok(self, fetch, parse, _api):
        self.use_config(_config())
        code, out = self.run_cmd(commands.check, skip_telegram=True)
        self.assertEqual(code, 0)
        self.assertIn("10 listings on the first page", out)
        parse.assert_called_once_with(fetch.return_value[0])   # no pagination session

    @patch("scraper.parser.parse_listings", return_value=[])
    @patch("scraper.fetcher.fetch_page", return_value=(MagicMock(), MagicMock(), "csrf"))
    def test_site_zero_listings_fails(self, *_):
        self.use_config(_config())
        code, out = self.run_cmd(commands.check, skip_telegram=True)
        self.assertEqual(code, 1)
        self.assertIn("layout may have changed", out)

    @patch("commands.requests.get")
    def test_llm_model_missing_is_warning(self, get, _api):
        cfg = _config()
        cfg["llm"] = {"enabled": True, "base_url": "http://llm.test/v1", "model": "gemma"}
        self.use_config(cfg)
        get.return_value = MagicMock(**{"json.return_value": {"data": [{"id": "llama"}]}})
        code, out = self.run_cmd(commands.check, skip_site=True, skip_telegram=True)
        self.assertEqual(code, 0)
        self.assertIn("'gemma' is not in its list", out)

    @patch("commands.requests.get")
    def test_llm_unreachable_fails(self, get, _api):
        import requests
        cfg = _config()
        cfg["llm"] = {"enabled": True, "base_url": "http://llm.test/v1", "model": "gemma"}
        self.use_config(cfg)
        get.side_effect = requests.ConnectionError("refused")
        code, out = self.run_cmd(commands.check, skip_site=True, skip_telegram=True)
        self.assertEqual(code, 1)
        self.assertIn("did not answer", out)


def _updates():
    return [
        {"update_id": 1, "message": {"chat": {"id": 111, "type": "private",
                                              "first_name": "Ana", "username": "ana"}}},
        {"update_id": 2, "message": {"chat": {"id": 111, "type": "private", "first_name": "Ana"}}},
        {"update_id": 3, "my_chat_member": {"chat": {"id": -100555, "type": "group",
                                                     "title": "Flat hunt"}}},
        {"update_id": 4, "callback_query": {"message": {"chat": {"id": 222, "type": "private"}}}},
        {"update_id": 5, "poll": {"id": "x"}},
    ]


class TestChatId(_Base):

    def test_chats_from_updates(self):
        chats = commands._chats_from_updates(_updates())
        self.assertEqual(list(chats), ["111", "-100555", "222"])
        self.assertEqual(chats["111"], ("private", "Ana (@ana)"))
        self.assertEqual(chats["-100555"], ("group", "Flat hunt"))
        self.assertEqual(chats["222"], ("private", "(no name)"))

    @patch("commands.call_api")
    def test_prints_ids_ready_to_paste(self, api):
        api.side_effect = [{"username": "flatbot"}, _updates()]
        self.use_config(_config())
        code, out = self.run_cmd(commands.chat_id)
        self.assertEqual(code, 0)
        self.assertIn("TELEGRAM_CHAT_IDS=111,-100555,222", out)
        # Must not consume messages or change the bot's stored update filter.
        params = api.call_args_list[1].args[2]
        self.assertNotIn("offset", params)
        self.assertNotIn("allowed_updates", params)

    @patch("commands.call_api")
    def test_no_messages_explains_what_to_do(self, api):
        api.side_effect = [{"username": "flatbot"}, []]
        self.use_config(_config())
        code, out = self.run_cmd(commands.chat_id)
        self.assertEqual(code, 1)
        self.assertIn("https://t.me/flatbot", out)

    @patch("commands.call_api")
    def test_works_with_unfinished_config_and_env_token(self, api):
        api.side_effect = [{"username": "flatbot"}, _updates()]
        self.use_config({"telegram": {}})                  # invalid: sections missing
        os.environ["TELEGRAM_BOT_TOKEN"] = "123456:from-env"
        code, _ = self.run_cmd(commands.chat_id)
        self.assertEqual(code, 0)
        self.assertEqual(api.call_args_list[0].args[0], "123456:from-env")

    def test_unfinished_config_without_token_is_exit_2(self):
        self.use_config({"telegram": {}})
        code, _ = self.run_cmd(commands.chat_id)
        self.assertEqual(code, 2)

    def test_placeholder_token_is_exit_2(self):
        self.use_config(_config(bot_token="YOUR_BOT_TOKEN"))
        code, out = self.run_cmd(commands.chat_id)
        self.assertEqual(code, 2)
        self.assertIn("@BotFather", out)

    @patch("commands.call_api", side_effect=TelegramError("409 Conflict — this bot has a webhook set"))
    def test_api_error_is_exit_1(self, _api):
        self.use_config(_config())
        code, out = self.run_cmd(commands.chat_id)
        self.assertEqual(code, 1)
        self.assertIn("webhook", out)


if __name__ == "__main__":
    unittest.main()
