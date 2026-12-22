# -*- coding: utf-8 -*-
"""Tests for the WeChat global agent (4.10.0).

Covers:
  * command / marker / natural-language intent helpers,
  * WeChatGateway against a fake wx client (any contact / group can be
    messaged, text / voice / image / Moments / voice call / friend requests / memory),
  * the DeepSeek function-calling loop against a local mock server,
  * light static checks that bot.py wires the agent.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config_store, wechat_agent, workspaces  # noqa: E402

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _MockFunctionServer:
    """Tiny local OpenAI-compatible server that returns scripted tool calls."""

    def __init__(self, script: list[dict]):
        self.script = list(script)
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("content-length", "0") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                with outer._lock:
                    outer.requests.append(body)
                    step = outer.script.pop(0) if outer.script else {"content": "完成。"}
                message = {"role": "assistant", "content": step.get("content", "")}
                if step.get("tool_calls"):
                    message["tool_calls"] = step["tool_calls"]
                resp = {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": body.get("model"),
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls" if step.get("tool_calls") else "stop",
                            "message": message,
                        }
                    ],
                }
                data = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass


def _tool_call(call_id: str, name: str, args: dict) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }


class AgentTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_agent_test_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.ws_root = self.root / "Workspaces"
        self.data = self.root / "data"
        self.data.mkdir(parents=True)
        (self.data / "config.py").write_text(
            "LISTEN_LIST = [['2', '角色1'], ['333', '角色1']]\n"
            "DEEPSEEK_API_KEY = ''\n"
            "DEEPSEEK_BASE_URL = 'https://api.deepseek.com'\n"
            "MODEL = 'deepseek-flash'\n",
            encoding="utf-8",
        )
        self._old_env = {k: os.environ.get(k) for k in ("WECHATBOT_WORKSPACE_ROOT", "WECHATBOT_DATA_DIR")}
        os.environ["WECHATBOT_WORKSPACE_ROOT"] = str(self.ws_root)
        os.environ["WECHATBOT_DATA_DIR"] = str(self.data)
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# --------------------------------------------------------------------------- pure helpers
class HelperTests(AgentTestCase):
    def test_strip_chat_envelope(self) -> None:
        s = wechat_agent.strip_chat_envelope("[2026-12-22 Tuesday 14:10:00] 转告333今晚见")
        self.assertEqual(s, "转告333今晚见")
        g = wechat_agent.strip_chat_envelope("[2026-12-22 Tuesday 14:10:00] [群聊消息-来自群'测试群'-发送者:张三]:在吗")
        self.assertEqual(g, "在吗")

    def test_global_command_parse(self) -> None:
        self.assertTrue(wechat_agent.is_global_command("/全局 帮我告诉333今晚七点见"))
        self.assertTrue(wechat_agent.is_global_command("[2026-12-22 Tuesday 14:10:00] /agent 发朋友圈"))
        ok, task = wechat_agent.parse_global_command("/转告 333 明早八点开会")
        self.assertTrue(ok)
        self.assertEqual(task, "333 明早八点开会")
        ok, task = wechat_agent.parse_global_command("/全局")
        self.assertTrue(ok)
        self.assertEqual(task, "")
        self.assertFalse(wechat_agent.is_global_command("帮我转告333"))
        ok, empty_task = wechat_agent.parse_global_command("/全局任务")
        self.assertTrue(ok)
        self.assertEqual(empty_task, "")
        self.assertTrue(wechat_agent.is_global_command("/全局任务 查一下未读消息"))

    def test_split_global_marker(self) -> None:
        clean, task = wechat_agent.split_global_marker("好嘞，马上发。\n[全局: 发九宫格朋友圈]")
        self.assertEqual(clean, "好嘞，马上发。")
        self.assertEqual(task, "发九宫格朋友圈")
        clean, task = wechat_agent.split_global_marker("【全局：帮我告诉333今晚七点老地方见】")
        self.assertEqual(clean, "")
        self.assertEqual(task, "帮我告诉333今晚七点老地方见")
        clean, task = wechat_agent.split_global_marker("[全局: 给333发语音说生日快乐]\n[global: 然后发条朋友圈]")
        self.assertEqual(task, "给333发语音说生日快乐；然后发条朋友圈")
        clean, task = wechat_agent.split_global_marker("普通回复，没有标记")
        self.assertEqual((clean, task), ("普通回复，没有标记", ""))
        self.assertIn("[全局:", wechat_agent.global_agent_hint())

    def test_natural_language_intent(self) -> None:
        names = ["2", "333"]
        positives = [
            "转告333今晚七点老地方见",
            "帮我带个话给333，明天不用来了",
            "帮我告诉333我晚点到",
            "跟333说一声生日快乐",
            "333刚才说了什么",
            "333那边在吗",
            "看看谁找我了",
            "有没有未读消息",
            "查一下聊天记录",
            "看看消息列表",
            "有没有好友申请",
            "新的朋友看看",
            "通过一下好友申请",
            "谁给我朋友圈点赞了",
            "看看朋友圈的评论",
            "给333打个语音电话",
            "打语音电话给333",
            "发起语音通话给333",
        ]
        for text in positives:
            self.assertTrue(wechat_agent.is_global_request(text, listen_names=names, current_chat="2"), text)
        negatives = [
            "今天天气怎么样",
            "发朋友圈",
            "帮我发条朋友圈",
            "帮我画一张猫的图片",
            "2点见",
            "333",
            "给我讲个笑话",
            "你喜欢什么颜色",
            "试着发一条",
        ]
        for text in negatives:
            self.assertFalse(wechat_agent.is_global_request(text, listen_names=names, current_chat="2"), text)
        # 当前聊天对象不算“列表里的其他人”
        self.assertFalse(wechat_agent.is_global_request("给333发消息", listen_names=names, current_chat="333"))


# --------------------------------------------------------------------------- gateway
class _FakeDB:
    def __init__(self) -> None:
        self.sessions = [
            {"username": "wxid_333", "unread": 2, "summary": "明天见", "last_time": 1766030000, "last_sender": "333"},
            {"username": "wxid_other", "unread": 1, "summary": "你好", "last_time": 1766030100, "last_sender": "陌生人"},
            {"username": "wxid_2", "unread": 0, "summary": "嗯嗯", "last_time": 1766030200, "last_sender": "2"},
        ]
        self.contacts = [
            {"username": "wxid_333", "nick_name": "333", "remark": ""},
            {"username": "wxid_other", "nick_name": "陌生人", "remark": ""},
        ]

    def get_sessions(self, limit: int = 100):
        return list(self.sessions)

    def search_contact(self, keyword: str):
        return [c for c in self.contacts if keyword in (c["nick_name"] or "") or keyword in (c["remark"] or "")]

    def get_groups(self):
        return [{"username": "123@chatroom", "name": "测试群", "member_count": 3}]

    def get_nickname(self, user: str):
        return {"wxid_333": "333", "wxid_2": "2", "wxid_other": "陌生人"}.get(user, user)


class _FakeWx:
    def __init__(self) -> None:
        self._db = _FakeDB()
        self.sent: list[tuple[str, str]] = []
        self.files: list[tuple[str, str]] = []
        self.calls: list[str] = []
        self.fail_send = False

    def GetNickname(self, user: str):
        return self._db.get_nickname(user)

    def ResolveSession(self, nickname: str):
        for c in self._db.contacts:
            if nickname in (c["nick_name"], c["remark"]):
                return c["username"]
        return None

    def GetHistoryText(self, who, limit=30, max_chars=4000):
        if who == "333":
            return "wxid_333", "[14:10] 333: 明天见\n[14:11] 我: 好"
        return None, ""

    def SendMsg(self, msg, who=None):
        if self.fail_send:
            return {"status": "失败", "message": "发送失败"}
        self.sent.append((msg, who))
        return {"status": "成功", "message": "ok"}

    def SendFiles(self, filepath=None, who=None):
        self.files.append((filepath, who))
        return {"status": "成功", "message": "ok"}

    def GetMoments(self, who=None, limit=5):
        return [
            {"nickname": who or "林知夏", "text": "今天天气很好", "create_time": 1766030000, "images": ["a.jpg", "b.jpg"],
             "likes": ["x", "y"], "comments": ["不错"]},
        ]

    def GetMomentInteractions(self, only_unread=False, limit=50):
        return [
            {"type": 1, "from_nickname": "333", "content": "", "create_time": 1766030000, "unread": True},
            {"type": 2, "from_nickname": "333", "content": "好看", "create_time": 1766030100, "unread": False},
        ]

    def AcceptFriendRequests(self, max_accept=5, dry_run=False):
        self.calls.append(f"accept:{max_accept}")
        return {"status": "成功", "message": "ok", "data": {"accepted_count": 2, "accepted": [{"name": "小李"}]}}

    def VoiceCall(self, user_id=None, video=False):
        self.calls.append(f"call:{user_id}")
        return True


class GatewayTests(AgentTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.wx = _FakeWx()

    def _gateway(self, **extra) -> wechat_agent.WeChatGateway:
        params = dict(listen_chats=["2", "333"], current_chat="2")
        params.update(extra)
        return wechat_agent.WeChatGateway(self.wx, **params)

    def test_list_chats_includes_all_sessions_by_default(self) -> None:
        gw = self._gateway()
        res = gw.list_chats()
        self.assertTrue(res["ok"])
        names = [c["chat"] for c in res["chats"]]
        self.assertEqual(set(names), {"2", "333", "陌生人"})
        by_name = {c["chat"]: c for c in res["chats"]}
        self.assertTrue(by_name["2"]["is_current_chat"])
        self.assertEqual(by_name["333"]["unread"], 2)
        self.assertEqual(by_name["333"]["last_summary"], "明天见")
        self.assertFalse(by_name["陌生人"]["in_listen_list"])
        # include_others=False restricts to the listening list
        res2 = gw.list_chats(include_others=False)
        self.assertEqual([c["chat"] for c in res2["chats"]], ["2", "333"])
        # unread filter
        res3 = gw.list_chats(unread_only=True)
        self.assertEqual(sorted(c["chat"] for c in res3["chats"]), ["333", "陌生人"])

    def test_target_resolution_any_contact_or_group(self) -> None:
        gw = self._gateway()
        ok = gw.send_message("333", "今晚七点老地方见")
        self.assertTrue(ok["ok"])
        self.assertEqual(self.wx.sent, [("今晚七点老地方见", "333")])
        # current-chat aliases
        ok2 = gw.send_message("当前聊天", "我自己")
        self.assertTrue(ok2["ok"])
        self.assertEqual(self.wx.sent[-1], ("我自己", "2"))
        # fuzzy unique match
        ok3 = gw.send_message("33", "模糊匹配")
        self.assertTrue(ok3["ok"])
        self.assertEqual(self.wx.sent[-1][1], "333")
        # 监听列表之外的联系人也可以发（没有对象白名单）
        other = gw.send_message("陌生人", "你好呀")
        self.assertTrue(other["ok"])
        self.assertEqual(self.wx.sent[-1], ("你好呀", "陌生人"))
        # 任意群聊也可以发
        group = gw.send_message("测试群", "群里好")
        self.assertTrue(group["ok"])
        self.assertEqual(self.wx.sent[-1], ("群里好", "测试群"))
        # 完全找不到的对象才报错，方便模型纠正
        bad = gw.send_message("查无此人", "发不出去")
        self.assertFalse(bad["ok"])
        self.assertIn("找不到", bad["error"])
        # empty text
        self.assertFalse(gw.send_message("333", "  ")["ok"])
        # failed wx response is reported
        self.wx.fail_send = True
        fail = gw.send_message("333", "会失败")
        self.assertFalse(fail["ok"])
        self.assertIn("发送失败", fail["error"])

    def test_read_tools(self) -> None:
        gw = self._gateway()
        hist = gw.get_chat_history("333", limit=10)
        self.assertTrue(hist["ok"])
        self.assertIn("明天见", hist["text"])
        self.assertFalse(gw.get_chat_history("查无此人")["ok"])
        found = gw.find_contact("陌生")
        self.assertTrue(any(c["name"] == "陌生人" and c["in_listen_list"] is False for c in found["results"]))
        self.assertTrue(any(c["name"] == "测试群" and c["type"] == "群聊" for c in gw.find_contact("测试")["results"]))
        found2 = gw.find_contact("33")
        self.assertTrue(any(c["name"] == "333" and c["in_listen_list"] for c in found2["results"]))
        moments = gw.get_moments(contact="333")
        self.assertTrue(moments["ok"])
        self.assertEqual(moments["moments"][0]["images"], 2)
        self.assertEqual(moments["moments"][0]["likes"], 2)
        inter = gw.get_moment_interactions(unread_only=True)
        self.assertEqual([i["type"] for i in inter["interactions"]], ["赞", "评论"])
        self.assertEqual(inter["interactions"][1]["from"], "333")

    def test_voice_image_moment_call_remember_callbacks(self) -> None:
        ws = workspaces.ensure_wechat_workspace("2")
        images = ws / "images"
        images.mkdir(parents=True, exist_ok=True)
        old = images / "old.png"
        new = images / "new.png"
        old.write_bytes(PNG_BYTES)
        new.write_bytes(PNG_BYTES)
        os.utime(old, (time.time() - 100, time.time() - 100))

        voice_calls = []
        moment_calls = []
        remembered = []
        gen_calls = []

        def fake_voice(chat, text):
            voice_calls.append((chat, text))
            return {"ok": True, "duration": 2.3, "error": "", "wav": "x.wav"}

        def fake_moment(text, privacy, count, task_text, fresh=False):
            moment_calls.append({"text": text, "privacy": privacy, "count": count, "task": task_text, "fresh": fresh})
            n = 0 if count <= 0 else (9 if count >= 9 else 1)
            return {"ok": True, "text": text or "自动文案", "images": n, "privacy": privacy or "公开",
                    "selfie": 3 if n == 9 else 0, "landscape": 6 if n == 9 else 0, "text_only": n == 0}

        def fake_remember(text, importance):
            remembered.append((text, importance))
            return {"ok": True, "added": 1}

        def fake_gen(prompt, workspace):
            gen_calls.append((prompt, str(workspace)))
            (images / "gen.png").write_bytes(PNG_BYTES)
            return {"path": str(images / "gen.png")}

        gw = self._gateway(
            workspace=ws, send_voice=fake_voice, publish_moment=fake_moment,
            remember=fake_remember, generate_image=fake_gen,
        )

        # voice
        v = gw.send_voice("333", "生日快乐呀")
        self.assertTrue(v["ok"])
        self.assertEqual(voice_calls, [("333", "生日快乐呀")])
        self.assertEqual(v["duration"], 2.3)
        # 任意联系人都能发语音，不再限于监听列表
        v2 = gw.send_voice("陌生人", "你好呀")
        self.assertTrue(v2["ok"])
        self.assertEqual(voice_calls[-1], ("陌生人", "你好呀"))
        # voice failure passthrough
        gw._send_voice_fn = lambda chat, text: {"ok": False, "error": "Breeze 未启动"}
        vf = gw.send_voice("333", "喂")
        self.assertFalse(vf["ok"])
        self.assertIn("Breeze", vf["error"])

        # image: latest in workspace
        im = gw.send_image("333")
        self.assertTrue(im["ok"])
        self.assertEqual(self.wx.files[-1][1], "333")
        self.assertEqual(Path(self.wx.files[-1][0]).name, "new.png")
        # image: explicit relative path
        im2 = gw.send_image("333", image="images/old.png")
        self.assertTrue(im2["ok"])
        self.assertEqual(Path(self.wx.files[-1][0]).name, "old.png")
        # image: 任意联系人也能发图
        im_other = gw.send_image("陌生人")
        self.assertTrue(im_other["ok"])
        self.assertEqual(self.wx.files[-1][1], "陌生人")
        # image: generate with prompt
        im3 = gw.send_image("333", prompt="一只橘猫")
        self.assertTrue(im3["ok"])
        self.assertEqual(gen_calls, [("一只橘猫", str(ws))])
        self.assertEqual(Path(self.wx.files[-1][0]).name, "gen.png")
        # image: non-image extension rejected
        images.joinpath("note.txt").write_text("hi", encoding="utf-8")
        bad = gw.send_image("333", image="images/note.txt")
        self.assertFalse(bad["ok"])
        self.assertIn("图片", bad["error"])

        # moments: 九宫格 / 纯文字 / 重新生成
        m = gw.post_moment(text="", count=9, privacy="公开", task_text="发九宫格朋友圈")
        self.assertTrue(m["ok"])
        self.assertEqual(m["images"], 9)
        self.assertEqual(moment_calls[-1]["count"], 9)
        self.assertEqual(moment_calls[-1]["task"], "发九宫格朋友圈")
        self.assertFalse(moment_calls[-1]["fresh"])
        mt = gw.post_moment(text="今天天气真好", count=0, privacy="仅自己可见", task_text="发纯文字朋友圈")
        self.assertTrue(mt["ok"])
        self.assertEqual(mt["images"], 0)
        self.assertTrue(mt["text_only"])
        self.assertEqual(moment_calls[-1]["count"], 0)
        self.assertEqual(moment_calls[-1]["privacy"], "仅自己可见")
        mf = gw.post_moment(count=9, fresh=True, task_text="重新生成九宫格")
        self.assertTrue(mf["ok"])
        self.assertTrue(moment_calls[-1]["fresh"])
        gw._publish_moment_fn = lambda *a: {"ok": False, "error": "九宫格的照片没准备好"}
        self.assertFalse(gw.post_moment(count=9)["ok"])

        # voice call: 任意联系人都可以打
        call = gw.start_voice_call("333")
        self.assertTrue(call["ok"])
        self.assertIn("call:333", self.wx.calls)
        call_other = gw.start_voice_call("陌生人")
        self.assertTrue(call_other["ok"])
        self.assertIn("call:陌生人", self.wx.calls)

        # friend requests
        fr = gw.accept_friend_requests(max_accept=3)
        self.assertTrue(fr["ok"])
        self.assertEqual(fr["accepted_count"], 2)
        self.assertEqual(fr["accepted"], ["小李"])
        self.assertIn("accept:3", self.wx.calls)

        # remember
        rem = gw.remember_fact("用户喜欢九宫格朋友圈", importance=7)
        self.assertTrue(rem["ok"])
        self.assertEqual(remembered, [("用户喜欢九宫格朋友圈", 7)])


# --------------------------------------------------------------------------- agent loop
class AgentLoopTests(AgentTestCase):
    def _settings_to(self, server: _MockFunctionServer, *, key: str = "sk-test-key") -> None:
        config_store.save_config(
            {"DEEPSEEK_BASE_URL": server.base_url, "DEEPSEEK_API_KEY": key, "MODEL": "deepseek-flash"}
        )

    def _gateway(self, wx: _FakeWx, **extra) -> wechat_agent.WeChatGateway:
        params = dict(listen_chats=["2", "333"], current_chat="2")
        params.update(extra)
        return wechat_agent.WeChatGateway(wx, **params)

    def test_relay_task_function_calling(self) -> None:
        wx = _FakeWx()
        server = _MockFunctionServer(
            [
                {"tool_calls": [_tool_call("c1", "list_chats", {})]},
                {"tool_calls": [_tool_call("c2", "send_message", {"chat": "333", "text": "今晚七点老地方见，别迟到"})]},
                {"content": "已经转告333啦：今晚七点老地方见。"},
            ]
        )
        self.addCleanup(server.close)
        self._settings_to(server)
        seen = []
        result = wechat_agent.run_wechat_task(
            "帮我告诉333今晚七点老地方见，别迟到", self._gateway(wx), chat_name="2", system_prompt="你是知夏，语气温柔。",
            context_messages=[{"role": "user", "content": "在吗"}, {"role": "assistant", "content": "在呢"}],
            on_tool=lambda name, args, res: seen.append(name),
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["rounds"], 3)
        self.assertEqual(result["tool_calls"], 2)
        self.assertEqual(wx.sent, [("今晚七点老地方见，别迟到", "333")])
        self.assertEqual(seen, ["list_chats", "send_message"])
        self.assertEqual(len(result["actions"]), 1)
        self.assertIn("给333发消息", result["actions"][0])
        self.assertIn("转告333", result["reply"])
        # request shape
        req = server.requests[0]
        self.assertEqual(req["model"], "deepseek-flash")
        self.assertEqual(req.get("thinking"), {"type": "disabled"})
        sys_prompt = req["messages"][0]["content"]
        self.assertIn("全局操作 Agent", sys_prompt)
        self.assertIn("监听列表", sys_prompt)
        self.assertIn("2、333", sys_prompt)
        self.assertIn("绝对不能凭空声称", sys_prompt)
        self.assertIn("知夏", sys_prompt)
        tool_names = {t["function"]["name"] for t in req["tools"]}
        self.assertTrue({"list_chats", "get_chat_history", "find_contact", "send_message", "send_voice",
                         "send_image", "post_moment", "get_moments", "get_moment_interactions",
                         "start_voice_call", "accept_friend_requests", "remember_fact"} <= tool_names)
        send_image_spec = next(t["function"] for t in req["tools"] if t["function"]["name"] == "send_image")
        self.assertIn("自己写成完整画面提示词", send_image_spec["description"])
        self.assertIn("不要套固定模板", send_image_spec["parameters"]["properties"]["prompt"]["description"])
        roles = [m["role"] for m in server.requests[1]["messages"]]
        self.assertEqual(roles[:4], ["system", "user", "assistant", "user"])
        self.assertIn("tool", roles)
        tool_msgs = [m for m in server.requests[1]["messages"] if m["role"] == "tool"]
        self.assertIn('"listen_list"', tool_msgs[0]["content"])

    def test_any_contact_can_be_messaged_by_model(self) -> None:
        wx = _FakeWx()
        server = _MockFunctionServer(
            [
                {"tool_calls": [_tool_call("c1", "send_message", {"chat": "陌生人", "text": "你好"})]},
                {"content": "已经发给陌生人啦。"},
            ]
        )
        self.addCleanup(server.close)
        self._settings_to(server)
        result = wechat_agent.run_wechat_task("给陌生人发你好", self._gateway(wx))
        self.assertEqual(wx.sent, [("你好", "陌生人")])
        self.assertEqual(len(result["actions"]), 1)
        self.assertIn("给陌生人发消息", result["actions"][0])
        self.assertIn("陌生人", result["reply"])

    def test_unknown_target_error_is_reported_to_model(self) -> None:
        wx = _FakeWx()
        server = _MockFunctionServer(
            [
                {"tool_calls": [_tool_call("c1", "send_message", {"chat": "查无此人", "text": "你好"})]},
                {"content": "找不到这个联系人，发不了。"},
            ]
        )
        self.addCleanup(server.close)
        self._settings_to(server)
        result = wechat_agent.run_wechat_task("给查无此人发你好", self._gateway(wx))
        self.assertEqual(wx.sent, [])
        self.assertEqual(result["actions"], [])
        tool_msgs = [m for m in server.requests[1]["messages"] if m["role"] == "tool"]
        self.assertIn("找不到", tool_msgs[0]["content"])

    def test_voice_and_moment_tools(self) -> None:
        wx = _FakeWx()
        moment_calls = []
        voice_calls = []

        def fake_voice(chat, text):
            voice_calls.append((chat, text))
            return {"ok": True, "duration": 1.8}

        def fake_moment(text, privacy, count, task_text, fresh=False):
            moment_calls.append((text, privacy, count, task_text, fresh))
            n = 0 if count <= 0 else (9 if count >= 9 else 1)
            return {"ok": True, "text": text or "最近的光都很好", "images": n, "privacy": privacy or "公开",
                    "text_only": n == 0}

        server = _MockFunctionServer(
            [
                {
                    "tool_calls": [
                        _tool_call("c1", "send_voice", {"chat": "333", "text": "生日快乐呀"}),
                        _tool_call("c2", "post_moment", {"count": 9, "privacy": "公开"}),
                    ]
                },
                {
                    "tool_calls": [
                        _tool_call("c3", "post_moment", {"text": "今天只发文字", "count": 0, "privacy": "仅自己可见"}),
                        _tool_call("c4", "post_moment", {"count": 9, "fresh": True}),
                    ]
                },
                {"content": "语音发啦，九宫格和纯文字朋友圈也发了。"},
            ]
        )
        self.addCleanup(server.close)
        self._settings_to(server)
        gw = self._gateway(wx, send_voice=fake_voice, publish_moment=fake_moment)
        result = wechat_agent.run_wechat_task("发一条九宫格朋友圈，再给333发条语音说生日快乐", gw)
        self.assertEqual(voice_calls, [("333", "生日快乐呀")])
        self.assertEqual(moment_calls[0], ("", "公开", 9, "发一条九宫格朋友圈，再给333发条语音说生日快乐", False))
        self.assertEqual(moment_calls[1], ("今天只发文字", "仅自己可见", 0,
                                           "发一条九宫格朋友圈，再给333发条语音说生日快乐", False))
        self.assertEqual(moment_calls[2], ("", "", 9,
                                           "发一条九宫格朋友圈，再给333发条语音说生日快乐", True))
        self.assertEqual(len(result["actions"]), 4)
        self.assertTrue(any("发纯文字朋友圈" in a for a in result["actions"]))
        self.assertTrue(any("发朋友圈" in a for a in result["actions"]))

    def test_no_send_tool_or_round_limit(self) -> None:
        wx = _FakeWx()
        script = []
        for i in range(21):  # 21 轮 × 2 次发送 = 42 次发送 / 42 次工具调用，超出旧上限
            script.append({"tool_calls": [
                _tool_call(f"c{i}a", "send_message", {"chat": "333", "text": f"消息{i}a"}),
                _tool_call(f"c{i}b", "send_message", {"chat": "333", "text": f"消息{i}b"}),
            ]})
        script.append({"content": "全部发完啦。"})
        server = _MockFunctionServer(script)
        self.addCleanup(server.close)
        self._settings_to(server)
        result = wechat_agent.run_wechat_task("发很多消息", self._gateway(wx))
        self.assertEqual(len(wx.sent), 42)
        self.assertEqual(result["rounds"], 22)
        self.assertEqual(result["tool_calls"], 42)
        self.assertEqual(len(result["actions"]), 42)
        self.assertIn("全部发完啦", result["reply"])
        self.assertNotIn("已达上限", json.dumps(server.requests[-1], ensure_ascii=False))
        self.assertNotIn("不能再发送", json.dumps(server.requests[-1], ensure_ascii=False))

    def test_system_prompt_has_no_whitelist_or_caps(self) -> None:
        wx = _FakeWx()
        server = _MockFunctionServer([{"content": "好"}])
        self.addCleanup(server.close)
        self._settings_to(server)
        wechat_agent.run_wechat_task("你好", self._gateway(wx))
        sys_prompt = server.requests[0]["messages"][0]["content"]
        self.assertIn("任意其他联系人或群", sys_prompt)
        self.assertIn("没有对象白名单", sys_prompt)
        self.assertIn("没有发送次数、工具调用次数或轮数上限", sys_prompt)
        self.assertIn("count=0", sys_prompt)
        self.assertIn("fresh=true", sys_prompt)
        self.assertIn("自己写成完整画面提示词", sys_prompt)
        self.assertIn("不要套固定模板", sys_prompt)
        self.assertNotIn("只能对「监听列表」", sys_prompt)
        self.assertNotIn("总数不超过", sys_prompt)

    def test_read_only_fallback_reply(self) -> None:
        wx = _FakeWx()
        server = _MockFunctionServer(
            [
                {"tool_calls": [_tool_call("c1", "list_chats", {})]},
                {"content": ""},
            ]
        )
        self.addCleanup(server.close)
        self._settings_to(server)
        result = wechat_agent.run_wechat_task("看看消息列表", self._gateway(wx))
        self.assertEqual(result["actions"], [])
        self.assertIn("没有执行发送操作", result["reply"])

    def test_missing_key_raises_friendly_error(self) -> None:
        server = _MockFunctionServer([{"content": "x"}])
        self.addCleanup(server.close)
        self._settings_to(server, key="")
        wx = _FakeWx()
        with self.assertRaises(wechat_agent.WeChatAgentError) as ctx:
            wechat_agent.run_wechat_task("转告333你好", self._gateway(wx))
        self.assertIn("DeepSeek API Key", str(ctx.exception))
        self.assertEqual(server.requests, [])
        with self.assertRaises(wechat_agent.WeChatAgentError):
            wechat_agent.run_wechat_task("  ", self._gateway(wx))


# --------------------------------------------------------------------------- bot.py wiring
class BotWiringTests(unittest.TestCase):
    """Light checks that bot.py wires the global agent (commands / marker / hint)."""

    def test_bot_defines_and_calls_global_agent_helpers(self) -> None:
        src = (ROOT / "bot.py").read_text(encoding="utf-8")
        for token in (
            "from app import wechat_agent",
            "def _wechat_listen_names(",
            "def _wechat_agent_gateway(",
            "def _wechat_agent_post_moment(",
            "def _run_wechat_agent_task(",
            "def _handle_wechat_agent_message(",
            "global_agent_hint()",
            "split_global_marker(",
            "wechat_agent.run_wechat_task(",
            "voice_api.send_voice_text(chat_name, text, settings=settings)",
            "_should_promote_moments_nine(",
            "_select_moments_assets(",
            "_moments_publish(",
            "_moments_record_success(",
        ):
            self.assertIn(token, src, token)
        # Routing order: global agent is checked before the moments/global-brain route
        body = src[src.index("def process_user_messages("):]
        self.assertLess(body.index("_handle_wechat_agent_message("), body.index("_handle_global_brain_action("))
        self.assertLess(body.index("_handle_wechat_agent_message("), body.index("_handle_workspace_message("))
        # Moments requests are handed to the global Agent (LLM decides text/images/fresh), not the old hardcoded flow
        moments_route = src[src.index('if action == "moments":'):src.index('if action == "photos":')]
        self.assertIn("_run_wechat_agent_task(", moments_route)
        self.assertNotIn("_handle_moments_chat_action(", moments_route)
        self.assertIn("reuse_existing=not fresh", src)
        self.assertIn("text_only", src[src.index("def _wechat_agent_post_moment("):src.index("def _wechat_agent_gateway(")])
        # The marker branch must be handled before the image marker branch
        self.assertIn("if _global_task:", body)

    def test_spec_includes_wechat_agent_module(self) -> None:
        spec = (ROOT / "WeChatBot.spec").read_text(encoding="utf-8")
        self.assertIn("app.workspace_agent", spec)
        # app.wechat_agent is a plain module in the same package; make sure hiddenimports style includes it
        # (PyInstaller picks up `from app import wechat_agent` statically, no hidden import needed).
        self.assertTrue((ROOT / "app" / "wechat_agent.py").is_file())


if __name__ == "__main__":
    unittest.main()