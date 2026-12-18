# -*- coding: utf-8 -*-
"""Tests for app.npc (settings + AI NPC comment generation) and its forum integration.

All AI paths monkeypatch ``app.forum._chat_completion`` (the seam used by both
modules) and never touch the network.
"""
from __future__ import annotations

import concurrent.futures
import json
import random
import sys
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import forum, npc  # noqa: E402
from tests.helpers import ForumTestCase  # noqa: E402

TIMESTAMP_FMT = "%Y-%m-%d %H:%M:%S"


class StubRng:
    """Deterministic random source for probability / delay / fallback tests."""

    def __init__(self, randoms, randint_value=30, choice_index=0):
        self._randoms = list(randoms)
        self._randint_value = randint_value
        self._choice_index = choice_index
        self.random_calls = 0
        self.randint_calls = []

    def random(self):
        self.random_calls += 1
        if not self._randoms:
            return 0.0
        if len(self._randoms) == 1:
            return self._randoms[0]
        return self._randoms.pop(0)

    def randint(self, low, high):
        self.randint_calls.append((low, high))
        return max(low, min(high, self._randint_value))

    def choice(self, seq):
        return seq[min(self._choice_index, len(seq) - 1)]


class NpcTestCase(ForumTestCase):
    def valid_payload(self):
        return {
            "selected_npcs": ["小明", "小红"],
            "npc_settings": {
                "小明": {
                    "language_style": "humorous",
                    "relationship": "friend",
                    "example_output": "哈哈",
                    "other_settings": "爱用网络梗",
                    "model_type": "should-be-removed",
                },
                "小红": {
                    "language_style": "formal",
                    "relationship": "colleague",
                    "example_output": "",
                    "other_settings": "",
                },
            },
        }

    def seed_single_npc(self, name="小明", **settings):
        base = {
            "language_style": "casual",
            "relationship": "friend",
            "example_output": "",
            "other_settings": "",
        }
        base.update(settings)
        return npc.save_npc_config({"selected_npcs": [name], "npc_settings": {name: base}})


# ===========================================================================
# NPC settings
# ===========================================================================
class TestNpcSettings(NpcTestCase):
    def test_defaults_and_path(self):
        self.assertEqual(npc.get_npc_settings(), {"selected_npcs": [], "npc_settings": {}})
        self.assertEqual(npc.load_npc_config(), {"selected_npcs": [], "npc_settings": {}})
        expected = self.data_dir / "forum_data" / "npc_config.json"
        self.assertEqual(npc.npc_config_path(), expected)
        self.assertFalse(expected.exists())
        self.assertInsideDataDir(npc.npc_config_path())

    def test_save_roundtrip_strips_model_type_and_preserves_extras(self):
        payload = self.valid_payload()
        payload["npc_settings"]["小明"]["custom_field"] = {"keep": True}
        saved = npc.save_npc_config(payload)
        self.assertEqual(saved["selected_npcs"], ["小明", "小红"])
        self.assertNotIn("model_type", saved["npc_settings"]["小明"])
        self.assertEqual(saved["npc_settings"]["小明"]["custom_field"], {"keep": True})
        self.assertEqual(saved["npc_settings"]["小明"]["language_style"], "humorous")
        self.assertEqual(saved["npc_settings"]["小明"]["example_output"], "哈哈")
        self.assertNotIn("model_type", json.dumps(saved, ensure_ascii=False))
        on_disk = json.loads(npc.npc_config_path().read_text(encoding="utf-8"))
        self.assertEqual(on_disk, saved)
        self.assertEqual(npc.get_npc_settings(), saved)
        self.assertEqual(npc.load_npc_config(), saved)
        self.assertEqual(npc.save_npc_settings(payload), saved)

    def test_save_merges_partial_updates(self):
        npc.save_npc_config(self.valid_payload())
        # 只更新选中列表：新 NPC 自动补默认设置，旧 NPC 设置保留
        updated = npc.save_npc_config({"selected_npcs": ["小明", "小刚"]})
        self.assertEqual(updated["selected_npcs"], ["小明", "小刚"])
        self.assertEqual(updated["npc_settings"]["小刚"], npc.DEFAULT_NPC_SETTINGS)
        self.assertEqual(updated["npc_settings"]["小明"]["language_style"], "humorous")
        self.assertIn("小红", updated["npc_settings"])  # 未选中的设置也保留（旧版合并语义）
        # 只更新设置：选中列表不变
        updated = npc.save_npc_config(
            {"npc_settings": {"小明": {"language_style": "serious", "relationship": "mentor"}}}
        )
        self.assertEqual(updated["selected_npcs"], ["小明", "小刚"])
        self.assertEqual(updated["npc_settings"]["小明"]["language_style"], "serious")
        self.assertEqual(updated["npc_settings"]["小明"]["relationship"], "mentor")
        self.assertEqual(updated["npc_settings"]["小明"]["example_output"], "")
        self.assertEqual(updated["npc_settings"]["小刚"], npc.DEFAULT_NPC_SETTINGS)

    def test_selected_npc_gets_default_settings(self):
        saved = npc.save_npc_config({"selected_npcs": ["甲"]})
        self.assertEqual(saved["npc_settings"]["甲"], npc.DEFAULT_NPC_SETTINGS)
        self.assertEqual(npc.get_npc_settings()["npc_settings"]["甲"], npc.DEFAULT_NPC_SETTINGS)

    def test_get_normalizes_legacy_config(self):
        raw = {
            "selected_npcs": ["甲", "甲", "", 123, "乙"],
            "npc_settings": {
                "甲": {
                    "language_style": "invalid",
                    "relationship": "boss",
                    "example_output": None,
                    "other_settings": 5,
                    "model_type": "x",
                    "keep": 1,
                },
                "丙": {"language_style": "formal"},
            },
            "top_extra": 1,
        }
        npc.npc_config_path().parent.mkdir(parents=True, exist_ok=True)
        npc.npc_config_path().write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        config = npc.get_npc_settings()
        self.assertEqual(config["selected_npcs"], ["甲", "乙"])
        self.assertEqual(config["top_extra"], 1)
        jia = config["npc_settings"]["甲"]
        self.assertEqual(jia["language_style"], "casual")
        self.assertEqual(jia["relationship"], "friend")
        self.assertEqual(jia["example_output"], "")
        self.assertEqual(jia["other_settings"], "5")
        self.assertNotIn("model_type", jia)
        self.assertEqual(jia["keep"], 1)
        self.assertEqual(config["npc_settings"]["乙"], npc.DEFAULT_NPC_SETTINGS)
        self.assertEqual(config["npc_settings"]["丙"]["language_style"], "formal")
        self.assertEqual(config["npc_settings"]["丙"]["relationship"], "friend")

    def test_corrupt_config_is_quarantined(self):
        path = npc.npc_config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ not json", encoding="utf-8")
        self.assertEqual(npc.get_npc_settings(), {"selected_npcs": [], "npc_settings": {}})
        backups = list(path.parent.glob("npc_config.json.corrupt-*"))
        self.assertEqual(len(backups), 1)
        self.assertFalse(path.exists())
        saved = npc.save_npc_config({"selected_npcs": ["甲"]})
        self.assertEqual(saved["selected_npcs"], ["甲"])
        self.assertTrue(path.exists())

    def test_save_validation_errors(self):
        npc.save_npc_config(self.valid_payload())
        before = npc.get_npc_settings()
        before_text = npc.npc_config_path().read_text(encoding="utf-8")
        bad_payloads = [
            [],
            "x",
            {},
            {"selected_npcs": "甲"},
            {"selected_npcs": ["甲", "甲"]},
            {"selected_npcs": [""]},
            {"selected_npcs": ["甲\n乙"]},
            {"selected_npcs": ["x" * (npc.MAX_NPC_NAME_LENGTH + 1)]},
            {"selected_npcs": [f"npc{i}" for i in range(npc.MAX_NPCS + 1)]},
            {"npc_settings": []},
            {"npc_settings": {"甲": "bad"}},
            {"npc_settings": {"甲": {"language_style": "weird"}}},
            {"npc_settings": {"甲": {"relationship": "boss"}}},
            {"npc_settings": {"甲": {"example_output": 123}}},
            {"npc_settings": {"甲": {"other_settings": ["x"]}}},
            {"npc_settings": {"甲": {"other_settings": "x" * (npc.MAX_NPC_TEXT_LENGTH + 1)}}},
            {"npc_settings": {"": {"language_style": "formal"}}},
            {"npc_settings": {123: {"language_style": "formal"}}},
        ]
        for index, payload in enumerate(bad_payloads):
            with self.subTest(index=index, payload=repr(payload)[:60]):
                with self.assertRaises(ValueError):
                    npc.save_npc_config(payload)
        self.assertEqual(npc.get_npc_settings(), before)
        self.assertEqual(npc.npc_config_path().read_text(encoding="utf-8"), before_text)

    def test_clear_selected_keeps_settings(self):
        npc.save_npc_config(self.valid_payload())
        cleared = npc.save_npc_config({"selected_npcs": []})
        self.assertEqual(cleared["selected_npcs"], [])
        self.assertIn("小明", cleared["npc_settings"])
        self.assertEqual(npc.get_npc_settings()["selected_npcs"], [])
        self.assertEqual(npc.generate_npc_comments("角色1", "内容"), [])

    def test_concurrent_saves_do_not_corrupt_file(self):
        def work(index):
            name = f"npc{index}"
            return npc.save_npc_config(
                {
                    "selected_npcs": [name],
                    "npc_settings": {
                        name: {
                            "language_style": "casual",
                            "relationship": "friend",
                            "example_output": "",
                            "other_settings": "",
                        }
                    },
                }
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(work, range(10)))
        self.assertEqual(len(results), 10)
        config = npc.get_npc_settings()
        self.assertEqual(len(config["selected_npcs"]), 1)
        for index in range(10):
            self.assertIn(f"npc{index}", config["npc_settings"])

    def test_forum_reexports_npc_api(self):
        self.assertIs(forum.get_npc_settings, npc.get_npc_settings)
        self.assertIs(forum.save_npc_config, npc.save_npc_config)
        self.assertIs(forum.load_npc_config, npc.load_npc_config)
        self.assertEqual(forum.npc_config_path(), npc.npc_config_path())
        self.assertEqual(forum.DEFAULT_NPC_SETTINGS, npc.DEFAULT_NPC_SETTINGS)
        self.assertIs(forum.generate_npc_comments, npc.generate_npc_comments)
        self.assertEqual(forum.get_npc_settings(), npc.get_npc_settings())
        with self.assertRaises(AttributeError):
            getattr(forum, "definitely_not_an_export")


# ===========================================================================
# NPC comment generation
# ===========================================================================
class TestNpcCommentGeneration(NpcTestCase):
    def test_no_npcs_returns_empty_without_ai(self):
        no_ai = self.patch_no_ai()
        self.assertEqual(npc.generate_npc_comments("角色1", "今天去海边", reply_probability=1.0), [])
        self.assertEqual(no_ai.call_count, 0)

    def test_generate_with_ai_prompt_and_fields(self):
        npc.save_npc_config(self.valid_payload())
        calls = []

        def fake(prompt, **kwargs):
            calls.append((prompt, kwargs))
            if "小明" in prompt:
                return "回复：哈哈，太真实了"
            return "我也有同感"

        self.patch_completion(fake)
        before = datetime.now()
        comments = npc.generate_npc_comments(
            "角色1", "今天去海边吹风", reply_probability=1.0, rng=random.Random(7)
        )
        after = datetime.now()
        self.assertEqual(len(comments), 2)
        self.assertEqual([c["npc_name"] for c in comments], ["小明", "小红"])
        self.assertEqual([c["content"] for c in comments], ["哈哈，太真实了", "我也有同感"])
        self.assertEqual([c["author"] for c in comments], ["npc", "npc"])
        ids = [c["id"] for c in comments]
        self.assertEqual(len(ids), len(set(ids)))
        for comment in comments:
            self.assertTrue(comment["id"].startswith("comment_"))
            ts = datetime.strptime(comment["timestamp"], TIMESTAMP_FMT)
            self.assertGreaterEqual(ts, before + timedelta(minutes=2) - timedelta(seconds=2))
            self.assertLessEqual(ts, after + timedelta(minutes=121))
        self.assertEqual(len(calls), 2)
        first_prompt, first_kwargs = calls[0]
        self.assertIn('"小明"', first_prompt)
        self.assertIn("幽默、有趣、轻松", first_prompt)
        self.assertIn("朋友关系，可以开玩笑、分享感受", first_prompt)
        self.assertIn("示例回复风格：哈哈", first_prompt)
        self.assertIn("其他要求：爱用网络梗", first_prompt)
        self.assertIn("今天去海边吹风", first_prompt)
        self.assertIn('"角色1"', first_prompt)
        self.assertEqual(first_kwargs["timeout"], 30)
        self.assertEqual(first_kwargs["max_tokens"], 120)
        self.assertEqual(first_kwargs["settings"]["max_tokens"], 2000)
        second_prompt, _ = calls[1]
        self.assertIn('"小红"', second_prompt)
        self.assertIn("正式、礼貌、得体", second_prompt)
        self.assertIn("同事关系，保持专业但友好", second_prompt)

    def test_probability_partial_and_zero(self):
        npc.save_npc_config(self.valid_payload())
        rng = StubRng([0.1, 0.9], randint_value=45)
        self.patch_completion(lambda prompt, **kw: "第一条回复")
        before = datetime.now()
        comments = npc.generate_npc_comments(
            "角色1", "今天去海边", reply_probability=0.5, rng=rng
        )
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["npc_name"], "小明")
        self.assertEqual(comments[0]["content"], "第一条回复")
        ts = datetime.strptime(comments[0]["timestamp"], TIMESTAMP_FMT)
        self.assertGreaterEqual(ts, before + timedelta(minutes=45) - timedelta(seconds=2))
        self.assertEqual(rng.randint_calls, [(2, 120)])

        no_ai = self.patch_no_ai()
        self.assertEqual(
            npc.generate_npc_comments("角色1", "今天去海边", reply_probability=0.0, rng=StubRng([0.0])),
            [],
        )
        self.assertEqual(no_ai.call_count, 0)

    def test_ai_unavailable_without_key_uses_fallback(self):
        self.seed_single_npc("小明", language_style="casual", relationship="friend")
        # 默认配置没有 API Key：真实接缝在联网前抛 AIUnavailableError → 兜底模板
        comments = npc.generate_npc_comments(
            "角色1", "今天去海边", reply_probability=1.0, rng=StubRng([0.0])
        )
        self.assertEqual(len(comments), 1)
        self.assertIn(comments[0]["content"], ["哈哈哈哈哈", "这个我懂", "真实", "好可爱wwww"])
        self.assertEqual(comments[0]["author"], "npc")

    def test_ai_error_uses_fallback(self):
        self.seed_single_npc("小明", language_style="formal", relationship="friend")
        patcher = mock.patch.object(
            forum, "_chat_completion", side_effect=forum.AIError("upstream down")
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        comments = npc.generate_npc_comments(
            "角色1", "今天去海边", reply_probability=1.0, rng=StubRng([0.0])
        )
        self.assertEqual(len(comments), 1)
        self.assertIn(comments[0]["content"], ["确实如此", "我理解你的感受", "说得很有道理"])

    def test_short_reply_falls_back(self):
        self.seed_single_npc("小明", language_style="friendly", relationship="family")
        self.patch_completion(lambda prompt, **kw: "好")
        comments = npc.generate_npc_comments(
            "角色1", "今天去海边", reply_probability=1.0, rng=StubRng([0.0])
        )
        self.assertEqual(len(comments), 1)
        self.assertIn(comments[0]["content"], ["我支持你", "相信你能行", "为你感到骄傲"])

    def test_reply_cleanup(self):
        self.seed_single_npc("小明")
        cases = [
            ("回复：哈哈太真实了", "哈哈太真实了"),
            ("回复: 哈哈太真实了", "哈哈太真实了"),
            ("NPC回复：不错不错", "不错不错"),
            ('"引号包围的回复"', "引号包围的回复"),
            ("反斜线\\换行", "反斜线\n换行"),
            (" 前后空格 ", "前后空格"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                patcher = mock.patch.object(forum, "_chat_completion", return_value=raw)
                patcher.start()
                try:
                    comments = npc.generate_npc_comments(
                        "角色1", "今天去海边", reply_probability=1.0, rng=StubRng([0.0])
                    )
                finally:
                    patcher.stop()
                self.assertEqual(comments[0]["content"], expected)

    def test_invalid_inputs(self):
        for bad_name in ("", "   ", "../x", "a/b", None, 123):
            with self.subTest(name=bad_name):
                with self.assertRaises(ValueError):
                    npc.generate_npc_comments(bad_name, "内容")
        for bad_content in ("", "   ", None, 123):
            with self.subTest(content=bad_content):
                with self.assertRaises(ValueError):
                    npc.generate_npc_comments("角色1", bad_content)
        for bad_probability in (-0.1, 1.1, "0.5x", True):
            with self.subTest(probability=bad_probability):
                with self.assertRaises(ValueError):
                    npc.generate_npc_comments("角色1", "内容", reply_probability=bad_probability)
        with self.assertRaises(ValueError):
            npc.generate_configured_npc_comments({"name": "x"}, "内容", "角色1")
        with self.assertRaises(ValueError):
            npc.generate_configured_npc_comments([{"name": ""}], "内容", "角色1", reply_probability=1.0)
        with self.assertRaises(ValueError):
            npc.generate_configured_npc_comments(
                [{"name": "小明"}], "内容", "角色1", reply_probability=1.5
            )
        with self.assertRaises(ValueError):
            npc.generate_smart_npc_reply("", {}, "内容", "角色1")
        with self.assertRaises(ValueError):
            npc.generate_smart_npc_reply("小明", {}, "", "角色1")

    def test_smart_reply_direct(self):
        calls = []

        def fake(prompt, **kwargs):
            calls.append((prompt, kwargs))
            return "回复：不错不错"

        self.patch_completion(fake)
        reply = npc.generate_smart_npc_reply(
            "小明", {"language_style": "casual", "relationship": "friend"}, "今天的动态", "角色1"
        )
        self.assertEqual(reply, "不错不错")
        prompt, kwargs = calls[0]
        self.assertIn('"小明"', prompt)
        self.assertIn('"角色1"', prompt)
        self.assertIn("今天的动态", prompt)
        self.assertIn("随意、轻松、日常", prompt)
        self.assertEqual(kwargs["timeout"], 30)
        self.assertEqual(kwargs["max_tokens"], 120)
        # 不要求角色 prompt 存在（角色可以只是数据目录里的安全名字）
        reply2 = npc.generate_smart_npc_reply("小明", {}, "动态", "没有设定的角色")
        self.assertEqual(reply2, "不错不错")
        self.assertIn('"没有设定的角色"', calls[1][0])

    def test_no_character_prompt_needed(self):
        self.seed_single_npc("小明")
        self.patch_completion(lambda prompt, **kw: "哈哈，说得好")
        comments = npc.generate_npc_comments(
            "没有设定的角色", "一条动态", reply_probability=1.0, rng=StubRng([0.0])
        )
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["content"], "哈哈，说得好")


# ===========================================================================
# Integration with forum posts
# ===========================================================================
class TestNpcForumIntegration(NpcTestCase):
    def test_add_forum_post_generates_npc_comments(self):
        self.seed_single_npc("小明", language_style="humorous", relationship="friend")
        calls = []

        def fake(prompt, **kwargs):
            calls.append(prompt)
            return "哈哈，太真实了"

        self.patch_completion(fake)
        constant = mock.patch("app.npc.DEFAULT_REPLY_PROBABILITY", 1.0)
        constant.start()
        self.addCleanup(constant.stop)
        post = forum.add_forum_post(
            "角色1", "今天去海边吹风", generate_npcs=True, rng=random.Random(0)
        )
        self.assertEqual(len(post["comments"]), 1)
        comment = post["comments"][0]
        self.assertEqual(comment["author"], "npc")
        self.assertEqual(comment["npc_name"], "小明")
        self.assertEqual(comment["content"], "哈哈，太真实了")
        self.assertTrue(comment["id"].startswith("comment_"))
        self.assertEqual(len(calls), 1)
        self.assertIn("小明", calls[0])
        self.assertIn("今天去海边吹风", calls[0])
        stored = forum.get_forum_post("角色1", post["id"])
        self.assertEqual(len(stored["comments"]), 1)
        self.assertEqual(stored["comments"][0]["content"], "哈哈，太真实了")

    def test_add_forum_post_without_npcs_skips_ai(self):
        self.seed_single_npc("小明")
        no_ai = self.patch_no_ai()
        post = forum.add_forum_post("角色1", "手动发的帖子", generate_npcs=False)
        self.assertEqual(post["comments"], [])
        self.assertEqual(no_ai.call_count, 0)

    def test_add_forum_post_npc_failure_does_not_block(self):
        self.seed_single_npc("小明")
        with mock.patch.object(npc, "generate_npc_comments", side_effect=RuntimeError("npc boom")):
            post = forum.add_forum_post("角色1", "NPC 失败也要能发帖", generate_npcs=True)
        self.assertEqual(post["content"], "NPC 失败也要能发帖")
        self.assertEqual(post["comments"], [])
        self.assertEqual(len(forum.get_forum_posts("角色1")), 1)

    def test_generate_npc_comments_for_post_append_replace_and_remove(self):
        self.seed_single_npc("小明", language_style="humorous", relationship="friend")
        calls = []

        def fake(prompt, **kwargs):
            calls.append(prompt)
            return "NPC新评论"

        self.patch_completion(fake)
        post = forum.add_forum_post("角色1", "帖子正文", generate_npcs=False)
        my = forum.add_forum_comment_with_parent("角色1", post["id"], "我的评论", "me", "我")
        character = forum.add_forum_comment_with_parent(
            "角色1", post["id"], "角色评论", "character", "角色1 的小号"
        )
        added = forum.generate_npc_comments_for_post(
            "角色1", post["id"], reply_probability=1.0, rng=random.Random(1)
        )
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["author"], "npc")
        self.assertEqual(added[0]["npc_name"], "小明")
        self.assertEqual(added[0]["content"], "NPC新评论")
        stored = forum.get_forum_post("角色1", post["id"])
        self.assertEqual([c["content"] for c in stored["comments"]], ["我的评论", "角色评论", "NPC新评论"])
        self.assertTrue(all(c["id"] for c in stored["comments"]))
        self.assertEqual(len({c["id"] for c in stored["comments"]}), 3)
        self.assertEqual(len(calls), 1)
        self.assertIn("帖子正文", calls[0])

        # replace=True：替换全部 NPC 评论，保留 me / character 评论
        patcher = mock.patch.object(forum, "_chat_completion", return_value="NPC替换评论")
        patcher.start()
        try:
            added2 = forum.generate_npc_comments_for_post(
                "角色1", post["id"], replace=True, reply_probability=1.0, rng=random.Random(2)
            )
        finally:
            patcher.stop()
        self.assertEqual([c["content"] for c in added2], ["NPC替换评论"])
        stored = forum.get_forum_post("角色1", post["id"])
        self.assertEqual(
            [c["content"] for c in stored["comments"]], ["我的评论", "角色评论", "NPC替换评论"]
        )
        self.assertEqual([c["id"] for c in stored["comments"]], [my["id"], character["id"], added2[0]["id"]])

        # replace=True 且没有生成任何评论（概率 0）：移除旧 NPC 评论
        removed = forum.generate_npc_comments_for_post(
            "角色1", post["id"], replace=True, reply_probability=0.0, rng=StubRng([0.0])
        )
        self.assertEqual(removed, [])
        stored = forum.get_forum_post("角色1", post["id"])
        self.assertEqual([c["author"] for c in stored["comments"]], ["me", "character"])

    def test_generate_npc_comments_for_post_missing_or_invalid(self):
        with self.assertRaisesRegex(ValueError, "帖子不存在"):
            forum.generate_npc_comments_for_post("角色1", "post_missing")
        with self.assertRaises(ValueError):
            forum.generate_npc_comments_for_post("角色1", None)

    def test_generate_npc_comments_for_post_no_config_is_noop(self):
        post = forum.add_forum_post("角色1", "没有任何 NPC 配置", generate_npcs=False)
        no_ai = self.patch_no_ai()
        self.assertEqual(forum.generate_npc_comments_for_post("角色1", post["id"]), [])
        self.assertEqual(no_ai.call_count, 0)
        self.assertEqual(forum.get_forum_post("角色1", post["id"])["comments"], [])

    def test_npc_comment_id_collision_with_existing_comment_is_resolved(self):
        self.seed_single_npc("小明", language_style="humorous", relationship="friend")
        self.write_forum_data(
            "角色1",
            {
                "posts": [
                    {
                        "id": "post_1",
                        "content": "碰撞测试帖子",
                        "timestamp": "2025-01-01 10:00:00",
                        "likes": 1,
                        "comments": [
                            {
                                "id": "comment_1700000000000_0",
                                "content": "已有评论",
                                "npc_name": "旧人",
                                "timestamp": "2025-01-01 10:01:00",
                                "author": "npc",
                            }
                        ],
                    }
                ],
                "npcs": [],
            },
        )
        self.patch_completion(lambda prompt, **kw: "碰撞回复")
        with mock.patch("app.npc.time.time", return_value=1700000000.0), mock.patch(
            "app.forum.time.time", return_value=1700000000.0
        ):
            added = forum.generate_npc_comments_for_post(
                "角色1", "post_1", reply_probability=1.0, rng=StubRng([0.0], randint_value=5)
            )
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["id"], "comment_1700000000000_0_2")
        stored = forum.get_forum_post("角色1", "post_1")
        self.assertEqual(
            [c["id"] for c in stored["comments"]],
            ["comment_1700000000000_0", "comment_1700000000000_0_2"],
        )

    def test_refresh_forum_with_npcs_creates_post_and_comments(self):
        self.seed_single_npc("小明", language_style="humorous", relationship="friend")
        calls = []

        def fake(prompt, **kwargs):
            calls.append(prompt)
            if "NPC" in prompt:
                return "哈哈，说得太对了"
            return "今天去海边吹风了 风很大 #日常"

        self.patch_completion(fake)
        constant = mock.patch("app.npc.DEFAULT_REPLY_PROBABILITY", 1.0)
        constant.start()
        self.addCleanup(constant.stop)
        result = forum.refresh_forum(
            "角色1", use_online=False, rng=random.Random(0)
        )
        self.assertTrue(result["has_new_content"])
        post = result["post"]
        self.assertEqual(post["content"], "今天去海边吹风了 风很大 #日常")
        self.assertEqual(len(post["comments"]), 1)
        self.assertEqual(post["comments"][0]["content"], "哈哈，说得太对了")
        self.assertEqual(len(calls), 2)
        self.assertIn("不要重复最近发过的内容", calls[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
