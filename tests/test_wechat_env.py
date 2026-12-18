# -*- coding: utf-8 -*-
"""Tests for WeChat environment detection and latest-WeChat compatibility layer."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import wechat_env


class WechatEnvTests(unittest.TestCase):
    def _detect(self, version: str, running: bool = True, backends: dict | None = None):
        backends = backends if backends is not None else {
            "wxautox4_wechatbot": True,
            "wxbot": True,
            "wxauto4": True,
        }
        with mock.patch.object(wechat_env, "_registry_version", return_value=version), \
             mock.patch.object(wechat_env, "_wechat_processes", return_value=[{"pid": 1}] if running else []), \
             mock.patch.object(wechat_env, "available_backends", return_value=backends):
            return wechat_env.detect_wechat()

    def test_latest_wechat_4_2_is_ready_with_wechatauto(self) -> None:
        info = self._detect("4.2.1.53")
        self.assertEqual(info["level"], "ok")
        self.assertIn("4.2.1.53", info["message"])
        self.assertIn("wechatauto", info["message"])
        self.assertEqual(info["component"], "wechatauto（最新版）")
        self.assertEqual(info["backends"]["wxbot"], True)

    def test_latest_wechat_without_wechatauto_is_error(self) -> None:
        info = self._detect("4.2.1.53", backends={"wxautox4_wechatbot": True, "wxbot": False, "wxauto4": True})
        self.assertEqual(info["level"], "error")
        self.assertIn("wechatauto", info["message"])

    def test_legacy_4_1_2_uses_wxautox4(self) -> None:
        info = self._detect("4.1.2.18")
        self.assertEqual(info["level"], "ok")
        self.assertIn("wxautox4", info["message"])
        self.assertIn("wxautox4", info["component"])

    def test_4_1_12_plus_auto(self) -> None:
        info = self._detect("4.1.15.53")
        self.assertEqual(info["level"], "ok")
        self.assertIn("自动选择", info["message"])
        self.assertIn("wechatauto", info["component"])

    def test_old_or_unsupported_versions_warn(self) -> None:
        self.assertEqual(self._detect("4.0.6.0")["level"], "warning")
        self.assertEqual(self._detect("3.9.12.54")["level"], "warning")
        self.assertEqual(self._detect("4.2.1.53", running=False)["level"], "warning")
        self.assertEqual(self._detect("", running=False)["level"], "error")

    def test_available_backends_reports_wxbot(self) -> None:
        backends = wechat_env.available_backends()
        self.assertIn("wxbot", backends)
        self.assertIn("wxautox4_wechatbot", backends)
        self.assertIn("wxauto4", backends)


class WxbotAdapterTests(unittest.TestCase):
    def test_sender_info_group_and_private(self) -> None:
        from wxbot import WxMessage, WxParam  # noqa: F401

        group = object.__new__(WxMessage)
        group._is_group = True
        group.sender = "群成员甲"
        group.sender_wxid = "wxid_abc"
        info = group.sender_info()
        self.assertEqual(info["group_nickname"], "群成员甲")
        self.assertEqual(info["display_name"], "群成员甲")
        self.assertEqual(info["id"], "wxid_abc")

        private = object.__new__(WxMessage)
        private._is_group = False
        private.sender = "好友乙"
        private.sender_wxid = "wxid_xyz"
        info2 = private.sender_info()
        self.assertNotIn("group_nickname", info2)
        self.assertEqual(info2["display_name"], "好友乙")

    def test_adapter_exposes_required_methods_and_param(self) -> None:
        from wxbot import WeChat, WxParam

        for name in (
            "AddListenChat",
            "RemoveListenChat",
            "StartListening",
            "StopListening",
            "KeepRunning",
            "SendMsg",
            "SendFiles",
            "IsOnline",
            "GetMyInfo",
            "GetSession",
            "ChatWith",
        ):
            self.assertTrue(hasattr(WeChat, name), name)
        self.assertTrue(hasattr(WxParam, "DEFAULT_SAVE_PATH"))


class WxbotLoggingTests(unittest.TestCase):
    def test_import_preserves_bot_root_logging_handlers(self) -> None:
        """wechatauto clears root handlers at import; wxbot must restore bot's."""
        import subprocess
        import sys

        repo = Path(__file__).resolve().parent.parent
        code = (
            "import io, logging, sys\n"
            f"sys.path.insert(0, {str(repo)!r})\n"
            "h = logging.StreamHandler(io.StringIO())\n"
            "r = logging.getLogger(); r.handlers = [h]; r.setLevel(logging.INFO)\n"
            "import wxbot\n"
            "print(len(r.handlers), r.level, r.handlers == [h])\n"
        )
        out = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(out.returncode, 0, out.stderr[-500:])
        self.assertIn("1 20 True", out.stdout, out.stdout)


class BotRunnerPreflightTests(unittest.TestCase):
    def test_preflight_accepts_wxbot_backend(self) -> None:
        from app import bot_runner, config_store
        from tests.mock_deepseek import build_temp_data_dir

        tmp = tempfile.TemporaryDirectory(prefix="wb_preflight_")
        self.addCleanup(tmp.cleanup)
        old_env = {k: os.environ.get(k) for k in ("WECHATBOT_DATA_DIR", "WECHATBOT_WORKSPACE_ROOT")}
        try:
            data = build_temp_data_dir(
                "http://127.0.0.1:9",
                api_key="sk-test",
                overrides={"LISTEN_LIST": [["文件传输助手", "角色1"]], "CHAT_TYPE_OVERRIDES": {}},
            )
            os.environ["WECHATBOT_DATA_DIR"] = str(data)
            os.environ["WECHATBOT_WORKSPACE_ROOT"] = str(Path(tmp.name) / "Workspaces")
            runner = bot_runner.BotRunner()
            with mock.patch.object(
                bot_runner,
                "available_backends",
                return_value={"wxautox4_wechatbot": False, "wxbot": True, "wxauto4": False},
            ), mock.patch.object(
                bot_runner,
                "detect_wechat",
                return_value={"level": "ok", "message": "", "version": "4.2.1.53"},
            ):
                issues = runner.preflight()
            self.assertFalse(any(i.get("code") == "wx_library" for i in issues), issues)
        finally:
            for key, value in old_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
