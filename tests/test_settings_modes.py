# -*- coding: utf-8 -*-
"""Tests for settings modes (小白 / 普通 / 专家) and voice preset options (4.10.0)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config_schema, config_store, settings_modes, voice  # noqa: E402


class SettingsModesLogicTests(unittest.TestCase):
    def test_modes_and_normalize(self) -> None:
        self.assertEqual(settings_modes.MODES, ("小白", "普通", "专家"))
        self.assertEqual(settings_modes.DEFAULT_MODE, "普通")
        self.assertEqual(settings_modes.normalize_mode("小白"), "小白")
        self.assertEqual(settings_modes.normalize_mode("普通"), "普通")
        self.assertEqual(settings_modes.normalize_mode("专家"), "专家")
        self.assertEqual(settings_modes.normalize_mode("expert"), "专家")
        self.assertEqual(settings_modes.normalize_mode("basic"), "小白")
        self.assertEqual(settings_modes.normalize_mode("whatever"), "普通")
        self.assertEqual(settings_modes.normalize_mode(None), "普通")
        self.assertEqual(settings_modes.mode_rank("小白"), 0)
        self.assertLess(settings_modes.mode_rank("小白"), settings_modes.mode_rank("普通"))
        self.assertLess(settings_modes.mode_rank("普通"), settings_modes.mode_rank("专家"))
        self.assertTrue(settings_modes.mode_at_least("专家", "普通"))
        self.assertFalse(settings_modes.mode_at_least("小白", "普通"))

    def test_schema_consistency_and_settings_mode_field(self) -> None:
        fields = {f.key: f for f in config_schema.FIELDS}
        self.assertEqual(settings_modes.check_consistency(fields), [])
        field = fields.get("SETTINGS_MODE")
        self.assertIsNotNone(field)
        self.assertEqual(field.kind, "select")
        self.assertEqual(tuple(field.options or ()), ("小白", "普通", "专家"))
        self.assertEqual(field.default, "普通")
        self.assertEqual(config_schema.DEFAULTS["SETTINGS_MODE"], "普通")
        self.assertEqual(config_schema.DEFAULTS.get("SETTINGS_MODE"), field.default)
        self.assertIn("SETTINGS_MODE", config_schema.field_keys())

    def test_field_visibility_by_mode(self) -> None:
        # 小白：核心开关可见，技术参数/生图地址/自定义音色/CFG 不可见
        self.assertTrue(settings_modes.field_visible("DEEPSEEK_API_KEY", "小白"))
        self.assertTrue(settings_modes.field_visible("MODEL", "小白"))
        self.assertTrue(settings_modes.field_visible("ENABLE_VOICE_TTS", "小白"))
        self.assertTrue(settings_modes.field_visible("BREEZE_VOICE_INSTRUCTION", "小白"))
        self.assertTrue(settings_modes.field_visible("VOICE_CALL_GREETING", "小白"))
        self.assertTrue(settings_modes.field_visible("ENABLE_AUTO_MOMENTS", "小白"))
        for key in (
            "DEEPSEEK_BASE_URL", "TEMPERATURE", "MAX_TOKEN", "MAX_GROUPS",
            "BREEZE_SERVER_URL", "BREEZE_VOICE_ID", "BREEZE_CFG_SCALE",
            "COMFYUI_BASE_URL", "IMAGE_GEN_MODEL", "VOICE_MAX_SECONDS",
            "ENABLE_FORUM_CUSTOM_MODEL", "AUTO_MESSAGE", "MOMENTS_PROMPT",
        ):
            self.assertFalse(settings_modes.field_visible(key, "小白"), key)
        # 普通：常规字段可见，专家级技术参数不可见
        self.assertTrue(settings_modes.field_visible("MAX_TOKEN", "普通"))
        self.assertTrue(settings_modes.field_visible("BREEZE_CFG_SCALE", "普通"))
        self.assertTrue(settings_modes.field_visible("BREEZE_VOICE_ID", "普通"))
        self.assertTrue(settings_modes.field_visible("COMFYUI_BASE_URL", "普通") is False)
        for key in (
            "DEEPSEEK_BASE_URL", "TEMPERATURE", "BREEZE_SERVER_URL",
            "COMFYUI_BASE_URL", "IMAGE_GEN_MODEL", "IMAGE_GEN_TIMEOUT",
            "RESTART_INTERVAL_HOURS", "FORUM_MAX_TOKEN", "ONLINE_DETECTION_KEYWORDS",
        ):
            self.assertFalse(settings_modes.field_visible(key, "普通"), key)
        # 专家：全部字段可见
        for field in config_schema.FIELDS:
            self.assertTrue(settings_modes.field_visible(field, "专家"), field.key)
            self.assertTrue(settings_modes.field_visible(field.key, "专家"), field.key)
        # 小白可见集合是普通可见集合的子集
        basic = set(settings_modes.visible_field_keys("小白", [f.key for f in config_schema.FIELDS]))
        normal = set(settings_modes.visible_field_keys("普通", [f.key for f in config_schema.FIELDS]))
        expert = set(settings_modes.visible_field_keys("专家", [f.key for f in config_schema.FIELDS]))
        self.assertGreaterEqual(len(basic), 20)
        self.assertTrue(basic <= normal)
        self.assertTrue(normal < expert)
        self.assertEqual(len(expert), len(config_schema.FIELDS))

    def test_cards_and_panels_visibility(self) -> None:
        self.assertTrue(settings_modes.model_card_visible("chat", "小白"))
        for gid in ("assistant", "vision", "online", "forum"):
            self.assertFalse(settings_modes.model_card_visible(gid, "小白"), gid)
            self.assertTrue(settings_modes.model_card_visible(gid, "普通"), gid)
            self.assertTrue(settings_modes.model_card_visible(gid, "专家"), gid)
        self.assertFalse(settings_modes.group_card_visible("system", "小白"))
        for gid in ("group", "emoji", "auto", "moments", "life", "voice", "friendaccept", "fetch", "memory", "reminders", "update"):
            self.assertTrue(settings_modes.group_card_visible(gid, "小白"), gid)
        self.assertTrue(settings_modes.group_card_visible("system", "普通"))
        self.assertFalse(settings_modes.extra_visible("imagegen_card", "小白"))
        self.assertTrue(settings_modes.extra_visible("imagegen_card", "普通"))
        self.assertFalse(settings_modes.extra_visible("voice_panel", "小白"))
        self.assertTrue(settings_modes.extra_visible("voice_panel", "普通"))
        self.assertFalse(settings_modes.extra_visible("backup_card", "小白"))
        self.assertTrue(settings_modes.extra_visible("backup_card", "普通"))
        self.assertFalse(settings_modes.extra_visible("reset_card", "小白"))
        self.assertFalse(settings_modes.extra_visible("reset_card", "普通"))
        self.assertTrue(settings_modes.extra_visible("reset_card", "专家"))
        self.assertTrue(settings_modes.extra_visible("model_preset", "普通"))
        self.assertTrue(settings_modes.extra_visible("model_preset", "专家"))
        self.assertFalse(settings_modes.extra_visible("model_preset", "小白"))
        self.assertTrue(settings_modes.shows_advanced("专家"))
        self.assertFalse(settings_modes.shows_advanced("普通"))
        self.assertFalse(settings_modes.shows_advanced("小白"))
        self.assertTrue(settings_modes.mode_summary()["小白"]["label"] == "小白模式")


class VoicePresetTests(unittest.TestCase):
    def test_voice_presets_defined_and_valid(self) -> None:
        presets = voice.VOICE_PRESETS
        self.assertGreaterEqual(len(presets), 5)
        ids = [p["id"] for p in presets]
        self.assertEqual(len(ids), len(set(ids)))
        labels = voice.voice_preset_labels()
        self.assertEqual(len(labels), len(presets))
        self.assertIn("温柔御姐", labels)
        for preset in presets:
            self.assertTrue(str(preset.get("label") or "").strip())
            self.assertTrue(str(preset.get("instruction") or "").strip())
            cfg = preset.get("cfg_scale")
            self.assertTrue(isinstance(cfg, (int, float)))
            self.assertTrue(0.5 <= float(cfg) <= 5.0)
        # at least one preset differs from the default instruction
        self.assertTrue(any(p["instruction"] != voice.DEFAULT_VOICE_INSTRUCTION for p in presets))

    def test_voice_preset_lookup(self) -> None:
        preset = voice.voice_preset_by_id("yujie")
        self.assertIsNotNone(preset)
        self.assertEqual(preset["label"], "温柔御姐")
        self.assertIn("御姐", preset["instruction"])
        # returns a copy: mutating it must not change the shared table
        preset["instruction"] = "changed"
        self.assertNotEqual(voice.voice_preset_by_id("yujie")["instruction"], "changed")
        self.assertIsNone(voice.voice_preset_by_id("missing"))
        self.assertIsNone(voice.voice_preset_by_id(""))


class SettingsModeConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_settings_mode_test_")
        self.addCleanup(self._tmp.cleanup)
        self.data = Path(self._tmp.name) / "data"
        self.data.mkdir(parents=True)
        (self.data / "config.py").write_text(
            "LISTEN_LIST = [['2', '角色1']]\nDEEPSEEK_API_KEY = ''\nMODEL = 'deepseek-flash'\n",
            encoding="utf-8",
        )
        self._old_env = os.environ.get("WECHATBOT_DATA_DIR")
        os.environ["WECHATBOT_DATA_DIR"] = str(self.data)

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("WECHATBOT_DATA_DIR", None)
        else:
            os.environ["WECHATBOT_DATA_DIR"] = self._old_env

    def test_settings_mode_roundtrip_and_validation(self) -> None:
        self.assertEqual(config_store.load_config()["SETTINGS_MODE"], "普通")
        config_store.save_config({"SETTINGS_MODE": "小白"})
        self.assertEqual(config_store.load_config()["SETTINGS_MODE"], "小白")
        config_store.save_config({"SETTINGS_MODE": "专家"})
        self.assertEqual(config_store.load_config()["SETTINGS_MODE"], "专家")
        with self.assertRaises(config_store.ConfigError):
            config_store.save_config({"SETTINGS_MODE": "超级"})
        self.assertEqual(config_store.load_config()["SETTINGS_MODE"], "专家")

    def test_ensure_config_complete_appends_settings_mode(self) -> None:
        cfg = config_store.ensure_config_complete()
        self.assertEqual(cfg.get("SETTINGS_MODE"), "普通")
        self.assertIn("SETTINGS_MODE", config_store.load_raw_config())


# --------------------------------------------------------------------------- Qt UI (offscreen)
if os.name == "nt" and os.path.isdir(r"C:\Windows\Fonts"):
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication  # noqa: E402
except Exception:  # pragma: no cover - PySide6 not installed
    QApplication = None  # type: ignore[assignment]


@unittest.skipIf(QApplication is None, "PySide6 not available")
class SettingsPageModeUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_settings_ui_test_")
        self.addCleanup(self._tmp.cleanup)
        self.data = Path(self._tmp.name) / "data"
        self.data.mkdir(parents=True)
        (self.data / "config.py").write_text(
            "LISTEN_LIST = [['2', '角色1']]\nDEEPSEEK_API_KEY = ''\nMODEL = 'deepseek-flash'\n",
            encoding="utf-8",
        )
        self._old_env = {k: os.environ.get(k) for k in ("WECHATBOT_DATA_DIR", "WECHATBOT_WORKSPACE_ROOT")}
        os.environ["WECHATBOT_DATA_DIR"] = str(self.data)
        os.environ["WECHATBOT_WORKSPACE_ROOT"] = str(Path(self._tmp.name) / "Workspaces")
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _make_page(self):
        from types import SimpleNamespace

        from ui.pages.settings_page import SettingsPage

        page = SettingsPage(SimpleNamespace())
        self.addCleanup(page.deleteLater)
        return page

    def test_mode_switcher_filters_fields_cards_and_panels(self) -> None:
        page = self._make_page()
        self.assertEqual(page._settings_mode, "普通")
        self.assertEqual(set(page._mode_buttons), {"小白", "普通", "专家"})
        # default (普通): 常规字段可见、技术参数隐藏、生图卡片/自定义音色面板可见
        self.assertFalse(page._field_widgets["DEEPSEEK_API_KEY"].isHidden())
        self.assertFalse(page._field_widgets["BREEZE_CFG_SCALE"].isHidden())
        self.assertFalse(page._field_widgets["REASONING_EFFORT"].isHidden())
        self.assertTrue(page._field_widgets["DEEPSEEK_BASE_URL"].isHidden())
        self.assertTrue(page._field_widgets["BREEZE_SERVER_URL"].isHidden())
        self.assertFalse(page._extra_mode_widgets["imagegen_card"][0].isHidden())
        self.assertFalse(page._extra_mode_widgets["voice_panel"][0].isHidden())
        self.assertTrue(page._extra_mode_widgets["reset_card"][0].isHidden())
        self.assertFalse(page._is_dirty())

        # switch to 小白
        page._mode_buttons["小白"].click()
        self.assertEqual(page._settings_mode, "小白")
        self.assertTrue(page._is_dirty())
        self.assertFalse(page._field_widgets["DEEPSEEK_API_KEY"].isHidden())
        self.assertFalse(page._field_widgets["BREEZE_VOICE_INSTRUCTION"].isHidden())
        self.assertTrue(page._field_widgets["DEEPSEEK_BASE_URL"].isHidden())
        self.assertTrue(page._field_widgets["BREEZE_CFG_SCALE"].isHidden())
        self.assertTrue(page._field_widgets["REASONING_EFFORT"].isHidden())
        self.assertTrue(page._field_widgets["BREEZE_VOICE_ID"].isHidden())
        self.assertFalse(page._model_card_widgets["chat"].isHidden())
        self.assertTrue(page._model_card_widgets["assistant"].isHidden())
        self.assertTrue(page._model_card_widgets["online"].isHidden())
        self.assertTrue(page._extra_mode_widgets["imagegen_card"][0].isHidden())
        self.assertTrue(page._extra_mode_widgets["voice_panel"][0].isHidden())
        self.assertTrue(page._extra_mode_widgets["workspace_card"][0].isHidden())
        self.assertTrue(page._extra_mode_widgets["backup_card"][0].isHidden())
        self.assertTrue(page._extra_mode_widgets["reset_card"][0].isHidden())
        self._assert_mode_buttons(page, "小白")

        # save → persisted to config.py
        self.assertTrue(page._save(silent=True))
        self.assertFalse(page._is_dirty())
        self.assertEqual(config_store.load_config()["SETTINGS_MODE"], "小白")

        # switch to 专家: everything visible
        page._mode_buttons["专家"].click()
        self.assertEqual(page._settings_mode, "专家")
        for field in config_schema.FIELDS:
            widget = page._field_widgets.get(field.key)
            if widget is not None:
                self.assertFalse(widget.isHidden(), field.key)
        for gid in ("chat", "assistant", "vision", "online", "forum"):
            self.assertFalse(page._model_card_widgets[gid].isHidden(), gid)
        self.assertFalse(page._group_card_widgets["system"].isHidden())
        self.assertFalse(page._extra_mode_widgets["imagegen_card"][0].isHidden())
        self.assertFalse(page._extra_mode_widgets["reset_card"][0].isHidden())
        self.assertFalse(page._extra_mode_widgets["voice_panel"][0].isHidden())
        self._assert_mode_buttons(page, "专家")

    def test_reasoning_effort_select_saves(self) -> None:
        page = self._make_page()
        binding = page._bindings.get("REASONING_EFFORT")
        self.assertIsNotNone(binding)
        self.assertEqual(binding.getter(), "自动")
        binding.setter("高")
        self.assertTrue(page._is_dirty())
        self.assertTrue(page._save(silent=True))
        self.assertEqual(config_store.load_config()["REASONING_EFFORT"], "高")
        self.assertEqual(config_store.get_model_settings("chat")["reasoning_effort"], "高")

    def test_voice_preset_buttons_fill_instruction_and_cfg(self) -> None:
        page = self._make_page()
        self.assertIn("yujie", page.voice_preset_buttons)
        self.assertGreaterEqual(len(page.voice_preset_buttons), 5)
        preset = voice.voice_preset_by_id("yujie")
        page.voice_preset_buttons["yujie"].click()
        self.assertEqual(page._bindings["BREEZE_VOICE_INSTRUCTION"].getter(), preset["instruction"])
        self.assertAlmostEqual(float(page._bindings["BREEZE_CFG_SCALE"].getter()), float(preset["cfg_scale"]), places=2)
        self.assertIn("温柔御姐", page.voice_preset_status_label.text())
        self.assertTrue(page._is_dirty())
        # preset buttons live in the voice card and stay visible in 小白 mode
        page._mode_buttons["小白"].click()
        self.assertFalse(page.voice_preset_buttons["yujie"].isHidden())

    def _assert_mode_buttons(self, page, expected: str) -> None:
        for mode, button in page._mode_buttons.items():
            self.assertEqual(button.isChecked(), mode == expected, mode)


if __name__ == "__main__":
    unittest.main()