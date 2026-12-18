# -*- coding: utf-8 -*-
"""Cancellation API tests for app.imagegen (no real ComfyUI)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import imagegen


class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


class _FakeSession:
    def __init__(self, pending=None, running=None, history=None):
        self.pending = pending or []
        self.running = running or []
        self.history = history or {}
        self.get_calls = []
        self.posts = []
        self.closed = 0

    def get(self, url, timeout=None, **kwargs):
        self.get_calls.append(url)
        if url.endswith("/queue"):
            return _FakeResponse(200, {"queue_pending": self.pending, "queue_running": self.running})
        if "/history/" in url:
            return _FakeResponse(200, self.history)
        return _FakeResponse(200, {})

    def post(self, url, json=None, timeout=None, **kwargs):
        self.posts.append((url, json))
        return _FakeResponse(200, {})

    def close(self):
        self.closed += 1


class _CountingCancel:
    def __init__(self, true_at):
        self.true_at = true_at
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.calls >= self.true_at


class ImageGenCancelledTests(unittest.TestCase):
    def test_cancelled_is_imagegen_error_and_safe_check(self):
        self.assertTrue(issubclass(imagegen.ImageGenCancelled, imagegen.ImageGenError))
        # A buggy probe must not break generation; None/no callback stays normal.
        imagegen._check_cancel(None)
        imagegen._check_cancel(lambda: False)
        with mock.patch.object(imagegen.logger, "debug"):
            imagegen._check_cancel(lambda: 1 / 0)
        with self.assertRaises(imagegen.ImageGenCancelled):
            imagegen._check_cancel(lambda: True)

    def test_submit_and_wait_checks_before_submit(self):
        cancel = _CountingCancel(1)
        with mock.patch.object(imagegen, "_post_json") as post:
            with mock.patch.object(imagegen, "_http_session") as session:
                with self.assertRaises(imagegen.ImageGenCancelled):
                    imagegen._submit_and_wait("http://comfy", {}, timeout=30, label="测试", cancel_check=cancel)
        post.assert_not_called()
        session.assert_not_called()
        self.assertEqual(cancel.calls, 1)

    def test_cancel_during_poll_raises_fast_and_stops_waiting(self):
        cancel = _CountingCancel(5)
        session = _FakeSession()
        sleeps = []
        with mock.patch.object(imagegen, "_post_json", return_value={"prompt_id": "p1"}) as post:
            with mock.patch.object(imagegen, "_http_session", return_value=session):
                with mock.patch.object(imagegen.time, "sleep", side_effect=lambda seconds: sleeps.append(seconds)):
                    with self.assertRaises(imagegen.ImageGenCancelled) as ctx:
                        imagegen._submit_and_wait(
                            "http://comfy", {"1": {}}, timeout=30, label="测试", cancel_check=cancel
                        )
        post.assert_called_once()
        self.assertIn("已取消", str(ctx.exception))
        self.assertGreaterEqual(cancel.calls, 4)
        self.assertGreaterEqual(len(sleeps), 1)
        self.assertTrue(session.closed >= 1)
        self.assertTrue(any("/history/p1" in url for url in session.get_calls))
        # Pending list is empty in the fake session -> no delete request.
        self.assertEqual(session.posts, [])

    def test_cancel_removes_only_pending_prompt(self):
        cancel = _CountingCancel(3)  # initial + after submit + loop check
        session = _FakeSession(pending=[[1, "p1", {}, {}]], running=[["1", "other"]])
        with mock.patch.object(imagegen, "_post_json", return_value={"prompt_id": "p1"}):
            with mock.patch.object(imagegen, "_http_session", return_value=session):
                with mock.patch.object(imagegen.time, "sleep", return_value=None):
                    with self.assertRaises(imagegen.ImageGenCancelled):
                        imagegen._submit_and_wait(
                            "http://comfy", {}, timeout=30, label="测试", cancel_check=cancel
                        )
        queue_posts = [(url, payload) for url, payload in session.posts if url.endswith("/queue")]
        self.assertEqual(queue_posts, [("http://comfy/queue", {"delete": ["p1"]})])

    def test_cancel_does_not_delete_running_prompt(self):
        cancel = _CountingCancel(3)
        session = _FakeSession(running=[["1", "p1"]], pending=[])
        with mock.patch.object(imagegen, "_post_json", return_value={"prompt_id": "p1"}):
            with mock.patch.object(imagegen, "_http_session", return_value=session):
                with mock.patch.object(imagegen.time, "sleep", return_value=None):
                    with self.assertRaises(imagegen.ImageGenCancelled):
                        imagegen._submit_and_wait(
                            "http://comfy", {}, timeout=30, label="测试", cancel_check=cancel
                        )
        self.assertEqual(session.posts, [], "running prompt must never be deleted")

    def test_generate_image_cancels_before_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(imagegen, "_cfg", return_value={"ENABLE_IMAGE_GENERATION": True}):
                with mock.patch.object(imagegen, "check_comfy") as check:
                    with self.assertRaises(imagegen.ImageGenCancelled):
                        imagegen.generate_image(
                            "一只猫", tmp, enhance=False, cancel_check=lambda: True
                        )
        check.assert_not_called()

    def test_generate_image_cancels_after_preflight_before_submit(self):
        flag = {"cancel": False}

        def preflight(*args, **kwargs):
            flag["cancel"] = True
            return {"ok": True, "error": ""}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(imagegen, "_cfg", return_value={"ENABLE_IMAGE_GENERATION": True}):
                with mock.patch.object(imagegen, "check_comfy", side_effect=preflight):
                    with mock.patch.object(imagegen, "_submit_and_wait") as submit:
                        with mock.patch.object(imagegen, "_images_dir") as images_dir:
                            with self.assertRaises(imagegen.ImageGenCancelled):
                                imagegen.generate_image(
                                    "一只猫", tmp, enhance=False, cancel_check=lambda: flag["cancel"]
                                )
        submit.assert_not_called()
        images_dir.assert_not_called()

    def test_generate_image_cancel_after_stage1_skips_download_and_upscale(self):
        flag = {"cancel": False}

        def submit_side_effect(*args, **kwargs):
            # Mark cancellation as soon as the first ComfyUI stage finishes.
            flag["cancel"] = True
            return {"outputs": {"10": {"images": [{"filename": "x.png"}]}}}

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            images = ws / "images"
            images.mkdir(parents=True)
            with mock.patch.object(
                imagegen, "_cfg",
                return_value={
                    "ENABLE_IMAGE_GENERATION": True,
                    "IMAGE_GEN_MODEL": imagegen.ZIMAGE_CLIP,
                    "IMAGE_GEN_UPSCALE_MODEL": imagegen.SEEDVR2_VAE,
                    "IMAGE_GEN_TIMEOUT": 600,
                },
            ):
                with mock.patch.object(imagegen, "check_comfy", return_value={"ok": True, "error": ""}):
                    with mock.patch.object(imagegen, "_images_dir", return_value=(ws, images)):
                        with mock.patch.object(imagegen, "_submit_and_wait", side_effect=submit_side_effect) as submit:
                            with mock.patch.object(imagegen, "_download_image") as download:
                                with self.assertRaises(imagegen.ImageGenCancelled):
                                    imagegen.generate_image(
                                        "一只猫", ws, enhance=False,
                                        cancel_check=lambda: flag["cancel"],
                                    )
        self.assertEqual(submit.call_count, 1, "must stop before SeedVR2 stage")
        download.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
