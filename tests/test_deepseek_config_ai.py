# -*- coding: utf-8 -*-
"""Independent verification of the DeepSeek-only config migration and app.ai.

No real network calls and no real DeepSeek key are used: every API request goes
to the local mock server in ``tests/mock_deepseek.py``.  Every test works on its
own temporary ``WECHATBOT_DATA_DIR``; the real project config/data is untouched.

Run from the repository root::

    python -m unittest tests.test_deepseek_config_ai -v
"""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app import ai, config_schema, config_store, deepseek  # noqa: E402
from tests.mock_deepseek import (  # noqa: E402
    DEFAULT_IMAGE_REPLY,
    DEFAULT_READ_URL_REPLY,
    DEFAULT_REPLY,
    DEFAULT_WEB_SEARCH_REPLY,
    FLASH_MODEL,
    OFFICIAL_BASE_URL,
    PRO_MODEL,
    READ_URL_TOOL,
    TEST_API_KEY,
    WEB_SEARCH_TOOL,
    build_mock_config_values,
    build_temp_data_dir,
    mock_deepseek_env,
    start_mock_server,
)

# --------------------------------------------------------------------------- fixtures
LEGACY_401_CONFIG = """# -*- coding: utf-8 -*-
# WeChatBot 4.0.1 config (third-party endpoints)
LISTEN_LIST = [['2', '角色1'], ['333', '角色1'], ['测试寝室群', '群'], ['AI聊天', '群']]

DEEPSEEK_API_KEY = 'sk-old-third-party-chat'
DEEPSEEK_BASE_URL = 'https://vg.v1api.cc/v1'
MODEL = 'gpt-6.3-astra'
MAX_GROUPS = 33
MAX_TOKEN = 8192
TEMPERATURE = 0.9

MOONSHOT_API_KEY = 'sk-old-moonshot'
MOONSHOT_BASE_URL = 'https://api.moonshot.cn/v1'
MOONSHOT_MODEL = 'moonshot-v1-8k'

ASSISTANT_API_KEY = 'sk-old-assistant'
ASSISTANT_BASE_URL = 'https://api.siliconflow.cn/v1'
ASSISTANT_MODEL = 'gpt-4o-mini'
ENABLE_ASSISTANT_MODEL = True

ONLINE_API_KEY = 'sk-old-online'
ONLINE_BASE_URL = 'https://api.weapis.com/v1'
ONLINE_MODEL = 'gpt-4o-mini'
ENABLE_ONLINE_API = True
ONLINE_API_MAX_TOKEN = 16384

FORUM_API_KEY = 'sk-old-forum'
FORUM_BASE_URL = 'https://api.weapis.com/v1'
FORUM_MODEL = 'gpt-4o-mini'
ENABLE_FORUM_CUSTOM_MODEL = True

# User preferences that must survive the migration.
QUEUE_WAITING_TIME = 1
ENABLE_HUMAN_DELAY = True
PRE_SEND_DELAY_MIN = 0.5
PRE_SEND_DELAY_MAX = 0.9
MAX_SEGMENT_DELAY = 2.0
GROUP_KEYWORD_LIST = ['自定义关键词']
AUTO_MESSAGE = '自定义主动消息'
CHAT_TYPE_OVERRIDES = {'测试寝室群': 'group', 'AI聊天': 'group'}
CUSTOM_KEEP_ME = 'preserved-user-value'
CONFIG_SCHEMA_VERSION = 2
"""

LEGACY_OFFICIAL_KEYS_CONFIG = """# -*- coding: utf-8 -*-
LISTEN_LIST = [['2', '角色1'], ['333', '角色1'], ['测试寝室群', '群']]
DEEPSEEK_API_KEY = 'sk-legit-deepseek-chat'
DEEPSEEK_BASE_URL = 'https://api.deepseek.com'
MODEL = 'deepseek-v4-pro'
MOONSHOT_API_KEY = 'sk-legit-deepseek-vision'
MOONSHOT_BASE_URL = 'https://api.deepseek.com'
MOONSHOT_MODEL = 'deepseek-flash'
ASSISTANT_API_KEY = 'sk-legit-deepseek-assistant'
ASSISTANT_BASE_URL = 'https://api.deepseek.com'
ASSISTANT_MODEL = 'deepseek-flash'
ENABLE_ASSISTANT_MODEL = True
ONLINE_API_KEY = 'sk-old-online'
ONLINE_BASE_URL = 'https://api.weapis.com/v1'
ONLINE_MODEL = 'gpt-4o-mini'
ENABLE_ONLINE_API = True
FORUM_API_KEY = 'sk-old-forum'
FORUM_BASE_URL = 'https://api.weapis.com/v1'
FORUM_MODEL = 'gpt-4o-mini'
ENABLE_FORUM_CUSTOM_MODEL = True
CONFIG_SCHEMA_VERSION = 2
"""


class _EnvMixin:
    """Set/restore WECHATBOT_DATA_DIR and create temp data dirs."""

    def set_data_dir(self, data_dir: Path) -> None:
        old = os.environ.get("WECHATBOT_DATA_DIR")

        def _restore() -> None:
            if old is None:
                os.environ.pop("WECHATBOT_DATA_DIR", None)
            else:
                os.environ["WECHATBOT_DATA_DIR"] = old

        self.addCleanup(_restore)
        os.environ["WECHATBOT_DATA_DIR"] = str(data_dir)

    def make_temp_data(self, config_text: str | None = None) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="wechatbot_ds_test_")
        self.addCleanup(tmp.cleanup)
        data = Path(tmp.name) / "data"
        data.mkdir(parents=True)
        (data / "prompts").mkdir()
        if config_text is not None:
            (data / "config.py").write_text(config_text, encoding="utf-8")
        self.set_data_dir(data)
        return data

    def start_mock_env(self, **kwargs):
        cm = mock_deepseek_env(**kwargs)
        env = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        return env


# =========================================================================== helpers
class DeepSeekHelperTests(unittest.TestCase):
    def test_constants_and_base_detection(self) -> None:
        self.assertEqual(OFFICIAL_BASE_URL, "https://api.deepseek.com")
        self.assertEqual(FLASH_MODEL, "deepseek-flash")
        self.assertEqual(PRO_MODEL, "deepseek-v4-pro")
        self.assertTrue(deepseek.is_deepseek_base("https://api.deepseek.com"))
        self.assertTrue(deepseek.is_deepseek_base("https://api.deepseek.com/v1"))
        self.assertTrue(deepseek.is_deepseek_base("api.deepseek.com"))
        self.assertFalse(deepseek.is_deepseek_base("https://api.moonshot.cn/v1"))
        self.assertFalse(deepseek.is_deepseek_base("http://127.0.0.1:1234"))
        self.assertFalse(deepseek.is_deepseek_base(""))

    def test_uses_deepseek_features_for_official_or_deepseek_model(self) -> None:
        self.assertTrue(deepseek.uses_deepseek_features("https://api.deepseek.com", "deepseek-v4-pro"))
        self.assertTrue(deepseek.uses_deepseek_features("https://api.deepseek.com", "anything"))
        # Local mock/proxy + DeepSeek model id still gets DeepSeek-only fields.
        self.assertTrue(deepseek.uses_deepseek_features("http://127.0.0.1:1234", "deepseek-flash"))
        self.assertFalse(deepseek.uses_deepseek_features("http://127.0.0.1:1234", "custom-model"))
        self.assertFalse(deepseek.uses_deepseek_features("https://api.moonshot.cn/v1", "moonshot-v1-8k"))

    def test_deepseek_extra_payloads(self) -> None:
        tools = [dict(WEB_SEARCH_TOOL), dict(READ_URL_TOOL)]
        extra = deepseek.deepseek_extra("https://api.deepseek.com", model=FLASH_MODEL, tools=tools, thinking=False)
        self.assertEqual(extra["thinking"], {"type": "disabled"})
        self.assertEqual(extra["tools"], tools)
        self.assertEqual(
            deepseek.deepseek_extra("https://api.deepseek.com", model=PRO_MODEL, thinking=True),
            {"thinking": {"type": "enabled"}},
        )
        # Mock/local base + DeepSeek model -> fields included.
        extra = deepseek.deepseek_extra("http://127.0.0.1:1234", model=FLASH_MODEL, tools=[dict(WEB_SEARCH_TOOL)])
        self.assertEqual(extra["thinking"], {"type": "disabled"})
        self.assertEqual(extra["tools"], [{"type": "deepseek_web_search"}])
        # Custom provider -> no DeepSeek-only fields, only explicit extra.
        extra = deepseek.deepseek_extra("http://127.0.0.1:1234", model="custom-model", tools=tools, extra={"foo": 1})
        self.assertEqual(extra, {"foo": 1})
        self.assertEqual(
            deepseek.deepseek_extra("https://api.deepseek.com", model=FLASH_MODEL, extra={"foo": 1}),
            {"thinking": {"type": "disabled"}, "foo": 1},
        )

    def test_reasoning_effort_payloads(self) -> None:
        # 规范化：中文选项与英文别名
        for raw, expected in (
            ("自动", ""), ("", ""), ("auto", ""), ("关闭", "off"), ("off", "off"), ("none", "off"),
            ("低", "low"), ("low", "low"), ("minimal", "low"),
            ("中", "medium"), ("高", "high"), ("high", "high"), ("unknown", ""),
        ):
            self.assertEqual(deepseek.normalize_reasoning_effort(raw), expected, raw)
        # DeepSeek 官方/DeepSeek 模型：低/中/高映射为 thinking enabled，关闭映射为 disabled，自动沿用调用方 thinking
        self.assertEqual(
            deepseek.deepseek_extra("https://api.deepseek.com", model=FLASH_MODEL, reasoning_effort="高"),
            {"thinking": {"type": "enabled"}},
        )
        self.assertEqual(
            deepseek.deepseek_extra("https://api.deepseek.com", model=FLASH_MODEL, thinking=True, reasoning_effort="关闭"),
            {"thinking": {"type": "disabled"}},
        )
        self.assertEqual(
            deepseek.deepseek_extra("https://api.deepseek.com", model=FLASH_MODEL, thinking=True, reasoning_effort="自动"),
            {"thinking": {"type": "enabled"}},
        )
        # 其他 OpenAI 兼容服务商：发送 reasoning_effort（关闭为 none），自动不发送
        self.assertEqual(
            deepseek.deepseek_extra("https://api.openai.com/v1", model="gpt-5", reasoning_effort="低"),
            {"reasoning_effort": "low"},
        )
        self.assertEqual(
            deepseek.deepseek_extra("https://api.openai.com/v1", model="gpt-5", reasoning_effort="中"),
            {"reasoning_effort": "medium"},
        )
        self.assertEqual(
            deepseek.deepseek_extra("https://api.openai.com/v1", model="gpt-5", reasoning_effort="高"),
            {"reasoning_effort": "high"},
        )
        self.assertEqual(
            deepseek.deepseek_extra("https://api.openai.com/v1", model="gpt-5", reasoning_effort="关闭"),
            {"reasoning_effort": "none"},
        )
        self.assertEqual(
            deepseek.deepseek_extra("https://api.openai.com/v1", model="gpt-5", reasoning_effort="自动"),
            {},
        )

    def test_reasoning_effort_schema_field(self) -> None:
        fields = {f.key: f for f in config_schema.FIELDS}
        field = fields.get("REASONING_EFFORT")
        self.assertIsNotNone(field)
        self.assertEqual(field.kind, "select")
        self.assertEqual(tuple(field.options or ()), deepseek.REASONING_EFFORT_OPTIONS)
        self.assertEqual(field.default, "自动")
        self.assertEqual(config_schema.DEFAULTS["REASONING_EFFORT"], "自动")
        self.assertIn("REASONING_EFFORT", config_schema.field_keys())

    def test_server_tools_and_resolvers(self) -> None:
        self.assertEqual(deepseek.server_tools(), [])
        self.assertEqual(deepseek.server_tools(web_search=True), [{"type": "deepseek_web_search"}])
        self.assertEqual(
            deepseek.server_tools(web_search=True, read_url=True),
            [{"type": "deepseek_web_search"}, {"type": "deepseek_read_url"}],
        )
        self.assertEqual(deepseek.resolve_key("", "sk-shared"), "sk-shared")
        self.assertEqual(deepseek.resolve_key("sk-own", "sk-shared"), "sk-own")
        self.assertEqual(deepseek.resolve_base("", ""), OFFICIAL_BASE_URL)
        self.assertEqual(deepseek.resolve_model("", ""), FLASH_MODEL)
        self.assertEqual(deepseek.resolve_model("", "deepseek-v4-pro"), "deepseek-v4-pro")
        self.assertTrue(deepseek.has_server_tools([{"type": "deepseek_read_url"}]))
        self.assertFalse(deepseek.has_server_tools([{"type": "function"}]))

    def test_schema_provider_presets(self) -> None:
        # 4.10.0：服务商预设扩展为「DeepSeek 官方 + 常见 OpenAI 兼容服务商 + 自定义 API（最后一项）」
        provider_ids = [p["id"] for p in config_schema.PROVIDERS]
        self.assertEqual(provider_ids[0], "deepseek")
        self.assertEqual(provider_ids[-1], "custom")
        self.assertEqual(len(provider_ids), len(set(provider_ids)))
        self.assertGreaterEqual(len(provider_ids), 15)
        deepseek_provider = config_schema.PROVIDERS[0]
        self.assertEqual(deepseek_provider["base_url"], OFFICIAL_BASE_URL)
        self.assertEqual(list(deepseek_provider["models"]), [FLASH_MODEL, PRO_MODEL])
        self.assertEqual(config_schema.PROVIDERS[-1]["base_url"], "")
        # Every non-custom preset has a label, an http(s) base url; local providers may leave the key empty.
        for preset in config_schema.PROVIDERS[:-1]:
            self.assertTrue(str(preset.get("label") or "").strip(), preset.get("id"))
            self.assertTrue(str(preset.get("base_url") or "").startswith(("https://", "http://")), preset.get("id"))
        key_optional = {p["id"] for p in config_schema.PROVIDERS if p.get("key_optional")}
        self.assertIn("ollama", key_optional)
        # 常见服务商都收录（OpenAI 兼容）
        preset_text = json.dumps(list(config_schema.PROVIDERS), ensure_ascii=False).lower()
        for token in ("openai", "moonshot", "siliconflow", "openrouter", "dashscope", "zhipu", "ollama", "groq", "custom"):
            self.assertIn(token, preset_text)
        # Model choices: vision/online are flash-only.
        self.assertEqual(config_schema.GROUP_MODEL_CHOICES["chat"], (FLASH_MODEL, PRO_MODEL))
        self.assertEqual(config_schema.GROUP_MODEL_CHOICES["assistant"], (FLASH_MODEL, PRO_MODEL))
        self.assertEqual(config_schema.GROUP_MODEL_CHOICES["vision"], (FLASH_MODEL,))
        self.assertEqual(config_schema.GROUP_MODEL_CHOICES["online"], (FLASH_MODEL,))
        self.assertEqual(config_schema.GROUP_MODEL_CHOICES["forum"], (FLASH_MODEL, PRO_MODEL))
        # Defaults: official base URLs, flash models and empty card keys.
        self.assertEqual(config_schema.DEFAULTS["CONFIG_SCHEMA_VERSION"], 3)
        for key in ("DEEPSEEK_BASE_URL", "MOONSHOT_BASE_URL", "ASSISTANT_BASE_URL", "ONLINE_BASE_URL", "FORUM_BASE_URL"):
            self.assertEqual(config_schema.DEFAULTS[key], OFFICIAL_BASE_URL, key)
        for key in ("MODEL", "MOONSHOT_MODEL", "ASSISTANT_MODEL", "ONLINE_MODEL", "FORUM_MODEL"):
            self.assertEqual(config_schema.DEFAULTS[key], FLASH_MODEL, key)
        for key in ("DEEPSEEK_API_KEY", "MOONSHOT_API_KEY", "ASSISTANT_API_KEY", "ONLINE_API_KEY", "FORUM_API_KEY"):
            self.assertEqual(config_schema.DEFAULTS[key], "", key)
        # The fetch group only keeps the DeepSeek URL-reading switch.
        self.assertEqual([f.key for f in config_schema.GROUP_MAP["fetch"].fields], ["ENABLE_URL_FETCHING"])
        for removed in ("REQUESTS_TIMEOUT", "MAX_WEB_CONTENT_LENGTH", "REQUESTS_USER_AGENT"):
            self.assertNotIn(removed, config_schema.field_keys())
        # Shared-key hints are present on optional cards.
        for key in ("ASSISTANT_API_KEY", "MOONSHOT_API_KEY", "ONLINE_API_KEY", "FORUM_API_KEY"):
            self.assertIn("共用", config_schema.FIELD_MAP[key].hint, key)
        self.assertIn("DeepSeek", config_schema.GROUP_MAP["chat"].title)
        self.assertIn("DeepSeek", config_schema.GROUP_MAP["online"].title)
        self.assertIn("DeepSeek", config_schema.GROUP_MAP["vision"].title)


# =========================================================================== migration
class ConfigMigrationTests(_EnvMixin, unittest.TestCase):
    def _migrate(self, config_text: str) -> tuple[Path, dict]:
        data = self.make_temp_data(config_text)
        config_store.ensure_config_complete()
        return data, config_store.load_raw_config()

    def test_v3_migration_clears_third_party_keys_and_preserves_user_prefs(self) -> None:
        data, raw = self._migrate(LEGACY_401_CONFIG)
        cfg = config_store.load_config()
        raw_text = (data / "config.py").read_text(encoding="utf-8")

        # Version + DeepSeek endpoints/models.
        self.assertEqual(raw["CONFIG_SCHEMA_VERSION"], 3)
        self.assertEqual(cfg["CONFIG_SCHEMA_VERSION"], 3)
        for key in ("DEEPSEEK_BASE_URL", "MOONSHOT_BASE_URL", "ASSISTANT_BASE_URL", "ONLINE_BASE_URL", "FORUM_BASE_URL"):
            self.assertEqual(cfg[key], OFFICIAL_BASE_URL, key)
        for key in ("MODEL", "MOONSHOT_MODEL", "ASSISTANT_MODEL", "ONLINE_MODEL", "FORUM_MODEL"):
            self.assertEqual(cfg[key], FLASH_MODEL, key)
        self.assertFalse(cfg["ENABLE_FORUM_CUSTOM_MODEL"])

        # Third-party keys are cleared and never written into the new config.
        for key in ("DEEPSEEK_API_KEY", "MOONSHOT_API_KEY", "ASSISTANT_API_KEY", "ONLINE_API_KEY", "FORUM_API_KEY"):
            self.assertEqual(cfg[key], "", key)
        for old_key in (
            "sk-old-third-party-chat",
            "sk-old-moonshot",
            "sk-old-assistant",
            "sk-old-online",
            "sk-old-forum",
        ):
            self.assertNotIn(old_key, raw_text)
        for old_host in ("vg.v1api.cc", "api.moonshot.cn", "siliconflow.cn", "api.weapis.com"):
            self.assertNotIn(old_host, raw_text)

        # Old config is backed up before the provider migration rewrites it.
        backup = data / "config.py.pre_deepseek.bak"
        self.assertTrue(backup.exists(), "config.py.pre_deepseek.bak should be written")
        self.assertEqual(backup.read_text(encoding="utf-8"), LEGACY_401_CONFIG)
        self.assertIn("sk-old-third-party-chat", backup.read_text(encoding="utf-8"))

        # User data/preferences preserved, including extra listeners.
        self.assertEqual(
            cfg["LISTEN_LIST"],
            [["2", "角色1"], ["333", "角色1"], ["测试寝室群", "群"], ["AI聊天", "群"]],
        )
        self.assertEqual(cfg["MAX_GROUPS"], 33)
        self.assertEqual(cfg["MAX_TOKEN"], 8192)
        self.assertAlmostEqual(cfg["TEMPERATURE"], 0.9)
        self.assertEqual(cfg["QUEUE_WAITING_TIME"], 1)
        self.assertTrue(cfg["ENABLE_HUMAN_DELAY"])
        self.assertAlmostEqual(cfg["PRE_SEND_DELAY_MIN"], 0.5)
        self.assertAlmostEqual(cfg["PRE_SEND_DELAY_MAX"], 0.9)
        self.assertAlmostEqual(cfg["MAX_SEGMENT_DELAY"], 2.0)
        self.assertEqual(cfg["GROUP_KEYWORD_LIST"], ["自定义关键词"])
        self.assertEqual(cfg["AUTO_MESSAGE"], "自定义主动消息")
        self.assertEqual(cfg["CUSTOM_KEEP_ME"], "preserved-user-value")
        self.assertEqual(cfg["CHAT_TYPE_OVERRIDES"], {"测试寝室群": "group", "AI聊天": "group"})
        self.assertTrue(cfg["ENABLE_ONLINE_API"])
        self.assertTrue(cfg["ENABLE_ASSISTANT_MODEL"])

        # Model settings after migration: everything resolves to DeepSeek, no keys.
        for group in ("chat", "assistant", "vision", "online", "forum"):
            settings = config_store.get_model_settings(group)
            self.assertEqual(settings["base_url"], OFFICIAL_BASE_URL, group)
            self.assertEqual(settings["api_key"], "", group)
            self.assertEqual(settings["model"], FLASH_MODEL, group)
        self.assertEqual(config_store.active_assistant_settings()["api_key"], "")
        self.assertEqual(config_store.active_online_settings()["base_url"], OFFICIAL_BASE_URL)
        self.assertEqual(config_store.active_vision_settings()["model"], FLASH_MODEL)

        # Missing API key fails gracefully without constructing a client/network call.
        with mock.patch.object(ai, "OpenAI") as ctor:
            with self.assertRaises(ai.AIError) as caught:
                ai.chat_once([{"role": "user", "content": "hi"}], config_store.get_model_settings("chat"))
            ctor.assert_not_called()
        self.assertIn("API Key", str(caught.exception))

        # Running the migration again is idempotent (no rewrite, backup kept).
        before_text = (data / "config.py").read_text(encoding="utf-8")
        config_store.ensure_config_complete()
        self.assertEqual((data / "config.py").read_text(encoding="utf-8"), before_text)
        self.assertEqual(backup.read_text(encoding="utf-8"), LEGACY_401_CONFIG)

    def test_old_third_party_keys_are_not_sent_to_the_api(self) -> None:
        data, _raw = self._migrate(LEGACY_401_CONFIG)
        server = start_mock_server()
        self.addCleanup(server.stop)
        server.queue_reply("迁移后的新 Key 已生效")
        # The user enters a NEW DeepSeek key and points chat at the local mock.
        config_store.save_config(
            {
                "DEEPSEEK_API_KEY": "sk-new-deepseek-key",
                "DEEPSEEK_BASE_URL": server.base_url,
            }
        )
        settings = config_store.get_model_settings("chat")
        self.assertEqual(settings["api_key"], "sk-new-deepseek-key")
        self.assertEqual(settings["base_url"], server.base_url)
        reply = ai.chat_once([{"role": "user", "content": "你好"}], settings, temperature=0.2, max_tokens=32)
        self.assertEqual(reply, "迁移后的新 Key 已生效")
        self.assertEqual(server.request_count, 1)
        request = server.last_request
        self.assertEqual(request["api_key"], "sk-new-deepseek-key")
        self.assertEqual(request["authorization"], "Bearer sk-new-deepseek-key")
        self.assertEqual(request["json"]["model"], FLASH_MODEL)
        self.assertEqual(request["json"]["thinking"], {"type": "disabled"})
        for old_key in (
            "sk-old-third-party-chat",
            "sk-old-moonshot",
            "sk-old-assistant",
            "sk-old-online",
            "sk-old-forum",
        ):
            self.assertNotIn(old_key, request["raw"])
            self.assertNotIn(old_key, json.dumps(request["headers"], ensure_ascii=False))

    def test_official_deepseek_keys_are_preserved_and_third_party_cleared(self) -> None:
        data, _raw = self._migrate(LEGACY_OFFICIAL_KEYS_CONFIG)
        cfg = config_store.load_config()
        raw_text = (data / "config.py").read_text(encoding="utf-8")

        self.assertEqual(cfg["CONFIG_SCHEMA_VERSION"], 3)
        # Keys whose old base was already DeepSeek survive.
        self.assertEqual(cfg["DEEPSEEK_API_KEY"], "sk-legit-deepseek-chat")
        self.assertEqual(cfg["MOONSHOT_API_KEY"], "sk-legit-deepseek-vision")
        self.assertEqual(cfg["ASSISTANT_API_KEY"], "sk-legit-deepseek-assistant")
        # Keys whose old base was third-party are cleared.
        self.assertEqual(cfg["ONLINE_API_KEY"], "")
        self.assertEqual(cfg["FORUM_API_KEY"], "")
        self.assertNotIn("sk-old-online", raw_text)
        self.assertNotIn("sk-old-forum", raw_text)
        self.assertNotIn("api.weapis.com", raw_text)
        # DeepSeek model choice preserved; flash forced where required.
        self.assertEqual(cfg["MODEL"], PRO_MODEL)
        self.assertEqual(cfg["MOONSHOT_MODEL"], FLASH_MODEL)
        self.assertEqual(cfg["ASSISTANT_MODEL"], FLASH_MODEL)
        self.assertEqual(cfg["ONLINE_MODEL"], FLASH_MODEL)
        self.assertEqual(cfg["FORUM_MODEL"], FLASH_MODEL)
        for key in ("DEEPSEEK_BASE_URL", "MOONSHOT_BASE_URL", "ASSISTANT_BASE_URL", "ONLINE_BASE_URL", "FORUM_BASE_URL"):
            self.assertEqual(cfg[key], OFFICIAL_BASE_URL, key)
        self.assertFalse(cfg["ENABLE_FORUM_CUSTOM_MODEL"])

        # Shared settings: chat/forum use the preserved pro model; vision/online flash.
        chat = config_store.get_model_settings("chat")
        self.assertEqual(chat["model"], PRO_MODEL)
        self.assertEqual(chat["api_key"], "sk-legit-deepseek-chat")
        self.assertEqual(config_store.get_model_settings("forum")["model"], PRO_MODEL)
        self.assertEqual(config_store.get_model_settings("forum")["api_key"], "sk-legit-deepseek-chat")
        self.assertEqual(config_store.get_model_settings("vision")["model"], FLASH_MODEL)
        self.assertEqual(config_store.get_model_settings("vision")["api_key"], "sk-legit-deepseek-vision")
        self.assertEqual(config_store.get_model_settings("assistant")["api_key"], "sk-legit-deepseek-assistant")
        self.assertEqual(config_store.get_model_settings("online")["api_key"], "sk-legit-deepseek-chat")
        self.assertEqual(config_store.get_model_settings("online")["model"], FLASH_MODEL)
        self.assertTrue((data / "config.py.pre_deepseek.bak").exists())

    def test_missing_config_creates_deepseek_defaults(self) -> None:
        data = self.make_temp_data(None)
        self.assertFalse((data / "config.py").exists())
        cfg = config_store.ensure_config_complete()
        self.assertTrue((data / "config.py").exists())
        self.assertEqual(cfg["CONFIG_SCHEMA_VERSION"], 3)
        self.assertEqual(cfg["DEEPSEEK_BASE_URL"], OFFICIAL_BASE_URL)
        self.assertEqual(cfg["MODEL"], FLASH_MODEL)
        self.assertEqual(cfg["DEEPSEEK_API_KEY"], "")
        for key in ("MOONSHOT_BASE_URL", "ASSISTANT_BASE_URL", "ONLINE_BASE_URL", "FORUM_BASE_URL"):
            self.assertEqual(cfg[key], OFFICIAL_BASE_URL, key)
        self.assertFalse((data / "config.py.pre_deepseek.bak").exists())

    def test_v3_config_is_not_rewritten_or_cleared(self) -> None:
        text = (
            "# -*- coding: utf-8 -*-\n"
            "DEEPSEEK_API_KEY = 'sk-user-deepseek'\n"
            "DEEPSEEK_BASE_URL = 'https://api.deepseek.com'\n"
            "MODEL = 'deepseek-v4-pro'\n"
            "MAX_GROUPS = 7\n"
            "QUEUE_WAITING_TIME = 3\n"
            "CUSTOM_KEEP_ME = 'v3-custom'\n"
            "CONFIG_SCHEMA_VERSION = 3\n"
        )
        data = self.make_temp_data(text)
        cfg = config_store.ensure_config_complete()
        self.assertEqual(cfg["DEEPSEEK_API_KEY"], "sk-user-deepseek")
        self.assertEqual(cfg["DEEPSEEK_BASE_URL"], OFFICIAL_BASE_URL)
        self.assertEqual(cfg["MODEL"], PRO_MODEL)
        self.assertEqual(cfg["MAX_GROUPS"], 7)
        self.assertEqual(cfg["QUEUE_WAITING_TIME"], 3)
        self.assertEqual(cfg["CUSTOM_KEEP_ME"], "v3-custom")
        self.assertEqual(cfg["CONFIG_SCHEMA_VERSION"], 3)
        # Missing keys are appended, but existing DeepSeek values/keys are kept.
        raw_text = (data / "config.py").read_text(encoding="utf-8")
        self.assertIn("DEEPSEEK_API_KEY = 'sk-user-deepseek'", raw_text)
        self.assertIn("ENABLE_URL_FETCHING", raw_text)
        self.assertFalse((data / "config.py.pre_deepseek.bak").exists())


# =========================================================================== fallback
class SharedKeyFallbackTests(_EnvMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.env = self.start_mock_env()
        self.server = self.env.server

    def test_env_config_points_every_card_at_mock_with_shared_key(self) -> None:
        cfg = config_store.load_config()
        self.assertEqual(cfg["DEEPSEEK_API_KEY"], TEST_API_KEY)
        self.assertEqual(cfg["DEEPSEEK_BASE_URL"], self.env.base_url)
        self.assertEqual(cfg["MODEL"], FLASH_MODEL)
        for key in ("MOONSHOT_BASE_URL", "ASSISTANT_BASE_URL", "ONLINE_BASE_URL", "FORUM_BASE_URL"):
            self.assertEqual(cfg[key], self.env.base_url, key)
        self.assertEqual(cfg["ENABLE_ONLINE_API"], True)
        self.assertEqual(cfg["ENABLE_ASSISTANT_MODEL"], True)
        self.assertEqual(cfg["ENABLE_FORUM_CUSTOM_MODEL"], False)
        self.assertEqual(cfg["LISTEN_LIST"], [["测试好友", "角色1"], ["测试群", "群"]])
        self.assertEqual(cfg["CHAT_TYPE_OVERRIDES"], {"测试群": "group"})
        self.assertEqual(cfg["CONFIG_SCHEMA_VERSION"], 3)
        self.assertTrue((self.env.data_dir / "prompts" / "角色1.md").exists())
        self.assertTrue((self.env.data_dir / "prompts" / "群.md").exists())

    def test_single_key_fallback_for_all_model_cards(self) -> None:
        for group in ("chat", "assistant", "vision", "online", "forum"):
            settings = config_store.get_model_settings(group)
            self.assertEqual(settings["api_key"], TEST_API_KEY, group)
            self.assertEqual(settings["base_url"], self.env.base_url, group)
            self.assertEqual(settings["model"], FLASH_MODEL, group)
        # active_* selectors also resolve to shared-key DeepSeek settings.
        for getter in (
            config_store.active_assistant_settings,
            config_store.active_vision_settings,
            config_store.active_online_settings,
            config_store.active_forum_settings,
        ):
            settings = getter()
            self.assertEqual(settings["api_key"], TEST_API_KEY, getter.__name__)
            self.assertEqual(settings["base_url"], self.env.base_url, getter.__name__)
            self.assertEqual(settings["model"], FLASH_MODEL, getter.__name__)
        # Per-card tuning survives.
        self.assertAlmostEqual(config_store.get_model_settings("assistant")["temperature"], 0.3)
        self.assertEqual(config_store.get_model_settings("assistant")["max_tokens"], 1000)
        self.assertEqual(config_store.get_model_settings("vision")["max_tokens"], config_store.load_config()["MAX_TOKEN"])
        self.assertEqual(config_store.get_model_settings("online")["max_tokens"], 600)

    def test_assistant_and_online_toggles_fall_back_to_chat(self) -> None:
        config_store.save_config({"ENABLE_ASSISTANT_MODEL": False, "ENABLE_ONLINE_API": False})
        assistant = config_store.active_assistant_settings()
        self.assertEqual(assistant["api_key"], TEST_API_KEY)
        self.assertEqual(assistant["base_url"], self.env.base_url)
        self.assertEqual(assistant["model"], FLASH_MODEL)
        online = config_store.active_online_settings()
        self.assertEqual(online["api_key"], TEST_API_KEY)
        self.assertEqual(online["base_url"], self.env.base_url)
        self.assertEqual(online["model"], FLASH_MODEL)
        # get_model_settings("assistant"/"online") still resolves the card settings.
        self.assertEqual(config_store.get_model_settings("assistant")["api_key"], TEST_API_KEY)
        self.assertEqual(config_store.get_model_settings("online")["api_key"], TEST_API_KEY)

    def test_per_card_keys_override_shared_key(self) -> None:
        config_store.save_config(
            {
                "ASSISTANT_API_KEY": "sk-assistant-own",
                "MOONSHOT_API_KEY": "sk-vision-own",
                "ONLINE_API_KEY": "sk-online-own",
                "FORUM_API_KEY": "sk-forum-own",
                "ENABLE_FORUM_CUSTOM_MODEL": True,
            }
        )
        expected = {
            "chat": TEST_API_KEY,
            "assistant": "sk-assistant-own",
            "vision": "sk-vision-own",
            "online": "sk-online-own",
            "forum": "sk-forum-own",
        }
        for group, key in expected.items():
            settings = config_store.get_model_settings(group)
            self.assertEqual(settings["api_key"], key, group)
            self.assertEqual(settings["base_url"], self.env.base_url, group)
            self.assertEqual(settings["model"], FLASH_MODEL, group)
        self.assertEqual(config_store.active_assistant_settings()["api_key"], "sk-assistant-own")
        self.assertEqual(config_store.active_vision_settings()["api_key"], "sk-vision-own")
        self.assertEqual(config_store.active_online_settings()["api_key"], "sk-online-own")
        self.assertEqual(config_store.active_forum_settings()["api_key"], "sk-forum-own")

    def test_forum_custom_base_and_model_override(self) -> None:
        config_store.save_config(
            {
                "ENABLE_FORUM_CUSTOM_MODEL": True,
                "FORUM_MODEL": "deepseek-v4-pro",
                "FORUM_TEMPERATURE": 0.6,
                "FORUM_MAX_TOKEN": 300,
            }
        )
        forum = config_store.get_model_settings("forum")
        self.assertEqual(forum["model"], "deepseek-v4-pro")
        self.assertEqual(forum["api_key"], TEST_API_KEY)  # empty FORUM_API_KEY shares
        self.assertEqual(forum["base_url"], self.env.base_url)
        self.assertAlmostEqual(forum["temperature"], 0.6)
        self.assertEqual(forum["max_tokens"], 300)


# =========================================================================== app.ai chat
class AppAIChatTests(_EnvMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.env = self.start_mock_env()
        self.server = self.env.server
        self.settings = config_store.get_model_settings("chat")

    def test_chat_once_sends_thinking_disabled_and_uses_shared_key(self) -> None:
        self.server.queue_reply("你好，我是 Mock DeepSeek。")
        reply = ai.chat_once(
            [{"role": "system", "content": "你是测试角色"}, {"role": "user", "content": "你好"}],
            self.settings,
            temperature=0.25,
            max_tokens=48,
        )
        self.assertEqual(reply, "你好，我是 Mock DeepSeek。")
        self.assertEqual(self.server.request_count, 1)
        req = self.server.last_request
        payload = req["json"]
        self.assertEqual(req["path"], "/chat/completions")
        self.assertEqual(req["api_key"], TEST_API_KEY)
        self.assertEqual(payload["model"], FLASH_MODEL)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertNotIn("tools", payload)
        self.assertFalse(payload.get("stream", False))
        self.assertAlmostEqual(payload["temperature"], 0.25)
        self.assertEqual(payload["max_tokens"], 48)
        self.assertEqual(payload["messages"][1], {"role": "user", "content": "你好"})
        self.assertEqual(req["detected"]["server_tools"], [])
        self.assertFalse(req["detected"]["has_image"])

    def test_chat_once_sends_reasoning_effort_from_chat_settings(self) -> None:
        config_store.save_config({"REASONING_EFFORT": "高"})
        cfg = config_store.load_config()
        self.assertEqual(cfg["REASONING_EFFORT"], "高")
        settings = config_store.get_model_settings("chat")
        self.assertEqual(settings["reasoning_effort"], "高")
        # 只有对话模型使用推理等级；其他模型卡片保持服务商默认
        self.assertEqual(config_store.get_model_settings("vision")["reasoning_effort"], "")
        self.server.queue_reply("好的")
        ai.chat_once([{"role": "user", "content": "你好"}], settings, temperature=0.2, max_tokens=32)
        payload = self.server.last_request["json"]
        self.assertEqual(payload["thinking"], {"type": "enabled"})
        # 改回自动：恢复默认 thinking disabled
        config_store.save_config({"REASONING_EFFORT": "自动"})
        self.server.queue_reply("好的")
        ai.chat_once([{"role": "user", "content": "你好"}], config_store.get_model_settings("chat"))
        self.assertEqual(self.server.last_request["json"]["thinking"], {"type": "disabled"})

    def test_chat_once_strips_thinking_blocks(self) -> None:
        self.server.queue_reply("先想一想\n</think>\n\n最终答案")
        reply = ai.chat_once([{"role": "user", "content": "hi"}], self.settings)
        self.assertEqual(reply, "最终答案")

    def test_chat_once_with_web_search_tool(self) -> None:
        reply = ai.chat_once(
            [{"role": "user", "content": "今天天气怎么样？"}],
            self.settings,
            tools=[dict(WEB_SEARCH_TOOL)],
        )
        self.assertIn("联网搜索结果", reply)
        self.assertEqual(reply, DEFAULT_WEB_SEARCH_REPLY)
        req = self.server.last_request
        self.assertEqual(req["json"]["tools"], [{"type": "deepseek_web_search"}])
        self.assertEqual(req["json"]["thinking"], {"type": "disabled"})
        self.assertEqual(req["json"]["model"], FLASH_MODEL)
        self.assertEqual(req["detected"]["server_tools"], ["deepseek_web_search"])
        # Mock response exposes citations/tool calls (DeepSeek server-tool shape).
        response = self.server.last_response
        message = response["choices"][0]["message"]
        self.assertTrue(message["annotations"])
        self.assertEqual(message["annotations"][0]["type"], "url_citation")
        self.assertIn("https://example.com/news/weather", message["annotations"][0]["url"])
        self.assertEqual(message["server_tool_calls"][0]["type"], "deepseek_web_search")
        self.assertEqual(response["server_tool_calls"], message["server_tool_calls"])
        self.assertEqual(response["annotations"], message["annotations"])

    def test_chat_once_with_read_url_tool(self) -> None:
        target = "https://example.org/articles/test-page"
        reply = ai.chat_once(
            [{"role": "user", "content": f"帮我读一下这个链接 {target}"}],
            self.settings,
            tools=[dict(READ_URL_TOOL)],
        )
        self.assertEqual(reply, DEFAULT_READ_URL_REPLY)
        req = self.server.last_request
        self.assertEqual(req["json"]["tools"], [{"type": "deepseek_read_url"}])
        self.assertEqual(req["detected"]["server_tools"], ["deepseek_read_url"])
        message = self.server.last_response["choices"][0]["message"]
        self.assertEqual(message["server_tool_calls"][0]["type"], "deepseek_read_url")
        self.assertEqual(message["annotations"][0]["url"], target)

    def test_chat_once_custom_provider_gets_no_deepseek_only_fields(self) -> None:
        other = start_mock_server()
        self.addCleanup(other.stop)
        other.queue_reply("custom provider reply")
        settings = {
            "base_url": other.base_url,
            "api_key": "sk-custom-provider",
            "model": "custom-model-x",
            "temperature": 0.5,
            "max_tokens": 64,
        }
        reply = ai.chat_once(
            [{"role": "user", "content": "hello"}],
            settings,
            tools=[dict(WEB_SEARCH_TOOL)],
        )
        self.assertEqual(reply, "custom provider reply")
        req = other.last_request
        self.assertEqual(req["api_key"], "sk-custom-provider")
        self.assertEqual(req["json"]["model"], "custom-model-x")
        self.assertNotIn("thinking", req["json"])
        self.assertNotIn("tools", req["json"])
        self.assertEqual(other.request_count, 1)

    def test_chat_once_missing_key_raises_without_network(self) -> None:
        settings = dict(self.settings, api_key="")
        with mock.patch.object(ai, "OpenAI") as ctor:
            with self.assertRaises(ai.AIError) as caught:
                ai.chat_once([{"role": "user", "content": "hi"}], settings)
            ctor.assert_not_called()
        self.assertIn("API Key", str(caught.exception))
        self.assertEqual(self.server.request_count, 0)

    def test_chat_once_error_handling(self) -> None:
        # 401 is not retried by the SDK -> friendly API Key error.
        self.server.queue_error(401, "Invalid API key provided")
        with self.assertRaises(ai.AIError) as caught:
            ai.chat_once([{"role": "user", "content": "hi"}], self.settings)
        self.assertIn("API Key", str(caught.exception))
        self.assertEqual(self.server.request_count, 1)

        # Persistent 500 -> SDK retries once, then AIError mentions HTTP 500.
        self.server.set_error(500, "upstream boom")
        with self.assertRaises(ai.AIError) as caught:
            ai.chat_once([{"role": "user", "content": "hi"}], self.settings)
        message = str(caught.exception)
        self.assertIn("500", message)
        self.assertIn("upstream boom", message)
        self.assertGreaterEqual(self.server.request_count, 2)

        # Recovery after clearing the error.
        self.server.clear_error()
        self.server.queue_reply("恢复成功")
        self.assertEqual(ai.chat_once([{"role": "user", "content": "hi"}], self.settings), "恢复成功")

    def test_stream_chat_sends_deepseek_fields_and_parses_sse(self) -> None:
        content = "流式回复测试内容，多个分片返回。"
        self.server.queue_reply(content)
        self.server.stream_chunk_size = 2
        pieces = list(ai.stream_chat([{"role": "user", "content": "流式测试"}], self.settings))
        self.assertEqual("".join(pieces), content)
        self.assertGreater(len(pieces), 1, f"expected multiple SSE chunks, got {pieces}")
        req = self.server.last_request
        payload = req["json"]
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["model"], FLASH_MODEL)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertNotIn("tools", payload)
        self.assertEqual(req["api_key"], TEST_API_KEY)
        self.assertTrue(self.server.last_response["stream"])
        self.assertGreater(len(self.server.last_response["chunks"]), 2)

    def test_stream_chat_cancel_event_stops_iteration(self) -> None:
        import threading

        content = "一二三四五六七八九十" * 6
        self.server.queue_reply(content)
        self.server.stream_chunk_size = 2
        self.server.stream_delay = 0.01
        cancel = threading.Event()
        pieces: list[str] = []
        stream = ai.stream_chat([{"role": "user", "content": "cancel"}], self.settings, cancel_event=cancel)
        try:
            first = next(stream)
            pieces.append(first)
            cancel.set()
            for piece in stream:
                pieces.append(piece)
        finally:
            stream.close()
        self.assertTrue(pieces)
        self.assertLess(len("".join(pieces)), len(content), "cancel_event should stop before the full reply")

    def test_generate_prompt_uses_deepseek_chat_model(self) -> None:
        self.server.queue_reply("# 角色\n一个测试角色")
        result = ai.generate_prompt("一个爱吐槽的测试角色")
        self.assertEqual(result, "# 角色\n一个测试角色")
        req = self.server.last_request
        payload = req["json"]
        self.assertEqual(payload["model"], FLASH_MODEL)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertIn("请严格按照以下格式生成提示词", payload["messages"][0]["content"])
        self.assertIn("一个爱吐槽的测试角色", payload["messages"][0]["content"])


# =========================================================================== test_connection
class TestConnectionTests(_EnvMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.env = self.start_mock_env()
        self.server = self.env.server

    def test_chat_connection(self) -> None:
        self.server.queue_reply("连接正常")
        ok, message = ai.test_connection("chat")
        self.assertTrue(ok, message)
        self.assertIn("连接成功", message)  # 4.10.0：提示里的服务商名按 API 地址识别（mock 地址显示「自定义 API」）
        self.assertIn(FLASH_MODEL, message)
        self.assertIn("连接正常", message)
        req = self.server.last_request
        self.assertEqual(req["json"]["model"], FLASH_MODEL)
        self.assertEqual(req["json"]["thinking"], {"type": "disabled"})
        self.assertEqual(req["api_key"], TEST_API_KEY)
        self.assertNotIn("tools", req["json"])
        self.assertEqual(req["json"]["max_tokens"], 16)

    def test_assistant_connection_uses_shared_key(self) -> None:
        self.server.queue_reply("连接正常")
        ok, message = ai.test_connection("assistant")
        self.assertTrue(ok, message)
        self.assertIn("连接成功", message)  # 4.10.0：提示里的服务商名按 API 地址识别（mock 地址显示「自定义 API」）
        req = self.server.last_request
        self.assertEqual(req["api_key"], TEST_API_KEY)
        self.assertEqual(req["json"]["model"], FLASH_MODEL)
        self.assertEqual(req["json"]["thinking"], {"type": "disabled"})
        self.assertEqual(req["json"]["max_tokens"], 16)

    def test_vision_connection_sends_image_content_block(self) -> None:
        ok, message = ai.test_connection("vision")
        self.assertTrue(ok, message)
        self.assertIn("连接成功", message)  # 4.10.0：提示里的服务商名按 API 地址识别（mock 地址显示「自定义 API」）
        self.assertIn(DEFAULT_IMAGE_REPLY, message)
        req = self.server.last_request
        payload = req["json"]
        self.assertEqual(payload["model"], FLASH_MODEL)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(req["api_key"], TEST_API_KEY)
        self.assertNotIn("tools", payload)
        self.assertEqual(payload["max_tokens"], 24)
        self.assertTrue(req["detected"]["has_image"])
        self.assertEqual(req["detected"]["image_count"], 1)
        blocks = payload["messages"][0]["content"]
        self.assertIsInstance(blocks, list)
        text_blocks = [b for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
        image_blocks = [b for b in blocks if isinstance(b, dict) and b.get("type") == "image_url"]
        self.assertTrue(text_blocks)
        self.assertEqual(len(image_blocks), 1)
        data_url = image_blocks[0]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/"), data_url[:40])
        header, b64 = data_url.split(",", 1)
        self.assertIn(";base64", header)
        raw = base64.b64decode(b64)
        self.assertGreater(len(raw), 100)
        self.assertTrue(raw.startswith(b"\x89PNG") or b"<svg" in raw[:300] or raw[:4] in (b"RIFF", b"\xff\xd8\xff\xe0"))

    def test_online_connection_sends_web_search_tool(self) -> None:
        ok, message = ai.test_connection("online")
        self.assertTrue(ok, message)
        self.assertIn("连接成功", message)  # 4.10.0：提示里的服务商名按 API 地址识别（mock 地址显示「自定义 API」）
        self.assertIn("联网搜索", message)
        req = self.server.last_request
        payload = req["json"]
        self.assertEqual(payload["model"], FLASH_MODEL)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["tools"], [{"type": "deepseek_web_search"}])
        self.assertEqual(req["api_key"], TEST_API_KEY)
        self.assertEqual(payload["max_tokens"], 24)
        self.assertEqual(req["detected"]["server_tools"], ["deepseek_web_search"])
        response = self.server.last_response
        self.assertTrue(response["annotations"])
        self.assertEqual(response["server_tool_calls"][0]["type"], "deepseek_web_search")
        self.assertEqual(response["choices"][0]["message"]["content"], DEFAULT_WEB_SEARCH_REPLY)

    def test_forum_connection_uses_shared_key(self) -> None:
        self.server.queue_reply("连接正常")
        ok, message = ai.test_connection("forum")
        self.assertTrue(ok, message)
        self.assertIn("连接成功", message)  # 4.10.0：提示里的服务商名按 API 地址识别（mock 地址显示「自定义 API」）
        req = self.server.last_request
        self.assertEqual(req["api_key"], TEST_API_KEY)
        self.assertEqual(req["json"]["model"], FLASH_MODEL)
        self.assertEqual(req["json"]["thinking"], {"type": "disabled"})

    def test_assistant_own_key_is_used_when_set(self) -> None:
        config_store.save_config({"ASSISTANT_API_KEY": "sk-assistant-own"})
        self.server.queue_reply("连接正常")
        ok, message = ai.test_connection("assistant")
        self.assertTrue(ok, message)
        req = self.server.last_request
        self.assertEqual(req["api_key"], "sk-assistant-own")
        self.assertEqual(req["authorization"], "Bearer sk-assistant-own")
        self.assertEqual(req["json"]["model"], FLASH_MODEL)
        self.assertEqual(req["json"]["thinking"], {"type": "disabled"})

    def test_disabled_optional_features_refuse_connection_check(self) -> None:
        config_store.save_config({"ENABLE_ASSISTANT_MODEL": False, "ENABLE_ONLINE_API": False})
        ok, message = ai.test_connection("assistant")
        self.assertFalse(ok)
        self.assertIn("辅助模型尚未启用", message)
        ok, message = ai.test_connection("online")
        self.assertFalse(ok)
        self.assertIn("联网搜索尚未启用", message)
        self.assertEqual(self.server.request_count, 0)

    def test_missing_key_returns_friendly_error_without_network(self) -> None:
        config_store.save_config({"DEEPSEEK_API_KEY": ""})
        for group in ("chat", "assistant", "vision", "online", "forum"):
            ok, message = ai.test_connection(group)
            self.assertFalse(ok, f"{group} should fail without a key")
            self.assertIn("API Key", message, f"{group}: {message}")
        self.assertEqual(self.server.request_count, 0)

    def test_connection_api_error_returns_false(self) -> None:
        self.server.queue_error(401, "Incorrect API key provided")
        ok, message = ai.test_connection("chat")
        self.assertFalse(ok)
        self.assertIn("API Key", message)
        self.assertEqual(self.server.request_count, 1)


# =========================================================================== mock server
class MockServerUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = start_mock_server()
        self.addCleanup(self.server.stop)

    def _post(self, payload: dict, *, path: str = "/chat/completions", headers: dict | None = None) -> httpx.Response:
        return httpx.post(self.server.url(path), json=payload, headers=headers or {}, timeout=10)

    def _payload(self, **overrides) -> dict:
        payload = {"model": FLASH_MODEL, "messages": [{"role": "user", "content": "你好"}]}
        payload.update(overrides)
        return payload

    def test_non_stream_records_request_and_auth(self) -> None:
        self.server.queue_reply("hello mock")
        resp = self._post(self._payload(thinking={"type": "disabled"}), headers={"Authorization": "Bearer sk-test-123"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["object"], "chat.completion")
        self.assertEqual(body["model"], FLASH_MODEL)
        self.assertEqual(body["choices"][0]["message"]["content"], "hello mock")
        self.assertEqual(body["choices"][0]["message"]["role"], "assistant")
        self.assertEqual(body["choices"][0]["finish_reason"], "stop")
        self.assertEqual(self.server.request_count, 1)
        record = self.server.last_request
        self.assertEqual(record["path"], "/chat/completions")
        self.assertEqual(record["api_key"], "sk-test-123")
        self.assertEqual(record["authorization"], "Bearer sk-test-123")
        self.assertEqual(record["json"]["model"], FLASH_MODEL)
        self.assertEqual(record["detected"]["thinking"], {"type": "disabled"})
        self.assertEqual(record["detected"]["server_tools"], [])
        self.assertIn("hello mock", json.dumps(self.server.last_response, ensure_ascii=False))

    def test_tool_response_has_annotations_and_server_tool_calls(self) -> None:
        payload = self._payload(
            messages=[{"role": "user", "content": "帮我查一下 https://example.org/doc 这篇新闻"}],
            tools=[dict(WEB_SEARCH_TOOL), dict(READ_URL_TOOL)],
            thinking={"type": "disabled"},
        )
        resp = self._post(payload)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        message = body["choices"][0]["message"]
        self.assertIn(DEFAULT_WEB_SEARCH_REPLY, message["content"])
        self.assertIn(DEFAULT_READ_URL_REPLY, message["content"])
        self.assertEqual({a["type"] for a in message["annotations"]}, {"url_citation"})
        self.assertEqual(len(message["annotations"]), 2)
        urls = {a["url"] for a in message["annotations"]}
        self.assertIn("https://example.com/news/weather", urls)
        self.assertIn("https://example.org/doc", urls)
        call_types = [c["type"] for c in message["server_tool_calls"]]
        self.assertEqual(call_types, ["deepseek_web_search", "deepseek_read_url"])
        self.assertTrue(all(c["status"] == "completed" for c in message["server_tool_calls"]))
        # Top-level fields mirror the message fields.
        self.assertEqual(body["annotations"], message["annotations"])
        self.assertEqual(body["server_tool_calls"], message["server_tool_calls"])
        self.assertEqual(self.server.last_request["detected"]["server_tools"], ["deepseek_web_search", "deepseek_read_url"])

    def test_single_web_search_tool_and_add_read_url(self) -> None:
        self._post(self._payload(tools=[dict(WEB_SEARCH_TOOL)]))
        msg = self.server.last_response["choices"][0]["message"]
        self.assertIn(DEFAULT_WEB_SEARCH_REPLY, msg["content"])
        self.assertEqual([c["type"] for c in msg["server_tool_calls"]], ["deepseek_web_search"])
        self._post(self._payload(tools=[dict(READ_URL_TOOL)]))
        msg = self.server.last_response["choices"][0]["message"]
        self.assertIn(DEFAULT_READ_URL_REPLY, msg["content"])
        self.assertEqual(msg["annotations"][0]["url"], "https://example.com/article")
        self.assertEqual([c["type"] for c in msg["server_tool_calls"]], ["deepseek_read_url"])

    def test_image_block_detection_and_configurable_reply(self) -> None:
        payload = self._payload(
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "这是什么表情？"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                    ],
                }
            ]
        )
        resp = self._post(payload)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["choices"][0]["message"]["content"], DEFAULT_IMAGE_REPLY)
        record = self.server.last_request
        self.assertTrue(record["detected"]["has_image"])
        self.assertEqual(record["detected"]["image_count"], 1)
        self.assertEqual(record["detected"]["server_tools"], [])
        # Configurable image reply.
        self.server.image_reply = "自定义看图结果：一只猫"
        resp = self._post(payload)
        self.assertEqual(resp.json()["choices"][0]["message"]["content"], "自定义看图结果：一只猫")

    def test_streaming_sse_chunks_and_done(self) -> None:
        reply = "流式测试回复内容"
        self.server.queue_reply(reply)
        self.server.stream_chunk_size = 2
        payload = self._payload(stream=True)
        with httpx.stream("POST", self.server.url("/chat/completions"), json=payload, timeout=10) as resp:
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.headers["content-type"].startswith("text/event-stream"))
            lines = list(resp.iter_lines())
        data_lines = [line for line in lines if line.startswith("data: ")]
        self.assertIn("[DONE]", [line[6:] for line in data_lines])
        chunks = [json.loads(line[6:]) for line in data_lines if line[6:] != "[DONE]"]
        contents = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        self.assertEqual(contents, reply)
        self.assertGreaterEqual(len([c for c in chunks if c["choices"][0]["delta"].get("content")]), 2)
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")
        self.assertTrue(all(c["object"] == "chat.completion.chunk" for c in chunks))
        req = self.server.last_request
        self.assertTrue(req["detected"]["stream"])
        self.assertTrue(self.server.last_response["stream"])
        self.assertGreater(len(self.server.last_response["chunks"]), 2)

    def test_error_queue_and_persistent_error(self) -> None:
        self.server.queue_error(429, "rate limited")
        resp = self._post(self._payload())
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["error"]["message"], "rate limited")
        # Next request succeeds.
        resp = self._post(self._payload())
        self.assertEqual(resp.status_code, 200)
        # Persistent error until cleared.
        self.server.set_error(500, "upstream down")
        self.assertEqual(self._post(self._payload()).status_code, 500)
        self.assertEqual(self._post(self._payload()).status_code, 500)
        self.server.clear_error()
        self.assertEqual(self._post(self._payload()).status_code, 200)
        # Custom raw error body.
        self.server.queue_error(400, body={"error": {"message": "custom body", "type": "invalid_request_error"}})
        resp = self._post(self._payload())
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["message"], "custom body")

    def test_reply_factory_queue_and_reset(self) -> None:
        self.server.queue_reply("first", "second")
        self.assertEqual(self._post(self._payload()).json()["choices"][0]["message"]["content"], "first")
        self.assertEqual(self._post(self._payload()).json()["choices"][0]["message"]["content"], "second")
        self.assertEqual(self._post(self._payload()).json()["choices"][0]["message"]["content"], DEFAULT_REPLY)
        self.server.reply_factory = lambda payload: f"factory:{payload['messages'][0]['content']}"
        resp = self._post(self._payload(messages=[{"role": "user", "content": "动态回复"}]))
        self.assertEqual(resp.json()["choices"][0]["message"]["content"], "factory:动态回复")
        # A dict spec can override content + add annotations.
        self.server.reply_factory = lambda payload: {
            "content": "dict reply",
            "annotations": [{"type": "url_citation", "url": "https://example.com/x", "title": "X"}],
        }
        resp = self._post(self._payload())
        body = resp.json()
        self.assertEqual(body["choices"][0]["message"]["content"], "dict reply")
        self.assertEqual(body["annotations"][0]["url"], "https://example.com/x")
        self.server.reset()
        self.assertEqual(self.server.request_count, 0)
        self.assertIsNone(self.server.reply_factory)
        # reset() also cleared the persistent/queued errors.
        self.assertEqual(self._post(self._payload()).json()["choices"][0]["message"]["content"], DEFAULT_REPLY)

    def test_models_health_v1_path_and_404(self) -> None:
        models = httpx.get(self.server.url("/models"), timeout=10)
        self.assertEqual(models.status_code, 200)
        ids = [item["id"] for item in models.json()["data"]]
        self.assertEqual(ids, [FLASH_MODEL, PRO_MODEL])
        health = httpx.get(self.server.url("/health"), timeout=10)
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")
        # OpenAI-style base ending in /v1 works too.
        resp = self._post(self._payload(), path="/v1/chat/completions")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.server.last_request["path"], "/v1/chat/completions")
        missing = self._post(self._payload(), path="/nope")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(self.server.last_request["path"], "/nope")


# =========================================================================== env helper
class MockEnvHelperTests(unittest.TestCase):
    def test_env_sets_and_restores_data_dir_and_writes_complete_config(self) -> None:
        old = os.environ.get("WECHATBOT_DATA_DIR")
        os.environ["WECHATBOT_DATA_DIR"] = "C:/existing-data-dir"
        try:
            with mock_deepseek_env() as env:
                self.assertEqual(os.environ["WECHATBOT_DATA_DIR"], str(env.data_dir))
                cfg = config_store.load_config()
                self.assertEqual(cfg["DEEPSEEK_API_KEY"], TEST_API_KEY)
                self.assertEqual(cfg["DEEPSEEK_BASE_URL"], env.base_url)
                self.assertEqual(cfg["ENABLE_ONLINE_API"], True)
                self.assertEqual(cfg["ENABLE_URL_FETCHING"], True)
                self.assertEqual(cfg["CONFIG_SCHEMA_VERSION"], 3)
                # Every key from config.py/DEFAULTS is present so bot.py can import it.
                raw = config_store.load_raw_config()
                for key in config_schema.DEFAULTS:
                    self.assertIn(key, raw, f"generated config missing {key}")
                self.assertTrue((env.data_dir / "prompts" / "角色1.md").exists())
                self.assertTrue((env.data_dir / "prompts" / "群.md").exists())
                self.assertTrue((env.data_dir / "logs").is_dir())
                self.assertTrue((env.data_dir / "CoreMemory").is_dir())
                self.assertEqual(env.server.request_count, 0)
                self.assertTrue(env.server.started)
            self.assertEqual(os.environ["WECHATBOT_DATA_DIR"], "C:/existing-data-dir")
            self.assertFalse(env.server.started)
        finally:
            if old is None:
                os.environ.pop("WECHATBOT_DATA_DIR", None)
            else:
                os.environ["WECHATBOT_DATA_DIR"] = old

    def test_build_mock_config_values_and_temp_data_dir_overrides(self) -> None:
        values = build_mock_config_values(
            "http://127.0.0.1:9999/",
            api_key="sk-override",
            overrides={"ENABLE_ONLINE_API": False, "MODEL": PRO_MODEL},
        )
        self.assertEqual(values["DEEPSEEK_API_KEY"], "sk-override")
        self.assertEqual(values["DEEPSEEK_BASE_URL"], "http://127.0.0.1:9999")
        self.assertEqual(values["ONLINE_BASE_URL"], "http://127.0.0.1:9999")
        self.assertEqual(values["FORUM_BASE_URL"], "http://127.0.0.1:9999")
        self.assertEqual(values["MODEL"], PRO_MODEL)
        # Base URLs stay DeepSeek for every card unless explicitly overridden.
        for key in ("MOONSHOT_BASE_URL", "ASSISTANT_BASE_URL"):
            self.assertEqual(values[key], "http://127.0.0.1:9999", key)
        self.assertFalse(values["ENABLE_ONLINE_API"])
        self.assertEqual(values["CONFIG_SCHEMA_VERSION"], 3)
        self.assertEqual(values["LISTEN_LIST"], [["测试好友", "角色1"], ["测试群", "群"]])
        self.assertEqual(values["FORUM_API_KEY"], "")
        self.assertEqual(values["ASSISTANT_API_KEY"], "")

        tmp = tempfile.TemporaryDirectory(prefix="wechatbot_mock_ds_unit_")
        self.addCleanup(tmp.cleanup)
        data_dir = build_temp_data_dir("http://127.0.0.1:9999", root=Path(tmp.name) / "data")
        self.assertTrue((data_dir / "config.py").exists())
        text = (data_dir / "config.py").read_text(encoding="utf-8")
        self.assertIn("DEEPSEEK_BASE_URL = 'http://127.0.0.1:9999'", text)
        self.assertIn("CONFIG_SCHEMA_VERSION = 3", text)
        self.assertIn("ENABLE_ONLINE_API = True", text)
        self.assertTrue((data_dir / "recurring_reminders.json").exists())
        self.assertEqual(json.loads((data_dir / "recurring_reminders.json").read_text(encoding="utf-8")), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
