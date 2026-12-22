# -*- coding: utf-8 -*-
"""Tests for 4.0.1 chat-type separation, settings migration and context rendering."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from app import config_schema, config_store, contexts


LEGACY_CONFIG = """# -*- coding: utf-8 -*-
LISTEN_LIST = [['2', '角色1'], ['333', '角色1']]
DEEPSEEK_API_KEY = 'test-key'
DEEPSEEK_BASE_URL = 'https://example.test/v1'
MODEL = 'test-model'
QUEUE_WAITING_TIME = 7
AVERAGE_TYPING_SPEED = 0.2
RANDOM_TYPING_SPEED_MIN = 0.05
RANDOM_TYPING_SPEED_MAX = 0.1
ONLINE_API_MAX_TOKEN = 16384
ENABLE_ONLINE_API = True
CUSTOM_KEEP_ME = 'preserved'
"""


class DesktopChatConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_desktop_test_")
        self.addCleanup(self._tmp.cleanup)
        self._old_env = os.environ.get("WECHATBOT_DATA_DIR")
        os.environ["WECHATBOT_DATA_DIR"] = self._tmp.name
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        if self._old_env is None:
            os.environ.pop("WECHATBOT_DATA_DIR", None)
        else:
            os.environ["WECHATBOT_DATA_DIR"] = self._old_env

    @property
    def root(self) -> Path:
        return Path(self._tmp.name)

    def _write(self, name: str, text: str) -> None:
        (self.root / name).write_text(text, encoding="utf-8")

    def _write_legacy(self) -> None:
        self._write("config.py", LEGACY_CONFIG)
        self._write(
            "chat_contexts.json",
            json.dumps(
                {
                    "2": [{"role": "user", "content": "[2026-12-16 Wednesday 00:06:27] 你好"}],
                    "测试寝室群": [
                        {"role": "user", "content": "[2026-12-16 Wednesday 00:06:27] 大家好"}
                    ],
                },
                ensure_ascii=False,
            ),
        )

    def test_schema_exposes_speed_and_online_fields(self) -> None:
        keys = set(config_schema.field_keys())
        for key in (
            "ENABLE_HUMAN_DELAY",
            "PRE_SEND_DELAY_MIN",
            "PRE_SEND_DELAY_MAX",
            "MAX_SEGMENT_DELAY",
            "ENABLE_ONLINE_FAST_FILTER",
            "ONLINE_DETECTION_KEYWORDS",
        ):
            self.assertIn(key, keys)
        self.assertIn("CHAT_TYPE_OVERRIDES", config_schema.HIDDEN_KEYS)
        self.assertEqual(config_schema.DEFAULTS["QUEUE_WAITING_TIME"], 2)
        self.assertFalse(config_schema.DEFAULTS["ENABLE_HUMAN_DELAY"])
        self.assertGreaterEqual(len(config_schema.DEFAULTS["ONLINE_DETECTION_KEYWORDS"]), 20)

    def test_legacy_config_migrates_to_deepseek_and_preserves_custom_values(self) -> None:
        self._write_legacy()
        cfg = config_store.ensure_config_complete()
        self.assertEqual(cfg["CONFIG_SCHEMA_VERSION"], 3)
        self.assertEqual(cfg["QUEUE_WAITING_TIME"], 2)
        self.assertFalse(cfg["ENABLE_HUMAN_DELAY"])
        self.assertAlmostEqual(cfg["AVERAGE_TYPING_SPEED"], 0.08)
        self.assertAlmostEqual(cfg["PRE_SEND_DELAY_MIN"], 0.2)
        self.assertAlmostEqual(cfg["MAX_SEGMENT_DELAY"], 1.5)
        self.assertTrue(cfg["ENABLE_ONLINE_FAST_FILTER"])
        self.assertEqual(cfg["ONLINE_API_MAX_TOKEN"], 600)
        self.assertEqual(cfg["CHAT_TYPE_OVERRIDES"], {"测试寝室群": "group"})
        # DeepSeek official provider migration.
        self.assertEqual(cfg["DEEPSEEK_BASE_URL"], "https://api.deepseek.com")
        self.assertEqual(cfg["MODEL"], "deepseek-flash")
        self.assertEqual(cfg["MOONSHOT_BASE_URL"], "https://api.deepseek.com")
        self.assertEqual(cfg["MOONSHOT_MODEL"], "deepseek-flash")
        self.assertEqual(cfg["ASSISTANT_BASE_URL"], "https://api.deepseek.com")
        self.assertEqual(cfg["ONLINE_BASE_URL"], "https://api.deepseek.com")
        self.assertEqual(cfg["FORUM_BASE_URL"], "https://api.deepseek.com")
        self.assertEqual(cfg["ENABLE_FORUM_CUSTOM_MODEL"], False)
        # Third-party keys are cleared; a backup of the old config is written.
        self.assertEqual(cfg["DEEPSEEK_API_KEY"], "")
        self.assertEqual(cfg["MOONSHOT_API_KEY"], "")
        self.assertEqual(cfg["ONLINE_API_KEY"], "")
        self.assertEqual(cfg["ASSISTANT_API_KEY"], "")
        self.assertEqual(cfg["FORUM_API_KEY"], "")
        self.assertTrue((self.root / "config.py.pre_deepseek.bak").exists())
        self.assertEqual(cfg["CUSTOM_KEEP_ME"], "preserved")
        self.assertEqual(cfg["ENABLE_ONLINE_API"], True)
        raw = (self.root / "config.py").read_text(encoding="utf-8")
        self.assertIn("CONFIG_SCHEMA_VERSION = 3", raw)
        self.assertIn("ENABLE_HUMAN_DELAY = False", raw)
        self.assertNotIn("DEEPSEEK_API_KEY = 'test-key'", raw)
        # Idempotent on the next app start.
        cfg2 = config_store.ensure_config_complete()
        self.assertEqual(cfg2["CONFIG_SCHEMA_VERSION"], 3)
        self.assertEqual(cfg2["QUEUE_WAITING_TIME"], 2)

    def test_shared_deepseek_key_fallback_for_all_model_cards(self) -> None:
        self._write_legacy()
        config_store.ensure_config_complete()
        config_store.save_config(
            {
                "DEEPSEEK_API_KEY": "sk-shared-test",
                "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
                "MODEL": "deepseek-flash",
                "ASSISTANT_API_KEY": "",
                "MOONSHOT_API_KEY": "",
                "ONLINE_API_KEY": "",
                "FORUM_API_KEY": "",
            }
        )
        for group in ("chat", "assistant", "vision", "online", "forum"):
            settings = config_store.get_model_settings(group)
            self.assertEqual(settings["api_key"], "sk-shared-test", group)
            self.assertEqual(settings["base_url"], "https://api.deepseek.com", group)
            self.assertEqual(settings["model"], "deepseek-flash", group)
        self.assertEqual(config_store.active_vision_settings()["api_key"], "sk-shared-test")
        self.assertEqual(config_store.active_online_settings()["api_key"], "sk-shared-test")
        self.assertEqual(config_store.active_assistant_settings()["api_key"], "sk-shared-test")

    def test_deepseek_key_preserved_only_when_old_base_was_official(self) -> None:
        legacy = LEGACY_CONFIG.replace(
            "DEEPSEEK_BASE_URL = 'https://example.test/v1'",
            "DEEPSEEK_BASE_URL = 'https://api.deepseek.com'",
        )
        self._write("config.py", legacy)
        cfg = config_store.ensure_config_complete()
        self.assertEqual(cfg["DEEPSEEK_API_KEY"], "test-key")
        self.assertEqual(cfg["DEEPSEEK_BASE_URL"], "https://api.deepseek.com")
        self.assertEqual(cfg["CONFIG_SCHEMA_VERSION"], 3)
        # Provider presets: DeepSeek official first, common OpenAI-compatible providers, custom fallback last.
        ids = [p["id"] for p in config_schema.PROVIDERS]
        self.assertEqual(ids[0], "deepseek")
        self.assertEqual(ids[-1], "custom")
        self.assertIn("openai", ids)
        self.assertIn("ollama", ids)
        self.assertEqual(config_schema.PROVIDERS[0]["base_url"], "https://api.deepseek.com")
        self.assertIn("deepseek-flash", config_schema.PROVIDERS[0]["models"])

    def test_override_roundtrip_and_validation(self) -> None:
        self._write_legacy()
        saved = config_store.save_chat_type_overrides({"测试寝室群": "group", "2": "friend"})
        self.assertEqual(saved, {"测试寝室群": "group", "2": "friend"})
        self.assertEqual(config_store.get_chat_type_overrides(), saved)
        # auto is represented by omitting the key, so callers can clear overrides.
        saved2 = config_store.save_chat_type_overrides({"测试寝室群": "group", "2": "auto"})
        self.assertEqual(saved2, {"测试寝室群": "group"})
        with self.assertRaises(config_store.ConfigError):
            config_store.save_chat_type_overrides({"2": "nonsense"})
        with self.assertRaises(config_store.ConfigError):
            config_store.save_chat_type_overrides("not-a-dict")

    def test_speed_pairs_are_validated(self) -> None:
        self._write_legacy()
        with self.assertRaises(config_store.ConfigError):
            config_store.save_config({"PRE_SEND_DELAY_MIN": 2.0, "PRE_SEND_DELAY_MAX": 1.0})

    def test_context_classification_and_group_sender_rendering(self) -> None:
        self._write_legacy()
        config_store.ensure_config_complete()
        self.assertEqual(contexts.get_chat_type("2"), "friend")
        self.assertEqual(contexts.get_chat_type("333"), "friend")
        self.assertEqual(contexts.get_chat_type("测试寝室群"), "group")
        display = contexts._display_content(
            "[2026-12-16 Wednesday 00:13:02] "
            "[群聊消息-来自群'测试寝室群'-发送者:严培珂]:@林知夏（知夏） 明天吃火锅吗",
            "user",
        )
        self.assertEqual(len(display), 1)
        self.assertEqual(display[0]["sender"], "严培珂")
        self.assertEqual(display[0]["text"], "@林知夏（知夏） 明天吃火锅吗")
        self.assertEqual(
            contexts._preview_of(
                {
                    "content": "[2026-12-16 Wednesday 00:13:02] "
                    "[群聊消息-来自群'测试寝室群'-发送者:严培珂]:明天吃火锅吗"
                }
            ),
            "明天吃火锅吗",
        )
        overview = {row["user"]: row for row in contexts.context_overview()}
        self.assertEqual(overview["2"]["chat_type"], "friend")
        self.assertEqual(overview["测试寝室群"]["chat_type"], "group")

    def test_explicit_override_wins_for_context_rendering(self) -> None:
        self._write_legacy()
        config_store.ensure_config_complete()
        config_store.save_chat_type_overrides({"2": "group", "测试寝室群": "friend"})
        self.assertEqual(contexts.get_chat_type("2"), "group")
        self.assertEqual(contexts.get_chat_type("测试寝室群"), "friend")
        overview = {row["user"]: row for row in contexts.context_overview()}
        self.assertEqual(overview["2"]["chat_type"], "group")
        self.assertEqual(overview["测试寝室群"]["chat_type"], "friend")


if __name__ == "__main__":
    unittest.main()
