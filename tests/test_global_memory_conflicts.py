# -*- coding: utf-8 -*-
"""4.8.0 memory conflict replacement and obsolete-fact cleanup tests."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app import global_memory as gm


class MemoryConflictTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="wx_gm_conflict_")
        self.path = Path(self._tmp.name) / "global_memory.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_extraction_schema_allows_replaces(self):
        msgs = gm.build_extraction_messages([], [{"chat": "2", "text": "现在愿意用 AI 生成了"}])
        joined = "\n".join(m["content"] for m in msgs)
        self.assertIn("replaces", joined)
        self.assertIn("推翻", joined)

    def test_parse_keeps_replaces_only_when_present(self):
        facts = gm.parse_extracted_facts(json.dumps([
            {"text": "现在愿意用 AI 生成自拍", "importance": 7,
             "replaces": ["坚持自拍要自己拍"]},
            {"text": "普通事实", "importance": 5},
        ], ensure_ascii=False))
        self.assertEqual(facts[0]["text"], "现在愿意用 AI 生成自拍")
        self.assertEqual(facts[0]["replaces"], ["坚持自拍要自己拍"])
        self.assertEqual(set(facts[1].keys()), {"text", "importance"})

    def test_add_facts_replaces_conflicting_old_fact(self):
        gm.add_facts(["林知夏坚持自拍要自己拍，不愿用AI生成自己的样子。", "无关事实"], path=self.path)
        added = gm.add_facts([
            {"text": "林知夏现在愿意用本地生成的图片发九宫格朋友圈。", "importance": 7,
             "replaces": ["坚持自拍要自己拍"]},
        ], source="chat", path=self.path)
        self.assertEqual(len(added), 1)
        texts = [f["text"] for f in gm.list_facts(self.path)]
        self.assertNotIn("林知夏坚持自拍要自己拍，不愿用AI生成自己的样子。", texts)
        self.assertIn("无关事实", texts)
        self.assertIn("林知夏现在愿意用本地生成的图片发九宫格朋友圈。", texts)

    def test_add_facts_replaces_by_exact_text(self):
        gm.add_facts(["旧约定：发朋友圈前会先让用户确认", "保留事实"], path=self.path)
        gm.add_facts([{"text": "可以直接按用户要求发朋友圈", "replaces": "旧约定：发朋友圈前会先让用户确认"}], path=self.path)
        texts = [f["text"] for f in gm.list_facts(self.path)]
        self.assertEqual(texts, ["保留事实", "可以直接按用户要求发朋友圈"])

    def test_drop_obsolete_facts_with_backup(self):
        gm.add_facts([
            "林知夏坚持自拍要自己拍，不愿用AI生成自己的样子。",
            "林知夏答应给用户三张自拍和六张风景照，凑成九宫格；发朋友圈前会先让用户确认。",
            "林知夏喜欢摄影，常拍海和傍晚的风景。",
        ], path=self.path)
        removed = gm.drop_obsolete_facts(self.path)
        self.assertEqual(len(removed), 1)
        texts = [f["text"] for f in gm.list_facts(self.path)]
        # A promise fact that also contains an obsolete clause is kept here;
        # the chat action replaces it after the 9-grid Moment is actually published.
        self.assertIn("林知夏答应给用户三张自拍和六张风景照，凑成九宫格；发朋友圈前会先让用户确认。", texts)
        self.assertIn("林知夏喜欢摄影，常拍海和傍晚的风景。", texts)
        backups = list(self.path.parent.glob("global_memory.json.bak_cleanup_*"))
        self.assertTrue(backups)
        self.assertIn("坚持自拍要自己拍", backups[0].read_text(encoding="utf-8"))

    def test_drop_obsolete_facts_no_match_does_not_write_backup(self):
        gm.add_facts(["普通事实"], path=self.path)
        removed = gm.drop_obsolete_facts(self.path)
        self.assertEqual(removed, [])
        self.assertFalse(list(self.path.parent.glob("global_memory.json.bak_cleanup_*")))


if __name__ == "__main__":
    unittest.main()
