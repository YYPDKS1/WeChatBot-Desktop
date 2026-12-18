# -*- coding: utf-8 -*-
"""Tests for app.global_memory (cross-chat shared facts).

All tests use a temporary data directory / temporary file path and a fake
``llm_call``; no network or real DeepSeek call is made.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import global_memory as gm  # noqa: E402


class GlobalMemoryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old_env = os.environ.get("WECHATBOT_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_global_memory_test_")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.path = self.tmp / "global_memory.json"
        os.environ["WECHATBOT_DATA_DIR"] = str(self.tmp)
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        if self._old_env is None:
            os.environ.pop("WECHATBOT_DATA_DIR", None)
        else:
            os.environ["WECHATBOT_DATA_DIR"] = self._old_env

    def write_state(self, state) -> Path:
        self.path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return self.path

    def read_raw(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def seed_facts(self, facts, *, updated_at: int = 100) -> None:
        self.write_state({"version": 1, "facts": facts, "updated_at": updated_at})


# ===========================================================================
# Load / save / schema
# ===========================================================================
class TestLoadSave(GlobalMemoryTestCase):
    def test_load_missing_returns_default_without_creating_file(self):
        self.assertEqual(gm.load_global_memory(self.path), {"version": 1, "facts": [], "updated_at": 0})
        self.assertFalse(self.path.exists())
        # 默认路径使用 WECHATBOT_DATA_DIR
        self.assertEqual(gm.load_global_memory(), {"version": 1, "facts": [], "updated_at": 0})
        self.assertFalse((self.tmp / "global_memory.json").exists())
        # 别名
        self.assertEqual(gm.default_state(), gm.default_global_memory())

    def test_save_and_load_roundtrip_preserves_schema(self):
        state = {
            "version": 1,
            "facts": [
                {
                    "id": "f1",
                    "text": "  小明是我大学室友  ",
                    "source": "chatA",
                    "created_at": 100,
                    "updated_at": 200,
                    "importance": 8,
                    "extra_field": "should be dropped",
                }
            ],
            "updated_at": 300,
            "extra_top": "dropped",
        }
        saved = gm.save_global_memory(state, self.path)
        expected = {
            "version": 1,
            "facts": [
                {
                    "id": "f1",
                    "text": "小明是我大学室友",
                    "source": "chatA",
                    "created_at": 100,
                    "updated_at": 200,
                    "importance": 8,
                }
            ],
            "updated_at": 300,
        }
        self.assertEqual(saved, expected)
        self.assertEqual(gm.load_global_memory(self.path), expected)
        self.assertEqual(self.read_raw(), expected)
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])

    def test_save_fills_missing_ids_and_timestamps(self):
        saved = gm.save_global_memory({"facts": [{"text": "新事实"}]}, self.path)
        self.assertEqual(saved["version"], 1)
        self.assertGreater(saved["updated_at"], 0)
        fact = saved["facts"][0]
        self.assertTrue(fact["id"].startswith("gm_"))
        self.assertEqual(fact["text"], "新事实")
        self.assertEqual(fact["source"], "")
        self.assertEqual(fact["importance"], 5)
        self.assertGreater(fact["created_at"], 0)
        self.assertGreaterEqual(fact["updated_at"], fact["created_at"])

    def test_save_normalizes_bad_data(self):
        state = {
            "version": "9",
            "facts": [
                "not-a-fact",
                {"text": "   "},
                {"text": "好事实", "importance": 99, "created_at": "bad", "updated_at": "bad"},
                {"text": "另一条", "importance": -5},
                {"text": "重复ID一", "id": "same"},
                {"text": "重复ID二", "id": "same"},
            ],
            "updated_at": "bad",
        }
        saved = gm.save_global_memory(state, self.path)
        self.assertEqual(saved["version"], 1)
        self.assertGreater(saved["updated_at"], 0)
        facts = saved["facts"]
        self.assertEqual(len(facts), 4)
        self.assertEqual([f["text"] for f in facts], ["好事实", "另一条", "重复ID一", "重复ID二"])
        self.assertEqual(facts[0]["importance"], 10)
        self.assertEqual(facts[1]["importance"], 1)
        self.assertGreater(facts[0]["created_at"], 0)
        self.assertEqual(facts[2]["id"], "same")
        self.assertNotEqual(facts[3]["id"], "same")
        self.assertNotEqual(facts[3]["id"], "")
        self.assertEqual(gm.load_global_memory(self.path), saved)

    def test_save_non_mapping_uses_empty_state(self):
        saved = gm.save_global_memory([], self.path)
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["facts"], [])
        self.assertGreater(saved["updated_at"], 0)
        self.assertEqual(gm.load_global_memory(self.path), saved)


# ===========================================================================
# add / dedupe / secret / prune
# ===========================================================================
class TestAddFacts(GlobalMemoryTestCase):
    def test_add_strings_and_dicts(self):
        added = gm.add_facts(
            [
                "  喜欢  猫  ",
                {"text": "喜欢狗", "importance": 9, "source": "chatB"},
                {"text": "   ", "importance": 8},
                "",
                None,
                123,
                {"text": "喜欢看书", "importance": "7"},
            ],
            source="chatA",
            importance=4,
            path=self.path,
        )
        self.assertEqual(len(added), 3)
        self.assertEqual([f["text"] for f in added], ["喜欢 猫", "喜欢狗", "喜欢看书"])
        self.assertEqual([f["importance"] for f in added], [4, 9, 7])
        self.assertEqual([f["source"] for f in added], ["chatA", "chatB", "chatA"])
        for fact in added:
            self.assertEqual(
                set(fact.keys()),
                {"id", "text", "source", "created_at", "updated_at", "importance"},
            )
            self.assertTrue(fact["id"].startswith("gm_"))
            self.assertIsInstance(fact["importance"], int)
            self.assertGreater(fact["created_at"], 0)
        self.assertEqual(len({f["id"] for f in added}), 3)

        stored = gm.list_facts(self.path)
        self.assertEqual([f["text"] for f in stored], ["喜欢狗", "喜欢看书", "喜欢 猫"])
        self.assertEqual([f["importance"] for f in stored], [9, 7, 4])

    def test_importance_clamped_and_invalid_defaults(self):
        added = gm.add_facts(
            [
                {"text": "零重要度", "importance": 0},
                {"text": "超高重要度", "importance": 99},
                {"text": "字符串重要度", "importance": "8"},
                {"text": "非法重要度", "importance": "bad"},
                {"text": "空重要度", "importance": None},
            ],
            importance=5,
            path=self.path,
        )
        self.assertEqual([f["importance"] for f in added], [1, 10, 8, 5, 5])

    def test_dedupe_casefold_and_merge(self):
        self.seed_facts(
            [
                {
                    "id": "f1",
                    "text": "Hello   World",
                    "source": "chatA",
                    "created_at": 100,
                    "updated_at": 100,
                    "importance": 5,
                }
            ]
        )
        added = gm.add_facts(
            ["  hello   world  ", "HELLO WORLD"], source="chatB", importance=8, path=self.path
        )
        self.assertEqual(added, [])
        facts = gm.load_global_memory(self.path)["facts"]
        self.assertEqual(len(facts), 1)
        fact = facts[0]
        self.assertEqual(fact["id"], "f1")
        self.assertEqual(fact["text"], "Hello World")
        self.assertEqual(fact["created_at"], 100)
        self.assertGreater(fact["updated_at"], 100)
        self.assertEqual(fact["importance"], 8)  # merge 取较大重要度
        self.assertIn("chatA", fact["source"])
        self.assertIn("chatB", fact["source"])

        # 同一批次里的重复项只新增一次
        added2 = gm.add_facts(["  新事实  ", "新事实"], source="batch", path=self.path)
        self.assertEqual([f["text"] for f in added2], ["新事实"])
        texts = [f["text"] for f in gm.list_facts(self.path)]
        self.assertEqual(texts.count("新事实"), 1)

    def test_secret_filter(self):
        items = [
            "我的密码是abc123",
            "验证码 123456",
            "银行卡号 6222020200112233445",
            "身份证号 110101199003071234",
            "password: hunter2",
            "API Key: sk-abcdefghijklmnop",
            "6222020200112233445",
            "11010119900307123X",
            "我的手机号是13800138000",
            "我的生日是5月20日",
            "喜欢喝三分糖奶茶",
            "我住在北京市朝阳区",
        ]
        added = gm.add_facts(items, source="chat", path=self.path)
        texts = [f["text"] for f in added]
        self.assertIn("我的手机号是13800138000", texts)
        self.assertIn("我的生日是5月20日", texts)
        self.assertIn("喜欢喝三分糖奶茶", texts)
        self.assertIn("我住在北京市朝阳区", texts)
        self.assertEqual(len(texts), 4)
        joined = " ".join(f["text"] for f in gm.list_facts(self.path))
        for secret in ("密码", "验证码", "银行卡", "身份证", "hunter2", "sk-abcdef"):
            self.assertNotIn(secret, joined)

    def test_prune_keeps_most_important_and_newest(self):
        self.seed_facts(
            [
                {"id": "low", "text": "低重要度旧事", "source": "", "created_at": 100, "updated_at": 100, "importance": 1},
                {"id": "mid", "text": "中等重要度", "source": "", "created_at": 200, "updated_at": 200, "importance": 5},
                {"id": "high", "text": "高重要度旧事", "source": "", "created_at": 50, "updated_at": 50, "importance": 9},
            ]
        )
        added = gm.add_facts([{"text": "新事实", "importance": 7}], path=self.path, max_facts=3)
        self.assertEqual([f["text"] for f in added], ["新事实"])
        facts = gm.list_facts(self.path)
        self.assertEqual(len(facts), 3)
        self.assertEqual([f["text"] for f in facts], ["高重要度旧事", "新事实", "中等重要度"])
        self.assertNotIn("低重要度旧事", [f["text"] for f in facts])

    def test_prune_same_importance_drops_oldest(self):
        self.seed_facts(
            [
                {"id": "old", "text": "旧同重要", "source": "", "created_at": 100, "updated_at": 100, "importance": 5},
                {"id": "new", "text": "新同重要", "source": "", "created_at": 200, "updated_at": 200, "importance": 5},
            ]
        )
        gm.add_facts([{"text": "新增同重要", "importance": 5}], path=self.path, max_facts=2)
        texts = [f["text"] for f in gm.list_facts(self.path)]
        self.assertEqual(len(texts), 2)
        self.assertNotIn("旧同重要", texts)
        self.assertIn("新同重要", texts)
        self.assertIn("新增同重要", texts)

    def test_default_max_facts_prunes_to_80(self):
        gm.add_facts([f"事实{i:03d}" for i in range(85)], path=self.path)
        facts = gm.list_facts(self.path)
        self.assertEqual(len(facts), gm.DEFAULT_MAX_FACTS)
        self.assertEqual(len(gm.load_global_memory(self.path)["facts"]), 80)

    def test_empty_add_does_not_break(self):
        self.assertEqual(gm.add_facts([], path=self.path), [])
        self.assertEqual(gm.add_facts(None, path=self.path), [])
        self.assertEqual(gm.add_facts("   ", path=self.path), [])
        self.assertEqual(gm.list_facts(self.path), [])


# ===========================================================================
# list / remove / clear
# ===========================================================================
class TestListRemoveClear(GlobalMemoryTestCase):
    def test_list_facts_sorted_and_limited(self):
        self.seed_facts(
            [
                {"id": "a", "text": "重要度5旧", "source": "", "created_at": 10, "updated_at": 10, "importance": 5},
                {"id": "b", "text": "重要度9", "source": "", "created_at": 20, "updated_at": 20, "importance": 9},
                {"id": "c", "text": "重要度5新", "source": "", "created_at": 30, "updated_at": 30, "importance": 5},
                {"id": "d", "text": "重要度1", "source": "", "created_at": 40, "updated_at": 40, "importance": 1},
            ]
        )
        ordered = gm.list_facts(self.path)
        self.assertEqual([f["id"] for f in ordered], ["b", "c", "a", "d"])
        self.assertEqual([f["id"] for f in gm.list_facts(self.path, limit=2)], ["b", "c"])
        self.assertEqual(gm.list_facts(self.path, limit=0), [])
        self.assertEqual(gm.list_facts(self.path, limit="2"), [f for f in ordered[:2]])
        self.assertEqual(len(gm.list_facts(self.path, limit=None)), 4)
        # 返回副本，不污染磁盘状态
        ordered[0]["text"] = "被修改"
        self.assertEqual(gm.list_facts(self.path)[0]["text"], "重要度9")

    def test_remove_fact(self):
        gm.add_facts(["保留事实", "删除事实"], source="s", path=self.path)
        target = [f for f in gm.list_facts(self.path) if f["text"] == "删除事实"][0]
        before = gm.load_global_memory(self.path)["updated_at"]
        self.assertTrue(gm.remove_fact(target["id"], self.path))
        self.assertEqual([f["text"] for f in gm.list_facts(self.path)], ["保留事实"])
        self.assertGreaterEqual(gm.load_global_memory(self.path)["updated_at"], before)
        self.assertFalse(gm.remove_fact(target["id"], self.path))
        self.assertFalse(gm.remove_fact("", self.path))
        self.assertFalse(gm.remove_fact(None, self.path))
        self.assertFalse(gm.remove_fact(123, self.path))
        self.assertEqual(len(gm.list_facts(self.path)), 1)

    def test_clear_global_memory(self):
        gm.add_facts(["事实一", "事实二"], path=self.path)
        cleared = gm.clear_global_memory(self.path)
        self.assertEqual(cleared["version"], 1)
        self.assertEqual(cleared["facts"], [])
        self.assertGreater(cleared["updated_at"], 0)
        self.assertEqual(gm.list_facts(self.path), [])
        self.assertEqual(gm.format_global_memory_for_prompt(self.path), "")
        self.assertEqual(gm.load_global_memory(self.path), cleared)
        # 清空不存在/损坏的文件也安全
        self.path.write_text("{bad", encoding="utf-8")
        cleared2 = gm.clear_global_memory(self.path)
        self.assertEqual(gm.list_facts(self.path), [])
        self.assertGreater(cleared2["updated_at"], 0)


# ===========================================================================
# Formatting for prompts
# ===========================================================================
class TestFormatGlobalMemory(GlobalMemoryTestCase):
    def test_empty_returns_empty_string(self):
        self.assertEqual(gm.format_global_memory_for_prompt(self.path), "")
        self.assertEqual(gm.format_global_memory_for_prompt(self.path, max_facts=0), "")
        self.assertEqual(gm.format_global_memory_for_prompt(self.path, max_chars=0), "")

    def test_header_numbering_and_order(self):
        gm.add_facts(
            [
                {"text": "低优先事实", "importance": 1},
                {"text": "高优先事实", "importance": 9},
                {"text": "中优先事实", "importance": 5},
            ],
            path=self.path,
        )
        text = gm.format_global_memory_for_prompt(self.path)
        self.assertTrue(text.startswith("【全局记忆（跨聊天共享）】\n"))
        self.assertIn("1. 高优先事实", text)
        self.assertIn("2. 中优先事实", text)
        self.assertIn("3. 低优先事实", text)
        self.assertLess(text.index("高优先事实"), text.index("中优先事实"))
        self.assertLess(text.index("中优先事实"), text.index("低优先事实"))

    def test_max_facts_and_max_chars(self):
        gm.add_facts(
            [
                {"text": "重要九", "importance": 9},
                {"text": "重要八", "importance": 8},
                {"text": "重要七", "importance": 7},
            ],
            path=self.path,
        )
        limited = gm.format_global_memory_for_prompt(self.path, max_facts=2)
        self.assertIn("1. 重要九", limited)
        self.assertIn("2. 重要八", limited)
        self.assertNotIn("重要七", limited)

        header = "【全局记忆（跨聊天共享）】"
        short = gm.format_global_memory_for_prompt(self.path, max_chars=40)
        self.assertLessEqual(len(short), 40)
        self.assertTrue(short.startswith(header))

        short2 = gm.format_global_memory_for_prompt(self.path, max_chars=len(header) + 12)
        self.assertLessEqual(len(short2), len(header) + 12)
        self.assertTrue(short2.startswith(header))
        self.assertIn("1. ", short2)

    def test_long_fact_truncated_to_respect_max_chars(self):
        gm.add_facts([{"text": "长" * 200, "importance": 10}], path=self.path)
        text = gm.format_global_memory_for_prompt(self.path, max_chars=40)
        self.assertLessEqual(len(text), 40)
        self.assertTrue(text.startswith("【全局记忆（跨聊天共享）】"))
        self.assertIn("1. ", text)
        self.assertIn("…", text)

    def test_default_path_and_max_facts_none(self):
        gm.add_facts(["默认路径事实"], path=None)
        self.assertTrue((self.tmp / "global_memory.json").exists())
        text = gm.format_global_memory_for_prompt()
        self.assertIn("默认路径事实", text)
        text2 = gm.format_global_memory_for_prompt(max_facts=None, max_chars=None)
        self.assertIn("默认路径事实", text2)


# ===========================================================================
# Extraction prompt building
# ===========================================================================
class TestBuildExtractionMessages(GlobalMemoryTestCase):
    def test_messages_contain_existing_new_and_schema(self):
        existing = [{"text": "小明是角色的大学室友"}, "喜欢猫"]
        new_items = [
            {"chat": "家庭群", "sender": "妈妈", "time": "2026-12-18 09:00", "text": "周末回家吃饭"},
            {"chat": "私聊-小明", "sender": "小明", "time": "2026-12-18 09:05", "text": "约好周六打球"},
            "补充：角色下周三考试",
        ]
        messages = gm.build_extraction_messages(existing, new_items, max_new=3)
        self.assertEqual(len(messages), 2)
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        for message in messages:
            self.assertIsInstance(message["content"], str)
            self.assertTrue(message["content"].strip())
        user = messages[1]["content"]
        system = messages[0]["content"]
        all_text = system + "\n" + user
        for expected in (
            "小明是角色的大学室友",
            "喜欢猫",
            "家庭群",
            "妈妈",
            "2026-12-18 09:00",
            "周末回家吃饭",
            "私聊-小明",
            "约好周六打球",
            "补充：角色下周三考试",
        ):
            self.assertIn(expected, all_text)
        for expected in ("JSON", "importance", "text", "3", "密码", "验证码", "银行卡", "身份证"):
            self.assertIn(expected, all_text)
        self.assertIn("最多输出 3 条", system)
        self.assertIn("最多 3 条", user)
        self.assertIn("人物", system)
        self.assertIn("关系", system)
        self.assertIn("偏好", system)
        self.assertIn("承诺", system)
        self.assertIn("重要日期", system)
        self.assertIn("不要重复", user)

    def test_existing_can_be_state_dict_and_new_can_be_mapping(self):
        messages = gm.build_extraction_messages(
            {"facts": [{"text": "已有事实A"}]},
            {"chat": "群聊", "sender": "朋友", "time": "10:00", "text": "新消息B"},
        )
        all_text = "\n".join(m["content"] for m in messages)
        self.assertIn("已有事实A", all_text)
        self.assertIn("新消息B", all_text)
        self.assertIn("群聊", all_text)
        self.assertIn("朋友", all_text)

    def test_empty_inputs_still_produce_valid_messages(self):
        messages = gm.build_extraction_messages([], [])
        self.assertEqual(len(messages), 2)
        all_text = "\n".join(m["content"] for m in messages)
        self.assertIn("5", all_text)  # 默认 max_new=5
        self.assertEqual([m["role"] for m in messages], ["system", "user"])

    def test_max_new_is_clamped(self):
        messages = gm.build_extraction_messages([], ["内容"], max_new=999)
        joined = "\n".join(m["content"] for m in messages)
        self.assertIn("最多 10 条", joined)
        messages0 = gm.build_extraction_messages([], ["内容"], max_new=0)
        joined0 = "\n".join(m["content"] for m in messages0)
        self.assertIn("最多 1 条", joined0)


# ===========================================================================
# Parsing model output
# ===========================================================================
class TestParseExtractedFacts(GlobalMemoryTestCase):
    def test_plain_json_array_normalizes_and_caps(self):
        text = json.dumps(
            [
                {"text": "  小明  是室友 ", "importance": 8},
                {"text": "喜欢猫", "importance": 99},
                {"text": "喜欢猫", "importance": 3},
                {"text": "   ", "importance": 4},
                {"text": "我的密码是 abc123", "importance": 6},
                {"importance": 7},
                {"text": "喜欢看海"},
                {"text": "重要度字符串", "importance": "6"},
                {"text": "重要度非法", "importance": "high"},
            ],
            ensure_ascii=False,
        )
        facts = gm.parse_extracted_facts(text)
        self.assertEqual(
            facts,
            [
                {"text": "小明 是室友", "importance": 8},
                {"text": "喜欢猫", "importance": 10},
                {"text": "喜欢看海", "importance": 5},
                {"text": "重要度字符串", "importance": 6},
                {"text": "重要度非法", "importance": 5},
            ],
        )
        for fact in facts:
            self.assertEqual(set(fact.keys()), {"text", "importance"})
            self.assertIsInstance(fact["importance"], int)
            self.assertGreaterEqual(fact["importance"], 1)
            self.assertLessEqual(fact["importance"], 10)

    def test_json_variants_fenced_wrapped_prose_and_trailing_comma(self):
        variants = [
            '```json\n[{"text": "喜欢猫", "importance": 7}]\n```',
            '```\n{"facts": [{"text": "喜欢猫", "importance": 7}]}\n```',
            '{"facts": [{"text": "喜欢猫", "importance": 7}]}',
            '以下是提取结果：\n[{"text": "喜欢猫", "importance": 7}]\n希望有帮助。',
            '[{"text": "喜欢猫", "importance": 7},]',
            '```json\n[{"text": "喜欢猫", "importance": 7,},]\n```',
        ]
        for text in variants:
            with self.subTest(text=text[:30]):
                self.assertEqual(
                    gm.parse_extracted_facts(text),
                    [{"text": "喜欢猫", "importance": 7}],
                )

    def test_direct_python_values(self):
        self.assertEqual(
            gm.parse_extracted_facts({"facts": [{"text": "直接字典", "importance": 4}]}),
            [{"text": "直接字典", "importance": 4}],
        )
        self.assertEqual(
            gm.parse_extracted_facts([{"text": "直接列表"}]),
            [{"text": "直接列表", "importance": 5}],
        )
        self.assertEqual(gm.parse_extracted_facts([{"text": "A", "importance": 3}, "B"]), [
            {"text": "A", "importance": 3},
            {"text": "B", "importance": 5},
        ])

    def test_cap_at_ten(self):
        raw = [{"text": f"事实{i}", "importance": 5} for i in range(15)]
        facts = gm.parse_extracted_facts(json.dumps(raw, ensure_ascii=False))
        self.assertEqual(len(facts), 10)
        self.assertEqual([f["text"] for f in facts], [f"事实{i}" for i in range(10)])

    def test_broken_json_rescued_by_regex(self):
        text = '[{"text": "喜欢猫", "importance": 8}, {"text": "喜欢狗", "importance": 6}, {"text": "喜欢看'
        facts = gm.parse_extracted_facts(text)
        self.assertEqual(facts[:2], [
            {"text": "喜欢猫", "importance": 8},
            {"text": "喜欢狗", "importance": 6},
        ])
        self.assertEqual(len(facts), 2)

    def test_fallback_lines(self):
        text = "- 喜欢猫\n- 喜欢狗\n2. 喜欢看书\n事实：喜欢旅行\n喜欢跑步 | 9\n\n  "
        facts = gm.parse_extracted_facts(text)
        self.assertEqual(
            facts,
            [
                {"text": "喜欢猫", "importance": 5},
                {"text": "喜欢狗", "importance": 5},
                {"text": "喜欢看书", "importance": 5},
                {"text": "喜欢旅行", "importance": 5},
                {"text": "喜欢跑步", "importance": 9},
            ],
        )

    def test_empty_and_unusable_inputs(self):
        for text in (None, "", "   ", "[]", {"foo": "bar"}, '{"foo": "bar"}', 123):
            with self.subTest(text=text):
                facts = gm.parse_extracted_facts(text)
                self.assertEqual(facts, [])
        self.assertEqual(
            gm.parse_extracted_facts("以下是提取结果：\n- 喜欢猫"),
            [{"text": "喜欢猫", "importance": 5}],
        )

    def test_secrets_filtered_by_parser(self):
        raw = [
            {"text": "正常事实", "importance": 5},
            {"text": "银行卡号 6222020200112233445", "importance": 8},
        ]
        self.assertEqual(
            gm.parse_extracted_facts(json.dumps(raw, ensure_ascii=False)),
            [{"text": "正常事实", "importance": 5}],
        )


# ===========================================================================
# Robustness / concurrency / default path
# ===========================================================================
class TestRobustness(GlobalMemoryTestCase):
    def test_corrupt_file_tolerated_and_repaired(self):
        for raw in ("{not json", "[]", '{"facts": "nope"}', '{"facts": [1, null, "x"]}'):
            with self.subTest(raw=raw):
                self.path.write_text(raw, encoding="utf-8")
                state = gm.load_global_memory(self.path)
                self.assertEqual(state["version"], 1)
                self.assertEqual(state["facts"], [])
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(gm.remove_fact("missing", self.path), False)
        added = gm.add_facts(["损坏后新增"], path=self.path)
        self.assertEqual([f["text"] for f in added], ["损坏后新增"])
        self.assertEqual([f["text"] for f in gm.list_facts(self.path)], ["损坏后新增"])
        self.assertEqual(self.read_raw()["facts"][0]["text"], "损坏后新增")

    def test_malformed_facts_are_normalized(self):
        self.write_state(
            {
                "version": 7,
                "updated_at": "bad",
                "facts": [
                    {"id": "", "text": "缺ID", "importance": "20"},
                    {"id": "dup", "text": "重复一", "created_at": "x", "updated_at": -5},
                    {"id": "dup", "text": "重复二", "importance": True},
                    {"id": 123, "text": "数字ID", "source": 456},
                    {"text": "缺少所有字段"},
                    {"text": "   ", "importance": 9},
                ],
            }
        )
        state = gm.load_global_memory(self.path)
        self.assertEqual(state["version"], 1)
        self.assertEqual(state["updated_at"], 0)
        facts = state["facts"]
        self.assertEqual([f["text"] for f in facts], ["缺ID", "重复一", "重复二", "数字ID", "缺少所有字段"])
        self.assertEqual(facts[0]["importance"], 10)
        self.assertNotEqual(facts[0]["id"], "")
        self.assertEqual(facts[1]["id"], "dup")
        self.assertNotEqual(facts[2]["id"], "dup")
        self.assertEqual(facts[2]["importance"], 5)  # bool 视为非法 → 默认 5
        self.assertEqual(facts[3]["id"], "123")
        self.assertEqual(facts[3]["source"], "456")
        self.assertEqual(facts[1]["created_at"], facts[1]["updated_at"])
        self.assertEqual(len({f["id"] for f in facts}), len(facts))

    def test_concurrent_add_facts_no_lost_updates(self):
        def work(index):
            return gm.add_facts([f"并发事实{index}"], source="threads", path=self.path)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(work, range(20)))
        self.assertEqual(sum(len(r) for r in results), 20)
        facts = gm.list_facts(self.path)
        self.assertEqual(len(facts), 20)
        self.assertEqual({f["text"] for f in facts}, {f"并发事实{i}" for i in range(20)})
        self.assertEqual(len({f["id"] for f in facts}), 20)

    def test_concurrent_duplicate_adds_collapse(self):
        def work(_):
            return gm.add_facts(["重复并发事实"], source="threads", path=self.path)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(work, range(6)))
        facts = gm.list_facts(self.path)
        self.assertEqual([f["text"] for f in facts], ["重复并发事实"])
        self.assertIn("threads", facts[0]["source"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
