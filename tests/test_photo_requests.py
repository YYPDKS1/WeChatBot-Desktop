# -*- coding: utf-8 -*-
"""4.6.1 photo/selfie request recognition + prompt building (no network/GPU)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import imagegen  # noqa: E402


class PhotoRequestTests(unittest.TestCase):
    def test_selfie_and_photo_requests_are_recognized(self) -> None:
        cases = {
            "你的自拍呢": (1, 0),
            "发我一张自拍": (1, 0),
            "发我几张自拍": (3, 0),
            "我想看你自拍": (1, 0),
            "看看你长什么样": (1, 0),
            "你的照片还没拍好啊": (1, 0),
            "我实验报告都交啦，你的照片还没拍好啊": (1, 0),
            "行，今天拍的照片记得发给我哦，我要看到你的自拍，我想发朋友圈呢": (1, 1),
            "今天拍的照片记得发给我哦": (0, 1),
            "发我几张风景照": (0, 3),
            "给我发点风景": (0, 3),
            "发我几张你的照片": (3, 0),
            "发我两张你的照片": (2, 0),
            "发我一张你的自拍": (1, 0),
            "拍好的照片发我": (1, 0),
            "你的自拍借我看一下": (1, 0),
        }
        for text, (sc, lc) in cases.items():
            with self.subTest(text=text):
                req = imagegen.extract_photo_request(text)
                self.assertIsNotNone(req, text)
                self.assertEqual((req["selfie_count"], req["landscape_count"]), (sc, lc), text)
                self.assertTrue(imagegen.is_photo_request(text), text)
                self.assertTrue(imagegen.is_image_request(text), text)

    def test_grid_and_mixed_counts(self) -> None:
        req = imagegen.extract_photo_request("我要九宫格，你给我发六张风景和三张自拍呗")
        self.assertIsNotNone(req)
        self.assertEqual(req["kind"], "mixed")
        self.assertEqual(req["selfie_count"], 3)
        self.assertEqual(req["landscape_count"], 6)
        self.assertEqual(req["total"], 9)
        self.assertTrue(req["grid"])

        req = imagegen.extract_photo_request("九宫格")
        self.assertEqual((req["selfie_count"], req["landscape_count"], req["total"]), (3, 6, 9))
        req = imagegen.extract_photo_request("九宫格，三张自拍")
        self.assertEqual((req["selfie_count"], req["landscape_count"]), (3, 6))
        req = imagegen.extract_photo_request("九宫格，六张风景")
        self.assertEqual((req["selfie_count"], req["landscape_count"]), (3, 6))
        req = imagegen.extract_photo_request("发我六张风景和三张自拍")
        self.assertEqual((req["selfie_count"], req["landscape_count"], req["total"]), (3, 6, 9))
        req = imagegen.extract_photo_request("发我两张自拍和一张风景")
        self.assertEqual((req["selfie_count"], req["landscape_count"]), (2, 1))

    def test_counts_are_capped_at_nine(self) -> None:
        req = imagegen.extract_photo_request("发我十张自拍")
        self.assertEqual(req["total"], 9)
        self.assertEqual(req["selfie_count"], 9)
        req = imagegen.extract_photo_request("发我十张风景照")
        self.assertEqual(req["total"], 9)
        self.assertEqual(req["landscape_count"], 9)

    def test_non_requests_are_not_intercepted(self) -> None:
        cases = [
            "其实你可以调用 AI 生成的功能，直接帮我生成的",
            "我不理解为啥现在不给我发了",
            "你之前给我发过你的照片的",
            "照片拍得怎么样",
            "帮我看看这张照片",
            "我想看看这张照片",
            "把图片发给我",
            "发个表情包",
            "今天天气怎么样",
            "你会画图吗",
            "怎么画图",
            "怎么拍自拍",
            "我要发朋友圈",
            "你发的照片真好看",
            "这是谁的照片",
            "谁拍的照片",
            "照片",
            "你的自拍借我发朋友圈",
            "帮我画一张猫",
            "我想看一张猫的图片",
            "帮我做个表格",
            "帮我写一段文案",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertIsNone(imagegen.extract_photo_request(text), text)
                self.assertFalse(imagegen.is_photo_request(text), text)

    def test_existing_draw_command_keeps_old_path(self) -> None:
        self.assertIsNone(imagegen.extract_photo_request("/画图 自拍"))
        self.assertTrue(imagegen.is_image_command("/画图 自拍"))
        self.assertTrue(imagegen.is_image_request("/画图 自拍"))
        # not a photo request, but still a normal image request
        for text in ("帮我画一张猫", "来一张猫咪壁纸", "我想看一张猫的图片", "帮我画一张自拍"):
            self.assertIsNone(imagegen.extract_photo_request(text), text)

    def test_build_photo_prompts(self) -> None:
        req = imagegen.extract_photo_request("我要九宫格，六张风景和三张自拍")
        prompts = imagegen.build_photo_prompts(req)
        self.assertEqual(len(prompts), 9)
        self.assertEqual([p["kind"] for p in prompts], ["selfie"] * 3 + ["landscape"] * 6)
        self.assertEqual([p["orientation"] for p in prompts], ["portrait"] * 3 + ["landscape"] * 6)
        for p in prompts:
            self.assertTrue(p["prompt"])
            self.assertLessEqual(len(p["prompt"]), imagegen.MAX_PROMPT_CHARS)
            if p["kind"] == "selfie":
                self.assertIn("黑色长直发", p["prompt"])
        self.assertEqual(len({p["prompt"] for p in prompts}), 9, "prompts should vary")
        req = imagegen.extract_photo_request("你的自拍呢")
        self.assertEqual(len(imagegen.build_photo_prompts(req)), 1)
        self.assertEqual(imagegen.build_photo_prompts(None), [])

    def test_ai_image_hint_covers_photos_without_refusal(self) -> None:
        hint = imagegen.auto_image_hint()
        self.assertTrue(hint)
        self.assertIn("发送图片能力", hint)
        self.assertIn("自拍", hint)
        self.assertIn("不要拒绝", hint)
        self.assertIn("黑色长直发", hint)


if __name__ == "__main__":
    unittest.main()
