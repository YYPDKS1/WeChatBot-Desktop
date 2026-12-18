# -*- coding: utf-8 -*-
"""4.7.0 auto-update detection tests (no real network calls)."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app import paths, updater


class _Resp:
    def __init__(self, status_code=200, payload=None, text="", url=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or ""
        self.url = url or ""

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _release(tag="v9.9.0", assets=None):
    return {
        "tag_name": tag,
        "name": f"WeChatBot Desktop {tag}",
        "html_url": f"https://github.com/YYPDKS1/WeChatBot-Desktop/releases/tag/{tag}",
        "body": "## 更新\n- 新功能\n- 修复",
        "published_at": "2026-12-18T12:00:00Z",
        "assets": assets if assets is not None else [
            {"name": "WeChatBot_Setup_9.9.0.exe", "browser_download_url": "https://example.invalid/setup.exe",
             "size": 12345678},
            {"name": "checksums.txt", "browser_download_url": "https://example.invalid/checksums.txt", "size": 10},
        ],
    }


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="wx_update_test_")
        self.state_path = Path(self._tmp.name) / "update_state.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_version_normalize_and_compare(self):
        self.assertEqual(updater.normalize_version("v4.7.0"), "4.7.0")
        self.assertEqual(updater.normalize_version("4.7"), "4.7")
        self.assertEqual(updater.normalize_version("WeChatBot v4.7.0-beta"), "4.7.0")
        self.assertEqual(updater.normalize_version(""), "")
        self.assertTrue(updater.is_newer("4.7.0", "4.6.2"))
        self.assertTrue(updater.is_newer("v4.10.0", "4.9.9"))
        self.assertTrue(updater.is_newer("4.7.0.1", "4.7.0"))
        self.assertFalse(updater.is_newer("4.6.2", "4.6.2"))
        self.assertFalse(updater.is_newer("4.6.1", "4.6.2"))
        self.assertFalse(updater.is_newer("not-a-version", "4.6.2"))
        self.assertFalse(updater.is_newer("4.7.0", ""))

    def test_pick_asset_prefers_setup_exe(self):
        rel = _release(assets=[
            {"name": "checksums.sha256", "browser_download_url": "u1", "size": 1},
            {"name": "WeChatBot_Setup_9.9.0.exe", "browser_download_url": "u2", "size": 22},
            {"name": "portable.exe", "browser_download_url": "u3", "size": 33},
        ])
        asset = updater.pick_asset(rel)
        self.assertEqual(asset, {"name": "WeChatBot_Setup_9.9.0.exe", "url": "u2", "size": 22})
        self.assertEqual(updater.pick_asset({"assets": []}), None)
        self.assertEqual(updater.pick_asset({"assets": [{"name": "a.zip", "browser_download_url": "u"}]}), None)
        self.assertEqual(updater.pick_asset({"assets": [{"name": "x.exe", "browser_download_url": "u4", "size": 4}]})["url"], "u4")

    def test_update_available_recorded(self):
        with mock.patch.object(updater.requests, "get", return_value=_Resp(200, _release())) as get:
            result = updater.check_for_update("4.7.0", path=self.state_path, record=True)
        self.assertEqual(result["status"], "update_available")
        self.assertEqual(result["latest_version"], "9.9.0")
        self.assertEqual(result["asset_name"], "WeChatBot_Setup_9.9.0.exe")
        self.assertEqual(result["asset_url"], "https://example.invalid/setup.exe")
        self.assertIn("新功能", result["notes"])
        state = updater.load_update_state(self.state_path)
        self.assertEqual(state["last_status"], "update_available")
        self.assertEqual(state["latest_version"], "9.9.0")
        self.assertEqual(state["current_version"], "4.7.0")
        self.assertGreater(state["last_check_at"], 0)
        self.assertTrue(updater.has_update(state))
        get.assert_called_once()
        headers = get.call_args.kwargs.get("headers") or {}
        self.assertIn("User-Agent", headers)

    def test_up_to_date_and_ignored_preserved(self):
        updater.set_ignored_version("9.9.0", self.state_path)
        with mock.patch.object(updater.requests, "get", return_value=_Resp(200, _release(assets=[]))):
            result = updater.check_for_update("9.9.0", path=self.state_path, record=True)
        self.assertEqual(result["status"], "up_to_date")
        self.assertEqual(result["asset_url"], "")
        state = updater.load_update_state(self.state_path)
        self.assertEqual(state["last_status"], "up_to_date")
        self.assertEqual(state["ignored_version"], "9.9.0")
        self.assertFalse(updater.has_update(state, current_version="9.9.0"))
        # A stale state from an older app must not count as an update for the
        # current installed version once latest <= installed.
        self.assertTrue(updater.has_update(state))

    def test_web_fallback_when_api_rate_limited(self):
        api_resp = _Resp(403, text="API rate limit exceeded")
        latest_url = "https://github.com/YYPDKS1/WeChatBot-Desktop/releases/tag/v9.9.0"
        web_resp = _Resp(200, text='<relative-time datetime="2026-12-18T12:00:00Z">', url=latest_url)
        assets_resp = _Resp(200, text='<a href="/YYPDKS1/WeChatBot-Desktop/releases/download/v9.9.0/WeChatBot_Setup_9.9.0.exe">x</a>')
        with mock.patch.object(updater.requests, "get", side_effect=[api_resp, web_resp, assets_resp]) as get:
            result = updater.check_for_update("4.7.0", path=self.state_path, record=True)
        self.assertEqual(result["status"], "update_available")
        self.assertEqual(result["latest_version"], "9.9.0")
        self.assertEqual(result["source"], "github-web-fallback")
        self.assertEqual(result["release_url"], latest_url)
        self.assertEqual(result["asset_name"], "WeChatBot_Setup_9.9.0.exe")
        self.assertEqual(result["asset_url"], "https://github.com/YYPDKS1/WeChatBot-Desktop/releases/download/v9.9.0/WeChatBot_Setup_9.9.0.exe")
        self.assertEqual(get.call_count, 3)
        self.assertEqual(updater.load_update_state(self.state_path)["last_source"], "github-web-fallback")

    def test_web_fallback_constructs_asset_without_expanded_fragment(self):
        api_resp = _Resp(403, text="API rate limit exceeded")
        latest_url = "https://github.com/YYPDKS1/WeChatBot-Desktop/releases/tag/v9.9.0"
        web_resp = _Resp(200, text='<relative-time datetime="2026-12-18T12:00:00Z">', url=latest_url)
        bad_assets = _Resp(404, text="")
        with mock.patch.object(updater.requests, "get", side_effect=[api_resp, web_resp, bad_assets]):
            result = updater.check_for_update("4.7.0", path=self.state_path, record=True)
        self.assertEqual(result["status"], "update_available")
        self.assertEqual(result["asset_url"], "https://github.com/YYPDKS1/WeChatBot-Desktop/releases/download/v9.9.0/WeChatBot_Setup_9.9.0.exe")

    def test_custom_api_does_not_fall_back_to_web(self):
        with mock.patch.object(updater.requests, "get", return_value=_Resp(403, text="rate limit")) as get:
            result = updater.check_for_update("4.7.0", api_url="http://127.0.0.1:9/custom", path=self.state_path)
        self.assertEqual(result["status"], "error")
        self.assertEqual(get.call_count, 1)

    def test_error_statuses_and_record(self):
        cases = [
            (mock.Mock(side_effect=updater.requests.Timeout()), "超时"),
            (mock.Mock(return_value=_Resp(403, text="rate limit exceeded")), "频率限制"),
            (mock.Mock(return_value=_Resp(404)), "尚未发布"),
            (mock.Mock(return_value=_Resp(500)), "HTTP 500"),
            (mock.Mock(return_value=_Resp(200, {"tag_name": "", "assets": []})), "版本号"),
        ]
        for patched, needle in cases:
            with self.subTest(needle=needle):
                if isinstance(patched, mock.Mock) and patched.side_effect is not None:
                    cm = mock.patch.object(updater.requests, "get", patched)
                else:
                    cm = mock.patch.object(updater.requests, "get", return_value=patched.return_value)
                with cm:
                    result = updater.check_for_update("4.7.0", path=self.state_path, record=True)
                self.assertEqual(result["status"], "error")
                self.assertIn(needle, result["error"])
                state = updater.load_update_state(self.state_path)
                self.assertEqual(state["last_status"], "error")
                self.assertFalse(updater.has_update(state))

    def test_malformed_json_is_error(self):
        with mock.patch.object(updater.requests, "get", return_value=_Resp(200, None)):
            result = updater.check_for_update("4.7.0", path=self.state_path)
        self.assertEqual(result["status"], "error")

    def test_custom_api_url_and_env_override(self):
        seen = {}

        def fake_get(url, **kwargs):
            seen["url"] = url
            return _Resp(200, _release())

        with mock.patch.object(updater.requests, "get", side_effect=fake_get):
            updater.check_for_update("4.7.0", api_url="http://127.0.0.1:9/mock/release", path=self.state_path)
        self.assertEqual(seen["url"], "http://127.0.0.1:9/mock/release")
        with mock.patch.dict("os.environ", {"WECHATBOT_UPDATE_API": "http://127.0.0.1:9/env/release"}):
            with mock.patch.object(updater.requests, "get", side_effect=fake_get):
                updater.check_for_update("4.7.0", path=self.state_path)
        self.assertEqual(seen["url"], "http://127.0.0.1:9/env/release")
        with self.assertRaises(updater.UpdateError):
            updater.fetch_latest_release("file:///etc/passwd")

    def test_should_auto_check_interval_and_upgrade(self):
        now = 1_800_000_000.0
        state = {"last_check_at": int(now - 3600), "current_version": "4.7.0"}
        self.assertFalse(updater.should_auto_check(24, now=now, state=state, current_version="4.7.0"))
        self.assertTrue(updater.should_auto_check(1, now=now + 30, state=state, current_version="4.7.0"))
        self.assertTrue(updater.should_auto_check(24, now=now, state=state, current_version="4.8.0"))
        self.assertTrue(updater.should_auto_check(24, now=now, state={}, current_version="4.7.0"))
        self.assertEqual(updater.should_auto_check("bad", now=now, state={}, current_version="4.7.0"), True)
        self.assertTrue(updater.should_auto_check(0, now=now, state={}, current_version="4.7.0"))

    def test_auto_update_settings_defaults_and_clamp(self):
        with mock.patch.object(updater, "load_config", return_value={}):
            cfg = updater.auto_update_settings()
        self.assertEqual(cfg, {"enabled": True, "on_startup": True, "interval_hours": 24})
        with mock.patch.object(updater, "load_config", return_value={
            "ENABLE_AUTO_UPDATE": False, "UPDATE_CHECK_ON_STARTUP": "false",
            "UPDATE_CHECK_INTERVAL_HOURS": 9999,
        }):
            cfg = updater.auto_update_settings()
        self.assertEqual(cfg, {"enabled": False, "on_startup": False, "interval_hours": 168})
        with mock.patch.object(updater, "load_config", return_value={"UPDATE_CHECK_INTERVAL_HOURS": 0}):
            cfg = updater.auto_update_settings()
        self.assertEqual(cfg["interval_hours"], 1)
        with mock.patch.object(updater, "load_config", side_effect=RuntimeError("boom")):
            cfg = updater.auto_update_settings()
        self.assertEqual(cfg["enabled"], True)

    def test_ignore_and_clear_ignore(self):
        updater.set_ignored_version("v9.9.0", self.state_path)
        self.assertEqual(updater.load_update_state(self.state_path)["ignored_version"], "9.9.0")
        updater.set_ignored_version("", self.state_path)
        self.assertEqual(updater.load_update_state(self.state_path)["ignored_version"], "")

    def test_corrupt_state_falls_back(self):
        self.state_path.write_text("{bad json", encoding="utf-8")
        state = updater.load_update_state(self.state_path)
        self.assertEqual(state["last_status"], "")
        self.assertEqual(state["ignored_version"], "")
        self.assertFalse(updater.has_update(state))

    def test_format_last_check(self):
        self.assertEqual(updater.format_last_check(0), "尚未检查")
        self.assertRegex(updater.format_last_check(1_800_000_000), r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")

    def test_defaults_reference_current_version(self):
        self.assertTrue(updater.UPDATE_API_URL.startswith("https://api.github.com/repos/YYPDKS1/WeChatBot-Desktop/"))
        self.assertTrue(isinstance(paths.APP_VERSION, str) and paths.APP_VERSION)


if __name__ == "__main__":
    unittest.main()
