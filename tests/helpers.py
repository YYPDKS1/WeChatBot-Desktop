# -*- coding: utf-8 -*-
"""Shared helpers for forum / NPC tests.

Every test gets its own temporary ``WECHATBOT_DATA_DIR`` so the real project
data (config.py, prompts/, forum_data/) is never read or modified.  No test
performs a real network call: AI paths either monkeypatch
``app.forum._chat_completion`` or patch ``openai.OpenAI``.
"""
from __future__ import annotations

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

from app import forum, npc, paths  # noqa: E402

# Minimal payloads that satisfy the backend's magic-byte detection.
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 48
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 48
GIF_BYTES = b"GIF89a" + b"\x00" * 48
WEBP_BYTES = b"RIFF" + (36).to_bytes(4, "little") + b"WEBP" + b"\x00" * 48

CHARACTER_PROMPT = "# 角色1\n你是角色1，一个爱看海的女孩，说话直接，喜欢分享日常。"
GROUP_PROMPT = "# 群聊\n群聊角色设定。"
ALICE_PROMPT = "# Alice\nA curious character who loves books."


class ForumTestCase(unittest.TestCase):
    """Base test case with an isolated temp data dir and prompt fixtures."""

    def setUp(self) -> None:
        self._old_env = os.environ.get("WECHATBOT_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_forum_test_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.data_dir = self.root / "data"
        (self.data_dir / "prompts").mkdir(parents=True)
        self.write_prompt("角色1", CHARACTER_PROMPT)
        self.write_prompt("群", GROUP_PROMPT)
        self.write_prompt("Alice", ALICE_PROMPT)
        os.environ["WECHATBOT_DATA_DIR"] = str(self.data_dir)
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        if self._old_env is None:
            os.environ.pop("WECHATBOT_DATA_DIR", None)
        else:
            os.environ["WECHATBOT_DATA_DIR"] = self._old_env

    # -- fixture helpers ---------------------------------------------------
    def write_prompt(self, name: str, text: str) -> Path:
        path = self.data_dir / "prompts" / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_config(self, **values) -> Path:
        lines = [f"{key} = {value!r}" for key, value in values.items()]
        path = self.data_dir / "config.py"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def write_forum_data(self, character: str, data: dict) -> Path:
        target = self.data_dir / "forum_data" / f"forum_data_{character}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    def read_forum_data(self, character: str) -> dict:
        target = self.data_dir / "forum_data" / f"forum_data_{character}.json"
        return json.loads(target.read_text(encoding="utf-8"))

    def seed_post(self, character: str = "角色1", **overrides) -> dict:
        """直接写入一条帖子并返回它（不触发 AI / 随机 ID）。"""
        post = {
            "id": "post_seed_1",
            "content": "种子帖子",
            "timestamp": "2025-01-01 08:00:00",
            "likes": 10,
            "liked_by_me": False,
            "comments": [],
        }
        post.update(overrides)
        data = forum.load_forum_data(character)
        data["posts"].append(post)
        forum.save_forum_data(character, data)
        return post

    def patch_completion(self, fake):
        """Monkeypatch ``app.forum._chat_completion`` with ``fake(prompt, **kw)``."""
        patcher = mock.patch.object(forum, "_chat_completion", side_effect=fake)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def patch_no_ai(self):
        """Fail the test if any AI call is attempted; returns the mock."""
        mocked = mock.Mock(side_effect=AssertionError("AI must not be called in this test"))
        patcher = mock.patch.object(forum, "_chat_completion", mocked)
        patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    # -- assertions --------------------------------------------------------
    def assertInsideDataDir(self, path) -> None:
        target = Path(path).resolve()
        data_dir = self.data_dir.resolve()
        self.assertTrue(
            target == data_dir or data_dir in target.parents,
            f"{target} is outside the temp data dir {data_dir}",
        )


__all__ = [
    "ALICE_PROMPT",
    "CHARACTER_PROMPT",
    "ForumTestCase",
    "GIF_BYTES",
    "GROUP_PROMPT",
    "JPEG_BYTES",
    "PNG_BYTES",
    "ROOT",
    "WEBP_BYTES",
    "forum",
    "npc",
    "paths",
]
