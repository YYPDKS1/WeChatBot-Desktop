# -*- coding: utf-8 -*-
"""Tests for app.forum (non-AI paths + AI paths with monkeypatched completion).

Run from the repository root::

    python -m unittest discover -s tests -t . -v

No test touches the real config.py / prompts/ / forum_data/ or the network.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import random
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import forum, npc  # noqa: E402
from tests.helpers import (  # noqa: E402
    ALICE_PROMPT,
    CHARACTER_PROMPT,
    GIF_BYTES,
    JPEG_BYTES,
    PNG_BYTES,
    WEBP_BYTES,
    ForumTestCase,
)

TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
FEED_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")


def _chat_config(**overrides) -> dict:
    values = {
        "DEEPSEEK_API_KEY": "chat-key",
        "DEEPSEEK_BASE_URL": "https://chat.example/v1",
        "MODEL": "chat-model",
        "TEMPERATURE": 0.7,
        "MAX_TOKEN": 2000,
    }
    values.update(overrides)
    return values


# ===========================================================================
# Character listing / prompts
# ===========================================================================
class TestCharacterListing(ForumTestCase):
    def test_list_characters_scans_prompts_and_metadata(self):
        self.write_config(LISTEN_LIST=[["2", "角色1"], ["好友333", "角色1"], ["群", "群"]])
        self.seed_post("角色1", liked_by_me=True)
        raw = self.read_forum_data("角色1")
        raw["liked_feed"] = [
            {"id": "liked_1", "author": "A", "content": "x", "timestamp": "2025-01-01 10:00"}
        ]
        self.write_forum_data("角色1", raw)
        # 非 .md / 非法角色名 / 子目录都应被忽略
        (self.data_dir / "prompts" / "notes.txt").write_text("ignore", encoding="utf-8")
        (self.data_dir / "prompts" / ".hidden.md").write_text("ignore", encoding="utf-8")
        (self.data_dir / "prompts" / "nested").mkdir()

        entries = forum.list_characters()
        names = [entry["name"] for entry in entries]
        self.assertEqual(names, ["Alice", "群", "角色1"])
        self.assertEqual(forum.list_character_names(), names)

        by_name = {entry["name"]: entry for entry in entries}
        char = by_name["角色1"]
        self.assertEqual(char["prompt_file"], "角色1.md")
        self.assertEqual(char["prompt_chars"], len(CHARACTER_PROMPT))
        self.assertTrue(char["in_listen_list"])
        self.assertEqual(char["listen_nicknames"], ["2", "好友333"])
        self.assertEqual(char["post_count"], 1)
        self.assertEqual(char["like_count"], 1)
        self.assertEqual(char["liked_feed_count"], 1)
        self.assertIsNone(char["avatar"])
        self.assertInsideDataDir(char["prompt_path"])
        self.assertEqual(by_name["Alice"]["prompt_chars"], len(ALICE_PROMPT))
        self.assertFalse(by_name["Alice"]["in_listen_list"])
        self.assertEqual(by_name["Alice"]["listen_nicknames"], [])
        self.assertTrue(by_name["群"]["in_listen_list"])

    def test_only_listen_filters_prompts(self):
        self.write_config(LISTEN_LIST=[["2", "角色1"], ["群", "群"]])
        self.assertEqual(forum.list_character_names(only_listen=True), ["群", "角色1"])
        self.assertEqual(forum.list_character_names(), ["Alice", "群", "角色1"])

    def test_list_characters_without_prompts_dir(self):
        (self.data_dir / "prompts" / "角色1.md").unlink()
        (self.data_dir / "prompts" / "群.md").unlink()
        (self.data_dir / "prompts" / "Alice.md").unlink()
        (self.data_dir / "prompts").rmdir()
        self.assertEqual(forum.list_characters(), [])

    def test_list_includes_avatar(self):
        result = forum.upload_avatar("角色1", data=PNG_BYTES, filename="a.png")
        entry = {e["name"]: e for e in forum.list_characters()}["角色1"]
        self.assertIsNotNone(entry["avatar"])
        self.assertEqual(entry["avatar"]["filename"], result["filename"])
        self.assertEqual(entry["avatar"]["path"], result["path"])
        self.assertEqual(entry["avatar"]["mime_type"], "image/png")

    def test_load_character_prompt(self):
        self.assertEqual(forum.load_character_prompt("角色1"), CHARACTER_PROMPT)
        self.assertIsNone(forum.load_character_prompt("不存在的角色"))
        with self.assertRaises(ValueError):
            forum.load_character_prompt("../evil")


# ===========================================================================
# Name validation, path safety, bad input
# ===========================================================================
class TestValidationAndPathSafety(ForumTestCase):
    def test_valid_names_are_trimmed(self):
        self.assertEqual(forum.validate_character_name("角色1"), "角色1")
        self.assertEqual(forum.validate_character_name("  Alice  "), "Alice")
        self.assertEqual(forum.validate_character_name("My Bot-2_x.1"), "My Bot-2_x.1")

    def test_invalid_character_names_raise(self):
        bad_names = [
            "",
            "   ",
            None,
            123,
            "../evil",
            "..\\evil",
            "a/b",
            "a\\b",
            "C:evil",
            "..",
            ".hidden",
            "name.",
            "a..b",
            "bad\x00name",
            "bad\nname",
            "bad?name",
            "x" * 81,
        ]
        for bad in bad_names:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    forum.validate_character_name(bad)

    def test_path_traversal_never_creates_files(self):
        calls = [
            lambda: forum.get_forum_posts("../evil"),
            lambda: forum.get_forum_post("../evil", "post_1"),
            lambda: forum.add_forum_post("../evil", "x", generate_npcs=False),
            lambda: forum.delete_forum_post("../evil", "post_1"),
            lambda: forum.delete_forum_post_by_id("../evil", "post_1"),
            lambda: forum.get_thread_posts("../evil"),
            lambda: forum.get_liked_forum_posts("../evil"),
            lambda: forum.toggle_like_forum_post("../evil", "post_1"),
            lambda: forum.get_likes_feed("../evil"),
            lambda: forum.refresh_likes_feed("../evil"),
            lambda: forum.refresh_forum("../evil"),
            lambda: forum.generate_forum_post("../evil", use_online=False),
            lambda: forum.load_forum_data("..\\..\\evil"),
            lambda: forum.save_forum_data("../evil", {}),
            lambda: forum.add_forum_comment("../evil", "post_1", "x"),
            lambda: forum.reply_to_post("../evil", "post_1", "x"),
            lambda: forum.delete_likes_feed_item("../evil", "liked_1"),
            lambda: forum.avatar_path("../evil"),
            lambda: forum.get_avatar("../evil"),
            lambda: forum.upload_avatar("../evil", data=PNG_BYTES, filename="a.png"),
            lambda: forum.delete_avatar("../evil"),
        ]
        for index, call in enumerate(calls):
            with self.subTest(index=index):
                with self.assertRaises(ValueError):
                    call()
        self.assertEqual(list(self.root.rglob("*evil*")), [])
        self.assertEqual(list(self.root.rglob("forum_data_*")), [])

    def test_data_path_is_inside_forum_dir(self):
        path = forum.forum_data_path("角色1")
        self.assertEqual(path.name, "forum_data_角色1.json")
        self.assertEqual(path.parent, self.data_dir / "forum_data")
        self.assertFalse(path.exists())  # 纯路径计算，不创建文件
        self.assertInsideDataDir(path)

    def test_save_forum_data_rejects_non_dict(self):
        for bad in ([], "x", 1, None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    forum.save_forum_data("角色1", bad)

    def test_bad_post_ids_raise(self):
        for bad in (None, "", "   ", True, False, [], {}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    forum.get_forum_post("角色1", bad)
                with self.assertRaises(ValueError):
                    forum.delete_forum_post("角色1", bad)
                with self.assertRaises(ValueError):
                    forum.toggle_like_forum_post("角色1", bad)


# ===========================================================================
# Legacy data compatibility
# ===========================================================================
class TestLegacyDataCompatibility(ForumTestCase):
    def _write_legacy(self):
        legacy = {
            "posts": [
                {
                    "id": "post_1",
                    "content": "旧帖",
                    "timestamp": "2025-01-01 10:00:00",
                    "likes": "7",
                    "comments": [
                        {"npc_name": "小明", "content": "评论1", "timestamp": "2025-01-01 10:01:00"},
                        {
                            "id": "comment_1",
                            "npc_name": "我",
                            "content": "评论2",
                            "timestamp": "2025-01-01 10:02:00",
                            "author": "me",
                        },
                        {
                            "id": "comment_1",
                            "npc_name": "小红",
                            "content": "重复ID",
                            "timestamp": "2025-01-01 10:03:00",
                            "author": "npc",
                        },
                    ],
                },
                {
                    "id": "post_1",
                    "content": "重复帖子ID",
                    "timestamp": "2025-01-02 10:00:00",
                    "likes": 3,
                    "comments": "oops-not-a-list",
                },
                {"content": "缺ID帖子", "timestamp": "2025-01-03 10:00:00"},
                "not-a-dict",
            ],
            "liked_feed": [
                {"author": "A", "content": "旧喜欢", "timestamp": "2025-01-01 10:00"},
                {
                    "id": "liked_x",
                    "author": "B",
                    "content": "有统计",
                    "timestamp": "2025-01-02 10:00",
                    "likes": 5,
                    "replies": 2,
                },
            ],
            "npcs": [{"name": "n1"}, "bad"],
            "custom_top": {"keep": True},
        }
        self.write_forum_data("角色1", legacy)

    def test_load_normalizes_legacy_posts_and_comments(self):
        self._write_legacy()
        data = forum.load_forum_data("角色1")
        self.assertEqual(set(data.keys()), {"posts", "npcs", "liked_feed", "custom_top"})
        self.assertEqual(data["custom_top"], {"keep": True})
        self.assertEqual(data["npcs"], [{"name": "n1"}])
        posts = data["posts"]
        self.assertEqual(len(posts), 3)  # 非 dict 项被丢弃
        self.assertEqual([p["id"] for p in posts], ["post_1", "post_1_2", "post_legacy_3"])
        first = posts[0]
        self.assertEqual(first["likes"], 7)  # 数字字符串被转换
        self.assertFalse(first["liked_by_me"])  # 缺失字段补 False
        self.assertEqual(first["content"], "旧帖")
        self.assertEqual(
            [c["id"] for c in first["comments"]],
            ["comment_legacy_1", "comment_1", "comment_1_2"],
        )
        self.assertEqual([c["author"] for c in first["comments"]], ["npc", "me", "npc"])
        self.assertEqual(first["comments"][0]["content"], "评论1")
        second = posts[1]
        self.assertEqual(second["comments"], [])  # 非列表 comments 不崩
        self.assertEqual(second["likes"], 3)
        third = posts[2]
        self.assertEqual(third["content"], "缺ID帖子")
        self.assertEqual(third["likes"], 0)
        self.assertEqual(third["timestamp"], "2025-01-03 10:00:00")

        # 列表读取：按时间倒序
        self.assertEqual(
            [p["id"] for p in forum.get_forum_posts("角色1")],
            ["post_legacy_3", "post_1_2", "post_1"],
        )
        self.assertEqual(
            [p["id"] for p in forum.get_forum_posts("角色1", limit=2)],
            ["post_legacy_3", "post_1_2"],
        )
        # 重复 ID 帖子仍可独立操作
        self.assertEqual(forum.get_forum_post("角色1", "post_1")["content"], "旧帖")
        self.assertEqual(forum.get_forum_post("角色1", "post_1_2")["content"], "重复帖子ID")

    def test_load_is_deterministic_across_reads(self):
        self._write_legacy()
        first = forum.load_forum_data("角色1")
        second = forum.load_forum_data("角色1")
        self.assertEqual(first, second)
        # 多次读取不会重复修改磁盘文件（文件保持旧格式）
        raw = json.loads(
            (self.data_dir / "forum_data" / "forum_data_角色1.json").read_text(encoding="utf-8")
        )
        self.assertEqual(raw["posts"][0]["comments"][0].get("id"), None)

    def test_legacy_liked_feed_backfill_is_stable(self):
        self._write_legacy()
        feed1 = forum.get_likes_feed("角色1")
        feed2 = forum.get_likes_feed("角色1")
        self.assertEqual(feed1, feed2)
        by_author = {item["author"]: item for item in feed1}
        old = by_author["A"]
        self.assertEqual(old["id"], "liked_legacy_1")
        self.assertTrue(20 <= old["likes"] <= 500)
        self.assertTrue(0 <= old["replies"] <= 120)
        kept = by_author["B"]
        self.assertEqual(kept["id"], "liked_x")
        self.assertEqual((kept["likes"], kept["replies"]), (5, 2))
        # 时间倒序：liked_x（01-02）在 liked_legacy_1（01-01）前
        self.assertEqual([item["id"] for item in feed1], ["liked_x", "liked_legacy_1"])

    def test_corrupt_json_is_quarantined_and_recovered(self):
        target = self.data_dir / "forum_data" / "forum_data_角色1.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{ this is not json", encoding="utf-8")
        data = forum.load_forum_data("角色1")
        self.assertEqual(data, {"posts": [], "npcs": [], "liked_feed": []})
        backups = list(target.parent.glob("forum_data_角色1.json.corrupt-*"))
        self.assertEqual(len(backups), 1)
        self.assertFalse(target.exists())
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "{ this is not json")
        # 之后仍可正常写入
        post = forum.add_forum_post("角色1", "恢复后的帖子", generate_npcs=False)
        self.assertEqual(forum.get_forum_posts("角色1")[0]["id"], post["id"])
        self.assertTrue(target.exists())

    def test_non_object_json_is_quarantined(self):
        target = self.data_dir / "forum_data" / "forum_data_Alice.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("[1, 2, 3]", encoding="utf-8")
        self.assertEqual(forum.load_forum_data("Alice")["posts"], [])
        backups = list(target.parent.glob("forum_data_Alice.json.corrupt-*"))
        self.assertEqual(len(backups), 1)
        self.assertFalse(target.exists())

    def test_missing_file_returns_empty_structure(self):
        self.assertEqual(
            forum.load_forum_data("Alice"),
            {"posts": [], "npcs": [], "liked_feed": []},
        )
        self.assertEqual(forum.get_forum_posts("Alice"), [])

    def test_save_roundtrip_preserves_extra_keys_and_drops_bad_items(self):
        payload = {
            "posts": [
                {
                    "id": "post_x",
                    "content": "内容",
                    "timestamp": "2025-02-01 10:00:00",
                    "likes": -5,
                    "mood": "happy",
                    "comments": [
                        {"id": "c1", "content": "hi", "npc_name": "n", "timestamp": "t", "extra": 1}
                    ],
                },
                "bad-post",
            ],
            "npcs": [{"name": "n"}],
            "liked_feed": [],
            "custom": [1, 2, 3],
        }
        saved = forum.save_forum_data("角色1", payload)
        self.assertEqual(saved["custom"], [1, 2, 3])
        self.assertEqual(saved["posts"][0]["mood"], "happy")
        self.assertEqual(saved["posts"][0]["likes"], 0)  # 负数修正
        self.assertEqual(saved["posts"][0]["comments"][0]["extra"], 1)
        on_disk = self.read_forum_data("角色1")
        self.assertEqual(on_disk, saved)
        # 没有残留临时文件
        self.assertEqual(list((self.data_dir / "forum_data").glob("*.tmp")), [])

    def test_ensure_comment_ids_in_post(self):
        post = {
            "id": "post_1",
            "comments": [
                {"content": "a", "npc_name": "x"},
                {"id": "comment_1", "content": "b", "npc_name": "y"},
                {"id": "comment_1", "content": "c", "npc_name": "z"},
                "bad",
            ],
        }
        result = forum.ensure_comment_ids_in_post(post)
        self.assertIs(result, post)
        ids = [c["id"] for c in post["comments"]]
        self.assertEqual(ids, ["comment_legacy_1", "comment_1", "comment_1_2"])
        self.assertEqual([c["author"] for c in post["comments"]], ["npc", "npc", "npc"])
        with self.assertRaises(ValueError):
            forum.ensure_comment_ids_in_post("not a post")


# ===========================================================================
# Posts
# ===========================================================================
class TestPosts(ForumTestCase):
    def test_add_get_sorted_limit(self):
        self.patch_no_ai()
        first = forum.add_forum_post("角色1", "第一篇", generate_npcs=False)
        second = forum.add_forum_post("角色1", "第二篇", generate_npcs=False)
        posts = forum.get_forum_posts("角色1")
        self.assertEqual([p["id"] for p in posts], [second["id"], first["id"]])
        self.assertEqual([p["content"] for p in posts], ["第二篇", "第一篇"])
        self.assertEqual(len(forum.get_forum_posts("角色1", limit=1)), 1)
        self.assertEqual(
            [p["id"] for p in forum.get_forum_posts("角色1", limit=1)], [second["id"]]
        )
        self.assertEqual(forum.get_character_forum_posts("角色1", limit=1)[0]["id"], second["id"])
        self.assertEqual(forum.get_character_forum_posts("角色1", limit=0), posts)
        self.assertEqual(forum.get_character_forum_posts("角色1", limit=None), posts)

    def test_add_post_validation(self):
        self.patch_no_ai()
        for bad in ("", "   ", None, 123, "x" * (forum.MAX_POST_CONTENT + 1)):
            with self.subTest(bad=repr(bad)[:40]):
                with self.assertRaises(ValueError):
                    forum.add_forum_post("角色1", bad, generate_npcs=False)
        post = forum.add_forum_post("角色1", "  " + "x" * forum.MAX_POST_CONTENT + "  ", generate_npcs=False)
        self.assertEqual(len(post["content"]), forum.MAX_POST_CONTENT)
        stripped = forum.add_forum_post("角色1", "  留白内容  ", generate_npcs=False)
        self.assertEqual(stripped["content"], "留白内容")

    def test_manual_post_without_ai(self):
        no_ai = self.patch_no_ai()
        npc_patcher = mock.patch.object(
            npc, "generate_npc_comments", side_effect=AssertionError("NPC AI must not run")
        )
        npc_patcher.start()
        self.addCleanup(npc_patcher.stop)
        post = forum.add_forum_post("角色1", "手动发的帖子", generate_npcs=False)
        self.assertEqual(post["content"], "手动发的帖子")
        self.assertTrue(TIMESTAMP_RE.match(post["timestamp"]))
        self.assertTrue(5 <= post["likes"] <= 50)
        self.assertFalse(post["liked_by_me"])
        self.assertEqual(post["comments"], [])
        self.assertEqual(no_ai.call_count, 0)
        self.assertEqual(len(forum.get_forum_posts("角色1")), 1)

    def test_add_post_likes_range_and_persistence(self):
        self.patch_no_ai()
        post = forum.add_forum_post("角色1", "随机点赞范围", generate_npcs=False, rng=random.Random(42))
        self.assertTrue(5 <= post["likes"] <= 50)
        on_disk = self.read_forum_data("角色1")["posts"][0]
        self.assertEqual(on_disk["id"], post["id"])
        self.assertEqual(on_disk["content"], "随机点赞范围")
        self.assertEqual(on_disk["comments"], [])
        self.assertEqual(on_disk["liked_by_me"], False)

    def test_duplicate_post_ids_avoided(self):
        self.patch_no_ai()
        with mock.patch("app.forum.time.time", return_value=1700000000.0):
            first = forum.add_forum_post("角色1", "同一毫秒一", generate_npcs=False)
            second = forum.add_forum_post("角色1", "同一毫秒二", generate_npcs=False)
        self.assertEqual(first["id"], "post_1700000000000")
        self.assertEqual(second["id"], "post_1700000000000_2")
        self.assertNotEqual(first["id"], second["id"])
        posts = forum.get_forum_posts("角色1")
        self.assertEqual(len(posts), 2)
        self.assertEqual({p["id"] for p in posts}, {first["id"], second["id"]})
        self.assertEqual(forum.get_forum_post("角色1", second["id"])["content"], "同一毫秒二")
        forum.delete_forum_post("角色1", first["id"])
        self.assertEqual([p["id"] for p in forum.get_forum_posts("角色1")], [second["id"]])

    def test_posts_capped_at_100_and_keeps_newest(self):
        self.patch_no_ai()
        for index in range(102):
            forum.add_forum_post("角色1", f"帖子{index}", generate_npcs=False)
        on_disk = self.read_forum_data("角色1")["posts"]
        self.assertEqual(len(on_disk), forum.MAX_POSTS)
        contents = {p["content"] for p in on_disk}
        self.assertNotIn("帖子0", contents)
        self.assertNotIn("帖子1", contents)
        self.assertIn("帖子2", contents)
        self.assertIn("帖子101", contents)
        self.assertEqual(len(forum.get_forum_posts("角色1")), 100)

    def test_delete_post(self):
        self.patch_no_ai()
        first = forum.add_forum_post("角色1", "保留还是删除1", generate_npcs=False)
        second = forum.add_forum_post("角色1", "保留还是删除2", generate_npcs=False)
        result = forum.delete_forum_post("角色1", first["id"])
        self.assertEqual(result, {"message": "删除成功", "post_id": first["id"]})
        self.assertEqual([p["id"] for p in forum.get_forum_posts("角色1")], [second["id"]])
        with self.assertRaises(ValueError):
            forum.get_forum_post("角色1", first["id"])
        with self.assertRaises(ValueError):
            forum.delete_forum_post("角色1", first["id"])
        self.assertTrue(forum.delete_forum_post_by_id("角色1", second["id"]))
        self.assertFalse(forum.delete_forum_post_by_id("角色1", second["id"]))
        self.assertEqual(forum.get_forum_posts("角色1"), [])

    def test_get_forum_post_missing(self):
        with self.assertRaisesRegex(ValueError, "帖子不存在"):
            forum.get_forum_post("角色1", "post_missing")

    def test_limit_validation(self):
        for bad in (0, -1, True, "2", 1.5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    forum.get_forum_posts("角色1", limit=bad)

    def test_data_ops_do_not_require_prompt(self):
        self.patch_no_ai()
        self.assertEqual(forum.get_forum_posts("不存在的角色"), [])
        self.assertFalse(
            (self.data_dir / "forum_data" / "forum_data_不存在的角色.json").exists()
        )
        post = forum.add_forum_post("不存在的角色", "没有设定也能手动发", generate_npcs=False)
        self.assertEqual(forum.get_forum_post("不存在的角色", post["id"])["content"], "没有设定也能手动发")


# ===========================================================================
# Likes, liked list, threads, comment tree
# ===========================================================================
class TestLikesAndThreads(ForumTestCase):
    def test_toggle_like_and_liked_list(self):
        self.write_forum_data(
            "角色1",
            {
                "posts": [
                    {"id": "p_old", "content": "旧", "timestamp": "2025-01-01 10:00:00", "likes": 10},
                    {"id": "p_new", "content": "新", "timestamp": "2025-01-02 10:00:00", "likes": 20},
                ],
                "npcs": [],
            },
        )
        result = forum.toggle_like_forum_post("角色1", "p_old")
        self.assertEqual(result, {"likes": 11, "liked_by_me": True, "post_id": "p_old"})
        forum.toggle_like_forum_post("角色1", "p_new")
        self.assertEqual(
            [p["id"] for p in forum.get_liked_forum_posts("角色1")], ["p_new", "p_old"]
        )
        self.assertEqual(
            [p["id"] for p in forum.get_likes("角色1")], ["p_new", "p_old"]
        )
        self.assertEqual(forum.get_likes("角色1"), forum.get_liked_forum_posts("角色1"))
        again = forum.toggle_like_forum_post("角色1", "p_old")
        self.assertEqual(again, {"likes": 10, "liked_by_me": False, "post_id": "p_old"})
        self.assertEqual([p["id"] for p in forum.get_liked_forum_posts("角色1")], ["p_new"])
        on_disk = {p["id"]: p for p in self.read_forum_data("角色1")["posts"]}
        self.assertEqual(on_disk["p_old"]["likes"], 10)
        self.assertFalse(on_disk["p_old"]["liked_by_me"])
        self.assertTrue(on_disk["p_new"]["liked_by_me"])

    def test_explicit_like_states_clamp_and_alias(self):
        self.write_forum_data(
            "角色1",
            {
                "posts": [
                    {"id": "p0", "content": "0赞", "timestamp": "2025-01-01 10:00:00", "likes": 0},
                    {"id": "p_bad", "content": "脏数据", "timestamp": "2025-01-02 10:00:00", "likes": 0, "liked_by_me": True},
                ],
                "npcs": [],
            },
        )
        self.assertEqual(
            forum.set_forum_post_like("角色1", "p0", True),
            {"likes": 1, "liked_by_me": True, "post_id": "p0"},
        )
        self.assertEqual(
            forum.set_forum_post_like("角色1", "p0", True),
            {"likes": 1, "liked_by_me": True, "post_id": "p0"},
        )
        self.assertEqual(
            forum.set_forum_post_like("角色1", "p0", False),
            {"likes": 0, "liked_by_me": False, "post_id": "p0"},
        )
        self.assertEqual(
            forum.set_forum_post_like("角色1", "p_bad", False),
            {"likes": 0, "liked_by_me": False, "post_id": "p_bad"},
        )
        # like_forum_post 是旧路由名兼容；int 0/1 也可作为显式状态
        self.assertEqual(
            forum.like_forum_post("角色1", "p0", 1),
            {"likes": 1, "liked_by_me": True, "post_id": "p0"},
        )
        self.assertEqual(
            forum.like_forum_post("角色1", "p0", False),
            {"likes": 0, "liked_by_me": False, "post_id": "p0"},
        )
        self.assertEqual(
            forum.like_forum_post("角色1", "p0", None),
            {"likes": 1, "liked_by_me": True, "post_id": "p0"},
        )

    def test_like_invalid_inputs(self):
        self.seed_post()
        for bad in ("yes", 2, [], {}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    forum.toggle_like_forum_post("角色1", "post_seed_1", bad)
                with self.assertRaises(ValueError):
                    forum.set_forum_post_like("角色1", "post_seed_1", bad)
        with self.assertRaisesRegex(ValueError, "帖子不存在"):
            forum.toggle_like_forum_post("角色1", "post_missing")
        with self.assertRaisesRegex(ValueError, "帖子不存在"):
            forum.set_forum_post_like("角色1", "post_missing", True)

    def test_concurrent_toggles_are_serialized(self):
        self.seed_post(likes=10, liked_by_me=False)

        def toggle(_):
            return forum.toggle_like_forum_post("角色1", "post_seed_1")

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(toggle, range(10)))
        self.assertEqual(len(results), 10)
        post = forum.get_forum_post("角色1", "post_seed_1")
        self.assertEqual(post["likes"], 10)  # 偶数次切换回到原状态
        self.assertFalse(post["liked_by_me"])

    def test_threads_and_alias(self):
        self.write_forum_data(
            "角色1",
            {
                "posts": [
                    {"id": "p_none", "content": "无评论", "timestamp": "2025-01-03 10:00:00", "comments": []},
                    {
                        "id": "p_b",
                        "content": "有评论B",
                        "timestamp": "2025-01-01 10:00:00",
                        "comments": [{"npc_name": "小明", "content": "旧评论", "timestamp": "2025-01-01 10:01:00"}],
                    },
                    {
                        "id": "p_c",
                        "content": "有评论C",
                        "timestamp": "2025-01-02 10:00:00",
                        "comments": [{"id": "comment_x", "content": "评论", "npc_name": "我", "author": "me", "timestamp": "2025-01-02 10:01:00"}],
                    },
                ],
                "npcs": [],
            },
        )
        threads = forum.get_thread_posts("角色1")
        self.assertEqual([p["id"] for p in threads], ["p_c", "p_b"])
        self.assertEqual(forum.get_forum_threads("角色1"), threads)
        self.assertEqual(threads[1]["comments"][0]["id"], "comment_legacy_1")
        self.assertEqual(threads[1]["comments"][0]["author"], "npc")

    def test_build_comment_tree_nested_and_orphans(self):
        comments = [
            {"id": "c1", "content": "root", "author": "me"},
            {"id": "c2", "content": "child", "author": "character", "parent_id": "c1"},
            {"id": "c3", "content": "orphan", "parent_id": "missing"},
            {"id": "c4", "content": "grandchild", "parent_id": "c2"},
            {"id": "c1", "content": "duplicate id ignored"},
            "not-a-dict",
        ]
        tree = forum.build_comment_tree(comments)
        self.assertEqual([node["id"] for node in tree], ["c1", "c3"])
        self.assertEqual(tree[0]["content"], "root")
        self.assertEqual([child["id"] for child in tree[0]["children"]], ["c2"])
        self.assertEqual([child["id"] for child in tree[0]["children"][0]["children"]], ["c4"])
        self.assertEqual(tree[1]["children"], [])
        self.assertNotIn("children", comments[0])  # 不修改入参
        self.assertEqual(forum.build_comment_tree(None), [])
        self.assertEqual(forum.build_comment_tree([]), [])

    def test_build_comment_tree_cycle_safe(self):
        def flatten(nodes):
            out = []
            for node in nodes:
                out.append(node["id"])
                out.extend(flatten(node["children"]))
            return out

        cycle = [
            {"id": "a", "content": "a", "parent_id": "b"},
            {"id": "b", "content": "b", "parent_id": "a"},
        ]
        tree = forum.build_comment_tree(cycle)
        flat = flatten(tree)
        self.assertEqual(sorted(flat), ["a", "b"])
        self.assertEqual(len(flat), 2)
        self.assertEqual(len(tree), 1)
        self.assertIsNone(tree[0]["parent_id"])

        self_cycle = [{"id": "s", "content": "s", "parent_id": "s"}]
        tree = forum.build_comment_tree(self_cycle)
        self.assertEqual(flatten(tree), ["s"])
        self.assertIsNone(tree[0]["parent_id"])

        mixed = [
            {"id": "root", "content": "root"},
            {"id": "x", "content": "x", "parent_id": "y"},
            {"id": "y", "content": "y", "parent_id": "x"},
            {"id": "z", "content": "z", "parent_id": "root"},
        ]
        tree = forum.build_comment_tree(mixed)
        flat = flatten(tree)
        self.assertEqual(sorted(flat), ["root", "x", "y", "z"])
        self.assertEqual(len(flat), 4)
        self.assertEqual(tree[0]["id"], "root")


# ===========================================================================
# Comments & reply_to_post
# ===========================================================================
class TestCommentsAndReply(ForumTestCase):
    def test_add_forum_comment_legacy_shape(self):
        self.seed_post()
        comment = forum.add_forum_comment("角色1", "post_seed_1", "普通评论")
        self.assertEqual(comment["author"], "self")
        self.assertEqual(comment["npc_name"], "角色1 的小号")
        self.assertEqual(comment["content"], "普通评论")
        self.assertTrue(comment["id"].startswith("comment_"))
        self.assertTrue(TIMESTAMP_RE.match(comment["timestamp"]))
        custom = forum.add_forum_comment("角色1", "post_seed_1", "自定义", author_display_name="小明")
        self.assertEqual(custom["npc_name"], "小明")
        self.assertNotEqual(comment["id"], custom["id"])
        post = forum.get_forum_post("角色1", "post_seed_1")
        self.assertEqual([c["content"] for c in post["comments"]], ["普通评论", "自定义"])
        for bad in ("", "   ", None, "x" * (forum.MAX_COMMENT_LENGTH + 1)):
            with self.assertRaises(ValueError):
                forum.add_forum_comment("角色1", "post_seed_1", bad)
        with self.assertRaises(ValueError):
            forum.add_forum_comment("角色1", "post_seed_1", "x", author_display_name="")
        with self.assertRaises(ValueError):
            forum.add_forum_comment("角色1", "post_seed_1", "x", author_display_name="名" * 51)
        with self.assertRaisesRegex(ValueError, "帖子不存在"):
            forum.add_forum_comment("角色1", "post_missing", "x")

    def test_add_forum_comment_with_parent(self):
        self.seed_post()
        root = forum.add_forum_comment_with_parent("角色1", "post_seed_1", "根评论", "me", "我")
        child = forum.add_forum_comment_with_parent(
            "角色1", "post_seed_1", "子评论", "character", "角色1 的小号", parent_comment_id=root["id"]
        )
        self.assertEqual(root["author"], "me")
        self.assertEqual(root["npc_name"], "我")
        self.assertNotIn("parent_id", root)
        self.assertEqual(child["parent_id"], root["id"])
        self.assertNotEqual(root["id"], child["id"])
        with self.assertRaisesRegex(ValueError, "父评论|评论不存在"):
            forum.add_forum_comment_with_parent(
                "角色1", "post_seed_1", "x", "me", "我", parent_comment_id="comment_missing"
            )
        for bad_author in ("", "   ", None, 123, "x" * 21):
            with self.assertRaises(ValueError):
                forum.add_forum_comment_with_parent("角色1", "post_seed_1", "x", bad_author, "我")
        with self.assertRaises(ValueError):
            forum.add_forum_comment_with_parent("角色1", "post_seed_1", "x", "me", "")
        with self.assertRaises(ValueError):
            forum.add_forum_comment_with_parent("角色1", "post_seed_1", "x", "me", "我", parent_comment_id=object())
        with self.assertRaisesRegex(ValueError, "帖子不存在"):
            forum.add_forum_comment_with_parent("角色1", "post_missing", "x", "me", "我")

    def test_reply_to_post_adds_two_linked_comments(self):
        self.patch_no_ai()
        post = forum.add_forum_post("角色1", "今天去海边吹风了", generate_npcs=False)
        patcher = mock.patch.object(
            forum, "_chat_completion", side_effect=lambda prompt, **kw: "哈哈，确实如此～"
        )
        mocked = patcher.start()
        self.addCleanup(patcher.stop)

        result = forum.reply_to_post("角色1", post["id"], "我也想去海边")
        my_comment = result["my_comment"]
        ai_comment = result["ai_comment"]
        self.assertEqual(result["post_id"], post["id"])
        self.assertEqual(my_comment["author"], "me")
        self.assertEqual(my_comment["npc_name"], "我")
        self.assertEqual(my_comment["content"], "我也想去海边")
        self.assertNotIn("parent_id", my_comment)
        self.assertEqual(ai_comment["author"], "character")
        self.assertEqual(ai_comment["npc_name"], "角色1 的小号")
        self.assertEqual(ai_comment["content"], "哈哈，确实如此～")
        self.assertEqual(ai_comment["parent_id"], my_comment["id"])
        self.assertNotEqual(my_comment["id"], ai_comment["id"])
        self.assertTrue(my_comment["id"].startswith("comment_"))
        self.assertTrue(TIMESTAMP_RE.match(my_comment["timestamp"]))

        stored = forum.get_forum_post("角色1", post["id"])
        self.assertEqual([c["id"] for c in stored["comments"]], [my_comment["id"], ai_comment["id"]])
        tree = forum.build_comment_tree(stored["comments"])
        self.assertEqual([node["id"] for node in tree], [my_comment["id"]])
        self.assertEqual(tree[0]["children"][0]["id"], ai_comment["id"])
        self.assertEqual([p["id"] for p in forum.get_thread_posts("角色1")], [post["id"]])

        # 检查发给 AI 的 prompt 与预算
        self.assertEqual(mocked.call_count, 1)
        call = mocked.call_args
        prompt = call.args[0]
        self.assertIn(CHARACTER_PROMPT, prompt)
        self.assertIn("原始动态：今天去海边吹风了", prompt)
        self.assertIn("用户的话：我也想去海边", prompt)
        self.assertIn("直接输出回复文本", prompt)
        self.assertEqual(call.kwargs["timeout"], 20)
        self.assertLessEqual(call.kwargs["max_tokens"], 120)
        self.assertEqual(call.kwargs["settings"]["base_url"], "https://api.deepseek.com")

    def test_reply_uses_parent_comment(self):
        self.patch_no_ai()
        post = forum.add_forum_post("角色1", "帖子内容", generate_npcs=False)
        root = forum.add_forum_comment("角色1", post["id"], "已有评论")
        patcher = mock.patch.object(forum, "_chat_completion", side_effect=lambda prompt, **kw: "回复你")
        patcher.start()
        self.addCleanup(patcher.stop)
        result = forum.reply_to_post(
            "角色1", post["id"], "回复这条评论", parent_comment_id=root["id"]
        )
        my_comment = result["my_comment"]
        ai_comment = result["ai_comment"]
        self.assertEqual(my_comment["parent_id"], root["id"])
        self.assertEqual(ai_comment["parent_id"], my_comment["id"])
        tree = forum.build_comment_tree(forum.get_forum_post("角色1", post["id"])["comments"])
        self.assertEqual([node["id"] for node in tree], [root["id"]])
        self.assertEqual(tree[0]["children"][0]["id"], my_comment["id"])
        self.assertEqual(tree[0]["children"][0]["children"][0]["id"], ai_comment["id"])

    def test_reply_rejects_missing_post_or_parent_without_ai(self):
        no_ai = self.patch_no_ai()
        with self.assertRaisesRegex(ValueError, "帖子不存在"):
            forum.reply_to_post("角色1", "post_missing", "你好")
        post = forum.add_forum_post("角色1", "种子", generate_npcs=False)
        with self.assertRaisesRegex(ValueError, "评论不存在"):
            forum.reply_to_post("角色1", post["id"], "你好", parent_comment_id="comment_missing")
        self.assertEqual(no_ai.call_count, 0)
        self.assertEqual(forum.get_forum_post("角色1", post["id"])["comments"], [])

    def test_reply_validation(self):
        no_ai = self.patch_no_ai()
        post = forum.add_forum_post("角色1", "种子", generate_npcs=False)
        for bad in ("", "   ", None, 123, "x" * (forum.MAX_COMMENT_LENGTH + 1)):
            with self.subTest(bad=repr(bad)[:30]):
                with self.assertRaises(ValueError):
                    forum.reply_to_post("角色1", post["id"], bad)
        with self.assertRaises(ValueError):
            forum.reply_to_post("角色1", post["id"], "x", parent_comment_id=object())
        with self.assertRaises(ValueError):
            forum.reply_to_post("角色1", None, "x")
        self.assertEqual(no_ai.call_count, 0)
        self.assertEqual(forum.get_forum_post("角色1", post["id"])["comments"], [])

    def test_reply_fallbacks(self):
        self.patch_no_ai()
        post = forum.add_forum_post("角色1", "原始动态内容", generate_npcs=False)
        cases = [
            (forum.AIUnavailableError("no key"), "收到啦～"),
            (forum.AIError("boom"), "了解！"),
            (RuntimeError("unexpected"), "了解！"),
            ("", "收到啦～"),
            ("   ", "收到啦～"),
            ("回复：你好呀", "你好呀"),
            ("回复: 你好呀", "你好呀"),
            ("哈哈\\开心", "哈哈\n开心"),
        ]
        for side_effect, expected in cases:
            with self.subTest(expected=expected, side_effect=side_effect):
                if isinstance(side_effect, BaseException):
                    patcher = mock.patch.object(forum, "_chat_completion", side_effect=side_effect)
                else:
                    patcher = mock.patch.object(forum, "_chat_completion", return_value=side_effect)
                patcher.start()
                try:
                    result = forum.reply_to_post("角色1", post["id"], f"测试-{expected}")
                finally:
                    patcher.stop()
                self.assertEqual(result["ai_comment"]["content"], expected)
                self.assertEqual(result["my_comment"]["content"], f"测试-{expected}")

    def test_reply_works_without_api_key(self):
        # 默认配置没有 API Key：真实 _chat_completion 会在联网前抛 AIUnavailableError，
        # 回复必须仍然写入，AI 回复退化为旧版占位文案。
        post = forum.add_forum_post("角色1", "无 Key 的帖子", generate_npcs=False)
        self.assertFalse(forum.load_config()["DEEPSEEK_API_KEY"])
        result = forum.reply_to_post("角色1", post["id"], "你好呀")
        self.assertEqual(result["my_comment"]["content"], "你好呀")
        self.assertEqual(result["ai_comment"]["content"], "收到啦～")

    def test_reply_requires_character_prompt(self):
        self.patch_no_ai()
        post = forum.add_forum_post("角色1", "种子", generate_npcs=False)
        (self.data_dir / "prompts" / "角色1.md").unlink()
        with self.assertRaisesRegex(ValueError, "找不到角色"):
            forum.reply_to_post("角色1", post["id"], "你好")
        self.assertEqual(forum.get_forum_post("角色1", post["id"])["comments"], [])

    def test_concurrent_replies_no_lost_updates(self):
        self.patch_no_ai()
        post = forum.add_forum_post("角色1", "并发回复测试", generate_npcs=False)
        self.patch_completion(lambda prompt, **kw: "收到收到")

        def work(index):
            return forum.reply_to_post("角色1", post["id"], f"并发回复{index}")

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(work, range(8)))
        self.assertEqual(len(results), 8)
        stored = forum.get_forum_post("角色1", post["id"])
        self.assertEqual(len(stored["comments"]), 16)
        ids = [c["id"] for c in stored["comments"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sum(1 for c in stored["comments"] if c["author"] == "me"), 8)
        self.assertEqual(sum(1 for c in stored["comments"] if c["author"] == "character"), 8)
        me_ids = {c["id"] for c in stored["comments"] if c["author"] == "me"}
        self.assertTrue(
            all(c["parent_id"] in me_ids for c in stored["comments"] if c["author"] == "character")
        )
        tree = forum.build_comment_tree(stored["comments"])
        self.assertEqual(len(tree), 8)


# ===========================================================================
# AI post generation
# ===========================================================================
class TestAIPostGeneration(ForumTestCase):
    def test_generate_forum_post_prompt_and_cleanup(self):
        self.write_config(**_chat_config())
        captured = []

        def fake(prompt, **kwargs):
            captured.append((prompt, kwargs))
            return "内容：今天去海边吹风\\风很大 #日常 [具体的动态内容]"

        self.patch_completion(fake)
        result = forum.generate_forum_post("角色1", use_online=False)
        self.assertEqual(result["should_post"], True)
        self.assertEqual(result["content"], "今天去海边吹风\n风很大 #日常")
        self.assertFalse(result["used_online"])
        self.assertEqual(len(captured), 1)
        prompt, kwargs = captured[0]
        self.assertIn(CHARACTER_PROMPT, prompt)
        self.assertIn("角色设定：", prompt)
        self.assertIn("当前时间：", prompt)
        self.assertIn("内容类型和tag使用：", prompt)
        self.assertIn("不要重复最近发过的内容", prompt)
        self.assertIn('直接输出动态内容，不需要"内容："前缀', prompt)
        self.assertNotIn("今日热点参考", prompt)
        self.assertEqual(kwargs["timeout"], 30)
        settings = kwargs["settings"]
        self.assertEqual(settings["api_key"], "chat-key")
        self.assertEqual(settings["base_url"], "https://chat.example/v1")
        self.assertEqual(settings["model"], "chat-model")
        self.assertEqual(settings["temperature"], 0.7)
        self.assertEqual(settings["max_tokens"], 2000)

    def test_generate_post_includes_recent_posts_avoidance(self):
        self.write_config(**_chat_config())
        self.write_forum_data(
            "角色1",
            {
                "posts": [
                    {"id": "p1", "content": "最近内容1", "timestamp": "2025-01-01 10:00:00"},
                    {"id": "p2", "content": "最近内容2", "timestamp": "2025-01-02 10:00:00"},
                    {"id": "p3", "content": "最近内容3", "timestamp": "2025-01-03 10:00:00"},
                    {"id": "p4", "content": "最近内容4", "timestamp": "2025-01-04 10:00:00"},
                ],
                "npcs": [],
            },
        )
        captured = []
        self.patch_completion(lambda prompt, **kw: (captured.append(prompt), "今天的心情还不错")[1])
        result = forum.generate_forum_post("角色1", use_online=False)
        self.assertTrue(result["should_post"])
        prompt = captured[0]
        self.assertIn("最近发过的内容：", prompt)
        self.assertIn("- 最近内容4", prompt)
        self.assertIn("- 最近内容3", prompt)
        self.assertIn("- 最近内容2", prompt)
        self.assertNotIn("- 最近内容1", prompt)  # 只引用最新 3 条
        self.assertLess(prompt.index("最近内容4"), prompt.index("最近内容3"))
        self.assertLess(prompt.index("最近内容3"), prompt.index("最近内容2"))

    def test_short_reply_means_no_post(self):
        self.write_config(**_chat_config())
        self.patch_completion(lambda prompt, **kw: "嗯")
        result = forum.refresh_forum("角色1", use_online=False)
        self.assertEqual(result, {"has_new_content": False, "message": "暂时没有新的论坛动态"})
        self.assertEqual(forum.get_forum_posts("角色1"), [])
        self.assertFalse(
            (self.data_dir / "forum_data" / "forum_data_角色1.json").exists()
        )

    def test_check_should_post_forum_compat(self):
        self.write_config(**_chat_config())
        self.patch_completion(lambda prompt, **kw: "今天心情很好")
        self.assertEqual(
            forum.check_should_post_forum("角色1", use_online=False), (True, "今天心情很好")
        )

    def test_ai_errors_are_not_masked_by_placeholder_post(self):
        self.write_config(**_chat_config())

        class Boom:
            def __call__(self, prompt, **kwargs):
                raise forum.AIError("上游 500")

        self.patch_completion(Boom())
        with self.assertRaisesRegex(forum.AIError, "上游 500"):
            forum.refresh_forum("角色1", use_online=False)
        self.assertEqual(forum.get_forum_posts("角色1"), [])
        self.assertFalse(
            (self.data_dir / "forum_data" / "forum_data_角色1.json").exists()
        )

    def test_no_api_key_raises_ai_unavailable(self):
        # 不写 config.py → DEFAULTS 中 API Key 为空；真实接缝在联网前抛错
        with self.assertRaises(forum.AIUnavailableError) as ctx:
            forum.refresh_forum("角色1", use_online=False)
        self.assertIn("API Key", str(ctx.exception))
        self.assertEqual(forum.get_forum_posts("角色1"), [])

    def test_missing_prompt_raises_before_ai(self):
        no_ai = self.patch_no_ai()
        with self.assertRaisesRegex(ValueError, "找不到角色"):
            forum.generate_forum_post("不存在的角色", use_online=False)
        with self.assertRaisesRegex(ValueError, "找不到角色"):
            forum.refresh_forum("不存在的角色", use_online=False)
        self.assertEqual(no_ai.call_count, 0)

    def test_invalid_options_raise_before_ai(self):
        no_ai = self.patch_no_ai()
        with self.assertRaises(ValueError):
            forum.generate_forum_post("角色1", use_online="yes")
        for bad in (-0.1, 1.1, "x", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    forum.generate_forum_post("角色1", online_chance=bad)
        self.assertEqual(no_ai.call_count, 0)

    def test_refresh_forum_success_persists_post(self):
        self.write_config(**_chat_config())
        mocked = self.patch_completion(lambda prompt, **kw: "今天去海边吹风了 风很大 #日常")
        result = forum.refresh_forum("角色1", use_online=False)
        self.assertTrue(result["has_new_content"])
        post = result["post"]
        self.assertEqual(post["content"], "今天去海边吹风了 风很大 #日常")
        self.assertTrue(TIMESTAMP_RE.match(post["timestamp"]))
        self.assertTrue(5 <= post["likes"] <= 50)
        self.assertFalse(post["liked_by_me"])
        self.assertEqual(post["comments"], [])
        self.assertEqual(mocked.call_count, 1)  # 未配置 NPC 时不产生额外 AI 调用
        stored = forum.get_forum_posts("角色1")
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["id"], post["id"])
        self.assertEqual(self.read_forum_data("角色1")["posts"][0]["content"], post["content"])

    def test_online_hot_topics_and_settings_routing(self):
        self.write_config(
            **_chat_config(
                ENABLE_ONLINE_API=True,
                ONLINE_API_KEY="online-key",
                ONLINE_BASE_URL="https://online.example/v1",
                ONLINE_MODEL="online-model",
                ONLINE_API_TEMPERATURE=0.5,
                ONLINE_API_MAX_TOKEN=1000,
            )
        )
        calls = []

        def fake(prompt, **kwargs):
            calls.append((prompt, kwargs))
            if "中文互联网主要新闻与热点" in prompt:
                return "热点A\n热点B\n\n热点C\n热点D\n热点E\n热点F"
            return "结合热点A发的动态内容呀"

        self.patch_completion(fake)
        result = forum.generate_forum_post("角色1", use_online=True)
        self.assertTrue(result["should_post"])
        self.assertTrue(result["used_online"])
        self.assertEqual(result["content"], "结合热点A发的动态内容呀")
        self.assertEqual(len(calls), 2)

        online_prompt, online_kwargs = calls[0]
        self.assertIn("中文互联网主要新闻与热点", online_prompt)
        self.assertIn("3-5条", online_prompt)
        self.assertEqual(online_kwargs["timeout"], 20)
        self.assertEqual(online_kwargs["max_tokens"], 300)  # min(1000, 300)
        online_settings = online_kwargs["settings"]
        self.assertEqual(online_settings["api_key"], "online-key")
        self.assertEqual(online_settings["base_url"], "https://online.example/v1")
        self.assertEqual(online_settings["model"], "online-model")
        self.assertEqual(online_settings["temperature"], 0.5)

        post_prompt, post_kwargs = calls[1]
        self.assertIn("今日热点参考", post_prompt)
        self.assertIn("热点A", post_prompt)
        self.assertIn("热点E", post_prompt)
        self.assertNotIn("热点F", post_prompt)  # 只保留前 5 行
        self.assertIn("热点评论", post_prompt)
        self.assertEqual(post_kwargs["timeout"], 30)
        post_settings = post_kwargs["settings"]
        self.assertEqual(post_settings["api_key"], "chat-key")
        self.assertEqual(post_settings["model"], "chat-model")

    def test_online_failure_falls_back_to_local_prompt(self):
        self.write_config(
            **_chat_config(
                ENABLE_ONLINE_API=True,
                ONLINE_API_KEY="online-key",
                ONLINE_BASE_URL="https://online.example/v1",
                ONLINE_MODEL="online-model",
            )
        )
        calls = []

        def fake(prompt, **kwargs):
            calls.append(prompt)
            if "中文互联网主要新闻与热点" in prompt:
                raise forum.AIError("online down")
            return "今天天气不错，出去走走吧"

        self.patch_completion(fake)
        result = forum.generate_forum_post("角色1", use_online=True)
        self.assertTrue(result["should_post"])
        self.assertFalse(result["used_online"])
        self.assertEqual(len(calls), 2)
        self.assertIn("中文互联网主要新闻与热点", calls[0])
        self.assertNotIn("今日热点参考", calls[1])
        self.assertIn("今天天气不错，出去走走吧", result["content"])

    def test_online_chance_controls_attempt(self):
        self.write_config(
            **_chat_config(
                ENABLE_ONLINE_API=True,
                ONLINE_API_KEY="online-key",
                ONLINE_BASE_URL="https://online.example/v1",
                ONLINE_MODEL="online-model",
            )
        )
        calls = []

        def fake(prompt, **kwargs):
            calls.append(prompt)
            if "中文互联网主要新闻与热点" in prompt:
                return "热点A"
            return "一条新的动态内容"

        self.patch_completion(fake)
        always = forum.generate_forum_post("角色1", use_online=None, online_chance=1.0)
        self.assertTrue(always["used_online"])
        self.assertEqual(len(calls), 2)

        calls.clear()
        never = forum.generate_forum_post("角色1", use_online=None, online_chance=0.0)
        self.assertFalse(never["used_online"])
        self.assertEqual(len(calls), 1)
        self.assertNotIn("今日热点参考", calls[0])

    def test_online_disabled_ignores_use_online_true(self):
        self.write_config(**_chat_config())
        calls = []
        self.patch_completion(lambda prompt, **kw: (calls.append(prompt), "不联网也能发动态")[1])
        result = forum.generate_forum_post("角色1", use_online=True)
        self.assertTrue(result["should_post"])
        self.assertFalse(result["used_online"])
        self.assertEqual(len(calls), 1)
        self.assertNotIn("今日热点参考", calls[0])

    def test_forum_custom_model_settings_routing(self):
        self.write_config(
            **_chat_config(
                ENABLE_FORUM_CUSTOM_MODEL=True,
                FORUM_API_KEY="forum-key",
                FORUM_BASE_URL="https://forum.example/v1",
                FORUM_MODEL="forum-model",
                FORUM_TEMPERATURE=0.9,
                FORUM_MAX_TOKEN=800,
            )
        )
        calls = []
        self.patch_completion(lambda prompt, **kw: (calls.append(kw), "论坛自定义模型生成的动态")[1])
        forum.generate_forum_post("角色1", use_online=False)
        settings = calls[0]["settings"]
        self.assertEqual(settings["api_key"], "forum-key")
        self.assertEqual(settings["base_url"], "https://forum.example/v1")
        self.assertEqual(settings["model"], "forum-model")
        self.assertAlmostEqual(settings["temperature"], 0.9)
        self.assertEqual(settings["max_tokens"], 800)

    def test_forum_custom_model_falls_back_to_chat_when_empty(self):
        self.write_config(
            **_chat_config(
                ENABLE_FORUM_CUSTOM_MODEL=True,
                FORUM_API_KEY="",
                FORUM_BASE_URL="",
                FORUM_MODEL="",
            )
        )
        calls = []
        self.patch_completion(lambda prompt, **kw: (calls.append(kw), "回退到主模型的动态")[1])
        forum.generate_forum_post("角色1", use_online=False)
        settings = calls[0]["settings"]
        self.assertEqual(settings["api_key"], "chat-key")
        self.assertEqual(settings["base_url"], "https://chat.example/v1")
        self.assertEqual(settings["model"], "chat-model")


# ===========================================================================
# AI seam itself (openai.OpenAI is patched; no network)
# ===========================================================================
class TestChatCompletionSeam(ForumTestCase):
    def _fake_client(self, content="  模型回复  "):
        client = mock.MagicMock()
        completion = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )
        client.chat.completions.create.return_value = completion
        return client

    def test_success_and_settings(self):
        self.write_config(**_chat_config())
        client = self._fake_client()
        with mock.patch("openai.OpenAI", return_value=client) as ctor:
            text = forum._chat_completion("你好")
        self.assertEqual(text, "模型回复")
        ctor.assert_called_once_with(
            base_url="https://chat.example/v1", api_key="chat-key", timeout=30.0
        )
        create_kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual(create_kwargs["model"], "chat-model")
        self.assertEqual(create_kwargs["messages"], [{"role": "user", "content": "你好"}])
        self.assertEqual(create_kwargs["temperature"], 0.7)
        self.assertEqual(create_kwargs["max_tokens"], 2000)
        self.assertEqual(create_kwargs["timeout"], 30.0)

    def test_overrides(self):
        self.write_config(**_chat_config())
        client = self._fake_client("ok")
        settings = {
            "base_url": "https://override.example/v1",
            "api_key": "override-key",
            "model": "override-model",
            "temperature": 0.2,
            "max_tokens": 999,
        }
        with mock.patch("openai.OpenAI", return_value=client) as ctor:
            text = forum._chat_completion(
                "hi", settings=settings, timeout=5, max_tokens=50, temperature=0.1, model="m2"
            )
        self.assertEqual(text, "ok")
        ctor.assert_called_once_with(
            base_url="https://override.example/v1", api_key="override-key", timeout=5.0
        )
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs["model"], "m2")
        self.assertEqual(kwargs["max_tokens"], 50)
        self.assertAlmostEqual(kwargs["temperature"], 0.1)
        self.assertEqual(kwargs["timeout"], 5.0)

    def test_requires_api_key_before_network(self):
        with mock.patch("openai.OpenAI") as ctor:
            with self.assertRaises(forum.AIUnavailableError):
                forum._chat_completion("hi")
            ctor.assert_not_called()
        with mock.patch("openai.OpenAI") as ctor:
            with self.assertRaises(forum.AIUnavailableError):
                forum._chat_completion(
                    "hi",
                    settings={"base_url": "https://x/v1", "api_key": "", "model": "m"},
                )
            ctor.assert_not_called()
        with self.assertRaises(forum.AIUnavailableError):
            forum._chat_completion(
                "hi", settings={"base_url": "https://x/v1", "api_key": "k", "model": ""}
            )
        with self.assertRaises(forum.AIUnavailableError):
            forum._chat_completion(
                "hi", settings={"base_url": "", "api_key": "k", "model": "m"}
            )
        with self.assertRaises(ValueError):
            forum._chat_completion("")

    def test_api_error_is_wrapped(self):
        self.write_config(**_chat_config())
        client = mock.MagicMock()
        client.chat.completions.create.side_effect = RuntimeError("network down")
        with mock.patch("openai.OpenAI", return_value=client):
            with self.assertRaises(forum.AIError) as ctx:
                forum._chat_completion("hi")
        self.assertNotIsInstance(ctx.exception, forum.AIUnavailableError)
        self.assertIn("network down", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)

    def test_bad_response_is_wrapped(self):
        self.write_config(**_chat_config())
        client = mock.MagicMock()
        client.chat.completions.create.return_value = SimpleNamespace(choices=[])
        with mock.patch("openai.OpenAI", return_value=client):
            with self.assertRaises(forum.AIError):
                forum._chat_completion("hi")
        client = self._fake_client(content=None)
        with mock.patch("openai.OpenAI", return_value=client):
            self.assertEqual(forum._chat_completion("hi"), "")

    def test_missing_openai_dependency(self):
        self.write_config(**_chat_config())
        with mock.patch.dict(sys.modules, {"openai": None}):
            with self.assertRaises(forum.AIUnavailableError):
                forum._chat_completion("hi")

    def test_error_types_are_compatible_with_app_ai(self):
        self.assertTrue(issubclass(forum.AIError, RuntimeError))
        self.assertTrue(issubclass(forum.AIUnavailableError, forum.AIError))
        try:
            from app import ai as app_ai
        except Exception:  # pragma: no cover - app.ai is optional
            self.skipTest("app.ai not importable")
        self.assertTrue(issubclass(forum.AIError, app_ai.AIError))
        self.assertTrue(issubclass(forum.AIUnavailableError, app_ai.AIError))


# ===========================================================================
# Likes feed
# ===========================================================================
class TestLikesFeed(ForumTestCase):
    def test_generate_likes_feed_items_parses_lines(self):
        self.write_config(**_chat_config())
        captured = []

        def fake(prompt, **kwargs):
            captured.append((prompt, kwargs))
            return (
                "小明 - 今天的晚霞真好看 #日常\n"
                "博主B - 好想去看海\n"
                "- 缺作者\n"
                "第四行应忽略\n"
                "第五行"
            )

        self.patch_completion(fake)
        items = forum.generate_likes_feed_items(
            "角色1", use_online=False, rng=random.Random(0)
        )
        self.assertEqual(len(items), 3)
        self.assertEqual([item["author"] for item in items], ["小明", "博主B", "博主"])
        self.assertEqual(
            [item["content"] for item in items],
            ["今天的晚霞真好看 #日常", "好想去看海", "缺作者"],
        )
        for item in items:
            self.assertTrue(FEED_TIMESTAMP_RE.match(item["timestamp"]))
            self.assertTrue(20 <= item["likes"] <= 500)
            self.assertTrue(0 <= item["replies"] <= 120)
            self.assertNotIn("id", item)  # id 在 refresh 落盘时生成
        prompt, kwargs = captured[0]
        self.assertIn(CHARACTER_PROMPT, prompt)
        self.assertIn("仅输出三行内容", prompt)
        self.assertIn("如果具备联网能力", prompt)
        self.assertNotIn("今日热点（仅作参考", prompt)
        self.assertEqual(kwargs["timeout"], 25)
        self.assertEqual(kwargs["max_tokens"], 400)
        self.assertEqual(kwargs["settings"]["api_key"], "chat-key")

    def test_generate_likes_feed_items_fallback_single_line(self):
        self.write_config(**_chat_config())
        self.patch_completion(lambda prompt, **kw: "只有一行没有作者分隔符")
        items = forum.generate_likes_feed_items("角色1", use_online=False)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["author"], "博主")
        self.assertEqual(items[0]["content"], "只有一行没有作者分隔符")

    def test_generate_likes_feed_items_clean_backslash_and_author_len(self):
        self.write_config(**_chat_config())
        long_author = "作" * 30
        self.patch_completion(
            lambda prompt, **kw: f"{long_author} - 内容\\带反斜线 #tag\nA-B\nC - -多横线"
        )
        items = forum.generate_likes_feed_items("角色1", use_online=False)
        self.assertEqual(len(items[0]["author"]), 20)
        self.assertEqual(items[0]["content"], "内容带反斜线 #tag")
        self.assertEqual((items[1]["author"], items[1]["content"]), ("A", "B"))
        self.assertEqual((items[2]["author"], items[2]["content"]), ("C", "-多横线"))

    def test_generate_likes_feed_items_requires_prompt_and_key(self):
        with mock.patch.object(forum, "_chat_completion") as mocked:
            with self.assertRaisesRegex(ValueError, "找不到角色"):
                forum.generate_likes_feed_items("不存在的角色")
            mocked.assert_not_called()
        # 默认无 Key：真实接缝在联网前抛 AIUnavailableError
        with self.assertRaises(forum.AIUnavailableError):
            forum.generate_likes_feed_items("角色1")

    def test_empty_ai_reply_raises(self):
        self.write_config(**_chat_config())
        self.patch_completion(lambda prompt, **kw: "   ")
        with self.assertRaisesRegex(forum.AIError, "空内容"):
            forum.generate_likes_feed_items("角色1", use_online=False)
        with self.assertRaisesRegex(forum.AIError, "空内容"):
            forum.refresh_likes_feed("角色1", use_online=False)
        self.assertEqual(forum.get_likes_feed("角色1"), [])

    def test_ai_error_propagates_for_likes_feed(self):
        self.write_config(**_chat_config())

        def boom(prompt, **kw):
            raise forum.AIError("feed down")

        self.patch_completion(boom)
        with self.assertRaisesRegex(forum.AIError, "feed down"):
            forum.refresh_likes_feed("角色1", use_online=False)
        self.assertEqual(forum.get_likes_feed("角色1"), [])

    def test_refresh_likes_feed_persists_sorts_and_unique_ids(self):
        self.write_config(**_chat_config())
        self.write_forum_data(
            "角色1",
            {
                "posts": [],
                "npcs": [],
                "liked_feed": [
                    {
                        "id": "liked_old",
                        "author": "旧博主",
                        "content": "旧喜欢",
                        "timestamp": "2025-01-01 08:00",
                        "likes": 5,
                        "replies": 1,
                    }
                ],
            },
        )
        self.patch_completion(lambda prompt, **kw: "A - 第一条\nB - 第二条")
        first = forum.refresh_likes_feed("角色1", use_online=False, rng=random.Random(1))
        self.assertTrue(first["has_new_content"])
        self.assertEqual(len(first["items"]), 2)
        for item in first["items"]:
            self.assertTrue(item["id"].startswith("liked_"))
            self.assertIn("likes", item)
            self.assertIn("replies", item)
            self.assertTrue(FEED_TIMESTAMP_RE.match(item["timestamp"]))
        second = forum.refresh_likes_feed("角色1", use_online=False, rng=random.Random(2))
        self.assertEqual(len(second["items"]), 2)

        feed = forum.get_likes_feed("角色1")
        self.assertEqual(len(feed), 5)
        ids = [item["id"] for item in feed]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(feed[-1]["id"], "liked_old")  # 旧数据排在最后
        all_new_ids = {item["id"] for item in first["items"] + second["items"]}
        self.assertEqual({item["id"] for item in feed[:-1]}, all_new_ids)
        on_disk = self.read_forum_data("角色1")["liked_feed"]
        self.assertEqual(len(on_disk), 5)

    def test_refresh_likes_feed_online_routing(self):
        self.write_config(
            **_chat_config(
                ENABLE_ONLINE_API=True,
                ONLINE_API_KEY="online-key",
                ONLINE_BASE_URL="https://online.example/v1",
                ONLINE_MODEL="online-model",
                ONLINE_API_MAX_TOKEN=1000,
            )
        )
        calls = []

        def fake(prompt, **kwargs):
            calls.append((prompt, kwargs))
            if "中文互联网主要新闻与热点" in prompt:
                return "热点1\n热点2"
            return "A - 内容一\nB - 内容二"

        self.patch_completion(fake)
        result = forum.refresh_likes_feed("角色1")  # None → 跟随 ENABLE_ONLINE_API
        self.assertTrue(result["has_new_content"])
        self.assertEqual(len(calls), 2)
        online_prompt, online_kwargs = calls[0]
        self.assertIn("5-8条", online_prompt)
        self.assertEqual(online_kwargs["timeout"], 20)
        self.assertEqual(online_kwargs["max_tokens"], 500)
        self.assertEqual(online_kwargs["settings"]["api_key"], "online-key")
        self.assertEqual(online_kwargs["settings"]["model"], "online-model")
        feed_prompt, feed_kwargs = calls[1]
        self.assertIn("今日热点（仅作参考", feed_prompt)
        self.assertIn("热点1", feed_prompt)
        self.assertEqual(feed_kwargs["settings"]["api_key"], "chat-key")

        calls.clear()
        forum.refresh_likes_feed("角色1", use_online=False)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("中文互联网主要新闻与热点", calls[0][0])
        self.assertNotIn("今日热点（仅作参考", calls[0][0])

    def test_refresh_likes_feed_online_failure_falls_back(self):
        self.write_config(
            **_chat_config(
                ENABLE_ONLINE_API=True,
                ONLINE_API_KEY="online-key",
                ONLINE_BASE_URL="https://online.example/v1",
                ONLINE_MODEL="online-model",
            )
        )
        calls = []

        def fake(prompt, **kwargs):
            calls.append(prompt)
            if "中文互联网主要新闻与热点" in prompt:
                raise forum.AIError("online down")
            return "A - 依然能生成"

        self.patch_completion(fake)
        result = forum.refresh_likes_feed("角色1")
        self.assertTrue(result["has_new_content"])
        self.assertEqual(len(calls), 2)
        self.assertNotIn("今日热点（仅作参考", calls[1])

    def test_refresh_likes_feed_use_online_validation(self):
        with self.assertRaises(ValueError):
            forum.refresh_likes_feed("角色1", use_online="yes")

    def test_delete_likes_feed_item(self):
        self.write_forum_data(
            "角色1",
            {
                "posts": [],
                "npcs": [],
                "liked_feed": [
                    {"id": "liked_1", "author": "A", "content": "一", "timestamp": "2025-01-01 10:00", "likes": 1, "replies": 0},
                    {"id": "liked_2", "author": "B", "content": "二", "timestamp": "2025-01-02 10:00", "likes": 2, "replies": 0},
                ],
            },
        )
        result = forum.delete_likes_feed_item("角色1", "liked_1")
        self.assertEqual(result, {"message": "已移除", "item_id": "liked_1"})
        self.assertEqual([item["id"] for item in forum.get_likes_feed("角色1")], ["liked_2"])
        with self.assertRaisesRegex(ValueError, "未找到该喜欢项"):
            forum.delete_likes_feed_item("角色1", "liked_1")
        for bad in (None, "", "  ", True):
            with self.assertRaises(ValueError):
                forum.delete_likes_feed_item("角色1", bad)

    def test_delete_normalized_legacy_likes_item(self):
        self.write_forum_data(
            "角色1",
            {
                "posts": [],
                "npcs": [],
                "liked_feed": [{"author": "A", "content": "旧喜欢", "timestamp": "2025-01-01 10:00"}],
            },
        )
        feed = forum.get_likes_feed("角色1")
        self.assertEqual(feed[0]["id"], "liked_legacy_1")
        forum.delete_likes_feed_item("角色1", "liked_legacy_1")
        self.assertEqual(forum.get_likes_feed("角色1"), [])


# ===========================================================================
# Avatars
# ===========================================================================
class TestAvatars(ForumTestCase):
    def test_get_avatar_missing(self):
        self.assertEqual(
            forum.get_avatar("角色1"),
            {
                "exists": False,
                "character": "角色1",
                "filename": None,
                "path": None,
                "mime_type": None,
            },
        )
        self.assertIsNone(forum.avatar_path("角色1"))

    def test_upload_png_and_get(self):
        result = forum.upload_avatar("角色1", data=PNG_BYTES, filename="photo.png")
        self.assertEqual(result["message"], "头像上传成功")
        self.assertEqual(result["character"], "角色1")
        self.assertEqual(result["filename"], "角色1_avatar.png")
        self.assertEqual(result["mime_type"], "image/png")
        self.assertEqual(result["size"], len(PNG_BYTES))
        target = Path(result["path"])
        self.assertEqual(target, self.data_dir / "forum_data" / "avatar" / "角色1_avatar.png")
        self.assertInsideDataDir(target)
        self.assertEqual(target.read_bytes(), PNG_BYTES)
        self.assertEqual(forum.avatar_path("角色1"), target)
        info = forum.get_avatar("角色1")
        self.assertEqual(
            info,
            {
                "exists": True,
                "character": "角色1",
                "filename": "角色1_avatar.png",
                "path": str(target),
                "mime_type": "image/png",
            },
        )
        self.assertEqual(list(target.parent.glob("*.tmp")), [])

    def test_upload_replaces_old_extension(self):
        forum.upload_avatar("角色1", data=PNG_BYTES, filename="a.png")
        second = forum.upload_avatar("角色1", data=JPEG_BYTES, filename="b.jpg")
        self.assertEqual(second["filename"], "角色1_avatar.jpg")
        avatar_dir = self.data_dir / "forum_data" / "avatar"
        self.assertEqual(
            sorted(p.name for p in avatar_dir.glob("角色1_avatar.*")), ["角色1_avatar.jpg"]
        )
        self.assertEqual(forum.avatar_path("角色1").read_bytes(), JPEG_BYTES)
        info = forum.get_avatar("角色1")
        self.assertEqual(info["mime_type"], "image/jpeg")

    def test_upload_source_path(self):
        source = self.root / "my photo.PNG"
        source.write_bytes(PNG_BYTES)
        result = forum.upload_avatar("角色1", source_path=source)
        self.assertEqual(result["filename"], "角色1_avatar.png")
        self.assertEqual(Path(result["path"]).read_bytes(), PNG_BYTES)
        self.assertTrue(source.exists())
        # 允许同时指定 filename 来覆盖源文件扩展名
        result2 = forum.upload_avatar("Alice", source_path=source, filename="alice.gif")
        self.assertEqual(result2["filename"], "Alice_avatar.png")  # 以实际内容为准
        self.assertEqual(forum.get_avatar("Alice")["mime_type"], "image/png")

    def test_upload_detects_actual_format(self):
        result = forum.upload_avatar("角色1", data=PNG_BYTES, filename="misnamed.jpg")
        self.assertEqual(result["filename"], "角色1_avatar.png")
        self.assertEqual(result["mime_type"], "image/png")
        self.assertEqual(forum.get_avatar("角色1")["filename"], "角色1_avatar.png")
        jpeg = forum.upload_avatar("角色1", data=JPEG_BYTES, filename="x.jpeg")
        self.assertEqual(jpeg["filename"], "角色1_avatar.jpg")
        self.assertEqual(jpeg["mime_type"], "image/jpeg")

    def test_upload_gif_and_webp(self):
        gif = forum.upload_avatar("角色1", data=GIF_BYTES, filename="a.gif")
        self.assertEqual(gif["filename"], "角色1_avatar.gif")
        self.assertEqual(gif["mime_type"], "image/gif")
        webp = forum.upload_avatar("角色1", data=WEBP_BYTES, filename="a.webp")
        self.assertEqual(webp["filename"], "角色1_avatar.webp")
        self.assertEqual(webp["mime_type"], "image/webp")
        avatar_dir = self.data_dir / "forum_data" / "avatar"
        self.assertEqual(
            sorted(p.name for p in avatar_dir.glob("角色1_avatar.*")), ["角色1_avatar.webp"]
        )

    def test_upload_validation_errors(self):
        source = self.root / "empty.png"
        source.write_bytes(b"")
        cases = [
            lambda: forum.upload_avatar("角色1"),
            lambda: forum.upload_avatar("角色1", data=PNG_BYTES, source_path=source),
            lambda: forum.upload_avatar("角色1", data="not-bytes", filename="a.png"),
            lambda: forum.upload_avatar("角色1", data=b"", filename="a.png"),
            lambda: forum.upload_avatar("角色1", data=PNG_BYTES, filename=None),
            lambda: forum.upload_avatar("角色1", data=PNG_BYTES, filename="a.bmp"),
            lambda: forum.upload_avatar("角色1", data=PNG_BYTES, filename="avatar"),
            lambda: forum.upload_avatar("角色1", data=PNG_BYTES, filename=123),
            lambda: forum.upload_avatar("角色1", data=b"not an image", filename="a.png"),
            lambda: forum.upload_avatar("角色1", source_path=self.root / "missing.png"),
            lambda: forum.upload_avatar("角色1", source_path=source),
            lambda: forum.upload_avatar("角色1", source_path=self.data_dir),
            lambda: forum.upload_avatar("角色1", data=PNG_BYTES, filename="a.png", max_bytes=0),
        ]
        for index, call in enumerate(cases):
            with self.subTest(index=index):
                with self.assertRaises(ValueError):
                    call()
        self.assertIsNone(forum.avatar_path("角色1"))
        self.assertEqual(forum.get_avatar("角色1")["exists"], False)

    def test_upload_too_large(self):
        big = PNG_BYTES + b"0" * (5 * 1024 * 1024)
        with self.assertRaisesRegex(ValueError, "5MB"):
            forum.upload_avatar("角色1", data=big, filename="big.png")
        self.assertIsNone(forum.avatar_path("角色1"))
        with self.assertRaisesRegex(ValueError, "10 字节"):
            forum.upload_avatar("角色1", data=PNG_BYTES, filename="a.png", max_bytes=10)
        self.assertIsNone(forum.avatar_path("角色1"))
        source = self.root / "big.png"
        source.write_bytes(big)
        with self.assertRaisesRegex(ValueError, "5MB"):
            forum.upload_avatar("角色1", source_path=source)

    def test_delete_avatar(self):
        with self.assertRaisesRegex(ValueError, "头像不存在"):
            forum.delete_avatar("角色1")
        forum.upload_avatar("角色1", data=PNG_BYTES, filename="a.png")
        result = forum.delete_avatar("角色1")
        self.assertEqual(result, {"message": "头像删除成功", "character": "角色1"})
        self.assertFalse(forum.get_avatar("角色1")["exists"])
        self.assertIsNone(forum.avatar_path("角色1"))
        with self.assertRaisesRegex(ValueError, "头像不存在"):
            forum.delete_avatar("角色1")

    def test_avatar_works_for_unknown_safe_character(self):
        result = forum.upload_avatar("未知角色", data=WEBP_BYTES, filename="x.webp")
        self.assertEqual(result["filename"], "未知角色_avatar.webp")
        self.assertTrue(forum.get_avatar("未知角色")["exists"])
        forum.delete_avatar("未知角色")
        self.assertFalse(forum.get_avatar("未知角色")["exists"])

    def test_avatar_rejects_traversal_names(self):
        for bad in ("../evil", "a/b", "..\\evil", ".hidden"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    forum.upload_avatar(bad, data=PNG_BYTES, filename="a.png")
                with self.assertRaises(ValueError):
                    forum.get_avatar(bad)
        self.assertEqual(list((self.root / "data" / "forum_data" / "avatar").glob("*")), [])


# ===========================================================================
# Character rename migration (called by app.prompts.rename_prompt)
# ===========================================================================
class TestRenameCharacter(ForumTestCase):
    def test_rename_migrates_data_and_avatar(self):
        self.patch_no_ai()
        first = forum.add_forum_post("角色1", "旧角色帖子", generate_npcs=False)
        forum.toggle_like_forum_post("角色1", first["id"])
        forum.upload_avatar("角色1", data=PNG_BYTES, filename="a.png")
        result = forum.rename_character("角色1", "角色2")
        self.assertEqual(
            result,
            {"renamed": True, "old": "角色1", "new": "角色2", "migrated": ["data", "avatar.png"]},
        )
        self.assertEqual(forum.get_forum_posts("角色1"), [])
        posts = forum.get_forum_posts("角色2")
        self.assertEqual([p["id"] for p in posts], [first["id"]])
        self.assertTrue(posts[0]["liked_by_me"])
        self.assertEqual(forum.get_avatar("角色2")["filename"], "角色2_avatar.png")
        self.assertFalse(forum.get_avatar("角色1")["exists"])
        old_file = self.data_dir / "forum_data" / "forum_data_角色1.json"
        new_file = self.data_dir / "forum_data" / "forum_data_角色2.json"
        self.assertFalse(old_file.exists())
        self.assertTrue(new_file.exists())
        self.assertEqual(
            list((self.data_dir / "forum_data" / "avatar").glob("角色1_avatar.*")), []
        )

    def test_rename_noop_and_missing_source(self):
        result = forum.rename_character("角色1", "角色1")
        self.assertEqual(
            result, {"renamed": False, "old": "角色1", "new": "角色1", "migrated": []}
        )
        result = forum.rename_character("无数据角色", "新名字")
        self.assertFalse(result["renamed"])
        self.assertEqual(result["migrated"], [])
        self.assertFalse(
            (self.data_dir / "forum_data" / "forum_data_新名字.json").exists()
        )

    def test_rename_refuses_to_overwrite_existing_target_data(self):
        self.patch_no_ai()
        forum.add_forum_post("角色1", "旧", generate_npcs=False)
        forum.add_forum_post("角色2", "新", generate_npcs=False)
        with self.assertRaisesRegex(ValueError, "已存在"):
            forum.rename_character("角色1", "角色2")
        self.assertEqual(len(forum.get_forum_posts("角色1")), 1)
        self.assertEqual(len(forum.get_forum_posts("角色2")), 1)

    def test_rename_validates_names(self):
        with self.assertRaises(ValueError):
            forum.rename_character("../x", "角色2")
        with self.assertRaises(ValueError):
            forum.rename_character("角色1", "a/b")
        with self.assertRaises(ValueError):
            forum.rename_character("角色1", "")

    def test_rename_skips_avatar_when_target_has_one(self):
        forum.upload_avatar("角色1", data=PNG_BYTES, filename="a.png")
        forum.upload_avatar("角色2", data=JPEG_BYTES, filename="b.jpg")
        result = forum.rename_character("角色1", "角色2")
        self.assertEqual(result["migrated"], [])  # 无数据文件；目标已有头像 → 跳过
        self.assertEqual(forum.get_avatar("角色2")["filename"], "角色2_avatar.jpg")
        self.assertEqual(forum.get_avatar("角色1")["filename"], "角色1_avatar.png")

    def test_prompts_rename_prompt_migrates_forum_side(self):
        """app.prompts.rename_prompt 会通过 forum.rename_character 迁移数据与头像。"""
        from app import prompts

        self.patch_no_ai()
        post = forum.add_forum_post("角色1", "迁移测试帖子", generate_npcs=False)
        forum.upload_avatar("角色1", data=PNG_BYTES, filename="a.png")
        self.write_config(LISTEN_LIST=[["2", "角色1"]])
        new_name = prompts.rename_prompt("角色1", "角色2")
        self.assertEqual(new_name, "角色2")
        self.assertEqual([p["id"] for p in forum.get_forum_posts("角色2")], [post["id"]])
        self.assertEqual(forum.get_forum_posts("角色1"), [])
        self.assertEqual(forum.get_avatar("角色2")["filename"], "角色2_avatar.png")
        self.assertFalse(forum.get_avatar("角色1")["exists"])
        self.assertFalse((self.data_dir / "prompts" / "角色1.md").exists())
        self.assertTrue((self.data_dir / "prompts" / "角色2.md").exists())


# ===========================================================================
# Misc: no Flask / no real data touched
# ===========================================================================
class TestIsolationAndDependencies(ForumTestCase):
    def test_uses_temp_data_dir(self):
        self.assertInsideDataDir(forum.forum_data_path("角色1"))
        self.assertInsideDataDir(npc.npc_config_path())
        # 快照真实仓库论坛数据目录，确认整套操作没有碰它（不假设它本来为空）
        real_forum = ROOT / "forum_data"
        before = (
            sorted(p.name for p in real_forum.iterdir()) if real_forum.is_dir() else []
        )
        self.write_forum_data("角色1", {"posts": [], "npcs": []})
        self.assertInsideDataDir(self.data_dir / "forum_data" / "forum_data_角色1.json")
        forum.load_forum_data("角色1")
        forum.list_characters()
        after = sorted(p.name for p in real_forum.iterdir()) if real_forum.is_dir() else []
        self.assertEqual(before, after)

    def test_no_flask_or_qt_imported(self):
        # 在干净子进程中验证模块不引入 Flask / PySide6（避免同进程其他测试污染 sys.modules）
        code = (
            "import sys; import app.forum, app.npc; "
            "bad = [m for m in ('flask', 'PySide6') if m in sys.modules]; "
            "assert not bad, bad; print('clean')"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("clean", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
