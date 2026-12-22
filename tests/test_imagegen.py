# -*- coding: utf-8 -*-
"""Tests for local ComfyUI image generation (Z-Image-Turbo 720P -> SeedVR2 2K)."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app import config_store, imagegen, workspaces
from tests.mock_comfyui import DEFAULT_MODELS, MockComfyServer


class ImageIntentTests(unittest.TestCase):
    def test_commands_and_requests(self) -> None:
        positives = [
            "/画图 一只橘猫在窗台睡觉",
            "/生图 赛博朋克城市",
            "/image a cat",
            "/draw a cat",
            "帮我画一张猫",
            "画一张赛博朋克城市",
            "画个可爱的柴犬",
            "给我画一幅山水画",
            "可以帮我画一张猫吗",
            "帮我生成一张海报",
            "来一张猫咪壁纸",
            "我想要一张星空壁纸",
            "生成图片：夕阳下的海边",
            "配一张图",
            "帮我画个logo",
            "画一张竖版手机壁纸，内容是雪山",
            "把我们的对话画成漫画",
            "我想看一张猫的图片",
            "画只猫",
            "生成一张猫",
            "做一张贺卡",
            "帮我画一张猫发给我",
        ]
        for text in positives:
            with self.subTest(text=text):
                self.assertTrue(imagegen.is_image_request(text), text)
        negatives = [
            "今天天气怎么样",
            "帮我写一段文案",
            "帮我看看这张图片",
            "发个表情包",
            "你会画图吗",
            "你能生成图片吗",
            "怎么画图",
            "怎么生成一张图片",
            "怎么画一只猫",
            "画图软件推荐",
            "这个画风怎么样",
            "画面怎么样",
            "帮我做个表格",
            "写一份周报",
            "工作区",
            "/工作 做一份周报",
            "/发文件 图.png",
            "帮我识别图片",
            "把图片发给我",
            "生成图片的API是什么",
            "我想看看这张图片",
            "帮我做一张表格",
            "帮我做一个新功能",
            "做一张计划表",
        ]
        for text in negatives:
            with self.subTest(text=text):
                self.assertFalse(imagegen.is_image_request(text), text)
        self.assertTrue(imagegen.is_image_command("/画图 猫"))
        self.assertTrue(imagegen.is_image_command("/生图 猫"))
        self.assertTrue(imagegen.is_image_command("/image a cat"))
        self.assertFalse(imagegen.is_image_command("画图 猫"))
        self.assertEqual(imagegen.command_prompt("/画图 猫"), "猫")

    def test_prompt_extraction_and_orientation(self) -> None:
        cases = {
            "/画图 一只橘猫在窗台睡觉": ("一只橘猫在窗台睡觉", "landscape"),
            "帮我画一张猫": ("猫", "landscape"),
            "可以帮我画一张猫吗": ("猫", "landscape"),
            "给我画一幅山水画": ("山水画", "landscape"),
            "生成图片：夕阳下的海边": ("夕阳下的海边", "landscape"),
            "来一张猫咪壁纸": ("猫咪壁纸", "landscape"),
            "我想要一张星空壁纸": ("星空壁纸", "landscape"),
            "我想看一张猫的图片": ("猫的图片", "landscape"),
            "帮我画一张猫发给我": ("猫", "landscape"),
            "画一张猫，发给我": ("猫", "landscape"),
            "画一张竖版手机壁纸，内容是雪山": ("雪山", "portrait"),
            "帮我画个logo": ("", "square"),
            "来张二次元头像": ("二次元头像", "square"),
            "把我们的对话画成漫画": ("我们的对话，漫画风格", "landscape"),
            "画一张图": ("", "landscape"),
        }
        for text, (prompt, orientation) in cases.items():
            with self.subTest(text=text):
                req = imagegen.extract_image_request(text)
                self.assertEqual(req["prompt"], prompt)
                self.assertEqual(req["orientation"], orientation)
        # Group/timestamp envelope is stripped.
        req = imagegen.extract_image_request(
            "[2026-12-16 Wednesday 10:00:00] [群聊消息-来自群'619寝室群'-发送者:严培珂]:帮我画一张猫"
        )
        self.assertEqual(req["prompt"], "猫")
        self.assertTrue(req["raw"].startswith("帮我画一张猫"))

    def test_image_markers(self) -> None:
        text = "给你画了一张～\n[画图: 一只橘猫在洒满阳光的窗台上睡觉，旁边有拿铁和书]\n希望你喜欢"
        clean, markers = imagegen.split_image_markers(text)
        self.assertEqual(markers, ["一只橘猫在洒满阳光的窗台上睡觉，旁边有拿铁和书"])
        self.assertNotIn("画图", clean)
        self.assertIn("希望你喜欢", clean)
        clean2, markers2 = imagegen.split_image_markers("【画图：赛博朋克雨夜街道】")
        self.assertEqual(clean2, "")
        self.assertEqual(markers2, ["赛博朋克雨夜街道"])
        self.assertEqual(imagegen.split_image_markers("没有标记"), ("没有标记", []))
        # Markers are unique and capped.
        many = "[画图: a cat] [画图: a cat] [画图: a dog] [画图: a bird]"
        _clean, ms = imagegen.split_image_markers(many)
        self.assertEqual(ms, ["a cat", "a dog"])

    def test_config_defaults_expose_image_generation_fields(self) -> None:
        from app import config_schema

        for key in (
            "ENABLE_IMAGE_GENERATION",
            "COMFYUI_BASE_URL",
            "IMAGE_GEN_MODEL",
            "IMAGE_GEN_UPSCALE_MODEL",
            "IMAGE_GEN_AUTO",
            "IMAGE_GEN_ENHANCE_PROMPT",
            "IMAGE_GEN_TIMEOUT",
        ):
            self.assertIn(key, config_schema.DEFAULTS)
            self.assertIn(key, config_schema.FIELD_MAP)
        self.assertEqual(config_schema.FIELD_MAP["COMFYUI_BASE_URL"].default, "http://127.0.0.1:8188")
        self.assertEqual(config_schema.FIELD_MAP["IMAGE_GEN_MODEL"].default, "z_image_turbo_bf16.safetensors")
        self.assertEqual(config_schema.FIELD_MAP["IMAGE_GEN_UPSCALE_MODEL"].default, "seedvr2_7b_int8_convrot.safetensors")
        self.assertTrue(config_schema.DEFAULTS["ENABLE_IMAGE_GENERATION"])


class ImageGenBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_img_test_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.ws_root = self.root / "Workspaces"
        self.data = self.root / "data"
        self.data.mkdir(parents=True)
        (self.data / "config.py").write_text(
            "LISTEN_LIST = []\n"
            "DEEPSEEK_API_KEY = ''\n"
            "DEEPSEEK_BASE_URL = 'https://api.deepseek.com'\n"
            "MODEL = 'deepseek-flash'\n"
            "ENABLE_IMAGE_GENERATION = True\n"
            "COMFYUI_BASE_URL = 'http://127.0.0.1:8188'\n"
            "IMAGE_GEN_MODEL = 'z_image_turbo_bf16.safetensors'\n"
            "IMAGE_GEN_UPSCALE_MODEL = 'seedvr2_7b_int8_convrot.safetensors'\n"
            "IMAGE_GEN_AUTO = True\n"
            "IMAGE_GEN_ENHANCE_PROMPT = True\n"
            "IMAGE_GEN_TIMEOUT = 600\n",
            encoding="utf-8",
        )
        self._old_env = {k: os.environ.get(k) for k in ("WECHATBOT_WORKSPACE_ROOT", "WECHATBOT_DATA_DIR")}
        os.environ["WECHATBOT_WORKSPACE_ROOT"] = str(self.ws_root)
        os.environ["WECHATBOT_DATA_DIR"] = str(self.data)
        self.server = MockComfyServer()
        self.addCleanup(self.server.close)
        config_store.save_config({"COMFYUI_BASE_URL": self.server.url, "DEEPSEEK_API_KEY": ""})
        self.ws = workspaces.ensure_wechat_workspace("画图测试")

    def tearDown(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class ImageComfyTests(ImageGenBase):
    def test_check_comfy_ok_and_missing_models(self) -> None:
        ok = imagegen.check_comfy()
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["version"], "0.46.3-test")
        self.assertEqual(ok["missing"], [])
        self.assertIn("Z-Image Turbo 模型", ok["models"])
        self.assertTrue(ok["models"]["SeedVR2 7B 模型"]["available"])

        # Override config to a missing model name -> friendly missing list.
        bad = imagegen.check_comfy(
            config_override={
                "COMFYUI_BASE_URL": self.server.url,
                "IMAGE_GEN_MODEL": "does_not_exist.safetensors",
                "IMAGE_GEN_UPSCALE_MODEL": "seedvr2_7b_int8_convrot.safetensors",
            }
        )
        self.assertFalse(bad["ok"])
        self.assertIn("does_not_exist.safetensors", bad["error"])
        # Empty server model list -> missing.
        self.server.models = {"UNETLoader": [], "CLIPLoader": [], "VAELoader": []}
        empty = imagegen.check_comfy()
        self.assertFalse(empty["ok"])
        self.assertTrue(empty["missing"])

    def test_generate_landscape_with_mock_comfy(self) -> None:
        result = imagegen.generate_image(
            "一只橘猫趴在洒满阳光的窗台上睡觉，旁边有一杯拿铁和一本翻开的书，温暖的午后光线",
            self.ws,
            enhance=False,
            request_text="帮我画一张橘猫",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["orientation"], "landscape")
        self.assertEqual((result["source_width"], result["source_height"]), (1280, 720))
        self.assertEqual((result["width"], result["height"]), (2560, 1440))
        self.assertTrue(result["rel_path"].startswith("images/"))
        target = Path(result["path"])
        self.assertTrue(target.is_file())
        self.assertGreater(target.stat().st_size, 1000)
        self.assertEqual(result["model"], "z_image_turbo_bf16.safetensors")
        self.assertEqual(result["upscaler"], "seedvr2_7b_int8_convrot.safetensors")
        self.assertEqual(len(self.server.prompts), 2)
        z_wf, s_wf = self.server.prompts
        # Z-Image workflow: 720P, 8 steps, turbo sampler, prompt text.
        self.assertEqual(z_wf["6"]["inputs"]["width"], 1280)
        self.assertEqual(z_wf["6"]["inputs"]["height"], 720)
        self.assertEqual(z_wf["8"]["inputs"]["steps"], 8)
        self.assertEqual(z_wf["8"]["inputs"]["sampler_name"], "res_multistep")
        self.assertEqual(z_wf["1"]["inputs"]["unet_name"], "z_image_turbo_bf16.safetensors")
        self.assertIn("橘猫", z_wf["4"]["inputs"]["text"])
        # SeedVR2 workflow: 7B model, multiplier 2.0, upload used.
        self.assertEqual(s_wf["6"]["inputs"]["unet_name"], "seedvr2_7b_int8_convrot.safetensors")
        self.assertEqual(s_wf["2"]["inputs"]["resize_type.multiplier"], 2.0)
        self.assertEqual(s_wf["4"]["inputs"]["vae_name"], "seedvr2_ema_vae_fp16.safetensors")
        self.assertTrue(s_wf["1"]["inputs"]["image"].endswith(".png"))
        self.assertEqual(len(self.server.uploads), 1)
        # Saved file is a valid 2K PNG.
        from PIL import Image

        with Image.open(target) as im:
            self.assertEqual(im.size, (2560, 1440))
            self.assertEqual(im.format, "PNG")

    def test_portrait_and_square_orientations(self) -> None:
        port = imagegen.generate_image("雪山，竖版手机壁纸", self.ws, orientation="portrait", enhance=False)
        self.assertEqual((port["source_width"], port["source_height"]), (720, 1280))
        self.assertEqual((port["width"], port["height"]), (1440, 2560))
        self.assertEqual(port["orientation"], "portrait")
        sq = imagegen.generate_image("二次元头像", self.ws, orientation="square", enhance=False)
        self.assertEqual((sq["source_width"], sq["source_height"]), (1024, 1024))
        self.assertEqual((sq["width"], sq["height"]), (2048, 2048))
        self.assertNotEqual(port["path"], sq["path"])

    def test_missing_prompt_model_failure_and_comfy_down(self) -> None:
        with self.assertRaises(imagegen.ImageGenError):
            imagegen.generate_image("   ", self.ws, enhance=False)
        # Workflow execution error -> friendly ImageGenError.
        self.server.fail = "zimage"
        with self.assertRaises(imagegen.ImageGenError) as ctx:
            imagegen.generate_image("一只猫", self.ws, enhance=False)
        self.assertIn("失败", str(ctx.exception))
        self.server.fail = None
        # Disabled in config.
        config_store.save_config({"ENABLE_IMAGE_GENERATION": False})
        with self.assertRaises(imagegen.ImageGenError) as ctx2:
            imagegen.generate_image("一只猫", self.ws, enhance=False)
        self.assertIn("关闭", str(ctx2.exception))
        config_store.save_config({"ENABLE_IMAGE_GENERATION": True})
        # ComfyUI down: point to a closed local port.
        self.server.close()
        config_store.save_config({"COMFYUI_BASE_URL": "http://127.0.0.1:9"})
        down = imagegen.check_comfy(timeout=0.6)
        self.assertFalse(down["ok"])
        self.assertIn("无法连接", down["error"])
        with self.assertRaises(imagegen.ImageGenError) as ctx3:
            imagegen.generate_image("一只猫", self.ws, enhance=False)
        self.assertIn("ComfyUI", str(ctx3.exception))

    def test_timeout_is_friendly(self) -> None:
        self.server.delay = 5.0
        with mock.patch.object(imagegen, "_stage_timeout", return_value=2):
            with self.assertRaises(imagegen.ImageGenError) as ctx:
                imagegen.generate_image("一只猫", self.ws, enhance=False)
        self.assertIn("超时", str(ctx.exception))

    def test_prompt_enhancement_and_fallback(self) -> None:
        # No key -> no enhancement call, raw prompt used.
        called = []
        original = imagegen.enhance_prompt

        def spy(*args, **kwargs):
            called.append(True)
            return original(*args, **kwargs)

        with mock.patch.object(imagegen, "enhance_prompt", side_effect=spy):
            result = imagegen.generate_image("一只猫", self.ws, enhance=True)
        self.assertFalse(result["enhanced"])
        self.assertEqual(called, [True])
        # With a fake key and mocked DeepSeek, prompt is enhanced.
        config_store.save_config({"DEEPSEEK_API_KEY": "sk-test"})
        with mock.patch("app.ai.chat_once", return_value="一只橘猫趴在阳光窗台上睡觉，暖色午后光线，高清细节") as mocked:
            result2 = imagegen.generate_image("画我们刚才聊的猫", self.ws, enhance=True)
        self.assertTrue(result2["enhanced"])
        self.assertIn("橘猫", result2["prompt"])
        self.assertTrue(mocked.called)
        self.assertIn("橘猫", self.server.prompts[-2]["4"]["inputs"]["text"])
        # Enhancement failure falls back to raw prompt.
        with mock.patch("app.ai.chat_once", side_effect=RuntimeError("deepseek down")):
            result3 = imagegen.generate_image("雪山日落", self.ws, enhance=True)
        self.assertFalse(result3["enhanced"])
        self.assertEqual(result3["prompt"], "雪山日落")

    def test_should_enhance_prompt(self) -> None:
        config_store.save_config({"DEEPSEEK_API_KEY": "sk-test", "IMAGE_GEN_ENHANCE_PROMPT": True})
        self.assertTrue(imagegen.should_enhance_prompt("一只猫"))
        self.assertFalse(imagegen.should_enhance_prompt("一只非常具体的猫" * 20))
        self.assertTrue(imagegen.should_enhance_prompt("画我们刚才聊的场景" + "很长的描述" * 20))
        config_store.save_config({"IMAGE_GEN_ENHANCE_PROMPT": False})
        self.assertFalse(imagegen.should_enhance_prompt("一只猫"))


if __name__ == "__main__":
    unittest.main()
