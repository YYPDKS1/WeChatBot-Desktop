# -*- coding: utf-8 -*-
"""End-to-end DeepSeek tests for the forum / NPC backend.

Every test points the shared DeepSeek config at a local mock HTTP server that
implements ``POST /v1/chat/completions`` (OpenAI-compatible).  No test uses a
real API key or makes a real network request.

Covered:

* regular forum posts / replies / likes feed / NPC comments go through
  ``app.forum._chat_completion`` with ``deepseek-flash`` and
  ``thinking={"type": "disabled"}``; shared ``DEEPSEEK_API_KEY`` / base /
  model fallback when ``FORUM_*`` / ``ONLINE_*`` keys are empty;
* hot topics use the DeepSeek server-side ``deepseek_web_search`` tool, require
  only ``ENABLE_ONLINE_API`` (no separate ``ONLINE_API_KEY``), and force
  ``deepseek-flash`` for DeepSeek online requests;
* tool / online failures fall back to local generation without breaking posts;
* non-DeepSeek custom bases do not receive DeepSeek-only fields;
* DeepSeek HTTP 200 body errors and ``content_filter`` are surfaced as friendly
  ``AIError`` / safe fallbacks.
"""
from __future__ import annotations

import http.server
import json
import random
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import forum, npc  # noqa: E402
from tests.helpers import ForumTestCase  # noqa: E402

SHARED_KEY = "sk-shared-test"


# ---------------------------------------------------------------------------
# Mock DeepSeek server
# ---------------------------------------------------------------------------
def _prompt_of(payload: dict) -> str:
    messages = payload.get("messages") or []
    if messages and isinstance(messages[0], dict):
        return str(messages[0].get("content") or "")
    return ""


def _ok(content: str, model: str = "deepseek-flash"):
    return 200, {
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "created": 1700000000,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


def _body_error(message: str, code: str = "invalid_request_error", type_: str = "invalid_request_error"):
    """DeepSeek-style error returned with HTTP 200 (no/empty choices)."""
    return 200, {"error": {"message": message, "type": type_, "code": code}}


def _http_error(status: int, message: str, code: str = "invalid_request_error"):
    return status, {"error": {"message": message, "type": "invalid_request_error", "code": code}}


def _content_filter(content: str | None = ""):
    return 200, {
        "id": "chatcmpl-filter",
        "object": "chat.completion",
        "created": 1700000000,
        "model": "deepseek-flash",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "content_filter",
            }
        ],
    }


class MockDeepSeekServer:
    """Tiny OpenAI-compatible ``/v1/chat/completions`` mock recording requests."""

    def __init__(self, responder):
        self.responder = responder
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # keep test output clean
                pass

            def do_POST(self):
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception:
                    payload = {"_raw": raw.decode("utf-8", "replace")}
                headers = {key.lower(): value for key, value in self.headers.items()}
                with outer._lock:
                    outer.requests.append(
                        {"path": self.path, "headers": headers, "json": payload}
                    )
                try:
                    status, body = outer.responder(payload)
                except Exception as exc:  # pragma: no cover - test bug guard
                    status, body = 500, {"error": {"message": f"mock responder failed: {exc}"}}
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self._thread.start()

    @property
    def payloads(self) -> list[dict]:
        with self._lock:
            return [request["json"] for request in self.requests]

    def reset(self) -> None:
        with self._lock:
            self.requests.clear()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


# ---------------------------------------------------------------------------
# Base test case
# ---------------------------------------------------------------------------
class DeepSeekForumTestCase(ForumTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = MockDeepSeekServer(self._default_responder)
        self.addCleanup(self.server.close)
        self.base_url = self.server.base_url
        self.write_deepseek_config()

    # -- fixtures ----------------------------------------------------------
    def _default_responder(self, payload: dict):
        prompt = _prompt_of(payload)
        if "中文互联网主要新闻与热点" in prompt:
            return _ok("热点A\n热点B")
        if "用户的话" in prompt:
            return _ok("回复：哈哈，确实如此～")
        if "内容聚合" in prompt:
            return _ok("小明 - 今晚的晚霞真好看 #日常\n博主B - 好想去看海")
        if "NPC" in prompt:
            return _ok("回复：哈哈，太真实了")
        if "内容类型和tag使用" in prompt:
            return _ok("今天去海边吹风了 风很大 #日常")
        return _ok("好的")

    def write_deepseek_config(self, **overrides) -> None:
        values = {
            "LISTEN_LIST": [["2", "角色1"]],
            # 用户只填共享的 DeepSeek Key / base / model；论坛与联网卡片留空。
            "DEEPSEEK_API_KEY": SHARED_KEY,
            "DEEPSEEK_BASE_URL": self.base_url,
            "MODEL": "deepseek-flash",
            "TEMPERATURE": 0.7,
            "MAX_TOKEN": 2000,
            "ENABLE_FORUM_CUSTOM_MODEL": False,
            "FORUM_BASE_URL": "",
            "FORUM_API_KEY": "",
            "FORUM_MODEL": "",
            "FORUM_TEMPERATURE": 1.0,
            "FORUM_MAX_TOKEN": 1200,
            "ENABLE_ONLINE_API": True,
            "ONLINE_API_KEY": "",
            "ONLINE_BASE_URL": "",
            "ONLINE_MODEL": "",
            "ONLINE_API_TEMPERATURE": 0.5,
            "ONLINE_API_MAX_TOKEN": 600,
        }
        values.update(overrides)
        self.write_config(**values)

    def auth_of(self, index: int = 0) -> str:
        return self.server.requests[index]["headers"].get("authorization", "")


# ===========================================================================
# Regular forum generation
# ===========================================================================
class TestDeepSeekForumPost(DeepSeekForumTestCase):
    def test_refresh_forum_uses_deepseek_flash_and_shared_key(self):
        # FORUM_API_KEY/FORUM_BASE_URL/FORUM_MODEL 为空，Forum 卡片未启用独立模型：
        # 应回退共享 DEEPSEEK_API_KEY / base / model。
        result = forum.refresh_forum("角色1", use_online=False, generate_npcs=False)
        self.assertTrue(result["has_new_content"])
        post = result["post"]
        self.assertEqual(post["content"], "今天去海边吹风了 风很大 #日常")
        self.assertEqual(len(self.server.requests), 1)

        req = self.server.requests[0]
        self.assertEqual(req["path"], "/v1/chat/completions")
        self.assertEqual(self.auth_of(0), f"Bearer {SHARED_KEY}")
        payload = req["json"]
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertNotIn("tools", payload)
        self.assertAlmostEqual(payload["temperature"], 0.7)
        self.assertEqual(payload["max_tokens"], 2000)
        prompt = _prompt_of(payload)
        self.assertIn("内容类型和tag使用", prompt)
        self.assertIn("# 角色1", prompt)

    def test_shared_key_fallback_when_forum_custom_enabled_but_empty(self):
        # 开启“独立论坛模型”但三项目留空：仍回退共享 DeepSeek 配置。
        self.write_deepseek_config(ENABLE_FORUM_CUSTOM_MODEL=True)
        result = forum.refresh_forum("角色1", use_online=False, generate_npcs=False)
        self.assertTrue(result["has_new_content"])
        self.assertEqual(len(self.server.requests), 1)
        payload = self.server.requests[0]["json"]
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(self.auth_of(0), f"Bearer {SHARED_KEY}")

    def test_forum_custom_non_deepseek_model_gets_no_deepseek_fields(self):
        self.write_deepseek_config(
            ENABLE_FORUM_CUSTOM_MODEL=True,
            FORUM_BASE_URL=self.base_url,
            FORUM_API_KEY="forum-key",
            FORUM_MODEL="my-custom-model",
            FORUM_TEMPERATURE=0.3,
            FORUM_MAX_TOKEN=1234,
        )
        result = forum.refresh_forum("角色1", use_online=False, generate_npcs=False)
        self.assertTrue(result["has_new_content"])
        self.assertEqual(len(self.server.requests), 1)
        payload = self.server.requests[0]["json"]
        self.assertEqual(payload["model"], "my-custom-model")
        self.assertEqual(self.auth_of(0), "Bearer forum-key")
        self.assertNotIn("thinking", payload)
        self.assertNotIn("tools", payload)
        self.assertAlmostEqual(payload["temperature"], 0.3)
        self.assertEqual(payload["max_tokens"], 1234)

    def test_non_deepseek_custom_base_ignores_tools_and_thinking_args(self):
        settings = {
            "base_url": self.base_url,
            "api_key": "custom-key",
            "model": "my-custom-model",
            "temperature": 0.2,
            "max_tokens": 50,
        }
        text = forum._chat_completion(
            "你好",
            settings=settings,
            tools=[{"type": "deepseek_web_search"}],
            thinking=True,
        )
        self.assertEqual(text, "好的")
        self.assertEqual(len(self.server.requests), 1)
        payload = self.server.requests[0]["json"]
        self.assertEqual(payload["model"], "my-custom-model")
        self.assertEqual(self.auth_of(0), "Bearer custom-key")
        self.assertNotIn("thinking", payload)
        self.assertNotIn("tools", payload)

    def test_chat_completion_exposes_tools_and_thinking(self):
        settings = forum.active_forum_settings()
        text = forum._chat_completion(
            "你好",
            settings=settings,
            tools=[{"type": "deepseek_read_url"}],
            thinking=True,
        )
        self.assertEqual(text, "好的")
        payload = self.server.requests[0]["json"]
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"], {"type": "enabled"})
        self.assertEqual(payload["tools"], [{"type": "deepseek_read_url"}])

        self.server.reset()
        forum._chat_completion("你好", settings=settings)
        payload = self.server.requests[0]["json"]
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertNotIn("tools", payload)


# ===========================================================================
# DeepSeek web-search hot topics
# ===========================================================================
class TestDeepSeekWebSearch(DeepSeekForumTestCase):
    def test_online_hot_topics_use_web_search_without_online_key(self):
        # 只有共享 DEEPSEEK_API_KEY；ONLINE_API_KEY/ONLINE_BASE_URL/ONLINE_MODEL 为空。
        self.assertEqual(forum.load_config()["ONLINE_API_KEY"], "")
        self.assertEqual(forum.load_config()["FORUM_API_KEY"], "")
        result = forum.generate_forum_post("角色1", use_online=True)
        self.assertTrue(result["should_post"])
        self.assertTrue(result["used_online"])
        self.assertEqual(result["content"], "今天去海边吹风了 风很大 #日常")
        self.assertEqual(len(self.server.requests), 2)

        hot_req = self.server.requests[0]
        hot_payload = hot_req["json"]
        self.assertEqual(self.auth_of(0), f"Bearer {SHARED_KEY}")
        self.assertEqual(hot_payload["model"], "deepseek-flash")
        self.assertEqual(hot_payload["thinking"], {"type": "disabled"})
        self.assertEqual(hot_payload["tools"], [{"type": "deepseek_web_search"}])
        self.assertAlmostEqual(hot_payload["temperature"], 0.5)
        self.assertEqual(hot_payload["max_tokens"], 300)  # min(ONLINE_API_MAX_TOKEN=600, 300)
        hot_prompt = _prompt_of(hot_payload)
        self.assertIn("中文互联网主要新闻与热点", hot_prompt)
        self.assertIn("3-5条", hot_prompt)

        post_payload = self.server.requests[1]["json"]
        self.assertEqual(self.auth_of(1), f"Bearer {SHARED_KEY}")
        self.assertEqual(post_payload["model"], "deepseek-flash")
        self.assertEqual(post_payload["thinking"], {"type": "disabled"})
        self.assertNotIn("tools", post_payload)
        self.assertAlmostEqual(post_payload["temperature"], 0.7)
        self.assertEqual(post_payload["max_tokens"], 2000)
        post_prompt = _prompt_of(post_payload)
        self.assertIn("今日热点参考", post_prompt)
        self.assertIn("热点A", post_prompt)
        self.assertIn("热点B", post_prompt)

    def test_online_model_forced_to_deepseek_flash(self):
        self.write_deepseek_config(MODEL="deepseek-v4-pro", ONLINE_MODEL="deepseek-v4-pro")
        result = forum.generate_forum_post("角色1", use_online=True)
        self.assertTrue(result["used_online"])
        self.assertEqual(len(self.server.requests), 2)
        hot_payload = self.server.requests[0]["json"]
        # 联网工具只支持 deepseek-flash：即使在线卡片填了 v4-pro 也会被纠正。
        self.assertEqual(hot_payload["model"], "deepseek-flash")
        self.assertEqual(hot_payload["tools"], [{"type": "deepseek_web_search"}])
        self.assertEqual(hot_payload["thinking"], {"type": "disabled"})
        post_payload = self.server.requests[1]["json"]
        self.assertEqual(post_payload["model"], "deepseek-v4-pro")
        self.assertEqual(post_payload["thinking"], {"type": "disabled"})
        self.assertNotIn("tools", post_payload)

    def test_online_model_forced_to_flash_for_official_deepseek_base(self):
        # 官方 DeepSeek base + 自定义在线模型名 → 联网请求必须改为 deepseek-flash。
        # 用 mock 标记官方 base（请求仍发到本地 mock server）。
        from unittest import mock

        self.write_deepseek_config(ONLINE_MODEL="custom-online-model")
        with mock.patch("app.deepseek.is_deepseek_base", return_value=True):
            brief = forum._fetch_online_hot_topics()
        self.assertEqual(brief, "热点A\n热点B")
        self.assertEqual(len(self.server.requests), 1)
        payload = self.server.requests[0]["json"]
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["tools"], [{"type": "deepseek_web_search"}])
        self.assertEqual(payload["thinking"], {"type": "disabled"})

    def test_online_disabled_sends_no_tools(self):
        self.write_deepseek_config(ENABLE_ONLINE_API=False)
        result = forum.generate_forum_post("角色1", use_online=True)
        self.assertTrue(result["should_post"])
        self.assertFalse(result["used_online"])
        self.assertEqual(len(self.server.requests), 1)
        payload = self.server.requests[0]["json"]
        self.assertNotIn("tools", payload)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertNotIn("今日热点参考", _prompt_of(payload))

    def test_online_without_any_key_makes_no_http_request(self):
        self.write_deepseek_config(
            DEEPSEEK_API_KEY="", ONLINE_API_KEY="", FORUM_API_KEY=""
        )
        with self.assertRaises(forum.AIUnavailableError):
            forum.generate_forum_post("角色1", use_online=True)
        with self.assertRaises(forum.AIUnavailableError):
            forum.refresh_likes_feed("角色1")
        self.assertEqual(self.server.requests, [])

    def test_online_tool_failure_falls_back_to_local_generation(self):
        def responder(payload):
            prompt = _prompt_of(payload)
            if "中文互联网主要新闻与热点" in prompt:
                if self._mode == "http400":
                    return _http_error(400, "deepseek_web_search is not available", "invalid_tools")
                return _body_error("Service busy", code="server_error", type_="server_error")
            if "内容类型和tag使用" in prompt:
                return _ok("今天天气不错，出去走走吧")
            return _ok("好的")

        self._mode = "http400"
        self.server.responder = responder
        result = forum.refresh_forum("角色1", use_online=True, generate_npcs=False)
        self.assertTrue(result["has_new_content"])
        self.assertEqual(result["post"]["content"], "今天天气不错，出去走走吧")
        self.assertEqual(len(self.server.requests), 2)
        self.assertEqual(self.server.requests[0]["json"]["tools"], [{"type": "deepseek_web_search"}])
        self.assertNotIn("tools", self.server.requests[1]["json"])
        self.assertNotIn("今日热点参考", _prompt_of(self.server.requests[1]["json"]))

        # HTTP 200 body error from the online request is also treated as a soft failure.
        self.server.reset()
        self._mode = "error200"
        result = forum.refresh_forum("角色1", use_online=True, generate_npcs=False)
        self.assertTrue(result["has_new_content"])
        self.assertEqual(len(self.server.requests), 2)
        self.assertEqual(self.server.requests[0]["json"]["tools"], [{"type": "deepseek_web_search"}])
        self.assertNotIn("今日热点参考", _prompt_of(self.server.requests[1]["json"]))

    def test_likes_feed_online_tool_failure_falls_back(self):
        def responder(payload):
            prompt = _prompt_of(payload)
            if "中文互联网主要新闻与热点" in prompt:
                return _http_error(400, "deepseek_web_search is not available", "invalid_tools")
            if "内容聚合" in prompt:
                return _ok("A - 内容一\nB - 内容二")
            return _ok("好的")

        self.server.responder = responder
        result = forum.refresh_likes_feed("角色1")
        self.assertTrue(result["has_new_content"])
        self.assertEqual([item["content"] for item in result["items"]], ["内容一", "内容二"])
        self.assertEqual(len(self.server.requests), 2)
        self.assertEqual(self.server.requests[0]["json"]["tools"], [{"type": "deepseek_web_search"}])
        self.assertNotIn("tools", self.server.requests[1]["json"])
        self.assertNotIn("今日热点（仅作参考", _prompt_of(self.server.requests[1]["json"]))


# ===========================================================================
# Likes feed / replies / NPC comments
# ===========================================================================
class TestDeepSeekOtherFeatures(DeepSeekForumTestCase):
    def test_likes_feed_online_uses_web_search_and_shared_key(self):
        result = forum.refresh_likes_feed("角色1")  # None → 跟随 ENABLE_ONLINE_API
        self.assertTrue(result["has_new_content"])
        self.assertEqual(
            [item["content"] for item in result["items"]],
            ["今晚的晚霞真好看 #日常", "好想去看海"],
        )
        self.assertEqual(len(self.server.requests), 2)

        hot_payload = self.server.requests[0]["json"]
        self.assertEqual(self.auth_of(0), f"Bearer {SHARED_KEY}")
        self.assertEqual(hot_payload["model"], "deepseek-flash")
        self.assertEqual(hot_payload["thinking"], {"type": "disabled"})
        self.assertEqual(hot_payload["tools"], [{"type": "deepseek_web_search"}])
        self.assertEqual(hot_payload["max_tokens"], 500)  # min(600, 500)
        self.assertAlmostEqual(hot_payload["temperature"], 0.5)
        self.assertIn("5-8条", _prompt_of(hot_payload))

        feed_payload = self.server.requests[1]["json"]
        self.assertEqual(self.auth_of(1), f"Bearer {SHARED_KEY}")
        self.assertEqual(feed_payload["model"], "deepseek-flash")
        self.assertEqual(feed_payload["thinking"], {"type": "disabled"})
        self.assertNotIn("tools", feed_payload)
        self.assertEqual(feed_payload["max_tokens"], 400)  # min(MAX_TOKEN=2000, 400)
        self.assertAlmostEqual(feed_payload["temperature"], 0.7)
        feed_prompt = _prompt_of(feed_payload)
        self.assertIn("今日热点（仅作参考", feed_prompt)
        self.assertIn("热点A", feed_prompt)
        # 喜欢动态已落盘
        self.assertEqual(len(forum.get_likes_feed("角色1")), 2)

    def test_reply_likes_npc_and_npc_post_comments_use_deepseek(self):
        post = forum.add_forum_post("角色1", "种子帖子", generate_npcs=False)
        self.assertEqual(self.server.requests, [])  # 手动发帖不调用 AI

        reply = forum.reply_to_post("角色1", post["id"], "我也想去海边")
        self.assertEqual(reply["my_comment"]["content"], "我也想去海边")
        self.assertEqual(reply["ai_comment"]["content"], "哈哈，确实如此～")

        feed = forum.refresh_likes_feed("角色1", use_online=False)
        self.assertEqual(len(feed["items"]), 2)

        npc.save_npc_config(
            {
                "selected_npcs": ["小明"],
                "npc_settings": {
                    "小明": {
                        "language_style": "casual",
                        "relationship": "friend",
                        "example_output": "",
                        "other_settings": "",
                    }
                },
            }
        )
        added = forum.generate_npc_comments_for_post(
            "角色1", post["id"], reply_probability=1.0, rng=random.Random(1)
        )
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["npc_name"], "小明")
        self.assertEqual(added[0]["content"], "哈哈，太真实了")
        self.assertEqual(added[0]["author"], "npc")

        direct = npc.generate_npc_comments(
            "角色1", "另一条动态", reply_probability=1.0, rng=random.Random(2)
        )
        self.assertEqual(len(direct), 1)
        self.assertEqual(direct[0]["content"], "哈哈，太真实了")

        self.assertEqual(len(self.server.requests), 4)
        expected_max_tokens = [120, 400, 120, 120]
        for index, request in enumerate(self.server.requests):
            payload = request["json"]
            self.assertEqual(self.auth_of(index), f"Bearer {SHARED_KEY}")
            self.assertEqual(payload["model"], "deepseek-flash")
            self.assertEqual(payload["thinking"], {"type": "disabled"})
            self.assertNotIn("tools", payload)
            self.assertAlmostEqual(payload["temperature"], 0.7)
            self.assertEqual(payload["max_tokens"], expected_max_tokens[index], index)
        self.assertIn("用户的话", _prompt_of(self.server.requests[0]["json"]))
        self.assertIn("内容聚合", _prompt_of(self.server.requests[1]["json"]))
        self.assertIn("NPC", _prompt_of(self.server.requests[2]["json"]))
        self.assertIn("NPC", _prompt_of(self.server.requests[3]["json"]))

        stored = forum.get_forum_post("角色1", post["id"])
        self.assertEqual(
            [comment["author"] for comment in stored["comments"]],
            ["me", "character", "npc"],
        )


# ===========================================================================
# DeepSeek HTTP 200 body errors / content_filter
# ===========================================================================
class TestDeepSeekErrors(DeepSeekForumTestCase):
    def test_http_200_body_errors_raise_friendly_ai_error(self):
        cases = [
            (
                {"error": {"message": "Invalid model", "type": "invalid_request_error", "code": "model_not_found"}},
                "Invalid model",
            ),
            (
                {
                    "error": {"message": "Service busy", "type": "server_error", "code": "busy"},
                    "choices": [],
                },
                "Service busy",
            ),
            (
                {"error": {"message": "content_filter triggered", "code": "content_filter"}},
                "安全策略过滤",
            ),
        ]
        for body, expected in cases:
            with self.subTest(expected=expected):
                self.server.reset()
                self.server.responder = lambda payload, _body=body: (200, _body)
                with self.assertRaises(forum.AIError) as ctx:
                    forum._chat_completion("你好", settings=forum.active_forum_settings())
                self.assertNotIsInstance(ctx.exception, forum.AIUnavailableError)
                self.assertIn(expected, str(ctx.exception))
                self.assertEqual(len(self.server.requests), 1)
                # 错误体不会变成一条伪造帖子
                self.assertEqual(forum.get_forum_posts("角色1"), [])

    def test_forum_post_surfaces_200_body_error_without_placeholder(self):
        self.server.responder = lambda payload: _body_error(
            "Invalid model", code="model_not_found"
        )
        with self.assertRaises(forum.AIError) as ctx:
            forum.refresh_forum("角色1", use_online=False, generate_npcs=False)
        self.assertIn("Invalid model", str(ctx.exception))
        self.assertEqual(forum.get_forum_posts("角色1"), [])
        self.assertEqual(len(self.server.requests), 1)

    def test_content_filter_raises_and_reply_falls_back(self):
        for filtered in ("", None):
            with self.subTest(content=filtered):
                self.server.reset()
                self.server.responder = lambda payload, _c=filtered: _content_filter(_c)
                with self.assertRaises(forum.AIError) as ctx:
                    forum.generate_forum_post("角色1", use_online=False)
                self.assertIn("安全策略过滤", str(ctx.exception))
                self.assertEqual(forum.get_forum_posts("角色1"), [])

        # 喜欢动态遇到内容过滤：向上抛 AIError，不写入空 feed。
        self.server.reset()
        self.server.responder = lambda payload: _content_filter("")
        with self.assertRaises(forum.AIError):
            forum.refresh_likes_feed("角色1", use_online=False)
        self.assertEqual(forum.get_likes_feed("角色1"), [])

        # 用户回复：内容过滤不阻断用户评论，AI 回复退化为旧版兜底文案。
        post = forum.add_forum_post("角色1", "种子帖子", generate_npcs=False)
        self.server.reset()
        self.server.responder = lambda payload: _content_filter("")
        result = forum.reply_to_post("角色1", post["id"], "过滤测试")
        self.assertEqual(result["my_comment"]["content"], "过滤测试")
        self.assertEqual(result["ai_comment"]["content"], "了解！")
        self.assertEqual(len(self.server.requests), 1)
        payload = self.server.requests[0]["json"]
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        stored = forum.get_forum_post("角色1", post["id"])
        self.assertEqual([c["author"] for c in stored["comments"]], ["me", "character"])


# ===========================================================================
# Non-AI paths stay offline
# ===========================================================================
class TestNonAiPathsStayOffline(DeepSeekForumTestCase):
    def test_manual_forum_operations_do_not_call_server(self):
        post = forum.add_forum_post("角色1", "手动帖子", generate_npcs=False)
        self.assertEqual(len(forum.get_forum_posts("角色1")), 1)
        forum.toggle_like_forum_post("角色1", post["id"], like_state=True)
        forum.add_forum_comment("角色1", post["id"], "手动评论")
        self.assertEqual([p["id"] for p in forum.get_liked_forum_posts("角色1")], [post["id"]])
        self.assertEqual(len(forum.get_thread_posts("角色1")), 1)
        forum.delete_forum_post("角色1", post["id"])
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
