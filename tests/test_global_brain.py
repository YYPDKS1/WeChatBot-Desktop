# -*- coding: utf-8 -*-
"""4.8.0 Global Brain tests: action intent, cancellation, open loops, prompt."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from app import global_brain as gb


class GlobalBrainTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="wx_brain_test_")
        self.path = Path(self._tmp.name) / "global_brain.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _seed_moments_context(self):
        gb.note_incoming_message("2", "你会不会发朋友圈", path=self.path)
        gb.record_assistant_message("2", "会啊，怎么突然问这个？", path=self.path)
        gb.note_incoming_message("2", "快发一个", path=self.path)

    def test_moments_vs_photo_classification(self):
        self._seed_moments_context()
        # The real user follow-up: "发九宫格" after talking about Moments must
        # be a 9-grid Moment, not 9 photos sent to the user.
        gb.note_incoming_message("2", "发九宫格", path=self.path)
        decision = gb.classify_action("发九宫格", chat="2", brain=gb.load_brain(self.path))
        self.assertEqual(decision["action"], "moments")
        self.assertEqual(decision["count"], 9)
        self.assertEqual(decision["selfie_count"], 3)
        self.assertEqual(decision["landscape_count"], 6)

        # No Moments context: old deterministic photo-send behaviour stays.
        path2 = Path(self._tmp.name) / "brain2.json"
        decision = gb.classify_action("发九宫格", chat="2", brain=gb.load_brain(path2))
        self.assertEqual(decision["action"], "photos")

        # Explicitly sending to me wins over Moments context.
        decision = gb.classify_action("发九宫格给我", chat="2", brain=gb.load_brain(self.path))
        self.assertEqual(decision["action"], "photos")

        decision = gb.classify_action("发两张自拍给我", chat="2", brain=gb.load_brain(self.path))
        self.assertEqual(decision["action"], "photos")

    def test_question_is_not_a_request(self):
        self.assertEqual(gb.classify_action("你会不会发朋友圈", chat="2")["action"], "none")
        self.assertEqual(gb.classify_action("能不能发个朋友圈？", chat="2")["action"], "none")
        self.assertEqual(gb.classify_action("发朋友圈", chat="2")["action"], "moments")
        decision = gb.classify_action("你去发朋友圈", chat="2")
        self.assertEqual(decision["action"], "moments")
        self.assertEqual(decision["count"], 1)

    def test_short_followup_uses_context_and_open_loop(self):
        gb.note_incoming_message("2", "你会不会发朋友圈", path=self.path)
        gb.record_assistant_message("2", "会啊，怎么突然问这个？", path=self.path)
        gb.record_event("答应发九宫格朋友圈", kind="request", chat="2", open_loop="发九宫格朋友圈", path=self.path)
        decision = gb.classify_action("快发一个", chat="2", brain=gb.load_brain(self.path))
        self.assertEqual(decision["action"], "moments")
        self.assertEqual(decision["count"], 9)

    def test_counts_and_privacy(self):
        decision = gb.classify_action("发九宫格朋友圈，6张自拍3张风景，仅自己可见", chat="2")
        self.assertEqual(decision["action"], "moments")
        self.assertEqual(decision["selfie_count"], 6)
        self.assertEqual(decision["landscape_count"], 3)
        self.assertEqual(decision["privacy"], "仅自己可见")
        decision = gb.classify_action("发朋友圈，九宫格", chat="2")
        self.assertEqual(decision["count"], 9)

    def test_cancel_photos_vs_moments(self):
        # Photo-send action: "不用发给我" cancels.
        a = gb.begin_action("photos", "2", detail="发九宫格照片", count=9, path=self.path)
        res = gb.note_incoming_message("2", "不用发给我", path=self.path)
        self.assertTrue(res["canceled"])
        self.assertTrue(gb.action_cancel_requested(a["id"], path=self.path)["cancel"])

        # Moments action: "不用发给我" must NOT cancel (posting is not sending to me).
        path2 = Path(self._tmp.name) / "brain_moments.json"
        a2 = gb.begin_action("moments", "2", detail="发九宫格朋友圈", count=9, path=self.path)
        res = gb.note_incoming_message("2", "不用发给我", path=self.path)
        self.assertFalse(res["canceled"])
        self.assertFalse(gb.action_cancel_requested(a2["id"], path=self.path)["cancel"])
        # ...but explicit "别发了" cancels the Moment.
        res = gb.note_incoming_message("2", "别发了", path=self.path)
        self.assertTrue(res["canceled"])
        self.assertTrue(gb.action_cancel_requested(a2["id"], path=self.path)["cancel"])
        self.assertFalse(gb.load_brain(path2).get("active_action"))

    def test_redirect_photo_to_moments(self):
        a = gb.begin_action("photos", "2", detail="拍照发九宫格", count=9, path=self.path)
        res = gb.note_incoming_message("2", "不用发给我，你去发朋友圈", path=self.path)
        self.assertTrue(res["canceled"])
        self.assertEqual(res["redirect"], "moments")
        info = gb.action_cancel_requested(a["id"], path=self.path)
        self.assertTrue(info["cancel"])
        self.assertEqual(info["redirect"], "moments")

    def test_frustration_does_not_cancel_moments(self):
        a = gb.begin_action("moments", "2", detail="发九宫格朋友圈", count=9, path=self.path)
        res = gb.note_incoming_message("2", "你怎么傻傻的", path=self.path)
        self.assertFalse(res["canceled"])
        self.assertFalse(gb.action_cancel_requested(a["id"], path=self.path)["cancel"])

    def test_action_lifecycle_and_open_loops(self):
        gb.record_event("答应发九宫格朋友圈", kind="request", chat="2", open_loop="发九宫格朋友圈", path=self.path)
        self.assertIn("发九宫格朋友圈", gb.load_brain(self.path)["open_loops"])
        a = gb.begin_action("moments", "2", detail="发九宫格朋友圈", count=9, path=self.path)
        self.assertEqual(gb.get_active_action(self.path)["type"], "moments")
        done = gb.finish_action(a["id"], status="done", detail="九宫格朋友圈已发布", path=self.path)
        self.assertEqual(done["status"], "done")
        brain = gb.load_brain(self.path)
        self.assertIsNone(brain["active_action"])
        self.assertNotIn("发九宫格朋友圈", brain["open_loops"])
        self.assertTrue(any(e["kind"] == "action_done" for e in brain["events"]))
        self.assertEqual(brain["last_action"]["status"], "done")

    def test_cancel_finish_records_event(self):
        a = gb.begin_action("photos", "2", detail="拍照", path=self.path)
        gb.note_incoming_message("2", "不用发给我", path=self.path)
        gb.finish_action(a["id"], status="canceled", detail="用户叫停", path=self.path)
        brain = gb.load_brain(self.path)
        self.assertIsNone(brain["active_action"])
        self.assertTrue(any(e["kind"] == "action_canceled" for e in brain["events"]))

    def test_recent_messages_and_events_window(self):
        for i in range(60):
            gb.note_incoming_message("2", f"消息{i}", path=self.path)
        brain = gb.load_brain(self.path)
        self.assertLessEqual(len(brain["recent_messages"]), gb.MAX_RECENT_MESSAGES)
        self.assertEqual(brain["recent_messages"][-1]["text"], "消息59")
        self.assertLessEqual(len(brain["events"]), gb.MAX_EVENTS)

    def test_plan_heuristic(self):
        gb.note_incoming_message("2", "去东钱湖", path=self.path)
        brain = gb.load_brain(self.path)
        self.assertIn("去东钱湖", brain["plans"])
        self.assertTrue(any(e["kind"] == "plan" for e in brain["events"]))

    def test_prompt_block_privacy_and_content(self):
        gb.note_incoming_message("2", "去东钱湖", path=self.path)
        gb.record_event("九宫格朋友圈已发布", kind="action_done", chat="2", path=self.path)
        gb.note_incoming_message("测试寝室群", "大家晚上好", privacy="group", path=self.path)
        private_block = gb.format_brain_block(chat="2", is_group=False, path=self.path)
        self.assertIn("全局大脑", private_block)
        self.assertIn("东钱湖", private_block)
        self.assertIn("九宫格朋友圈已发布", private_block)
        group_block = gb.format_brain_block(chat="测试寝室群", is_group=True, path=self.path)
        self.assertNotIn("去东钱湖", group_block)
        self.assertNotIn("九宫格朋友圈已发布", group_block)
        self.assertIn("全局大脑", group_block)

    def test_behavior_guide_present(self):
        self.assertIn("能直接做", gb.BEHAVIOR_GUIDE)
        self.assertIn("不要每条消息", gb.BEHAVIOR_GUIDE)

    def test_summary_roundtrip_and_news_detection(self):
        gb.note_incoming_message("2", "去东钱湖", path=self.path)
        brain = gb.load_brain(self.path)
        msgs = gb.build_brain_update_messages(brain, path=self.path)
        self.assertEqual(msgs[0]["role"], "system")
        self.assertIn("全局大脑", msgs[0]["content"])
        self.assertIn("东钱湖", msgs[1]["content"])
        parsed = gb.parse_brain_summary('```json\n{"topics":["去东钱湖"],"plans":["约好去东钱湖"],"open_loops":["准备九宫格朋友圈"],"user_state":"想出门","recent_events":[{"kind":"plan","text":"约好去东钱湖","visibility":"private"}]}\n```')
        self.assertIsNotNone(parsed)
        gb.apply_summary(parsed, path=self.path, ts=time.time())
        after = gb.load_brain(self.path)
        self.assertIn("约好去东钱湖", after["plans"])
        self.assertIn("准备九宫格朋友圈", after["open_loops"])
        self.assertEqual(after["user_state"], "想出门")
        self.assertGreater(after["summary_at"], 0)

    def test_bad_summary_and_missing_file(self):
        self.assertIsNone(gb.parse_brain_summary("not json"))
        brain = gb.load_brain(Path(self._tmp.name) / "missing.json")
        self.assertEqual(brain["topics"], [])
        self.assertIsNone(brain["active_action"])

    def test_has_news_since_summary(self):
        gb.note_incoming_message("2", "hi", path=self.path, ts=1000)
        brain = gb.load_brain(self.path)
        self.assertTrue(gb.has_news_since_summary(brain, now=2000))
        brain["summary_at"] = 1500
        self.assertFalse(gb.has_news_since_summary(brain, now=1600, min_interval=200))
        gb.note_incoming_message("2", "新消息", path=self.path, ts=1700)
        self.assertTrue(gb.has_news_since_summary(gb.load_brain(self.path), now=2000, min_interval=100))

    def test_moments_state_block(self):
        gb.note_incoming_message("2", "去东钱湖", path=self.path)
        gb.record_event("答应了九宫格", kind="request", open_loop="发九宫格", path=self.path)
        block = gb.format_state_for_moments(path=self.path)
        self.assertIn("东钱湖", block)
        self.assertIn("九宫格", block)


if __name__ == "__main__":
    unittest.main()
