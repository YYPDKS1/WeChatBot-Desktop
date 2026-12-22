# -*- coding: utf-8 -*-
"""Unit tests for Moments privacy-layer scrolling/clicking fixes (no real WeChat/UI)."""
from __future__ import annotations

import sys
import types
import unittest
from unittest import mock

import wxbot


class _FakeRect:
    def __init__(self, left, top, right, bottom):
        self.left = left
        self.top = top
        self.right = right
        self.bottom = bottom


class _FakeCtrl:
    def __init__(self, rect):
        self.BoundingRectangle = _FakeRect(*rect)


class _FakeNode:
    """Minimal UIA node for _moment_dfs_find / _moment_find_privacy tests."""

    def __init__(self, control_type, name="", class_name="mmui::XTextView", children=None):
        self.ControlTypeName = control_type
        self.Name = name
        self.ClassName = class_name
        self.AutomationId = ""
        self._children = children or []

    def GetChildren(self):
        return list(self._children)


def _new_wx():
    return wxbot.WeChat.__new__(wxbot.WeChat)


class CenterInViewportTests(unittest.TestCase):
    def test_inside_and_outside(self):
        vp = (228, 267, 588, 701)
        # center (408, 686) inside (bottom margin 6 -> 695)
        self.assertEqual(
            wxbot.WeChat._moment_center_in_viewport(_FakeRect(260, 662, 556, 710), vp),
            (408, 686),
        )
        # center y=746 clipped below viewport (the 118-char / 3-image failure case)
        self.assertIsNone(
            wxbot.WeChat._moment_center_in_viewport(_FakeRect(260, 722, 556, 770), vp)
        )
        # center y=697 is inside viewport but within bottom margin -> treated as not safely clickable
        self.assertIsNone(
            wxbot.WeChat._moment_center_in_viewport(_FakeRect(260, 673, 556, 721), vp)
        )
        # horizontal out of viewport
        self.assertIsNone(
            wxbot.WeChat._moment_center_in_viewport(_FakeRect(600, 400, 700, 448), vp)
        )
        # tuple rect also accepted
        self.assertEqual(
            wxbot.WeChat._moment_center_in_viewport((300, 400, 400, 448), vp),
            (350, 424),
        )


class ScrollIntoViewTests(unittest.TestCase):
    def test_scrolls_down_until_button_center_enters_viewport(self):
        wx = _new_wx()
        vp = (228, 267, 588, 701)
        state = {"y": 722}  # initial rect (260, 722, 556, 770), center 746 (clipped)
        wheel_calls = []

        def fake_control(edh, kind, name=None, timeout=2.5, exists_wait=0.35):
            self.assertEqual(kind, "ButtonControl")
            self.assertEqual(name, "谁可以看")
            return None, _FakeCtrl((260, state["y"], 556, state["y"] + 48))

        def fake_wheel(edh, notches, viewport=None):
            wheel_calls.append(notches)
            state["y"] += 10 * notches  # negative notches move content up
            return True

        wx._moment_control = fake_control
        wx._moment_wheel_editor = fake_wheel
        with mock.patch.object(wxbot.time, "sleep", return_value=None):
            ctrl, center = wx._moment_scroll_into_view(12345, "ButtonControl", "谁可以看", viewport=vp)

        self.assertIsNotNone(ctrl)
        # 746 -> 726 -> 706 -> 686 (inside); three -2 notch scrolls
        self.assertEqual(center, (408, 686))
        self.assertEqual(wheel_calls, [-2, -2, -2])

    def test_already_visible_does_not_scroll(self):
        wx = _new_wx()
        vp = (228, 267, 588, 701)
        wheel_calls = []
        wx._moment_control = lambda *a, **k: (None, _FakeCtrl((260, 480, 556, 528)))
        wx._moment_wheel_editor = lambda *a, **k: wheel_calls.append(a) or True
        ctrl, center = wx._moment_scroll_into_view(12345, "ButtonControl", "谁可以看", viewport=vp)
        self.assertIsNotNone(ctrl)
        self.assertEqual(center, (408, 504))
        self.assertEqual(wheel_calls, [])

    def test_stops_when_control_missing(self):
        wx = _new_wx()
        wx._moment_control = lambda *a, **k: (None, None)
        wx._moment_wheel_editor = lambda *a, **k: self.fail("must not scroll a missing control")
        self.assertEqual(
            wx._moment_scroll_into_view(1, "ButtonControl", "谁可以看", viewport=(0, 0, 100, 100)),
            (None, None),
        )

    def test_unreachable_control_stops_after_two_stagnant_rounds(self):
        wx = _new_wx()
        vp = (228, 267, 588, 701)
        wheel_calls = []
        wx._moment_control = lambda *a, **k: (None, _FakeCtrl((260, 722, 556, 770)))
        wx._moment_wheel_editor = lambda edh, notches, vp=None: wheel_calls.append(notches) or True
        with mock.patch.object(wxbot.time, "sleep", return_value=None):
            self.assertEqual(
                wx._moment_scroll_into_view(1, "ButtonControl", "谁可以看", viewport=vp),
                (None, None),
            )
        self.assertEqual(wheel_calls, [-2, -2])


class SetPrivacyTests(unittest.TestCase):
    def _patch(self, wx, privacy_layer, label="公开"):
        wx._moment_editor_viewport = lambda edh: (228, 267, 588, 701)
        clicks = []
        control_calls = []

        def fake_control(hwnd, kind, name=None, timeout=2.5, exists_wait=0.35):
            control_calls.append((hwnd, kind, name))
            if kind == "RadioButtonControl" and name == "公开":
                return None, _FakeCtrl((259, 372, 555, 432))  # center (407, 402)
            if kind == "ButtonControl" and name == "确定":
                return None, _FakeCtrl((291, 669, 403, 699))  # center (347, 684)
            return None, None

        wx._moment_control = fake_control
        wx._moment_privacy_label = lambda edh: label

        fake_pyautogui = types.SimpleNamespace(click=lambda x, y: clicks.append((x, y)))
        return clicks, control_calls, fake_pyautogui

    def test_clicks_scrolled_visible_center_and_confirms(self):
        wx = _new_wx()
        clicks, control_calls, fake_pyautogui = self._patch(wx, privacy_layer=(555, object()))
        scroll_calls = []

        def fake_scroll_into_view(edh, kind, name, viewport=None, timeout=1.5):
            scroll_calls.append((kind, name))
            return _FakeCtrl((260, 662, 556, 710)), (408, 686)

        wx._moment_scroll_into_view = fake_scroll_into_view
        wx._moment_wait_privacy_layer = lambda timeout=2.5: (555, object())
        wx._moment_click_ocr = lambda *a, **k: self.fail("OCR fallback must not run on happy path")
        wx._moment_click_in_window = lambda *a, **k: self.fail("blind coordinate click must never run")

        with mock.patch("pyautogui.click", side_effect=fake_pyautogui.click), \
                mock.patch("win32gui.IsWindow", return_value=False), \
                mock.patch.object(wxbot.time, "sleep", return_value=None):
            ok, msg = wx._moment_set_privacy(12345, "公开")

        self.assertTrue(ok, msg)
        self.assertEqual(msg, "")
        self.assertEqual(scroll_calls, [("ButtonControl", "谁可以看")])
        # first click is the scrolled, viewport-verified center (not the clipped UIA rect center 408,746)
        self.assertEqual(clicks[0], (408, 686))
        self.assertIn((407, 402), clicks)  # radio 公开
        self.assertIn((347, 684), clicks)  # 确定
        self.assertTrue(any(hwnd == 555 and kind == "RadioButtonControl" for hwnd, kind, _ in control_calls))
        self.assertTrue(any(hwnd == 555 and kind == "ButtonControl" and name == "确定" for hwnd, kind, name in control_calls))

    def test_popup_missing_returns_failure_without_blind_click(self):
        wx = _new_wx()
        clicks, _control_calls, fake_pyautogui = self._patch(wx, privacy_layer=None)
        scroll_calls = []
        wait_calls = []

        def fake_scroll_into_view(edh, kind, name, viewport=None, timeout=1.5):
            scroll_calls.append((kind, name))
            return _FakeCtrl((260, 662, 556, 710)), (408, 686)

        def fake_wait(timeout=2.5):
            wait_calls.append(timeout)
            return None, None

        wx._moment_scroll_into_view = fake_scroll_into_view
        wx._moment_wait_privacy_layer = fake_wait
        wx._moment_click_ocr = lambda *a, **k: False
        wx._moment_click_in_window = lambda *a, **k: self.fail("blind coordinate click must never run")

        with mock.patch("pyautogui.click", side_effect=fake_pyautogui.click), \
                mock.patch.object(wxbot.time, "sleep", return_value=None):
            ok, msg = wx._moment_set_privacy(12345, "公开")

        self.assertFalse(ok)
        self.assertEqual(msg, "没有找到可见范围弹层")
        # retried once at the re-located visible center; every click stays inside the viewport
        self.assertEqual(clicks, [(408, 686), (408, 686)])
        self.assertEqual(len(scroll_calls), 2)
        self.assertEqual(len(wait_calls), 2)
        for x, y in clicks:
            self.assertTrue(228 <= x <= 588 and 267 <= y <= 701, (x, y))

    def test_uia_miss_uses_ocr_click_on_visible_text(self):
        wx = _new_wx()
        clicks, _control_calls, fake_pyautogui = self._patch(wx, privacy_layer=None, label="私密")
        ocr_calls = []
        wx._moment_scroll_into_view = lambda *a, **k: (None, None)

        def fake_click_ocr(hwnd, needles):
            ocr_calls.append((hwnd, tuple(needles)))
            if hwnd == 12345 and "谁可以看" in needles:
                clicks.append((408, 680))
                return True
            return False

        wx._moment_click_ocr = fake_click_ocr
        wx._moment_wait_privacy_layer = lambda timeout=2.5: (555, object())
        # patch radio for 私密
        orig_control = wx._moment_control

        def control(hwnd, kind, name=None, timeout=2.5, exists_wait=0.35):
            if kind == "RadioButtonControl" and name == "私密":
                return None, _FakeCtrl((259, 432, 555, 492))
            return orig_control(hwnd, kind, name, timeout, exists_wait)

        wx._moment_control = control
        with mock.patch("pyautogui.click", side_effect=fake_pyautogui.click), \
                mock.patch("win32gui.IsWindow", return_value=False), \
                mock.patch.object(wxbot.time, "sleep", return_value=None):
            ok, msg = wx._moment_set_privacy(12345, "私密")

        self.assertTrue(ok, msg)
        self.assertEqual(ocr_calls[0], (12345, ("谁可以看",)))
        self.assertEqual(clicks[0], (408, 680))
        self.assertIn((407, 462), clicks)  # 私密 radio center
        self.assertIn((347, 684), clicks)


class FindPrivacyWindowTests(unittest.TestCase):
    def test_accepts_popup_with_radio_when_class_changes(self):
        wx = _new_wx()
        popup = _FakeNode(
            "WindowControl",
            name="Weixin",
            class_name="mmui::XPopupWindow",
            children=[_FakeNode("RadioButtonControl", "私密"), _FakeNode("RadioButtonControl", "公开")],
        )
        other = _FakeNode("WindowControl", name="朋友圈", class_name="mmui::SnsPublishPanel")
        wx._moment_windows = lambda: [111, 222]
        with mock.patch("uiautomation.ControlFromHandle", side_effect=lambda h: other if h == 111 else popup):
            hwnd, root = wx._moment_find_privacy()
        self.assertEqual(hwnd, 222)
        self.assertIs(root, popup)

    def test_ignores_windows_without_privacy_radios(self):
        wx = _new_wx()
        other = _FakeNode("WindowControl", name="朋友圈", class_name="mmui::SnsPublishPanel")
        wx._moment_windows = lambda: [111]
        with mock.patch("uiautomation.ControlFromHandle", return_value=other):
            self.assertEqual(wx._moment_find_privacy(), (None, None))

    def test_prefers_known_layer_window_class(self):
        wx = _new_wx()
        unknown = _FakeNode(
            "WindowControl", name="Weixin", class_name="mmui::XOther",
            children=[_FakeNode("RadioButtonControl", "私密")],
        )
        layer = _FakeNode(
            "WindowControl", name="Weixin", class_name="mmui::XLayerWindow",
            children=[_FakeNode("RadioButtonControl", "私密")],
        )
        wx._moment_windows = lambda: [10, 20]
        with mock.patch("uiautomation.ControlFromHandle", side_effect=lambda h: unknown if h == 10 else layer):
            hwnd, root = wx._moment_find_privacy()
        self.assertEqual(hwnd, 20)
        self.assertIs(root, layer)


class AddImageButtonTests(unittest.TestCase):
    def test_add_image_fails_cleanly_when_button_not_visible(self):
        wx = _new_wx()
        wx._moment_scroll_into_view = lambda *a, **k: (None, None)
        with mock.patch("pyautogui.click") as click:
            ok = wx._moment_add_image_in_editor(12345, "C:\\a.png", 3)
        self.assertFalse(ok)
        click.assert_not_called()

    def test_add_image_clicks_scrolled_visible_center(self):
        wx = _new_wx()
        wx._moment_scroll_into_view = lambda *a, **k: (_FakeCtrl((260, 500, 356, 596)), (308, 548))
        wx._moment_find_file_dialog = lambda: None  # no file dialog appears
        clicks = []
        fake_pyautogui = types.SimpleNamespace(click=lambda x, y: clicks.append((x, y)))
        with mock.patch.dict(sys.modules, {"pyautogui": fake_pyautogui}), \
                mock.patch.object(wxbot.time, "sleep", return_value=None):
            ok = wx._moment_add_image_in_editor(12345, "C:\\a.png", 3)
        self.assertFalse(ok)  # no file dialog -> warn, but the click coordinates matter
        self.assertEqual(clicks, [(308, 548)])


if __name__ == "__main__":
    unittest.main(verbosity=2)