# -*- coding: utf-8 -*-
"""Unit tests for multi-image PublishMoment (fake wx/UIA, no real WeChat)."""
from __future__ import annotations

import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import wxbot


class _FakeWeChat(wxbot.WeChat):
    """Minimal fake for PublishMoment dry-run flow; never touches WeChat/UI."""

    def __init__(self, select_ok=True, select_returns_all=True):
        self.select_ok = select_ok
        self.select_calls = []
        self.open_editor_calls = 0
        self.discard_calls = 0
        self.control_calls = []
        self.select_called = False
        self.release_calls = 0
        self.front_calls = 0
        self.sequence_calls = []
        self.privacy_calls = []
        self.privacy_set_before_sequence = None

    def _moment_find_editor(self):
        if self.select_called:
            return 12345, object()
        return None, None

    def _moment_find_file_dialog(self):
        return None

    def _moment_bring_front(self):
        self.front_calls += 1

    def _moment_release_foreground(self):
        self.release_calls += 1

    def SwitchToMoments(self):
        return True

    def _moment_select_images(self, image_paths):
        self.select_called = True
        self.select_calls.append(list(image_paths))
        if not self.select_ok:
            return None, None, 0
        return 12345, object(), len(image_paths)

    def _moment_open_text_editor(self):
        self.open_editor_calls += 1
        self.select_called = True
        return 12345, object()

    def _moment_cleanup_file_dialog(self):
        return True

    def _moment_discard_editor(self, edh):
        self.discard_calls += 1
        return True

    def _moment_paste_text(self, edh, text):
        return True, ""

    def _moment_set_privacy(self, edh, ui_label):
        self.privacy_calls.append(ui_label)
        return True, ""

    def _moment_add_images_sequence(self, edh, image_paths, start_count):
        self.sequence_calls.append({"paths": list(image_paths), "start_count": start_count})
        self.privacy_set_before_sequence = bool(self.privacy_calls)
        return len(image_paths)

    def _moment_control(self, hwnd, kind, name=None, timeout=2.5, exists_wait=0.35):
        self.control_calls.append((hwnd, kind, name))
        return None, None

    def _moment_read_value(self, ctrl):
        return None

    def _moment_click_main_publish(self, long_press=False):
        raise AssertionError("multi-path paste mock should not be used in these tests")


class MultiImageNormalizeTests(unittest.TestCase):
    def test_merge_dedupe_filter_and_truncate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []
            for index in range(12):
                path = root / f"img_{index:02d}.png"
                path.write_bytes(b"x")
                files.append(str(path))
            missing = str(root / "missing.png")
            merged = wxbot.WeChat._moment_normalize_images(
                files[0],
                [files[0], files[1], missing, files[2], *files[3:11]],
            )
            self.assertEqual(len(merged), 9)
            self.assertEqual(merged[0], os.path.abspath(files[0]))
            self.assertEqual(merged[1], os.path.abspath(files[1]))
            self.assertEqual(merged[2], os.path.abspath(files[2]))
            # backward-compatible single image_path
            self.assertEqual(
                wxbot.WeChat._moment_normalize_images(files[3], None),
                [os.path.abspath(files[3])],
            )
            # string image_paths treated as one path
            self.assertEqual(
                wxbot.WeChat._moment_normalize_images(None, files[4]),
                [os.path.abspath(files[4])],
            )
            # duplicates only -> one image
            self.assertEqual(
                wxbot.WeChat._moment_normalize_images(files[5], [files[5]]),
                [os.path.abspath(files[5])],
            )
            # all invalid -> pure text
            self.assertEqual(
                wxbot.WeChat._moment_normalize_images(missing, [missing, root / "nope.png"]),
                [],
            )

    def test_dialog_paths_are_quoted_and_space_separated(self):
        paths = ["C:\\a b\\一张.png", "C:\\c\\两张.png"]
        quoted = wxbot.WeChat._moment_format_dialog_paths(paths)
        self.assertEqual(quoted, '"C:\\a b\\一张.png" "C:\\c\\两张.png"')

    def test_dry_run_multi_images_result_and_no_publish_click(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []
            for name in ("a.png", "b.png", "c.png"):
                path = root / name
                path.write_bytes(b"png")
                files.append(str(path))
            fake = _FakeWeChat()
            with mock.patch.object(wxbot.LockManager, "acquire", return_value=contextlib.nullcontext()):
                with mock.patch.object(wxbot.time, "sleep", return_value=None):
                    resp = wxbot.WeChat.PublishMoment(
                        fake, "九宫格测试", image_paths=files, privacy="仅自己可见", dry_run=True
                    )
            self.assertTrue(bool(resp), resp)
            data = resp["data"]
            self.assertEqual(data["images"], [os.path.abspath(p) for p in files])
            self.assertEqual(data["image_count"], 3)
            self.assertEqual(data["images_used"], 3)
            self.assertIs(data["image_used"], True)
            self.assertEqual(data["image_path"], os.path.abspath(files[0]))
            self.assertIs(data["retryable"], True)
            self.assertIs(data["dry_run"], True)
            self.assertIs(data["discarded"], True)
            self.assertEqual(data["privacy"], "仅自己可见")
            self.assertEqual(len(fake.select_calls), 1)
            self.assertEqual(fake.select_calls[0], [os.path.abspath(p) for p in files])
            self.assertEqual(fake.open_editor_calls, 0)
            self.assertGreaterEqual(fake.discard_calls, 1)
            # No click call for the publish button in dry-run.
            self.assertFalse(any(kind == "ButtonControl" and name == "发表" for _h, kind, name in fake.control_calls))

    def test_all_invalid_images_falls_back_to_text_without_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing.png")
            fake = _FakeWeChat()
            with mock.patch.object(wxbot.LockManager, "acquire", return_value=contextlib.nullcontext()):
                with mock.patch.object(wxbot.time, "sleep", return_value=None):
                    resp = wxbot.WeChat.PublishMoment(
                        fake, "纯文字", image_path=missing, dry_run=True
                    )
            self.assertTrue(bool(resp), resp)
            data = resp["data"]
            self.assertEqual(data["images"], [])
            self.assertEqual(data["image_count"], 0)
            self.assertEqual(data["images_used"], 0)
            self.assertIs(data["image_used"], False)
            self.assertEqual(data["image_path"], "")
            self.assertEqual(fake.select_calls, [])
            self.assertEqual(fake.open_editor_calls, 1)

    def test_multi_selection_failure_falls_back_to_text_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []
            for name in ("a.png", "b.png"):
                path = root / name
                path.write_bytes(b"png")
                files.append(str(path))
            fake = _FakeWeChat(select_ok=False)
            with mock.patch.object(wxbot.LockManager, "acquire", return_value=contextlib.nullcontext()):
                with mock.patch.object(wxbot.time, "sleep", return_value=None):
                    resp = wxbot.WeChat.PublishMoment(
                        fake, "配图失败", image_paths=files, dry_run=True
                    )
            self.assertTrue(bool(resp), resp)
            data = resp["data"]
            self.assertEqual(data["image_count"], 2)
            self.assertEqual(data["images_used"], 0)
            self.assertIs(data["image_used"], False)
            self.assertEqual(fake.open_editor_calls, 1)
            self.assertEqual(fake.select_calls[0], [os.path.abspath(p) for p in files])

    def test_more_than_three_images_sets_privacy_before_appending_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []
            for index in range(9):
                path = root / f"nine_{index}.png"
                path.write_bytes(b"png")
                files.append(str(path))
            fake = _FakeWeChat()
            with mock.patch.object(wxbot.LockManager, "acquire", return_value=contextlib.nullcontext()):
                with mock.patch.object(wxbot.time, "sleep", return_value=None):
                    resp = wxbot.WeChat.PublishMoment(
                        fake, "九图", image_paths=files, privacy="公开", dry_run=True
                    )
            self.assertTrue(bool(resp), resp)
            data = resp["data"]
            self.assertEqual(data["image_count"], 9)
            self.assertEqual(data["images_used"], 9)
            self.assertIs(data["image_used"], True)
            # Initial selector only sees the first 3; rest are appended after privacy.
            self.assertEqual(fake.select_calls[0], [os.path.abspath(p) for p in files[:3]])
            self.assertEqual(len(fake.sequence_calls), 1)
            self.assertEqual(fake.sequence_calls[0]["start_count"], 3)
            self.assertTrue(fake.privacy_set_before_sequence, "privacy must be set before appending images 4..9")
            self.assertEqual(fake.privacy_calls, ["公开"])

    def test_single_image_legacy_path_uses_single_selector(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "one.png"
            path.write_bytes(b"png")
            fake = _FakeWeChat()
            with mock.patch.object(wxbot.LockManager, "acquire", return_value=contextlib.nullcontext()):
                with mock.patch.object(wxbot.time, "sleep", return_value=None):
                    resp = wxbot.WeChat.PublishMoment(
                        fake, "旧单图调用", image_path=str(path), dry_run=True
                    )
            self.assertTrue(bool(resp), resp)
            data = resp["data"]
            self.assertEqual(data["image_count"], 1)
            self.assertEqual(data["images_used"], 1)
            self.assertIs(data["image_used"], True)
            self.assertEqual(data["images"], [os.path.abspath(str(path))])


if __name__ == "__main__":
    unittest.main(verbosity=2)
