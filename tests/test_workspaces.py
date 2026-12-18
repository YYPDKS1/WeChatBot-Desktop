# -*- coding: utf-8 -*-
"""Tests for safe per-chat workspaces and the DeepSeek workspace agent."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from pathlib import Path

from app import workspace_agent, workspaces
from app import config_store


class _MockFunctionServer:
    """Tiny local OpenAI-compatible server that returns scripted tool calls."""

    def __init__(self, script: list[dict]):
        self.script = list(script)
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D401
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("content-length", "0") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                with outer._lock:
                    outer.requests.append(body)
                    step = outer.script.pop(0) if outer.script else {"content": "完成。"}
                if "status" in step:
                    data = json.dumps({"error": {"message": step.get("error", "error")}}).encode()
                    self.send_response(int(step["status"]))
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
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


class WorkspaceBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_ws_test_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.ws_root = self.root / "Workspaces"
        self.data = self.root / "data"
        self.data.mkdir(parents=True)
        (self.data / "config.py").write_text(
            "LISTEN_LIST = [['2', '角色1']]\n"
            "DEEPSEEK_API_KEY = ''\n"
            "DEEPSEEK_BASE_URL = 'https://api.deepseek.com'\n"
            "MODEL = 'deepseek-flash'\n",
            encoding="utf-8",
        )
        self._old_env = {k: os.environ.get(k) for k in ("WECHATBOT_WORKSPACE_ROOT", "WECHATBOT_DATA_DIR")}
        os.environ["WECHATBOT_WORKSPACE_ROOT"] = str(self.ws_root)
        os.environ["WECHATBOT_DATA_DIR"] = str(self.data)

    def tearDown(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class WorkspaceConfinementTests(WorkspaceBase):
    def test_per_chat_workspace_paths_and_known_chats(self) -> None:
        a = workspaces.ensure_wechat_workspace("2")
        b = workspaces.ensure_wechat_workspace("测试寝室群")
        c = workspaces.ensure_test_workspace("sess-12345678")
        self.assertNotEqual(a, b)
        self.assertTrue(a.is_dir() and b.is_dir() and c.is_dir())
        self.assertEqual(a.parent, self.ws_root.resolve())
        self.assertIn("测试寝室群", b.name)
        self.assertTrue(c.name.startswith("test_"))
        # LISTEN_LIST chat is part of known chats.
        names = workspaces.known_wechat_chats()
        self.assertIn("2", names)
        paths = workspaces.ensure_known_workspaces()
        self.assertTrue(any(p.name.startswith("2_") for p in paths))

    def test_rejects_escape_paths(self) -> None:
        ws = workspaces.ensure_wechat_workspace("2")
        bads = [
            "../outside.txt", "..\\outside.txt", "a/../../outside.txt",
            "/etc/passwd", "C:\\Windows\\win.ini", "C:/Windows/win.ini",
            "\\\\server\\share\\x.txt", "~/file.txt", "con.txt", "a/b:bad.txt",
        ]
        for bad in bads:
            with self.subTest(bad=bad):
                with self.assertRaises(workspaces.WorkspaceError):
                    workspaces.resolve_in_workspace(ws, bad)
        with self.assertRaises(workspaces.WorkspaceError):
            workspaces.read_file(ws, "../outside.txt")
        with self.assertRaises(workspaces.WorkspaceError):
            workspaces.write_file(ws, "C:/evil.txt", "x")
        with self.assertRaises(workspaces.WorkspaceError):
            workspaces.validate_send_file(ws, "../outside.txt")

    def test_symlink_escape_rejected(self) -> None:
        ws = workspaces.ensure_wechat_workspace("2")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("secret", encoding="utf-8")
        link = ws / "link.txt"
        try:
            os.symlink(outside / "secret.txt", link)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation not available")
        with self.assertRaises(workspaces.WorkspaceError):
            workspaces.read_file(ws, "link.txt")
        with self.assertRaises(workspaces.WorkspaceError):
            workspaces.write_file(ws, "link.txt", "x")

    def test_write_read_replace_delete_and_blocks(self) -> None:
        ws = workspaces.ensure_wechat_workspace("2")
        res = workspaces.write_file(ws, "notes/plan.md", "# 计划\n- 第一步\n")
        self.assertEqual(res["path"], "notes/plan.md")
        _ = workspaces.list_files(ws)
        content = workspaces.read_file(ws, "notes/plan.md")["content"]
        self.assertIn("第一步", content)
        rep = workspaces.replace_in_file(ws, "notes/plan.md", "第一步", "第二步")
        self.assertEqual(rep["replaced"], 1)
        self.assertIn("第二步", workspaces.read_file(ws, "notes/plan.md")["content"])
        with self.assertRaises(workspaces.WorkspaceError):
            workspaces.write_file(ws, "evil.exe", "MZ")
        with self.assertRaises(workspaces.WorkspaceError):
            workspaces.write_file(ws, "run.ps1", "x")
        with self.assertRaises(workspaces.WorkspaceError):
            workspaces.write_file(ws, "report.docx", "x")  # must use create_docx
        deleted = workspaces.delete_file(ws, "notes/plan.md")
        self.assertTrue(deleted["deleted"])
        with self.assertRaises(workspaces.WorkspaceError):
            workspaces.read_file(ws, "notes/plan.md")

    def test_import_external_file_is_the_only_copy_in(self) -> None:
        ws = workspaces.ensure_wechat_workspace("2")
        src_dir = self.root / "picked"
        src_dir.mkdir()
        src = src_dir / "我的资料.txt"
        src.write_text("外部资料内容", encoding="utf-8")
        first = workspaces.import_external_file(ws, src)
        second = workspaces.import_external_file(ws, src)
        self.assertTrue(first["path"].startswith("uploads/"))
        self.assertNotEqual(first["path"], second["path"])
        self.assertTrue((ws / first["path"]).is_file())
        self.assertIn("外部资料内容", workspaces.read_file(ws, first["path"])["content"])
        exe = src_dir / "bad.exe"
        exe.write_bytes(b"MZ")
        with self.assertRaises(workspaces.WorkspaceError):
            workspaces.import_external_file(ws, exe)


class WorkspaceDocumentTests(WorkspaceBase):
    def test_generate_read_and_zip_office_files(self) -> None:
        ws = workspaces.ensure_wechat_workspace("2")
        docx = workspaces.create_docx(ws, "周报.docx", "本周周报", "# 工作内容\n- 完成 A\n- 完成 B\n\n## 下周计划\n继续推进")
        xlsx = workspaces.create_xlsx(ws, "数据.xlsx", [{"name": "销售", "rows": [["日期", "金额"], ["2026-12-15", 100], ["2026-12-16", 200]]}])
        pptx = workspaces.create_pptx(ws, "汇报.pptx", "项目汇报", [{"title": "进展", "bullets": ["完成需求", "修复问题"]}])
        self.assertGreater(docx["size"], 5000)
        self.assertGreater(xlsx["size"], 2000)
        self.assertGreater(pptx["size"], 5000)
        self.assertIn("完成 A", workspaces.read_file(ws, "周报.docx")["content"])
        xlsx_text = workspaces.read_file(ws, "数据.xlsx")["content"]
        self.assertIn("销售", xlsx_text)
        self.assertIn("2026-12-16", xlsx_text)
        self.assertIn("进展", workspaces.read_file(ws, "汇报.pptx")["content"])
        z = workspaces.create_zip(ws, "打包.zip", ["周报.docx", "数据.xlsx"])
        self.assertEqual(z["files"], 2)
        self.assertIn("周报.docx", workspaces.read_file(ws, "打包.zip")["content"])
        info = workspaces.workspace_info(ws)
        self.assertGreaterEqual(info["file_count"], 4)
        send = workspaces.validate_send_file(ws, "周报.docx")
        self.assertEqual(send["name"], "周报.docx")


class WorkspaceTriggerTests(unittest.TestCase):
    def test_work_request_heuristics(self) -> None:
        for text in (
            "/工作 帮我做一份周报并发送给我",
            "/work make a report",
            "帮我做个表格发给我",
            "写一份周报发我",
            "帮我把工作区里的数据整理成表格",
            "把这份资料整理成文档",
            "帮我做一个PPT",
            "做一份年度总结报告",
            "[2026-12-16 Wednesday 14:00:00] [群聊消息-来自群'测试寝室群'-发送者:严培珂]:帮我做个表格发给我",
        ):
            self.assertTrue(workspace_agent.is_work_request(text), text)
        for text in (
            "今天天气怎么样",
            "帮我写一段生日祝福",
            "帮我写一段文案",
            "发个表情包",
            "帮我看看这个文件",
            "/发文件 周报.docx",
            "/工作区",
        ):
            self.assertFalse(workspace_agent.is_work_request(text), text)
        self.assertTrue(workspace_agent.is_workspace_command("/发文件 周报.docx"))
        self.assertTrue(workspace_agent.is_workspace_command("/工作区"))
        self.assertEqual(workspace_agent.extract_work_task("[2026-12-16 Wednesday 14:00:00] /工作 写周报"), "写周报")
        self.assertEqual(
            workspace_agent.extract_work_task("[2026-12-16 Wednesday 14:00:00] [群聊消息-来自群'X'-发送者:Y]:做表格"),
            "做表格",
        )


class WorkspaceAgentTests(WorkspaceBase):
    def _settings_to(self, server: _MockFunctionServer, *, key: str = "sk-test-key") -> None:
        config_store.save_config(
            {
                "DEEPSEEK_BASE_URL": server.base_url,
                "DEEPSEEK_API_KEY": key,
                "MODEL": "deepseek-flash",
            }
        )

    def test_agent_creates_docx_sends_and_returns(self) -> None:
        server = _MockFunctionServer(
            [
                {
                    "tool_calls": [
                        _tool_call("c1", "create_docx", {"path": "周报.docx", "title": "本周周报", "content": "# 工作\n- 完成 A"}),
                        _tool_call("c2", "send_file", {"path": "周报.docx"}),
                    ]
                },
                {"content": "周报已生成并发送。"},
            ]
        )
        self.addCleanup(server.close)
        self._settings_to(server)
        ws = workspaces.ensure_wechat_workspace("2")
        result = workspace_agent.run_workspace_task("帮我做一份周报并发送给我", ws, chat_name="2", system_prompt="角色设定")
        self.assertTrue(result["ok"])
        self.assertEqual(result["files_created"], ["周报.docx"])
        self.assertEqual([p["path"] for p in result["pending_send"]], ["周报.docx"])
        self.assertEqual(result["rounds"], 2)
        self.assertIn("周报已生成并发送", result["reply"])
        self.assertTrue((ws / "周报.docx").is_file())
        req = server.requests[0]
        self.assertEqual(req["model"], "deepseek-flash")
        self.assertEqual(req.get("thinking"), {"type": "disabled"})
        self.assertTrue(any(t["function"]["name"] == "create_docx" for t in req["tools"]))
        self.assertIn("工作区", req["messages"][0]["content"])
        roles = [m["role"] for m in server.requests[1]["messages"]]
        self.assertEqual(roles[:2], ["system", "user"])
        self.assertIn("tool", roles)

    def test_auto_send_when_model_forgets_send_file(self) -> None:
        server = _MockFunctionServer(
            [
                {
                    "tool_calls": [
                        _tool_call("c1", "create_xlsx", {"path": "数据.xlsx", "sheets": [{"name": "S", "rows": [["a", "b"], [1, 2]]}]})
                    ]
                },
                {"content": "表格做好了。"},
            ]
        )
        self.addCleanup(server.close)
        self._settings_to(server)
        ws = workspaces.ensure_wechat_workspace("2")
        result = workspace_agent.run_workspace_task("帮我做个表格发给我", ws)
        self.assertEqual(result["files_created"], ["数据.xlsx"])
        self.assertEqual([p["path"] for p in result["pending_send"]], ["数据.xlsx"])

    def test_tool_error_is_returned_to_model_and_agent_recovers(self) -> None:
        server = _MockFunctionServer(
            [
                {"tool_calls": [_tool_call("c1", "write_file", {"path": "../escape.txt", "content": "x"})]},
                {"tool_calls": [_tool_call("c2", "write_file", {"path": "ok.txt", "content": "hello"})]},
                {"content": "已写入 ok.txt。"},
            ]
        )
        self.addCleanup(server.close)
        self._settings_to(server)
        ws = workspaces.ensure_wechat_workspace("2")
        result = workspace_agent.run_workspace_task("写个文件", ws)
        self.assertEqual(result["files_created"], ["ok.txt"])
        self.assertTrue((ws / "ok.txt").is_file())
        self.assertFalse((self.root / "escape.txt").exists())
        # The second request contains the tool error for the escaped path.
        tool_msgs = [m for m in server.requests[1]["messages"] if m["role"] == "tool"]
        self.assertIn('"ok": false', tool_msgs[0]["content"])

    def test_agent_generate_image_tool_creates_and_auto_sends(self) -> None:
        server = _MockFunctionServer(
            [
                {
                    "tool_calls": [
                        _tool_call("c1", "generate_image", {"prompt": "一只橘猫在窗台上睡觉", "orientation": "landscape"}),
                    ]
                },
                {"content": "图片已经画好并发送了。"},
            ]
        )
        self.addCleanup(server.close)
        self._settings_to(server)
        ws = workspaces.ensure_wechat_workspace("2")
        called = {}

        def fake_generate(prompt, workspace, **kwargs):
            called.update({"prompt": prompt, "workspace": str(workspace), **kwargs})
            images = Path(workspace) / "images"
            images.mkdir(parents=True, exist_ok=True)
            from PIL import Image

            target = images / "画图_测试.png"
            Image.new("RGB", (64, 36), (10, 20, 30)).save(target, "PNG")
            return {
                "ok": True,
                "path": str(target),
                "rel_path": "images/画图_测试.png",
                "name": target.name,
                "size": target.stat().st_size,
                "width": 2560,
                "height": 1440,
                "source_width": 1280,
                "source_height": 720,
                "orientation": "landscape",
                "prompt": prompt,
                "elapsed": 1.2,
            }

        import app.imagegen as imagegen_module

        with mock.patch.object(imagegen_module, "generate_image", side_effect=fake_generate):
            result = workspace_agent.run_workspace_task("画一张橘猫图片并发给我", ws, chat_name="2")
        self.assertEqual(called["prompt"], "一只橘猫在窗台上睡觉")
        self.assertEqual(called["orientation"], "landscape")
        self.assertFalse(called["enhance"])
        self.assertEqual(result["files_created"], ["images/画图_测试.png"])
        self.assertEqual([p["path"] for p in result["pending_send"]], ["images/画图_测试.png"])
        self.assertTrue((ws / "images" / "画图_测试.png").is_file())
        # System prompt advertises the image tool.
        self.assertIn("generate_image", server.requests[0]["messages"][0]["content"])
        # Tool result is sent back to the model with dimensions/path.
        tool_msgs = [m for m in server.requests[1]["messages"] if m["role"] == "tool"]
        self.assertIn("images/画图_测试.png", tool_msgs[0]["content"])

    def test_missing_key_raises_friendly_error(self) -> None:
        server = _MockFunctionServer([{"content": "x"}])
        self.addCleanup(server.close)
        self._settings_to(server, key="")
        ws = workspaces.ensure_wechat_workspace("2")
        with self.assertRaises(workspace_agent.WorkspaceAgentError) as ctx:
            workspace_agent.run_workspace_task("做个文档", ws)
        self.assertIn("DeepSeek API Key", str(ctx.exception))
        self.assertEqual(server.requests, [])


if __name__ == "__main__":
    unittest.main()
