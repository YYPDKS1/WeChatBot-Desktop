# -*- coding: utf-8 -*-
"""Tests for app.life (daily life simulation / "活人感" state).

All tests use a temporary data dir / explicit path and a fake ``llm_call``; no
network or real DeepSeek call is made.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import life  # noqa: E402

NOW = datetime(2026, 12, 18, 12, 30)
TODAY = "2026-12-18"
WEEKDAY = life.WEEKDAYS[NOW.weekday()]  # 2026-12-18 是星期五

CUSTOM_BLOCKS = [
    {"start": "00:00", "end": "07:00", "activity": "睡觉", "mood": "困", "location": "卧室"},
    {"start": "07:00", "end": "09:00", "activity": "早餐和通勤", "mood": "清醒", "location": "路上"},
    {"start": "09:00", "end": "12:00", "activity": "在图书馆复习", "mood": "专注", "location": "图书馆"},
    {"start": "12:00", "end": "14:00", "activity": "午饭和休息", "mood": "放松", "location": "食堂"},
    {"start": "14:00", "end": "18:00", "activity": "上课", "mood": "认真", "location": "教室"},
    {"start": "18:00", "end": "23:00", "activity": "晚饭和自由时间", "mood": "轻松", "location": "宿舍"},
    {"start": "23:00", "end": "24:00", "activity": "准备睡觉", "mood": "困", "location": "卧室"},
]
CUSTOM_EVENTS = [
    {"time": "07:40", "text": "早餐吃了豆浆油条"},
    {"time": "10:20", "text": "图书馆靠窗的位置很舒服"},
    {"time": "12:30", "text": "午饭点了番茄牛腩饭"},
    {"time": "19:00", "text": "和室友去操场散步"},
]


def custom_plan_json() -> str:
    return json.dumps(
        {"blocks": CUSTOM_BLOCKS, "events": CUSTOM_EVENTS}, ensure_ascii=False
    )


class LifeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old_env = os.environ.get("WECHATBOT_DATA_DIR")
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_life_test_")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.path = self.tmp / "life_state.json"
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

    def seed_today_state(self, *, plan, events, date_str=TODAY, current=None, persona="林知夏"):
        state = {
            "version": 1,
            "date": date_str,
            "persona": persona,
            "plan": plan,
            "events": events,
            "current": current or {},
            "generated_at": 100,
            "updated_at": 100,
        }
        return self.write_state(state)


# ===========================================================================
# State persistence / default plan
# ===========================================================================
class TestLifeState(LifeTestCase):
    def test_load_missing_returns_default_without_creating_file(self):
        expected = {
            "version": 1,
            "date": "",
            "persona": "",
            "plan": [],
            "events": [],
            "current": {},
            "generated_at": 0,
            "updated_at": 0,
        }
        self.assertEqual(life.load_life_state(self.path), expected)
        self.assertFalse(self.path.exists())
        self.assertEqual(life.load_life_state(), expected)
        self.assertFalse((self.tmp / "life_state.json").exists())
        self.assertEqual(life.default_state(), life.default_life_state())

    def test_save_load_roundtrip(self):
        state = {
            "version": 1,
            "date": TODAY,
            "persona": "林知夏，大学生",
            "plan": CUSTOM_BLOCKS,
            "events": CUSTOM_EVENTS,
            "current": {
                **CUSTOM_BLOCKS[3],
                "event": {"time": "12:30", "text": "午饭点了番茄牛腩饭", "recent": True},
            },
            "generated_at": 100,
            "updated_at": 200,
        }
        saved = life.save_life_state(state, self.path)
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["date"], TODAY)
        self.assertEqual(saved["persona"], "林知夏，大学生")
        self.assertEqual(saved["plan"], CUSTOM_BLOCKS)
        self.assertEqual(saved["events"], CUSTOM_EVENTS)
        self.assertEqual(saved["current"]["activity"], "午饭和休息")
        self.assertEqual(saved["current"]["event"]["text"], "午饭点了番茄牛腩饭")
        self.assertEqual(saved["generated_at"], 100)
        self.assertEqual(saved["updated_at"], 200)
        self.assertEqual(life.load_life_state(self.path), saved)
        self.assertEqual(self.read_raw(), saved)
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])

    def test_save_normalizes_and_fills_defaults(self):
        state = {
            "date": "2026-1-1",  # 非标准格式 → 规范化失败 → ""
            "persona": "  人设  ",
            "plan": [CUSTOM_BLOCKS[1], "bad", CUSTOM_BLOCKS[0]],
            "events": [CUSTOM_EVENTS[1], {"time": "bad", "text": "x"}, {"time": "08:00", "text": "   "}],
            "current": {"activity": "手工当前状态", "mood": "平静", "location": "家里"},
            "generated_at": "bad",
            "updated_at": 0,
        }
        saved = life.save_life_state(state, self.path)
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["date"], "")
        self.assertEqual(saved["persona"], "人设")
        self.assertEqual([b["activity"] for b in saved["plan"]], ["睡觉", "早餐和通勤"])
        self.assertEqual(saved["events"], [{"time": "10:20", "text": "图书馆靠窗的位置很舒服"}])
        self.assertEqual(saved["current"]["activity"], "手工当前状态")
        self.assertIsNone(saved["current"]["event"])
        self.assertGreater(saved["generated_at"], 0)
        self.assertGreater(saved["updated_at"], 0)
        self.assertEqual(life.load_life_state(self.path), saved)

    def test_save_non_mapping_uses_empty_state(self):
        saved = life.save_life_state([], self.path)
        self.assertEqual(saved["plan"], [])
        self.assertEqual(saved["events"], [])
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["date"], "")
        self.assertGreater(saved["generated_at"], 0)
        self.assertGreater(saved["updated_at"], 0)
        self.assertEqual(life.load_life_state(self.path), saved)

    def test_corrupt_and_malformed_state_tolerated(self):
        for raw in ("{not json", "[]", '"text"', '{"plan": "nope", "events": 5, "current": []}'):
            with self.subTest(raw=raw):
                self.path.write_text(raw, encoding="utf-8")
                state = life.load_life_state(self.path)
                self.assertEqual(state["version"], 1)
                self.assertIsInstance(state["plan"], list)
                self.assertIsInstance(state["events"], list)
                self.assertIsInstance(state["current"], dict)
                self.assertIsInstance(state["persona"], str)

        self.write_state(
            {
                "version": 5,
                "date": "2026-12-18",
                "plan": [
                    {"start": "7:00", "end": "8:00", "activity": " 早餐 ", "mood": " 清醒 ", "location": " 家 "},
                    {"start": "08:00", "end": "08:00", "activity": "零长度"},
                    {"start": "99:00", "end": "10:00", "activity": "坏时间"},
                    {"start": "09:00", "end": "12:00", "activity": "上课"},
                    {"start": "23:00", "end": "24:00", "activity": "睡觉"},
                ],
                "events": [
                    {"time": "7:40", "text": " 早餐 "},
                    {"time": "25:00", "text": "坏时间"},
                    {"time": "10:00", "text": ""},
                    {"time": "12:30", "text": "午饭"},
                ],
                "current": {"start": "7:00", "end": "8:00", "activity": "早餐", "event": {"time": "7:40", "text": "早餐", "recent": True}},
                "generated_at": "bad",
                "updated_at": 5,
            }
        )
        state = life.load_life_state(self.path)
        self.assertEqual(
            [b["start"] for b in state["plan"]], ["07:00", "09:00", "23:00"]
        )
        self.assertEqual(state["plan"][0]["activity"], "早餐")
        self.assertEqual(state["plan"][0]["mood"], "清醒")
        self.assertEqual(state["plan"][0]["location"], "家")
        self.assertEqual([e["time"] for e in state["events"]], ["07:40", "12:30"])
        self.assertEqual(state["current"]["event"], {"time": "07:40", "text": "早餐", "recent": True})
        self.assertEqual(state["generated_at"], 5)  # 缺失时用 updated_at 补齐
        self.assertEqual(state["updated_at"], 5)

    def test_default_daily_plan_is_complete_and_valid(self):
        plan, events = life.default_daily_plan(NOW)
        self.assertGreaterEqual(len(plan), 6)
        self.assertLessEqual(len(plan), 10)
        self.assertEqual(plan[0]["start"], "00:00")
        self.assertEqual(plan[-1]["end"], "24:00")
        for index, block in enumerate(plan):
            self.assertEqual(
                set(block.keys()), {"start", "end", "activity", "mood", "location"}
            )
            for key, value in block.items():
                self.assertIsInstance(value, str)
                self.assertTrue(value.strip(), f"block[{index}].{key} is empty")
            # 相邻时间段首尾相接
            if index > 0:
                self.assertEqual(block["start"], plan[index - 1]["end"])
        activities = " ".join(b["activity"] for b in plan)
        for keyword in ("睡觉", "早餐", "通勤", "上课/工作", "午饭", "学习/工作", "散步", "自由时间"):
            self.assertIn(keyword, activities)
        self.assertGreaterEqual(len(events), 3)
        self.assertLessEqual(len(events), 5)
        times = [e["time"] for e in events]
        self.assertEqual(times, sorted(times))
        for event in events:
            self.assertEqual(set(event.keys()), {"time", "text"})
            self.assertTrue(event["text"].strip())
            self.assertRegex(event["time"], r"^([01]\d|2[0-3]):[0-5]\d$")

        # 兼容不同调用方式（now / date / 无参）
        self.assertEqual(life.default_daily_plan(), (plan, events))
        self.assertEqual(life.default_daily_plan(date="2026-01-01"), (plan, events))
        self.assertEqual(life.default_daily_plan(date=date(2026, 1, 1)), (plan, events))


# ===========================================================================
# Prompt building
# ===========================================================================
class TestBuildLifePlanMessages(LifeTestCase):
    def test_messages_contain_persona_date_weekday_and_schema(self):
        persona = "林知夏，女，21岁，杭州某大学大三学生。\n性格安静，喜欢看书和散步。"
        messages = life.build_life_plan_messages(
            persona, "2026-12-18", "星期五"
        )
        self.assertEqual(len(messages), 2)
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        all_text = "\n".join(m["content"] for m in messages)
        self.assertIn(persona, all_text)
        self.assertIn("2026-12-18", all_text)
        self.assertIn("星期五", all_text)
        for keyword in (
            "6-10",
            "00:00",
            "24:00",
            "3-5",
            "blocks",
            "events",
            "start",
            "end",
            "activity",
            "mood",
            "location",
            "time",
            "text",
            "JSON",
            "不要",
        ):
            self.assertIn(keyword, all_text)
        self.assertNotIn("上一次的生活安排", all_text)
        # 不出现要求模型自称 AI 的内容；只作为禁止项出现
        self.assertIn("不要提到自己是 AI、机器人或程序", all_text)

    def test_previous_plan_and_events_are_included_for_continuity(self):
        previous = {
            "date": "2026-12-17",
            "plan": [
                {"start": "09:00", "end": "12:00", "activity": "昨天在图书馆复习", "mood": "专注", "location": "图书馆"},
                {"start": "19:00", "end": "22:00", "activity": "昨天和朋友看电影", "mood": "开心", "location": "电影院"},
            ],
            "events": [{"time": "20:30", "text": "昨天电影散场后吃了冰淇淋"}],
        }
        messages = life.build_life_plan_messages(
            "角色人设", "2026-12-18", "星期五", previous=previous
        )
        user = messages[1]["content"]
        self.assertIn("上一次的生活安排", user)
        self.assertIn("2026-12-17", user)
        self.assertIn("昨天在图书馆复习", user)
        self.assertIn("昨天和朋友看电影", user)
        self.assertIn("昨天电影散场后吃了冰淇淋", user)
        self.assertIn("不要照搬", user)

    def test_previous_accepts_list_and_text_and_weekday_int(self):
        messages = life.build_life_plan_messages(
            "人设", "2026-12-18", 4, previous=["昨天去了海边", "晚上吃了烧烤"]
        )
        all_text = "\n".join(m["content"] for m in messages)
        self.assertIn("星期五", all_text)
        self.assertIn("昨天去了海边", all_text)
        self.assertIn("晚上吃了烧烤", all_text)

        messages2 = life.build_life_plan_messages("人设", "2026-12-18", None)
        all_text2 = "\n".join(m["content"] for m in messages2)
        self.assertIn("星期五", all_text2)  # 由日期推导
        self.assertNotIn("上一次的生活安排", all_text2)


# ===========================================================================
# Parsing model output
# ===========================================================================
class TestParseLifePlan(LifeTestCase):
    def test_valid_json_with_messy_blocks_is_normalized_and_sorted(self):
        raw = json.dumps(
            {
                "blocks": [
                    {"start": "9:00", "end": "12:00", "activity": "学习", "mood": "专注", "location": "图书馆"},
                    {"start": "7:00", "end": "8:00", "activity": "早餐", "mood": "", "location": ""},
                    {"start": "bad", "end": "9:00", "activity": "坏块"},
                    {"start": "00:00", "end": "07:00", "activity": "睡觉"},
                    {"start": "23:00", "end": "24:00", "activity": "睡觉", "mood": "困", "location": "卧室"},
                    {"start": "12:00", "end": "12:00", "activity": "零长度"},
                ],
                "events": [
                    {"time": "12:30", "text": " 午饭 "},
                    {"time": "7:40", "text": "早餐"},
                    {"time": "bad", "text": "坏时间"},
                    {"time": "10:00", "text": ""},
                ],
            },
            ensure_ascii=False,
        )
        plan, events = life.parse_life_plan(raw)
        self.assertEqual(
            [(b["start"], b["end"], b["activity"]) for b in plan],
            [
                ("00:00", "07:00", "睡觉"),
                ("07:00", "08:00", "早餐"),
                ("09:00", "12:00", "学习"),
                ("23:00", "24:00", "睡觉"),
            ],
        )
        self.assertEqual(plan[1]["mood"], "")
        self.assertEqual(plan[1]["location"], "")
        self.assertEqual(plan[2]["mood"], "专注")
        self.assertEqual(plan[2]["location"], "图书馆")
        self.assertEqual(
            events,
            [
                {"time": "07:40", "text": "早餐"},
                {"time": "12:30", "text": "午饭"},
            ],
        )

    def test_fenced_prose_trailing_comma_and_direct_values(self):
        base = json.dumps({"blocks": CUSTOM_BLOCKS, "events": CUSTOM_EVENTS}, ensure_ascii=False)
        variants = [
            f"```json\n{base}\n```",
            f"```\n{base}\n```",
            f"好的，这是今天的安排：\n{base}\n希望符合人设。",
            base.replace("}]}", "},]}"),
            json.dumps({"plan": CUSTOM_BLOCKS, "events": CUSTOM_EVENTS}, ensure_ascii=False),
        ]
        for raw in variants:
            with self.subTest(raw=raw[:30]):
                plan, events = life.parse_life_plan(raw)
                self.assertEqual(plan, CUSTOM_BLOCKS)
                self.assertEqual(events, CUSTOM_EVENTS)
        plan, events = life.parse_life_plan({"blocks": CUSTOM_BLOCKS, "events": CUSTOM_EVENTS})
        self.assertEqual(plan, CUSTOM_BLOCKS)
        self.assertEqual(events, CUSTOM_EVENTS)
        plan, events = life.parse_life_plan(CUSTOM_BLOCKS)
        self.assertEqual(plan, CUSTOM_BLOCKS)
        self.assertEqual(len(events), 4)  # 无 events → 默认小事补齐

    def test_cross_midnight_block_is_accepted(self):
        plan, events = life.parse_life_plan(
            {
                "blocks": [
                    {"start": "23:00", "end": "07:00", "activity": "睡觉", "mood": "困", "location": "卧室"},
                    {"start": "07:00", "end": "24:00", "activity": "活动", "mood": "好", "location": "外面"},
                ],
                "events": [{"time": "08:00", "text": "小事"}],
            }
        )
        # 按开始时间排序：07:00 在前，跨午夜的 23:00-07:00 在后（本身仍有效）
        self.assertEqual(plan[0]["start"], "07:00")
        self.assertEqual(plan[0]["end"], "24:00")
        self.assertEqual(plan[1]["start"], "23:00")
        self.assertEqual(plan[1]["end"], "07:00")
        self.assertEqual(events, [{"time": "08:00", "text": "小事"}])

    def test_malformed_and_incomplete_fallbacks(self):
        default_plan, default_events = life.default_daily_plan()
        bad_inputs = [
            None,
            "",
            "   ",
            "这不是 JSON",
            "{}",
            {"blocks": []},
            {"blocks": [{"start": "00:00", "end": "07:00", "activity": "睡觉"}]},  # 只有 1 个有效块
            {"blocks": [{"start": "bad", "end": "bad", "activity": "x"}], "events": []},
        ]
        for raw in bad_inputs:
            with self.subTest(raw=raw):
                plan, events = life.parse_life_plan(raw)
                self.assertEqual(plan, default_plan)
                self.assertEqual(events, default_events)

        # 时间段有效但缺少事件 → 保留时间段，用默认小事补齐
        raw = {"blocks": CUSTOM_BLOCKS[:2], "events": []}
        plan, events = life.parse_life_plan(raw)
        self.assertEqual(plan, CUSTOM_BLOCKS[:2])
        self.assertEqual(events, default_events)

        # 完整但事件非法 → 同上
        plan, events = life.parse_life_plan(
            {"blocks": CUSTOM_BLOCKS[:2], "events": [{"time": "bad", "text": "x"}]}
        )
        self.assertEqual(plan, CUSTOM_BLOCKS[:2])
        self.assertEqual(events, default_events)


# ===========================================================================
# get_current_life
# ===========================================================================
class TestGetCurrentLife(LifeTestCase):
    def test_default_fallback_without_llm(self):
        state = life.get_current_life(
            persona_prompt="林知夏，大学生", now=NOW, path=self.path
        )
        self.assertEqual(state["version"], 1)
        self.assertEqual(state["date"], TODAY)
        self.assertEqual(state["persona"], "林知夏，大学生")
        default_plan, default_events = life.default_daily_plan()
        self.assertEqual(state["plan"], default_plan)
        self.assertEqual(state["events"], default_events)
        self.assertEqual(state["generated_at"], int(NOW.timestamp()))
        self.assertEqual(state["updated_at"], int(NOW.timestamp()))

        current = state["current"]
        self.assertEqual(current["start"], "12:00")
        self.assertEqual(current["end"], "13:30")
        self.assertEqual(current["activity"], "吃午饭、午休")
        self.assertEqual(current["mood"], "放松")
        self.assertEqual(current["location"], "食堂/附近的小店")
        self.assertEqual(current["event"]["time"], "12:30")
        self.assertEqual(current["event"]["text"], "午饭吃了西红柿鸡蛋面，味道还不错")
        self.assertTrue(current["event"]["recent"])

        self.assertEqual(life.load_life_state(self.path), state)
        self.assertEqual(self.read_raw(), state)
        # 默认路径同样生效
        state2 = life.get_current_life(persona_prompt="默认路径", now=NOW)
        self.assertTrue((self.tmp / "life_state.json").exists())
        self.assertEqual(life.load_life_state(), state2)

    def test_current_block_boundaries_and_overnight(self):
        plan = [
            {"start": "23:00", "end": "07:00", "activity": "睡觉", "mood": "困", "location": "卧室"},
            {"start": "07:00", "end": "09:00", "activity": "早餐", "mood": "清醒", "location": "家"},
            {"start": "09:00", "end": "17:00", "activity": "工作", "mood": "专注", "location": "公司"},
            {"start": "17:00", "end": "23:00", "activity": "晚间自由", "mood": "放松", "location": "家"},
        ]
        events = [
            {"time": "07:30", "text": "早餐事件"},
            {"time": "10:00", "text": "工作事件"},
        ]
        self.seed_today_state(plan=plan, events=events)

        def at(hour, minute):
            return life.get_current_life(
                now=datetime(2026, 12, 18, hour, minute), path=self.path
            )["current"]

        # 跨午夜区间 23:00-07:00：01:00 属于睡觉
        current = at(1, 0)
        self.assertEqual((current["start"], current["end"], current["activity"]), ("23:00", "07:00", "睡觉"))
        self.assertIsNone(current["event"])

        # 边界：07:00 属于早餐（start 含、end 不含）
        current = at(7, 0)
        self.assertEqual((current["start"], current["activity"]), ("07:00", "早餐"))
        self.assertIsNone(current["event"])

        # 07:30 事件；08:00 查询 → 最近小事，30 分钟内 → recent
        current = at(8, 0)
        self.assertEqual(current["activity"], "早餐")
        self.assertEqual(current["event"]["text"], "早餐事件")
        self.assertTrue(current["event"]["recent"])

        # 10:30 → 工作 + 10:00 事件 recent
        current = at(10, 30)
        self.assertEqual(current["activity"], "工作")
        self.assertEqual(current["event"]["text"], "工作事件")
        self.assertTrue(current["event"]["recent"])

        # 14:30 → 工作 + 10:00 事件已过 4.5 小时 → 非 recent
        current = at(14, 30)
        self.assertEqual(current["activity"], "工作")
        self.assertEqual(current["event"]["text"], "工作事件")
        self.assertFalse(current["event"]["recent"])

        # 23:30 → 又回到跨午夜的睡觉段；事件仍是最新的 10:00（非 recent）
        current = at(23, 30)
        self.assertEqual((current["start"], current["end"], current["activity"]), ("23:00", "07:00", "睡觉"))
        self.assertEqual(current["event"]["text"], "工作事件")
        self.assertFalse(current["event"]["recent"])

    def test_sleeping_fallback_when_no_block_covers_now(self):
        plan = [
            {"start": "09:00", "end": "17:00", "activity": "上班", "mood": "专注", "location": "公司"},
        ]
        self.seed_today_state(plan=plan, events=[])
        state = life.get_current_life(now=datetime(2026, 12, 18, 3, 0), path=self.path)
        current = state["current"]
        self.assertEqual(current["activity"], "睡觉")
        self.assertEqual(current["start"], "00:00")
        self.assertEqual(current["end"], "07:00")
        self.assertIsNone(current["event"])

    def test_llm_plan_parsed_persisted_and_reused(self):
        captured: list[list[dict]] = []

        def fake_llm(messages):
            captured.append(messages)
            return custom_plan_json()

        persona = "林知夏，21岁，大学生"
        state = life.get_current_life(
            persona_prompt=persona, llm_call=fake_llm, now=NOW, path=self.path
        )
        self.assertEqual(len(captured), 1)
        prompt_text = "\n".join(m["content"] for m in captured[0])
        self.assertIn(persona, prompt_text)
        self.assertIn(TODAY, prompt_text)
        self.assertIn(WEEKDAY, prompt_text)
        self.assertEqual(state["plan"], CUSTOM_BLOCKS)
        self.assertEqual(state["events"], CUSTOM_EVENTS)
        self.assertEqual(state["date"], TODAY)
        self.assertEqual(state["generated_at"], int(NOW.timestamp()))
        current = state["current"]
        self.assertEqual(current["activity"], "午饭和休息")
        self.assertEqual(current["mood"], "放松")
        self.assertEqual(current["location"], "食堂")
        self.assertEqual(current["event"]["text"], "午饭点了番茄牛腩饭")
        self.assertTrue(current["event"]["recent"])
        self.assertEqual(life.load_life_state(self.path), state)

        # 同一天再次调用：不调用 llm，复用计划，只更新 current/updated_at
        later = datetime(2026, 12, 18, 13, 0, 30)

        def should_not_call(messages):
            raise AssertionError("同一天已有计划时不应再次调用 llm_call")

        state2 = life.get_current_life(
            llm_call=should_not_call, now=later, path=self.path
        )
        self.assertEqual(state2["plan"], CUSTOM_BLOCKS)
        self.assertEqual(state2["events"], CUSTOM_EVENTS)
        self.assertEqual(state2["generated_at"], int(NOW.timestamp()))
        self.assertEqual(state2["updated_at"], int(later.timestamp()))
        self.assertEqual(state2["persona"], persona)  # 未传 persona 时保留已有
        self.assertEqual(state2["current"]["activity"], "午饭和休息")
        self.assertTrue(state2["current"]["event"]["recent"])  # 12:30 → 13:00 为 30 分钟

        # force_new_plan=True：重新调用 llm，previous 包含旧计划/事件
        new_blocks = [
            {"start": "00:00", "end": "08:00", "activity": "新计划睡觉", "mood": "安稳", "location": "卧室"},
            {"start": "08:00", "end": "12:00", "activity": "新计划上午", "mood": "不错", "location": "自习室"},
            {"start": "12:00", "end": "24:00", "activity": "新计划下午", "mood": "充实", "location": "外面"},
        ]
        new_events = [{"time": "09:00", "text": "新计划的小事"}]
        captured.clear()

        def fake_llm2(messages):
            captured.append(messages)
            return json.dumps({"blocks": new_blocks, "events": new_events}, ensure_ascii=False)

        state3 = life.get_current_life(
            llm_call=fake_llm2,
            now=datetime(2026, 12, 18, 15, 0),
            path=self.path,
            force_new_plan=True,
        )
        self.assertEqual(len(captured), 1)
        prompt3 = "\n".join(m["content"] for m in captured[0])
        self.assertIn("上一次的生活安排", prompt3)
        self.assertIn("午饭和休息", prompt3)
        self.assertIn("午饭点了番茄牛腩饭", prompt3)
        self.assertEqual(state3["plan"], new_blocks)
        self.assertEqual(state3["events"], new_events)
        self.assertEqual(state3["generated_at"], int(datetime(2026, 12, 18, 15, 0).timestamp()))
        self.assertEqual(state3["current"]["activity"], "新计划下午")
        self.assertEqual(state3["current"]["event"]["text"], "新计划的小事")
        self.assertFalse(state3["current"]["event"]["recent"])  # 09:00 → 15:00 已超过 3h

    def test_day_rollover_generates_new_plan_and_passes_previous(self):
        self.seed_today_state(
            date_str="2026-12-17",
            plan=[
                {"start": "00:00", "end": "07:00", "activity": "昨天睡觉", "mood": "困", "location": "卧室"},
                {"start": "07:00", "end": "24:00", "activity": "昨天活动", "mood": "一般", "location": "外面"},
            ],
            events=[{"time": "10:00", "text": "昨天的小事"}],
            current={},
            persona="旧人设",
        )
        captured: list[list[dict]] = []

        def fake_llm(messages):
            captured.append(messages)
            return custom_plan_json()

        state = life.get_current_life(
            llm_call=fake_llm, now=datetime(2026, 12, 18, 8, 0), path=self.path
        )
        self.assertEqual(len(captured), 1)
        prompt_text = "\n".join(m["content"] for m in captured[0])
        self.assertIn("2026-12-17", prompt_text)
        self.assertIn("昨天活动", prompt_text)
        self.assertIn("昨天的小事", prompt_text)
        self.assertEqual(state["date"], TODAY)
        self.assertEqual(state["plan"], CUSTOM_BLOCKS)
        self.assertEqual(state["events"], CUSTOM_EVENTS)
        self.assertEqual(state["persona"], "旧人设")  # 未传新 persona 时沿用旧人设
        self.assertEqual(state["current"]["activity"], "早餐和通勤")
        self.assertEqual(state["current"]["event"]["text"], "早餐吃了豆浆油条")
        self.assertTrue(state["current"]["event"]["recent"])

        # 跨天且无 llm → 默认计划
        state2 = life.get_current_life(
            now=datetime(2026, 12, 19, 9, 0), path=self.path
        )
        self.assertEqual(state2["date"], "2026-12-19")
        self.assertEqual(state2["plan"], life.default_daily_plan()[0])
        self.assertEqual(state2["current"]["activity"], "上课/工作")

    def test_malformed_llm_outputs_fall_back_to_default_plan(self):
        default_plan, default_events = life.default_daily_plan()

        # 非 JSON 文本
        state = life.get_current_life(
            llm_call=lambda messages: "这不是 JSON，只是一段普通文字",
            now=NOW,
            path=self.path,
        )
        self.assertEqual(state["plan"], default_plan)
        self.assertEqual(state["events"], default_events)
        self.assertEqual(state["current"]["activity"], "吃午饭、午休")
        self.assertEqual(life.load_life_state(self.path), state)

        # llm 抛异常
        def boom(messages):
            raise RuntimeError("mock DeepSeek down")

        state2 = life.get_current_life(
            llm_call=boom,
            now=datetime(2026, 12, 18, 12, 40),
            path=self.path,
            force_new_plan=True,
        )
        self.assertEqual(state2["plan"], default_plan)
        self.assertEqual(state2["events"], default_events)
        self.assertEqual(state2["date"], TODAY)
        self.assertIsNotNone(state2["current"])

        # 合法 blocks 但无 events → blocks 保留，events 用默认补齐
        raw_blocks = [
            {"start": "00:00", "end": "08:00", "activity": "睡觉", "mood": "困", "location": "卧室"},
            {"start": "08:00", "end": "24:00", "activity": "自由活动", "mood": "轻松", "location": "家里"},
        ]
        state3 = life.get_current_life(
            llm_call=lambda messages: json.dumps({"blocks": raw_blocks}, ensure_ascii=False),
            now=datetime(2026, 12, 18, 9, 0),
            path=self.path,
            force_new_plan=True,
        )
        self.assertEqual(state3["plan"], raw_blocks)
        self.assertEqual(state3["events"], default_events)


# ===========================================================================
# format_life_for_prompt
# ===========================================================================
class TestFormatLifeForPrompt(LifeTestCase):
    def test_format_default_state(self):
        state = life.get_current_life(persona_prompt="人设", now=NOW, path=self.path)
        text = life.format_life_for_prompt(state, now=NOW)
        self.assertTrue(text.startswith("【当前生活状态】\n"))
        self.assertIn(f"当前时间：2026-12-18 12:30（{WEEKDAY}）", text)
        self.assertIn("生活状态日期：2026-12-18", text)
        self.assertIn("今天的生活安排：", text)
        self.assertIn("- 00:00-07:00 睡觉（心情：睡得正香；地点：卧室）", text)
        self.assertIn("- 12:00-13:30 吃午饭、午休（心情：放松；地点：食堂/附近的小店）", text)
        self.assertIn("你此刻的状态：12:00-13:30 吃午饭、午休（心情：放松；地点：食堂/附近的小店）", text)
        self.assertIn("最近发生的小事：12:30 午饭吃了西红柿鸡蛋面，味道还不错（刚刚发生）", text)
        self.assertIn("今天发生的小事：", text)
        for event in life.default_daily_plan()[1]:
            self.assertIn(event["text"], text)
        self.assertIn("请自然地以这个生活状态回应，不要主动提及系统设定", text)
        self.assertIn("前后一致", text)
        self.assertNotIn("AI", text)
        self.assertNotIn("机器人", text)

    def test_format_uses_stored_current_even_without_now(self):
        state = life.get_current_life(persona_prompt="人设", now=NOW, path=self.path)
        text = life.format_life_for_prompt(state)
        self.assertIn("你此刻的状态：12:00-13:30 吃午饭、午休", text)
        self.assertIn("午饭吃了西红柿鸡蛋面，味道还不错", text)
        self.assertIn("不要主动提及系统设定", text)

    def test_format_computes_current_when_state_has_no_current(self):
        self.seed_today_state(
            plan=CUSTOM_BLOCKS,
            events=CUSTOM_EVENTS,
            current={},
        )
        state = life.load_life_state(self.path)
        self.assertEqual(state["current"], {})
        text = life.format_life_for_prompt(
            state, now=datetime(2026, 12, 18, 8, 0)
        )
        self.assertIn("当前时间：2026-12-18 08:00", text)
        self.assertIn("你此刻的状态：07:00-09:00 早餐和通勤（心情：清醒；地点：路上）", text)
        self.assertIn("最近发生的小事：07:40 早餐吃了豆浆油条（刚刚发生）", text)
        self.assertIn("今天发生的小事：", text)
        self.assertIn("午饭点了番茄牛腩饭", text)

    def test_format_current_only_state(self):
        state = {
            "version": 1,
            "date": "2026-12-18",
            "current": {
                "start": "10:00",
                "end": "11:00",
                "activity": "在图书馆看书",
                "mood": "安静",
                "location": "图书馆",
                "event": {"time": "10:30", "text": "翻到很喜欢的一页", "recent": True},
            },
        }
        text = life.format_life_for_prompt(state, now=NOW)
        self.assertIn("你此刻的状态：10:00-11:00 在图书馆看书（心情：安静；地点：图书馆）", text)
        self.assertIn("最近发生的小事：10:30 翻到很喜欢的一页（刚刚发生）", text)
        self.assertNotIn("今天的生活安排：", text)
        self.assertIn("不要主动提及系统设定", text)

    def test_format_empty_and_default_path(self):
        self.assertEqual(life.format_life_for_prompt(), "")
        self.assertEqual(life.format_life_for_prompt({}), "")
        self.assertEqual(life.format_life_for_prompt("not json"), "")
        self.assertEqual(
            life.format_life_for_prompt({"plan": [], "current": {}}, now=NOW), ""
        )
        life.get_current_life(persona_prompt="默认路径", now=NOW)
        text = life.format_life_for_prompt()
        self.assertIn("你此刻的状态：12:00-13:30 吃午饭、午休", text)
        self.assertIn("不要主动提及系统设定", text)

    def test_format_tolerates_malformed_state(self):
        state = {
            "plan": [{"start": "bad", "end": "bad", "activity": "x"}],
            "events": "bad",
            "current": {"start": "12:00", "end": "13:00", "activity": "手工状态"},
        }
        text = life.format_life_for_prompt(state, now=NOW)
        self.assertIn("你此刻的状态：12:00-13:00 手工状态", text)
        self.assertIn("不要主动提及系统设定", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
