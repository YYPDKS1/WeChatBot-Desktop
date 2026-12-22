# -*- coding: utf-8 -*-
"""Tests for Breeze TTS voice features (voice messages / voice call answering).

No test touches the real WeChat window, audio devices or network: hardware
boundaries (soundcard / sounddevice / COM / UIA / Breeze HTTP) are replaced by
small fakes.  Every test runs in an isolated ``WECHATBOT_DATA_DIR``.
"""
from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import time
import types
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config_schema, config_store, paths, voice  # noqa: E402


class VoiceTestCase(unittest.TestCase):
    """Isolated temp data dir + clean env for every test."""

    def setUp(self) -> None:
        self._old_env = {k: os.environ.get(k) for k in (
            "WECHATBOT_DATA_DIR", "WECHATBOT_BREEZE_DIR", "WECHATBOT_SENSEVOICE_DIR", "WECHATBOT_BREEZE_URL",
        )}
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_voice_test_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.data_dir = self.root / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["WECHATBOT_DATA_DIR"] = str(self.data_dir)
        for key in ("WECHATBOT_BREEZE_DIR", "WECHATBOT_SENSEVOICE_DIR", "WECHATBOT_BREEZE_URL"):
            os.environ.pop(key, None)
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        for key, val in self._old_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    def write_config(self, text: str) -> None:
        cfg = paths.config_path()
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(text, encoding="utf-8")


class VoiceConfigTests(VoiceTestCase):
    def test_schema_has_voice_group_and_defaults(self) -> None:
        group_ids = [g.id for g in config_schema.GROUPS]
        self.assertIn("voice", group_ids)
        voice_group = next(g for g in config_schema.GROUPS if g.id == "voice")
        field_keys = [f.key for f in voice_group.fields]
        self.assertEqual(set(field_keys), set(voice.VOICE_DEFAULTS))
        for key in field_keys:
            self.assertEqual(config_schema.DEFAULTS[key], voice.VOICE_DEFAULTS[key], key)
        # 旧版本 config.py 升级：schema 版本不能变（否则会触发迁移）
        self.assertEqual(config_schema.DEFAULTS["CONFIG_SCHEMA_VERSION"], 3)

    def test_schema_field_definitions(self) -> None:
        by_key = {f.key: f for f in config_schema.FIELDS}
        self.assertEqual(by_key["VOICE_REPLY_MODE"].kind, "select")
        self.assertEqual(tuple(by_key["VOICE_REPLY_MODE"].options), ("模型判断", "收到语音消息时", "总是", "关闭"))
        self.assertEqual(by_key["VOICE_REPLY_MODE"].default, "模型判断")
        self.assertEqual(by_key["VOICE_MAX_SECONDS"].kind, "int")
        self.assertEqual((by_key["VOICE_MAX_SECONDS"].min, by_key["VOICE_MAX_SECONDS"].max), (5, 60))
        self.assertEqual((by_key["VOICE_CALL_MAX_SECONDS"].min, by_key["VOICE_CALL_MAX_SECONDS"].max), (30, 1800))
        self.assertEqual(by_key["BREEZE_CFG_SCALE"].kind, "float")
        self.assertEqual((by_key["BREEZE_CFG_SCALE"].min, by_key["BREEZE_CFG_SCALE"].max), (0.5, 5))
        self.assertEqual(by_key["ENABLE_VOICE_CALL_ANSWER"].kind, "bool")

    def test_defaults_file_matches_voice_defaults(self) -> None:
        ns: dict = {}
        exec(compile((ROOT / "defaults" / "config.py").read_text(encoding="utf-8"), "defaults/config.py", "exec"), ns)
        for key, value in voice.VOICE_DEFAULTS.items():
            self.assertIn(key, ns, key)
            self.assertEqual(ns[key], value, key)

    def test_get_voice_settings_defaults_without_config(self) -> None:
        s = voice.get_voice_settings()
        self.assertEqual(s, voice.VOICE_DEFAULTS)

    def test_get_voice_settings_reads_user_config_and_sanitizes(self) -> None:
        self.write_config(
            "VOICE_REPLY_MODE = '总是'\n"
            "VOICE_MAX_SECONDS = 30\n"
            "ENABLE_VOICE_TTS = False\n"
            "BREEZE_CFG_SCALE = 1.5\n"
            "BREEZE_SERVER_URL = 'ftp://bad-address'\n"
            "VOICE_CALL_GREETING = ''\n"
            "ENABLE_VOICE_ASR = 'off'\n"
        )
        s = voice.get_voice_settings()
        self.assertEqual(s["VOICE_REPLY_MODE"], "总是")
        self.assertEqual(s["VOICE_MAX_SECONDS"], 30)
        self.assertFalse(s["ENABLE_VOICE_TTS"])
        self.assertEqual(s["BREEZE_CFG_SCALE"], 1.5)
        # 非法 URL / 空开场白 / 关闭 ASR 的类型兜底
        self.assertEqual(s["BREEZE_SERVER_URL"], voice.DEFAULT_BREEZE_URL)
        self.assertEqual(s["VOICE_CALL_GREETING"], voice.DEFAULT_CALL_GREETING)
        self.assertFalse(s["ENABLE_VOICE_ASR"])
        # 未写的键仍取默认
        self.assertTrue(s["ENABLE_VOICE_CALL_ANSWER"])
        self.assertEqual(s["VOICE_CALL_MAX_SECONDS"], 300)

    def test_get_voice_settings_rejects_invalid_mode(self) -> None:
        self.write_config("VOICE_REPLY_MODE = '乱写的'\nVOICE_MAX_SECONDS = 9999\n")
        s = voice.get_voice_settings()
        self.assertEqual(s["VOICE_REPLY_MODE"], "模型判断")
        self.assertEqual(s["VOICE_MAX_SECONDS"], 60)

    def test_config_store_roundtrip_voice_keys(self) -> None:
        self.write_config(config_store.load_raw_config() and "" or "VOICE_REPLY_MODE = '收到语音消息时'\n")
        config_store.save_config({"VOICE_REPLY_MODE": "总是", "ENABLE_VOICE_CALL_ANSWER": False, "VOICE_MAX_SECONDS": 45})
        loaded = config_store.load_config()
        self.assertEqual(loaded["VOICE_REPLY_MODE"], "总是")
        self.assertFalse(loaded["ENABLE_VOICE_CALL_ANSWER"])
        self.assertEqual(loaded["VOICE_MAX_SECONDS"], 45)
        self.assertEqual(voice.get_voice_settings()["VOICE_REPLY_MODE"], "总是")


class VoiceMarkerTests(VoiceTestCase):
    """4.9.4：由接入的模型自己判断是否发语音（[语音] 标记 / decide_voice_reply / 提示词）。"""

    def test_split_voice_marker_variants(self) -> None:
        cases = [
            ("[语音]好，我试试。", "好，我试试。"),
            ("[语音]\n\n喂？能听到吗？", "喂？能听到吗？"),
            ("好呀\n[语音]\n你听", "好呀\n你听"),
            ("【语音】晚安啦", "晚安啦"),
            ("[发语音] 想你了", "想你了"),
            ("[语音回复] 抱抱", "抱抱"),
            ("[VOICE] hello", "hello"),
            ("先说一句 [语音] 然后继续", "先说一句  然后继续"),
        ]
        for raw, expected in cases:
            clean, marked = voice.split_voice_marker(raw)
            self.assertTrue(marked, raw)
            self.assertEqual(clean, expected, raw)

    def test_split_voice_marker_without_marker_keeps_text_verbatim(self) -> None:
        for raw in ("普通文字回复", "  带空白的回复  \n第二行", "", None, "[语音消息]: 这是收到的语音", "说到语音两个字不算"):
            clean, marked = voice.split_voice_marker(raw)
            self.assertFalse(marked, repr(raw))
            self.assertEqual(clean, raw if raw is not None else "", repr(raw))

    def test_clean_voice_text_strips_voice_marker(self) -> None:
        cleaned = voice.clean_voice_text("[语音] 知夏在呢，怎么啦～")
        self.assertNotIn("语音", cleaned)
        self.assertIn("知夏在呢", cleaned)
        self.assertEqual(voice.split_voice_text("[语音] 晚安。"), ["晚安。"])

    def test_decide_voice_reply_modes(self) -> None:
        # 模型判断（默认）：只看 AI 标记
        self.assertTrue(voice.decide_voice_reply("模型判断", ai_marker=True))
        self.assertFalse(voice.decide_voice_reply("模型判断", ai_marker=False))
        self.assertFalse(voice.decide_voice_reply("模型判断", ai_marker=False, got_voice_message=True))
        # 收到语音消息时：收到的语音消息用语音回；AI 标记也生效
        self.assertTrue(voice.decide_voice_reply("收到语音消息时", got_voice_message=True))
        self.assertTrue(voice.decide_voice_reply("收到语音消息时", ai_marker=True))
        self.assertFalse(voice.decide_voice_reply("收到语音消息时"))
        # 总是 / 关闭
        self.assertTrue(voice.decide_voice_reply("总是"))
        self.assertTrue(voice.decide_voice_reply("总是", ai_marker=True, got_voice_message=True))
        self.assertFalse(voice.decide_voice_reply("关闭"))
        self.assertFalse(voice.decide_voice_reply("关闭", ai_marker=True, got_voice_message=True))
        # 未知/空模式按「收到语音消息时」处理
        self.assertTrue(voice.decide_voice_reply("", got_voice_message=True))
        self.assertTrue(voice.decide_voice_reply("乱写", ai_marker=True))

    def test_auto_voice_hint_gating(self) -> None:
        hint = voice.auto_voice_hint()
        self.assertIn("[语音]", hint)
        self.assertIn("由你自己判断", hint)
        base = voice.get_voice_settings()
        self.assertTrue(voice.auto_voice_enabled())
        # 总开关关闭 / 模式关闭 → 不注入提示
        off_tts = dict(base, ENABLE_VOICE_TTS=False)
        self.assertFalse(voice.auto_voice_enabled(off_tts))
        self.assertEqual(voice.auto_voice_hint(off_tts), "")
        off_mode = dict(base, VOICE_REPLY_MODE="关闭")
        self.assertFalse(voice.auto_voice_enabled(off_mode))
        self.assertEqual(voice.auto_voice_hint(off_mode), "")
        # 总是 / 收到语音消息时 也允许 AI 标记发语音
        for mode in ("总是", "收到语音消息时", "模型判断"):
            s = dict(base, VOICE_REPLY_MODE=mode)
            self.assertTrue(voice.auto_voice_enabled(s), mode)
            self.assertIn("[语音]", voice.auto_voice_hint(s), mode)

    def test_get_voice_settings_accepts_model_mode(self) -> None:
        self.write_config("VOICE_REPLY_MODE = '模型判断'\n")
        self.assertEqual(voice.get_voice_settings()["VOICE_REPLY_MODE"], "模型判断")
        self.write_config("VOICE_REPLY_MODE = '关闭'\n")
        self.assertEqual(voice.get_voice_settings()["VOICE_REPLY_MODE"], "关闭")
        self.assertEqual(voice.auto_voice_hint(), "")

    def test_default_mode_is_model_decided(self) -> None:
        self.assertEqual(voice.VOICE_DEFAULTS["VOICE_REPLY_MODE"], "模型判断")
        self.assertEqual(config_schema.DEFAULTS["VOICE_REPLY_MODE"], "模型判断")
        self.assertEqual(voice.get_voice_settings()["VOICE_REPLY_MODE"], "模型判断")


class VoiceTextTests(unittest.TestCase):
    def test_clean_voice_text_strips_markers_and_decorations(self) -> None:
        raw = "[tickle] (歪头笑) 你好呀 **知夏** 在呢~ [画图:一只猫] 看 https://example.com/a 😊 [recall]"
        cleaned = voice.clean_voice_text(raw)
        self.assertNotIn("tickle", cleaned)
        self.assertNotIn("recall", cleaned)
        self.assertNotIn("歪头笑", cleaned)
        self.assertNotIn("画图", cleaned)
        self.assertNotIn("http", cleaned)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("😊", cleaned)
        self.assertIn("你好呀", cleaned)
        self.assertIn("知夏", cleaned)
        self.assertIn("在呢", cleaned)

    def test_clean_voice_text_keeps_plain_text_and_phone_numbers(self) -> None:
        self.assertEqual(voice.clean_voice_text("今天天气不错， 一起吃饭吗？"), "今天天气不错， 一起吃饭吗？")
        self.assertEqual(voice.clean_voice_text("我的电话是13800000000"), "我的电话是13800000000")

    def test_clean_voice_text_empty(self) -> None:
        self.assertEqual(voice.clean_voice_text(""), "")
        self.assertEqual(voice.clean_voice_text(None), "")
        self.assertEqual(voice.clean_voice_text("  [tickle]（笑）😊  "), "")

    def test_split_voice_text_sentences_and_limit(self) -> None:
        text = "第一句。第二句！第三句？"
        self.assertEqual(voice.split_voice_text(text), ["第一句。第二句！第三句？"])
        many = "".join(f"这是第{i}句话。" for i in range(40))  # 240 chars
        chunks = voice.split_voice_text(many)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 160 for c in chunks))
        self.assertEqual("".join(chunks), many)

    def test_split_voice_text_truncates_overlong_sentence(self) -> None:
        long_sentence = "啊" * 350
        chunks = voice.split_voice_text(long_sentence)
        self.assertEqual([len(c) for c in chunks], [160, 160, 30])
        self.assertEqual("".join(chunks), long_sentence)

    def test_split_voice_text_empty(self) -> None:
        self.assertEqual(voice.split_voice_text("   (笑) 😊 "), [])
        self.assertEqual(voice.split_voice_text(""), [])


class VoicePcmTests(unittest.TestCase):
    def test_resample_and_duration(self) -> None:
        import numpy as np

        pcm = np.sin(np.linspace(0, 2 * np.pi * 440, 24000)).astype(np.float32) * 0.5
        self.assertAlmostEqual(voice.pcm_duration(pcm, 24000), 1.0, places=6)
        out = voice.resample_pcm(pcm, 24000, 48000)
        self.assertEqual(len(out), 48000)
        self.assertTrue(np.isfinite(out).all())
        self.assertLess(float(np.max(np.abs(out))) , 1.0)
        same = voice.resample_pcm(pcm, 24000, 24000)
        self.assertEqual(same.dtype, np.float32)
        self.assertEqual(len(same), len(pcm))
        self.assertEqual(len(voice.resample_pcm(np.zeros(0, dtype=np.float32), 24000, 48000)), 0)
        self.assertEqual(voice.pcm_duration([], 0), 0.0)

    def test_wav_roundtrip(self) -> None:
        import numpy as np

        pcm = (np.sin(np.linspace(0, 20 * np.pi, 4800)) * 0.4).astype(np.float32)
        path = Path(tempfile.mkdtemp(prefix="voice_wav_")) / "sub" / "a.wav"
        try:
            voice.save_wav(path, pcm, 24000)
            with wave.open(str(path), "rb") as w:
                self.assertEqual(w.getnchannels(), 1)
                self.assertEqual(w.getsampwidth(), 2)
                self.assertEqual(w.getframerate(), 24000)
                self.assertEqual(w.getnframes(), 4800)
            back, sr = voice.read_wav(path)
            self.assertEqual(sr, 24000)
            self.assertEqual(len(back), 4800)
            self.assertLess(float(np.max(np.abs(back - pcm))), 1e-3)
        finally:
            import shutil

            shutil.rmtree(path.parent.parent, ignore_errors=True)

    def test_wav_bytes_to_pcm_and_pcm16_roundtrip(self) -> None:
        import numpy as np

        pcm = np.array([0.0, 0.5, -0.5, 0.99, -0.99], dtype=np.float32)
        blob = voice.float_to_pcm16_bytes(pcm)
        back = voice.pcm16_bytes_to_float(blob)
        self.assertEqual(len(back), len(pcm))
        self.assertLess(float(np.max(np.abs(back - np.clip(pcm, -1, 1)))), 1e-3)
        # 奇数长度容错
        self.assertEqual(len(voice.pcm16_bytes_to_float(b"\x01\x02\x03")), 1)
        # 拼一个 16bit 单声道 WAV 字节流
        import io

        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(blob)
        decoded, sr = voice.wav_bytes_to_pcm(buf.getvalue())
        self.assertEqual(sr, 16000)
        self.assertLess(float(np.max(np.abs(decoded - np.clip(pcm, -1, 1)))), 1e-3)

    def test_voice_temp_dir_inside_data_dir(self) -> None:
        self.assertEqual(voice.voice_temp_dir(), paths.data_dir() / "voice")
        self.assertEqual(voice.breeze_log_path(), paths.logs_dir() / "breeze-server.log")


class VoiceResourceFallbackTests(VoiceTestCase):
    """开发模式数据目录是项目根时，Breeze / SenseVoice 资源回退到 %LOCALAPPDATA%\\WeChatBot。"""

    def test_fallback_to_shared_data_dir(self) -> None:
        shared = self.root / "LocalAppData" / "WeChatBot"
        (shared / "breeze").mkdir(parents=True)
        (shared / "breeze" / "breeze-server.exe").write_bytes(b"MZ")
        (shared / "models" / "sense-voice").mkdir(parents=True)
        (shared / "models" / "sense-voice" / "tokens.txt").write_text("a", encoding="utf-8")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "LocalAppData")}):
            self.assertEqual(voice.breeze_dir(), shared / "breeze")
            self.assertEqual(voice.breeze_exe_path(), shared / "breeze" / "breeze-server.exe")
            self.assertEqual(voice.sense_voice_dir(), shared / "models" / "sense-voice")
            # 显式环境变量优先
            with mock.patch.dict(os.environ, {"WECHATBOT_BREEZE_DIR": str(self.root / "custom")}):
                self.assertEqual(voice.breeze_dir(), self.root / "custom")
            # 本地数据目录里存在时优先本地
            local_breeze = self.data_dir / "breeze"
            local_breeze.mkdir(parents=True)
            (local_breeze / "breeze-server.exe").write_bytes(b"MZ")
            local_asr = self.data_dir / "models" / "sense-voice"
            local_asr.mkdir(parents=True)
            (local_asr / "model.int8.onnx").write_bytes(b"x")
            self.assertEqual(voice.breeze_dir(), local_breeze)
            self.assertEqual(voice.sense_voice_dir(), local_asr)

    def test_no_resources_returns_primary(self) -> None:
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "EmptyLocal")}):
            self.assertEqual(voice.breeze_dir(), self.data_dir / "breeze")
            self.assertEqual(voice.sense_voice_dir(), self.data_dir / "models" / "sense-voice")


class _FakeResponse:
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None, text: str = ""):
        self.content = body
        self.status_code = status
        self.headers = headers or {}
        self.text = text


class BreezeSynthTests(VoiceTestCase):
    def _pcm_bytes(self, n: int = 2400) -> bytes:
        import numpy as np

        pcm = (np.sin(np.linspace(0, 10 * np.pi, n)) * 0.3).astype(np.float32)
        return voice.float_to_pcm16_bytes(pcm)

    def test_synthesize_raw_pcm(self) -> None:
        resp = _FakeResponse(self._pcm_bytes(2400), headers={"X-Sample-Rate": "24000"})
        with mock.patch.object(voice.BreezeServer, "health", return_value=True), \
             mock.patch("requests.post", return_value=resp) as post:
            pcm, sr = voice.synthesize("你好呀", instruction="温柔女声", cfg_scale=2.0, seed=7)
        self.assertEqual(sr, 24000)
        self.assertEqual(len(pcm), 2400)
        self.assertAlmostEqual(voice.pcm_duration(pcm, sr), 0.1, places=6)
        args, kwargs = post.call_args
        self.assertTrue(args[0].endswith("/v1/audio/speech"))
        self.assertEqual(kwargs["data"]["text"], "你好呀")
        self.assertEqual(kwargs["data"]["instruction"], "温柔女声")
        self.assertEqual(kwargs["data"]["cfg_scale"], "2.0")
        self.assertEqual(kwargs["data"]["seed"], "7")

    def test_synthesize_wav_response(self) -> None:
        import io
        import numpy as np

        pcm = (np.sin(np.linspace(0, 8 * np.pi, 1600)) * 0.2).astype(np.float32)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(voice.float_to_pcm16_bytes(pcm))
        with mock.patch.object(voice.BreezeServer, "health", return_value=True), \
             mock.patch("requests.post", return_value=_FakeResponse(buf.getvalue())):
            out, sr = voice.synthesize("hi")
        self.assertEqual(sr, 24000)
        self.assertEqual(len(out), 1600)

    def test_synthesize_errors(self) -> None:
        with self.assertRaises(voice.VoiceError):
            voice.synthesize("   ")
        with mock.patch.object(voice.BreezeServer, "health", return_value=True), \
             mock.patch("requests.post", return_value=_FakeResponse(b"", status=500, text="boom")):
            with self.assertRaises(voice.VoiceError) as ctx:
                voice.synthesize("hi")
            self.assertIn("500", str(ctx.exception))
        with mock.patch.object(voice.BreezeServer, "health", return_value=True), \
             mock.patch("requests.post", return_value=_FakeResponse(b"")):
            with self.assertRaises(voice.VoiceError):
                voice.synthesize("hi")
        with mock.patch.object(voice.BreezeServer, "health", return_value=True), \
             mock.patch("requests.post", side_effect=OSError("connection refused")):
            with self.assertRaises(voice.VoiceError):
                voice.synthesize("hi")

    def test_synthesize_autostart_failure(self) -> None:
        with mock.patch.object(voice.BreezeServer, "health", return_value=False), \
             mock.patch.object(voice.BreezeServer, "ensure_running", return_value=False):
            with self.assertRaises(voice.VoiceError) as ctx:
                voice.synthesize("hi")
            self.assertIn("未启动", str(ctx.exception))

    def test_synthesize_for_settings_joins_chunks_with_silence(self) -> None:
        import numpy as np

        calls = []

        def fake_synth(text, **kwargs):
            calls.append((text, kwargs))
            return np.full(2400, 0.25, dtype=np.float32), 24000  # 0.1s / 段

        settings = dict(voice.VOICE_DEFAULTS)
        with mock.patch.object(voice, "synthesize", side_effect=fake_synth):
            pcm, sr = voice.synthesize_for_settings("第一句话。第二句话！", settings)
        self.assertEqual(sr, 24000)
        self.assertEqual([c[0] for c in calls], ["第一句话。第二句话！"])
        self.assertEqual(len(pcm), 2400 + int(24000 * 0.18))
        self.assertTrue(np.allclose(pcm[2400:], 0.0))
        self.assertEqual(calls[0][1]["instruction"], settings["BREEZE_VOICE_INSTRUCTION"])
        self.assertEqual(calls[0][1]["cfg_scale"], settings["BREEZE_CFG_SCALE"])

        # 超长文本 → 多段
        long_text = "".join(f"这是第{i}句很长很长的话。" for i in range(30))
        with mock.patch.object(voice, "synthesize", side_effect=fake_synth):
            voice.synthesize_for_settings(long_text, settings)
        self.assertGreater(len(calls) - 1, 1)

    def test_synthesize_for_settings_truncates_to_max_seconds_with_fade(self) -> None:
        import numpy as np

        with mock.patch.object(voice, "synthesize", return_value=(np.full(24000 * 20, 0.5, dtype=np.float32), 24000)):
            settings = dict(voice.VOICE_DEFAULTS, VOICE_MAX_SECONDS=10)
            pcm, sr = voice.synthesize_for_settings("很长的一句话。", settings)
        self.assertEqual(sr, 24000)
        self.assertLessEqual(len(pcm), 9 * 24000)
        self.assertLess(abs(float(pcm[-1])), 0.05)  # 末尾淡出
        self.assertGreater(float(pcm[0]), 0.4)

    def test_synthesize_for_settings_empty_text(self) -> None:
        with self.assertRaises(voice.VoiceError):
            voice.synthesize_for_settings("(笑) 😊", dict(voice.VOICE_DEFAULTS))


class SendVoiceTests(VoiceTestCase):
    def test_send_voice_text_disabled(self) -> None:
        settings = dict(voice.VOICE_DEFAULTS, ENABLE_VOICE_TTS=False)
        res = voice.send_voice_text("文件传输助手", "你好", settings=settings)
        self.assertFalse(res["ok"])
        self.assertIn("已关闭", res["error"])

    def test_send_voice_text_empty_text(self) -> None:
        res = voice.send_voice_text("文件传输助手", "[tickle] (笑) 😊")
        self.assertFalse(res["ok"])
        self.assertIn("没有可朗读", res["error"])

    def test_send_voice_text_tts_failure(self) -> None:
        with mock.patch.object(voice, "synthesize_for_settings", side_effect=voice.VoiceError("服务挂了")):
            res = voice.send_voice_text("文件传输助手", "你好呀")
        self.assertFalse(res["ok"])
        self.assertIn("语音合成失败", res["error"])
        self.assertIn("服务挂了", res["error"])

    def test_send_voice_text_success(self) -> None:
        import numpy as np

        pcm = np.zeros(24000, dtype=np.float32)
        with mock.patch.object(voice, "synthesize_for_settings", return_value=(pcm, 24000)) as synth, \
             mock.patch.object(voice, "send_voice_pcm", return_value={"ok": True, "duration": 1.0, "error": "", "wav": "x.wav"}) as send:
            res = voice.send_voice_text("文件传输助手", "[tickle] 知夏在呢～", settings=dict(voice.VOICE_DEFAULTS))
        self.assertTrue(res["ok"])
        self.assertEqual(res["duration"], 1.0)
        synth.assert_called_once()
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0], "文件传输助手")

    def test_send_voice_pcm_without_cable(self) -> None:
        import numpy as np

        with mock.patch.object(voice, "find_cable_devices", return_value={"capture_id": None, "render_sd_index": None}):
            res = voice.send_voice_pcm("文件传输助手", np.zeros(2400, dtype=np.float32), 24000)
        self.assertFalse(res["ok"])
        self.assertIn("VB-Audio Virtual Cable", res["error"])

    def _fake_cable(self) -> dict:
        return {"capture_id": "CABLE-OUT-ID", "name": "CABLE Output", "render_sd_index": 35, "render_rate": 48000, "render_channels": 2}

    def test_send_voice_pcm_switches_mic_runs_ui_thread_and_restores(self) -> None:
        import numpy as np

        events = []
        seen_thread_names = []

        class FakeUI:
            def send_voice(self, chat_name, pcm, sr, device_index=None):
                events.append(("send_voice", chat_name, sr, device_index, len(pcm)))
                seen_thread_names.append(__import__("threading").current_thread().name)
                return 3.25

        mic = SimpleNamespace(id="PREV-MIC-ID", name="耳机")

        def fake_set_default(device_id, roles=(0, 1, 2)):
            events.append(("set_default", device_id))
            return True

        pcm = np.zeros(24000, dtype=np.float32)
        with mock.patch.object(voice, "find_cable_devices", return_value=self._fake_cable()), \
             mock.patch.object(voice, "default_capture", return_value=mic), \
             mock.patch.object(voice, "set_default_endpoint", side_effect=fake_set_default), \
             mock.patch.object(voice, "WeChatVoiceUI", FakeUI), \
             mock.patch.object(voice, "_ensure_com", lambda: None), \
             mock.patch.object(voice.time, "sleep", lambda s: None):
            res = voice.send_voice_pcm("文件传输助手", pcm, 24000)

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["duration"], 3.25)
        self.assertEqual(res["error"], "")
        self.assertTrue(Path(res["wav"]).is_file())
        self.assertEqual(seen_thread_names, ["VoiceSendUI"])
        self.assertEqual(events[0], ("set_default", "CABLE-OUT-ID"))
        self.assertEqual(events[1][0], "send_voice")
        self.assertEqual(events[1][1:4], ("文件传输助手", 24000, 35))
        self.assertEqual(events[-1], ("set_default", "PREV-MIC-ID"))

    def test_send_voice_pcm_skips_switch_when_cable_already_default(self) -> None:
        import numpy as np

        calls = []

        class FakeUI:
            def send_voice(self, chat_name, pcm, sr, device_index=None):
                return 1.0

        with mock.patch.object(voice, "find_cable_devices", return_value=self._fake_cable()), \
             mock.patch.object(voice, "default_capture", return_value=SimpleNamespace(id="CABLE-OUT-ID")), \
             mock.patch.object(voice, "set_default_endpoint", side_effect=lambda *a: calls.append(a) or True), \
             mock.patch.object(voice, "WeChatVoiceUI", FakeUI), \
             mock.patch.object(voice, "_ensure_com", lambda: None), \
             mock.patch.object(voice.time, "sleep", lambda s: None):
            res = voice.send_voice_pcm("文件传输助手", np.zeros(2400, dtype=np.float32), 24000, keep_wav=False)
        self.assertTrue(res["ok"])
        self.assertEqual(calls, [])
        self.assertEqual(res["wav"], "")

    def test_send_voice_pcm_ui_error_still_restores_mic(self) -> None:
        import numpy as np

        calls = []

        class BadUI:
            def send_voice(self, *a, **k):
                raise voice.VoiceSendError("点击「发语音」后未进入录音界面")

        with mock.patch.object(voice, "find_cable_devices", return_value=self._fake_cable()), \
             mock.patch.object(voice, "default_capture", return_value=SimpleNamespace(id="PREV-MIC-ID")), \
             mock.patch.object(voice, "set_default_endpoint", side_effect=lambda *a: calls.append(a) or True), \
             mock.patch.object(voice, "WeChatVoiceUI", BadUI), \
             mock.patch.object(voice, "_ensure_com", lambda: None), \
             mock.patch.object(voice.time, "sleep", lambda s: None):
            res = voice.send_voice_pcm("文件传输助手", np.zeros(2400, dtype=np.float32), 24000, keep_wav=False)
        self.assertFalse(res["ok"])
        self.assertIn("未进入录音界面", res["error"])
        self.assertEqual(calls, [("CABLE-OUT-ID",), ("PREV-MIC-ID",)])


class FakeUIA:
    def __init__(self, chat_name: str = "文件传输助手"):
        self.chat_name = chat_name

    def current_chat(self):
        return self.chat_name


class VoiceUIMatchTests(unittest.TestCase):
    def _ui(self, current: str) -> voice.WeChatVoiceUI:
        ui = object.__new__(voice.WeChatVoiceUI)
        ui.uia = FakeUIA(current)
        return ui

    def test_chat_matches(self) -> None:
        self.assertTrue(self._ui("文件传输助手")._chat_matches("文件传输助手"))
        self.assertTrue(self._ui("AI聊天(3)")._chat_matches("AI聊天"))
        self.assertTrue(self._ui("AI聊天（12）")._chat_matches("AI聊天"))
        self.assertTrue(self._ui("知夏的AI聊天群")._chat_matches("AI聊天"))
        self.assertFalse(self._ui("微信团队")._chat_matches("文件传输助手"))
        self.assertFalse(self._ui("")._chat_matches("文件传输助手"))

    def test_current_chat_handles_uia_errors(self) -> None:
        class Boom:
            def current_chat(self):
                raise RuntimeError("uia gone")

        ui = object.__new__(voice.WeChatVoiceUI)
        ui.uia = Boom()
        self.assertEqual(ui.current_chat(), "")
        self.assertFalse(ui._chat_matches("文件传输助手"))


class FakeRecorder:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.flushed = 0
        self.entered = False

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, *exc):
        return False

    def record(self, numframes):
        import numpy as np

        if self.chunks:
            return self.chunks.pop(0)
        return np.zeros((numframes, 1), dtype=np.float32)

    def flush(self):
        self.flushed += 1


class FakeLoopMic:
    def __init__(self, recorder):
        self._recorder = recorder
        self.kwargs = None

    def recorder(self, **kwargs):
        self.kwargs = kwargs
        return self._recorder


class VoiceCallTests(VoiceTestCase):
    def _make_fake_soundcard(self, recorder):
        loop_mic = FakeLoopMic(recorder)
        mod = types.ModuleType("soundcard")
        mod.default_speaker = lambda: SimpleNamespace(id="SPK-ID", name="扬声器")
        mod.get_microphone = lambda id=None, include_loopback=False: (self.assert_loopback(include_loopback, id) or loop_mic)
        return mod, loop_mic

    def assert_loopback(self, include_loopback, id):
        self.assertTrue(include_loopback)
        self.assertEqual(id, "SPK-ID")
        return None

    def _chunks(self):
        import numpy as np

        rate, block = 16000, 1600
        t = np.arange(block) / rate
        loud = (np.sin(2 * np.pi * 300 * t) * 0.3).astype(np.float32).reshape(-1, 1)
        quiet = np.zeros((block, 1), dtype=np.float32)
        # 7 块静音（未开口）→ 4 块说话(0.4s) → 7 块静音(0.7s) 触发一句话
        return [quiet.copy() for _ in range(3)] + [loud.copy() for _ in range(4)] + [quiet.copy() for _ in range(10)]

    def test_conversation_loop_utterance_to_reply(self) -> None:
        import numpy as np

        recorder = FakeRecorder(self._chunks())
        fake_sc, loop_mic = self._make_fake_soundcard(recorder)
        reply_calls = []
        played = []

        def reply_fn(text, caller):
            reply_calls.append((text, caller))
            return "我在呢，怎么啦"

        svc = voice.VoiceCallService(reply_fn)

        # 第一次检查窗口存活，之后判定窗口关闭 → 退出循环（最多 1 秒）
        checks = []

        def alive(hwnd):
            checks.append(hwnd)
            return len(checks) == 1

        svc._call_window_alive = alive
        settings = dict(voice.VOICE_DEFAULTS, VOICE_CALL_MAX_SECONDS=30)
        cable = {"render_sd_index": 35}

        with mock.patch.dict(sys.modules, {"soundcard": fake_sc}), \
             mock.patch.object(voice, "transcribe_audio", return_value="喂，能听到吗") as asr, \
             mock.patch.object(voice, "synthesize_for_settings", return_value=(np.ones(24000, dtype=np.float32) * 0.1, 24000)) as synth, \
             mock.patch.object(voice, "play_pcm", side_effect=lambda pcm, sr, device_index=None: played.append((len(pcm), sr, device_index))):
            t0 = time.time()
            svc._conversation_loop(12345, "严培珂", settings, cable)
            elapsed = time.time() - t0

        self.assertEqual(reply_calls, [("喂，能听到吗", "严培珂")])
        self.assertEqual(asr.call_count, 1)
        asr_audio, asr_rate = asr.call_args.args
        self.assertEqual(asr_rate, 16000)
        self.assertGreaterEqual(len(asr_audio), int(16000 * 0.4))
        synth.assert_called_once()
        self.assertEqual(synth.call_args.args[0], "我在呢，怎么啦")
        self.assertEqual(played, [(24000, 24000, 35)])
        self.assertGreaterEqual(recorder.flushed, 1)
        self.assertTrue(recorder.entered)
        self.assertEqual(loop_mic.kwargs, {"samplerate": 16000, "channels": 1})
        self.assertEqual(checks[0], 12345)
        self.assertLess(elapsed, 5.0)

    def test_conversation_loop_empty_reply_skips_tts(self) -> None:
        import numpy as np

        recorder = FakeRecorder(self._chunks())
        fake_sc, _ = self._make_fake_soundcard(recorder)
        svc = voice.VoiceCallService(lambda text, caller: "")
        checks = []
        svc._call_window_alive = lambda hwnd: (checks.append(hwnd), len(checks) == 1)[1]
        with mock.patch.dict(sys.modules, {"soundcard": fake_sc}), \
             mock.patch.object(voice, "transcribe_audio", return_value="喂"), \
             mock.patch.object(voice, "synthesize_for_settings") as synth, \
             mock.patch.object(voice, "play_pcm") as play:
            svc._conversation_loop(1, "x", dict(voice.VOICE_DEFAULTS), {"render_sd_index": 1})
        synth.assert_not_called()
        play.assert_not_called()

    def test_conversation_loop_reply_fn_exception_is_swallowed(self) -> None:
        import numpy as np

        recorder = FakeRecorder(self._chunks())
        fake_sc, _ = self._make_fake_soundcard(recorder)
        svc = voice.VoiceCallService(lambda text, caller: (_ for _ in ()).throw(RuntimeError("deepseek down")))
        checks = []
        svc._call_window_alive = lambda hwnd: (checks.append(hwnd), len(checks) == 1)[1]
        with mock.patch.dict(sys.modules, {"soundcard": fake_sc}), \
             mock.patch.object(voice, "transcribe_audio", return_value="喂"), \
             mock.patch.object(voice, "synthesize_for_settings") as synth:
            svc._conversation_loop(1, "x", dict(voice.VOICE_DEFAULTS), {"render_sd_index": 1})
        synth.assert_not_called()

    def test_conversation_loop_max_seconds_hangs_up(self) -> None:
        import numpy as np

        recorder = FakeRecorder([])
        fake_sc, _ = self._make_fake_soundcard(recorder)
        svc = voice.VoiceCallService(lambda text, caller: "x")
        svc._call_window_alive = lambda hwnd: True
        hung = []
        svc._hangup = lambda hwnd: hung.append(hwnd)
        settings = dict(voice.VOICE_DEFAULTS, VOICE_CALL_MAX_SECONDS=30)
        # started = time.time() - 100 通过伪造 time.time 序列实现
        real_time = time.time
        fake_now = [real_time() - 100.0]

        def fake_time():
            fake_now[0] += 0.01
            return fake_now[0]

        with mock.patch.dict(sys.modules, {"soundcard": fake_sc}), \
             mock.patch.object(voice.time, "time", side_effect=fake_time):
            svc._conversation_loop(42, "x", settings, {"render_sd_index": 1})
        self.assertEqual(hung, [42])

    def test_handle_call_accepts_greets_and_cleans_up(self) -> None:
        events = []
        svc = voice.VoiceCallService(lambda t, c: "")
        settings = dict(voice.VOICE_DEFAULTS, VOICE_CALL_GREETING="喂喂")

        @contextlib.contextmanager
        def fake_use_capture(device_id, settle=0.35):
            events.append(("enter_capture", device_id))
            try:
                yield
            finally:
                events.append(("exit_capture", device_id))

        svc._greet = lambda caller, settings, cable: events.append(("greet", caller))
        svc._conversation_loop = lambda hwnd, caller, settings, cable: events.append(("loop", hwnd, caller))
        cable = {"capture_id": "CAB-ID", "render_sd_index": 35}
        with mock.patch.object(voice, "find_cable_devices", return_value=cable), \
             mock.patch.object(voice, "use_default_capture", fake_use_capture), \
             mock.patch.object(voice, "click_call_button", side_effect=lambda hwnd, labels=None: events.append(("click", hwnd, labels)) or True), \
             mock.patch.object(voice, "find_call_window", return_value=888) as fcw, \
             mock.patch.object(voice.time, "sleep", lambda s: None):
            svc._handle_call({"hwnd": 777, "title": "严培珂"}, settings)
        self.assertEqual(events[0], ("enter_capture", "CAB-ID"))
        self.assertEqual(events[1], ("click", 777, voice._ACCEPT_LABELS))
        self.assertEqual(events[2], ("greet", "严培珂"))
        # 接听后托盘窗关闭 → 后续对话/挂断用新弹出的「微信音视频通话」窗口
        self.assertEqual(events[3], ("loop", 888, "严培珂"))
        self.assertEqual(events[4], ("exit_capture", "CAB-ID"))
        fcw.assert_called_once()
        self.assertFalse(svc._in_call)

    def test_handle_call_keeps_tray_hwnd_when_call_window_missing(self) -> None:
        events = []
        svc = voice.VoiceCallService(lambda t, c: "")
        svc._greet = lambda caller, settings, cable: events.append("greet")
        svc._conversation_loop = lambda hwnd, caller, settings, cable: events.append(("loop", hwnd))
        now = [1000.0]

        def fake_time():
            now[0] += 1.0  # 每次调用时间前进 1s → 6s 等待窗口循环最多几次就结束
            return now[0]

        cable = {"capture_id": "CAB-ID", "render_sd_index": 35}

        @contextlib.contextmanager
        def fake_use_capture(device_id, settle=0.35):
            yield

        with mock.patch.object(voice, "find_cable_devices", return_value=cable), \
             mock.patch.object(voice, "use_default_capture", fake_use_capture), \
             mock.patch.object(voice, "click_call_button", return_value=True), \
             mock.patch.object(voice, "find_call_window", return_value=None), \
             mock.patch.object(voice.time, "time", side_effect=fake_time), \
             mock.patch.object(voice.time, "sleep", lambda s: None):
            svc._handle_call({"hwnd": 777, "title": "x"}, dict(voice.VOICE_DEFAULTS))
        self.assertEqual(events, ["greet", ("loop", 777)])

    def test_find_call_window_matches_title_keywords(self) -> None:
        fakes = [(10, "微信", "Qt51514QWindowIcon"), (20, "微信音视频通话 ", "Qt51514QWindowIcon"), (30, "Weixin", "Qt51514QWindowIcon")]
        with mock.patch.object(voice, "_weixin_pids", return_value={1}), \
             mock.patch.object(voice, "find_wechat_main_window", return_value=10), \
             mock.patch.object(voice, "_enum_visible_top_windows", return_value=fakes) as enum:
            self.assertEqual(voice.find_call_window(), 20)
        # 主窗与 exclude 被排除
        self.assertEqual(enum.call_args.args[1], {10})

    def test_find_call_window_none_when_only_other_windows(self) -> None:
        fakes = [(10, "微信", "Qt51514QWindowIcon"), (30, "Weixin", "Qt51514QWindowIcon")]
        with mock.patch.object(voice, "_weixin_pids", return_value={1}), \
             mock.patch.object(voice, "find_wechat_main_window", return_value=10), \
             mock.patch.object(voice, "_enum_visible_top_windows", return_value=fakes):
            self.assertIsNone(voice.find_call_window())
        with mock.patch.object(voice, "_weixin_pids", return_value=set()):
            self.assertIsNone(voice.find_call_window())

    def test_handle_call_no_cable_does_nothing(self) -> None:
        svc = voice.VoiceCallService(lambda t, c: "")
        with mock.patch.object(voice, "find_cable_devices", return_value={"capture_id": None, "render_sd_index": None}), \
             mock.patch.object(voice, "click_call_button") as click:
            svc._handle_call({"hwnd": 1, "title": "x"}, dict(voice.VOICE_DEFAULTS))
        click.assert_not_called()
        self.assertFalse(svc._in_call)

    def test_handle_call_accept_click_failure_skips_greeting(self) -> None:
        svc = voice.VoiceCallService(lambda t, c: "")
        greeted = []
        svc._greet = lambda *a: greeted.append(a)
        cable = {"capture_id": "CAB-ID", "render_sd_index": 35}

        @contextlib.contextmanager
        def fake_use_capture(device_id, settle=0.35):
            yield

        with mock.patch.object(voice, "find_cable_devices", return_value=cable), \
             mock.patch.object(voice, "use_default_capture", fake_use_capture), \
             mock.patch.object(voice, "click_call_button", return_value=False):
            svc._handle_call({"hwnd": 5, "title": "x"}, dict(voice.VOICE_DEFAULTS))
        self.assertEqual(greeted, [])
        self.assertFalse(svc._in_call)

    def test_greet_plays_tts_and_swallows_errors(self) -> None:
        svc = voice.VoiceCallService(lambda t, c: "")
        played = []
        with mock.patch.object(voice, "synthesize_for_settings", return_value=([0.1, 0.2], 24000)), \
             mock.patch.object(voice, "play_pcm", side_effect=lambda pcm, sr, device_index=None: played.append((pcm, sr, device_index))):
            svc._greet("x", dict(voice.VOICE_DEFAULTS, VOICE_CALL_GREETING="喂？知夏在呢"), {"render_sd_index": 9})
        self.assertEqual(played, [([0.1, 0.2], 24000, 9)])
        with mock.patch.object(voice, "synthesize_for_settings", side_effect=voice.VoiceError("tts")):
            svc._greet("x", dict(voice.VOICE_DEFAULTS), {"render_sd_index": 9})  # 不抛异常

    def test_start_call_service_is_idempotent(self) -> None:
        old = voice._call_service
        self.addCleanup(lambda: setattr(voice, "_call_service", old))
        voice._call_service = None
        try:
            first = voice.start_call_service(lambda t, c: "")
            self.assertIsNotNone(first)
            self.assertTrue(first.is_alive())
            second = voice.start_call_service(lambda t, c: "")
            self.assertIs(first, second)
            first.stop()
            first.join(timeout=3)
            self.assertFalse(first.is_alive())
        finally:
            if voice._call_service is not None:
                voice._call_service.stop()


class BotVoiceIntegrationTests(unittest.TestCase):
    """Light checks that bot.py wires the voice commands / reply helper."""

    def test_bot_defines_voice_helpers(self) -> None:
        src = (ROOT / "bot.py").read_text(encoding="utf-8")
        for token in ("_voice_extract_message_pcm", "_voice_call_reply", "/语音回复", "/接听电话", "voice_api.start_call_service", "voice_reply=voice_reply",
                      "split_voice_marker", "decide_voice_reply", "auto_voice_hint"):
            self.assertIn(token, src, token)

    def test_spec_includes_voice_module(self) -> None:
        spec = (ROOT / "WeChatBot.spec").read_text(encoding="utf-8")
        self.assertIn("app.voice", spec)
        self.assertIn("sherpa_onnx", spec)
        self.assertIn("sounddevice", spec)
        req = (ROOT / "requirements-desktop.txt").read_text(encoding="utf-8").lower()
        for pkg in ("sounddevice", "soundcard", "sherpa-onnx", "numpy"):
            self.assertIn(pkg, req, pkg)


class VoiceLibraryTests(VoiceTestCase):
    """Breeze 音色库（自定义音色 / 声音克隆）与 voice_id 合成。"""

    def _make_wav(self, name: str = "ref.wav") -> Path:
        path = self.root / name
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(b"\x00\x01" * 2400)
        return path

    @staticmethod
    def _json_resp(payload, status: int = 200, text: str = ""):
        return SimpleNamespace(status_code=status, json=lambda: payload, text=text, content=b"")

    def test_voice_id_config_defaults_and_sanitize(self) -> None:
        self.assertEqual(voice.VOICE_DEFAULTS["BREEZE_VOICE_ID"], "")
        self.write_config("BREEZE_VOICE_ID = 'zhixia_01'\n")
        self.assertEqual(voice.get_voice_settings()["BREEZE_VOICE_ID"], "zhixia_01")
        self.write_config("BREEZE_VOICE_ID = '中文 音色'\n")
        self.assertEqual(voice.get_voice_settings()["BREEZE_VOICE_ID"], "")
        by_key = {f.key: f for f in config_schema.FIELDS}
        self.assertEqual(by_key["BREEZE_VOICE_ID"].kind, "str")
        self.assertEqual(by_key["BREEZE_VOICE_ID"].default, "")

    def test_synthesize_sends_voice_id_only_when_set(self) -> None:
        resp = _FakeResponse(b"\x00\x00" * 100, headers={"X-Sample-Rate": "24000"})
        with mock.patch.object(voice.BreezeServer, "health", return_value=True), \
             mock.patch("requests.post", return_value=resp) as post:
            voice.synthesize("你好", voice_id="zhixia", instruction="温柔", cfg_scale=2.0)
        self.assertEqual(post.call_args.kwargs["data"].get("voice_id"), "zhixia")
        with mock.patch.object(voice.BreezeServer, "health", return_value=True), \
             mock.patch("requests.post", return_value=resp) as post:
            voice.synthesize("你好")
        self.assertNotIn("voice_id", post.call_args.kwargs["data"])

    def test_synthesize_rejects_invalid_voice_id(self) -> None:
        with mock.patch.object(voice.BreezeServer, "health", return_value=True):
            with self.assertRaises(voice.VoiceError):
                voice.synthesize("你好", voice_id="中文音色")

    def test_synthesize_for_settings_passes_voice_id(self) -> None:
        calls = []

        def fake_synth(text, **kwargs):
            calls.append(kwargs)
            return [0.1] * 2400, 24000

        settings = dict(voice.VOICE_DEFAULTS, BREEZE_VOICE_ID="zhixia")
        with mock.patch.object(voice, "synthesize", side_effect=fake_synth):
            voice.synthesize_for_settings("你好。", settings)
        self.assertEqual(calls[0]["voice_id"], "zhixia")

    def test_list_breeze_voices(self) -> None:
        payload = [
            {"id": "zhixia", "frames": 10, "seconds": 3.2, "saved": True, "description": "温柔女声"},
            {"id": "", "seconds": 1},
            "junk",
        ]
        with mock.patch("requests.get", return_value=self._json_resp(payload)) as get:
            voices = voice.list_breeze_voices("http://127.0.0.1:8797", timeout=2.0)
        self.assertEqual([v["id"] for v in voices], ["zhixia"])
        self.assertTrue(get.call_args.args[0].endswith("/v1/voices"))
        with mock.patch("requests.get", return_value=self._json_resp({}, status=500)):
            self.assertEqual(voice.list_breeze_voices("http://127.0.0.1:8797"), [])
        with mock.patch("requests.get", side_effect=OSError("down")):
            self.assertEqual(voice.list_breeze_voices("http://127.0.0.1:8797"), [])

    def test_save_breeze_voice_validation(self) -> None:
        wav = self._make_wav()
        url = "http://127.0.0.1:8797"
        with self.assertRaises(voice.VoiceError):
            voice.save_breeze_voice("中文名", str(wav), "你好", base_url=url)
        with self.assertRaises(voice.VoiceError):
            voice.save_breeze_voice("zhixia", str(wav), "  ", base_url=url)
        with self.assertRaises(voice.VoiceError):
            voice.save_breeze_voice("zhixia", str(self.root / "missing.wav"), "你好", base_url=url)
        bad = self._make_wav("ref.mp3")
        with self.assertRaises(voice.VoiceError):
            voice.save_breeze_voice("zhixia", str(bad), "你好", base_url=url)

    def test_save_breeze_voice_posts_multipart(self) -> None:
        wav = self._make_wav()
        resp = self._json_resp({"id": "zhixia", "seconds": 3.3, "saved": True})
        with mock.patch.object(voice.BreezeServer, "health", return_value=True), \
             mock.patch("requests.post", return_value=resp) as post:
            out = voice.save_breeze_voice("zhixia", str(wav), "你好呀", " 温柔女声 ", base_url="http://127.0.0.1:8797")
        self.assertEqual(out["id"], "zhixia")
        args, kwargs = post.call_args
        self.assertTrue(args[0].endswith("/v1/voices"))
        self.assertEqual(kwargs["data"]["name"], "zhixia")
        self.assertEqual(kwargs["data"]["ref_text"], "你好呀")
        self.assertEqual(kwargs["data"]["description"], "温柔女声")
        self.assertIn("ref_audio", kwargs["files"])
        self.assertEqual(kwargs["files"]["ref_audio"][0], "ref.wav")

    def test_save_breeze_voice_errors(self) -> None:
        wav = self._make_wav()
        url = "http://127.0.0.1:8797"
        with mock.patch.object(voice.BreezeServer, "health", return_value=True), \
             mock.patch("requests.post", return_value=self._json_resp({"error": "bad"}, status=400, text="bad request")):
            with self.assertRaises(voice.VoiceError) as ctx:
                voice.save_breeze_voice("zhixia", str(wav), "你好呀", base_url=url)
            self.assertIn("400", str(ctx.exception))
        with mock.patch.object(voice.BreezeServer, "health", return_value=False), \
             mock.patch.object(voice.BreezeServer, "ensure_running", return_value=False):
            with self.assertRaises(voice.VoiceError):
                voice.save_breeze_voice("zhixia", str(wav), "你好呀", base_url=url)
        with mock.patch.object(voice.BreezeServer, "health", return_value=True), \
             mock.patch("requests.post", side_effect=OSError("boom")):
            with self.assertRaises(voice.VoiceError):
                voice.save_breeze_voice("zhixia", str(wav), "你好呀", base_url=url)

    def test_remove_breeze_voice_unloads_and_deletes_file(self) -> None:
        os.environ["WECHATBOT_BREEZE_DIR"] = str(self.root / "breeze")
        target = voice.breeze_voices_dir() / "zhixia.breeze"
        target.write_bytes(b"x")
        resp = SimpleNamespace(status_code=200, text="{}")
        with mock.patch("requests.delete", return_value=resp) as delete:
            out = voice.remove_breeze_voice("zhixia", base_url="http://127.0.0.1:8797")
        self.assertTrue(out["removed_from_server"])
        self.assertTrue(out["file_deleted"])
        self.assertFalse(target.exists())
        self.assertTrue(delete.call_args.args[0].endswith("/v1/voices/zhixia"))

    def test_remove_breeze_voice_without_server_still_deletes_file(self) -> None:
        os.environ["WECHATBOT_BREEZE_DIR"] = str(self.root / "breeze")
        target = voice.breeze_voices_dir() / "offline_voice.breeze"
        target.write_bytes(b"x")
        with mock.patch("requests.delete", side_effect=OSError("down")):
            out = voice.remove_breeze_voice("offline_voice", base_url="http://127.0.0.1:8797")
        self.assertFalse(out["removed_from_server"])
        self.assertTrue(out["file_deleted"])
        self.assertFalse(target.exists())
        with self.assertRaises(voice.VoiceError):
            voice.remove_breeze_voice("bad name!")


if __name__ == "__main__":
    unittest.main()