# -*- coding: utf-8 -*-
"""Tests for multi-provider presets, auto model-list fetching and connection testing (4.10.0)."""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import ai, config_schema, config_store, deepseek, model_providers  # noqa: E402
from app.deepseek import FLASH_MODEL, OFFICIAL_BASE_URL, PRO_MODEL  # noqa: E402
from tests.mock_deepseek import MockDeepSeekServer  # noqa: E402


# --------------------------------------------------------------------------- helpers
class MiniApiServer:
    """极简 OpenAI 兼容 HTTP 服务：按路径返回预设的状态码与 JSON（只实现 GET）。"""

    def __init__(self, routes: dict[str, tuple[int, dict]]) -> None:
        self.routes = dict(routes)
        self.requests: list[dict[str, str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - silence test logs
                return

            def do_GET(self) -> None:  # noqa: N802
                path = urlparse(self.path).path.rstrip("/") or "/"
                outer.requests.append({"path": path, "authorization": self.headers.get("Authorization") or ""})
                status, body = outer.routes.get(
                    path,
                    (404, {"error": {"message": f"Not found: {path}", "type": "invalid_request_error", "code": "not_found", "param": None}}),
                )
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(int(status))
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
        except Exception:
            pass
        try:
            self._httpd.server_close()
        except Exception:
            pass
        if self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def __enter__(self) -> "MiniApiServer":
        return self

    def __exit__(self, *exc_info) -> None:
        self.stop()


def _models_body(*ids: str) -> dict:
    return {"object": "list", "data": [{"id": model_id, "object": "model"} for model_id in ids]}


def _free_port() -> int:
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def _port_available(port: int) -> bool:
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


OLLAMA_PORT = 11434
OLLAMA_BASE_URL = f"http://127.0.0.1:{OLLAMA_PORT}/v1"


# --------------------------------------------------------------------------- 服务商预设
class ProviderPresetTests(unittest.TestCase):
    def test_providers_table_shape(self) -> None:
        providers = model_providers.PROVIDERS
        ids = [str(p.get("id")) for p in providers]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids[0], "deepseek")
        self.assertEqual(ids[-1], "custom")
        self.assertTrue(config_schema.PROVIDERS is providers or [p["id"] for p in config_schema.PROVIDERS] == ids)
        # 常见 OpenAI 兼容服务商 + 本地部署都已收录
        for expected in (
            "openai", "moonshot", "zhipu", "dashscope", "siliconflow", "openrouter", "volcengine",
            "qianfan", "hunyuan", "minimax", "stepfun", "groq", "together", "fireworks", "xai",
            "gemini", "ollama", "lmstudio", "vllm",
        ):
            self.assertIn(expected, ids, expected)
        for preset in providers:
            self.assertTrue(str(preset.get("label") or "").strip(), preset.get("id"))
        for preset in providers[:-1]:
            base = str(preset.get("base_url") or "")
            self.assertTrue(base.startswith(("https://", "http://")), preset.get("id"))
        # DeepSeek 官方预设保持原有候选；自定义 API 留空
        first = providers[0]
        self.assertEqual(first["base_url"], OFFICIAL_BASE_URL)
        self.assertEqual(list(first["models"]), [FLASH_MODEL, PRO_MODEL])
        self.assertEqual(providers[-1]["base_url"], "")
        self.assertTrue(model_providers.provider_is_key_optional("ollama"))
        self.assertTrue(model_providers.provider_is_key_optional("lmstudio"))
        self.assertTrue(model_providers.provider_is_key_optional("vllm"))
        self.assertFalse(model_providers.provider_is_key_optional("openai"))
        self.assertFalse(model_providers.provider_is_key_optional("deepseek"))

    def test_provider_lookup_returns_copy(self) -> None:
        preset = model_providers.provider_by_id("openai")
        self.assertIsNotNone(preset)
        self.assertEqual(preset["base_url"], "https://api.openai.com/v1")
        preset["base_url"] = "changed"
        self.assertEqual(model_providers.provider_by_id("openai")["base_url"], "https://api.openai.com/v1")
        self.assertIsNone(model_providers.provider_by_id("missing"))
        self.assertIsNone(model_providers.provider_by_id(None))
        self.assertEqual(model_providers.provider_models("custom"), [])
        self.assertEqual(model_providers.provider_models("missing"), [])
        models = model_providers.provider_models("siliconflow")
        self.assertEqual(len(models), len(set(models)))
        self.assertIn("deepseek-ai/DeepSeek-V3", models)

    def test_detect_provider(self) -> None:
        cases = {
            "https://api.deepseek.com": "deepseek",
            "https://api.deepseek.com/": "deepseek",
            "https://api.deepseek.com/v1": "deepseek",
            "https://proxy.deepseek.com/openai": "deepseek",
            "https://api.openai.com/v1": "openai",
            "https://api.moonshot.cn/v1/": "moonshot",
            "https://api.moonshot.cn": "moonshot",
            "https://open.bigmodel.cn/api/paas/v4": "zhipu",
            "https://dashscope.aliyuncs.com/compatible-mode/v1": "dashscope",
            "https://api.siliconflow.cn/v1": "siliconflow",
            "https://openrouter.ai/api/v1": "openrouter",
            "https://api.groq.com/openai/v1": "groq",
            "https://generativelanguage.googleapis.com/v1beta/openai": "gemini",
            "http://127.0.0.1:11434/v1": "ollama",
            "http://127.0.0.1:1234/v1": "lmstudio",
            "http://127.0.0.1:8000/v1": "vllm",
            "https://my-proxy.example.com/v1": "custom",
            "": "custom",
        }
        for base_url, expected in cases.items():
            self.assertEqual(model_providers.detect_provider(base_url), expected, base_url)
        self.assertEqual(model_providers.detect_provider(None), "custom")

    def test_provider_labels(self) -> None:
        self.assertEqual(model_providers.provider_label_for_base("https://api.deepseek.com"), "DeepSeek")
        self.assertEqual(model_providers.provider_label_for_base("https://api.openai.com/v1"), "OpenAI")
        self.assertEqual(model_providers.provider_label_for_base("https://api.moonshot.cn/v1"), "月之暗面 Kimi")
        self.assertEqual(model_providers.provider_label_for_base("http://127.0.0.1:11434/v1"), "Ollama 本地")
        self.assertEqual(model_providers.provider_label_for_base("https://my-proxy.example.com/v1"), "自定义 API")
        self.assertEqual(model_providers.provider_label_for_base(""), "自定义 API")

    def test_is_key_optional_base(self) -> None:
        self.assertTrue(model_providers.is_key_optional_base("http://127.0.0.1:11434/v1"))
        self.assertTrue(model_providers.is_key_optional_base("http://localhost:1234"))
        self.assertTrue(model_providers.is_key_optional_base("http://[::1]:8000/v1"))
        self.assertFalse(model_providers.is_key_optional_base("http://127.0.0.1:45678/v1"))
        self.assertFalse(model_providers.is_key_optional_base("https://api.openai.com/v1"))
        self.assertFalse(model_providers.is_key_optional_base(""))
        self.assertFalse(model_providers.is_key_optional_base("http://192.168.1.20:11434/v1"))

    def test_namespaced_third_party_models_do_not_get_deepseek_fields(self) -> None:
        # 第三方网关的 deepseek 系模型（带命名空间）不应收到 thinking / 服务端工具字段
        self.assertFalse(deepseek.uses_deepseek_features("https://api.siliconflow.cn/v1", "deepseek-ai/DeepSeek-V3"))
        self.assertFalse(deepseek.uses_deepseek_features("https://openrouter.ai/api/v1", "deepseek/deepseek-chat"))
        self.assertTrue(deepseek.uses_deepseek_features("http://127.0.0.1:1234", "deepseek-flash"))
        self.assertEqual(
            deepseek.deepseek_extra("https://api.siliconflow.cn/v1", model="deepseek-ai/DeepSeek-V3", thinking=True),
            {},
        )

    def test_models_endpoint_and_candidates(self) -> None:
        self.assertEqual(model_providers.models_endpoint("https://api.x.ai/v1/"), "https://api.x.ai/v1/models")
        self.assertEqual(model_providers.models_endpoint(" https://api.x.ai/v1 "), "https://api.x.ai/v1/models")
        self.assertEqual(model_providers.models_endpoint(""), "")
        self.assertEqual(model_providers.candidate_bases("https://api.x.ai/v1"), ["https://api.x.ai/v1"])
        self.assertEqual(model_providers.candidate_bases("https://gw.example.com/"), ["https://gw.example.com", "https://gw.example.com/v1"])
        self.assertEqual(model_providers.candidate_bases("http://127.0.0.1:11434/v1"), ["http://127.0.0.1:11434/v1"])
        self.assertEqual(model_providers.candidate_bases(""), [])


# --------------------------------------------------------------------------- 自动获取模型列表
class FetchModelsTests(unittest.TestCase):
    def test_fetch_models_against_deepseek_mock(self) -> None:
        with MockDeepSeekServer() as server:
            models = model_providers.fetch_models(server.url("/v1"), "sk-test", timeout=5)
            self.assertEqual(models, sorted([FLASH_MODEL, PRO_MODEL], key=str.lower))
            # bare host: /models exists on the mock as well
            self.assertEqual(model_providers.fetch_models(server.base_url, "", timeout=5), models)

    def test_fetch_models_sends_key_and_sorts(self) -> None:
        with MiniApiServer({"/v1/models": (200, _models_body("zeta-model", "Alpha-Model", "beta-model", "Alpha-Model"))}) as server:
            models = model_providers.fetch_models(server.base_url + "/v1", "sk-secret", timeout=5)
            self.assertEqual(models, ["Alpha-Model", "beta-model", "zeta-model"])
            self.assertTrue(server.requests)
            self.assertEqual(server.requests[0]["authorization"], "Bearer sk-secret")

    def test_fetch_models_falls_back_to_v1_on_404(self) -> None:
        with MiniApiServer({"/v1/models": (200, _models_body("qwen2.5:7b", "llama3.1:8b"))}) as server:
            # 只有域名的自定义地址：先 /models（404），回退 /v1/models 成功
            models = model_providers.fetch_models(server.base_url, "", timeout=5)
            self.assertEqual(models, ["llama3.1:8b", "qwen2.5:7b"])
            self.assertEqual([r["path"] for r in server.requests], ["/models", "/v1/models"])
            # 空 Key 的本地服务用占位 Key 请求
            self.assertEqual(server.requests[0]["authorization"], "Bearer sk-no-key-required")

    def test_fetch_models_404_without_fallback_raises_friendly_error(self) -> None:
        with MiniApiServer({}) as server:
            with self.assertRaises(model_providers.ModelListError) as ctx:
                model_providers.fetch_models(server.base_url + "/v1", "sk-test", timeout=5)
            self.assertIn("不支持自动获取模型列表", str(ctx.exception))

    def test_fetch_models_401_and_403_and_429(self) -> None:
        error_body = {"error": {"message": "Invalid API key", "type": "invalid_request_error", "code": "invalid_api_key", "param": None}}
        with MiniApiServer({"/v1/models": (401, error_body)}) as server:
            with self.assertRaises(model_providers.ModelListError) as ctx:
                model_providers.fetch_models(server.base_url + "/v1", "sk-bad", timeout=5)
            self.assertIn("API Key 无效", str(ctx.exception))
            self.assertIn("401", str(ctx.exception))
        with MiniApiServer({"/v1/models": (403, error_body)}) as server:
            with self.assertRaises(model_providers.ModelListError) as ctx:
                model_providers.fetch_models(server.base_url + "/v1", "sk-bad", timeout=5)
            self.assertIn("没有权限", str(ctx.exception))
        with MiniApiServer({"/v1/models": (500, {"error": {"message": "boom", "type": "server_error", "code": "server_error"}})}) as server:
            with self.assertRaises(model_providers.ModelListError) as ctx:
                model_providers.fetch_models(server.base_url + "/v1", "sk-bad", timeout=5)
            self.assertIn("HTTP 500", str(ctx.exception))

    def test_fetch_models_empty_list_and_empty_base(self) -> None:
        with MiniApiServer({"/v1/models": (200, _models_body())}) as server:
            self.assertEqual(model_providers.fetch_models(server.base_url + "/v1", "sk-test", timeout=5), [])
        with self.assertRaises(model_providers.ModelListError) as ctx:
            model_providers.fetch_models("", "sk-test")
        self.assertIn("API 地址", str(ctx.exception))
        with self.assertRaises(model_providers.ModelListError) as ctx:
            model_providers.fetch_models("   ", "")
        self.assertIn("API 地址", str(ctx.exception))

    def test_fetch_models_connection_refused(self) -> None:
        port = _free_port()
        with self.assertRaises(model_providers.ModelListError) as ctx:
            model_providers.fetch_models(f"http://127.0.0.1:{port}/v1", "sk-test", timeout=3)
        self.assertIn("无法连接", str(ctx.exception))


# --------------------------------------------------------------------------- ai.py：免 Key 本地服务商 + 服务商名提示
class _TempDataMixin:
    def setUp(self) -> None:  # noqa: D401
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_providers_test_")
        self.addCleanup(self._tmp.cleanup)
        self.data = Path(self._tmp.name) / "data"
        self.data.mkdir(parents=True)
        self._old_env = os.environ.get("WECHATBOT_DATA_DIR")
        os.environ["WECHATBOT_DATA_DIR"] = str(self.data)

        def _restore() -> None:
            if self._old_env is None:
                os.environ.pop("WECHATBOT_DATA_DIR", None)
            else:
                os.environ["WECHATBOT_DATA_DIR"] = self._old_env

        self.addCleanup(_restore)

    def write_config(self, text: str) -> None:
        (self.data / "config.py").write_text(text, encoding="utf-8")


class AiProviderHelperTests(_TempDataMixin, unittest.TestCase):
    def test_client_requires_key_for_remote_but_allows_local(self) -> None:
        with self.assertRaises(ai.AIError) as ctx:
            ai._client({"api_key": "", "base_url": "https://api.openai.com/v1", "model": "gpt-4o"})
        self.assertIn("API Key", str(ctx.exception))
        with self.assertRaises(ai.AIError) as ctx:
            ai._client({"api_key": "", "base_url": "", "model": "gpt-4o"})
        self.assertIn("API Key", str(ctx.exception))
        with self.assertRaises(ai.AIError) as ctx:
            ai._client({"api_key": "sk-x", "base_url": "", "model": "gpt-4o"})
        self.assertIn("API 地址", str(ctx.exception))
        client = ai._client({"api_key": "", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b"})
        self.assertEqual(client.api_key, model_providers.NO_KEY_PLACEHOLDER)
        self.assertEqual(str(client.base_url).rstrip("/"), "http://127.0.0.1:11434/v1")

    def test_chat_once_works_with_local_provider_without_key(self) -> None:
        if not _port_available(OLLAMA_PORT):
            self.skipTest(f"port {OLLAMA_PORT} is already in use")
        with MockDeepSeekServer(port=OLLAMA_PORT) as server:
            settings = {"api_key": "", "base_url": OLLAMA_BASE_URL, "model": FLASH_MODEL}
            reply = ai.chat_once([{"role": "user", "content": "你好"}], settings, temperature=0.1, max_tokens=32)
            self.assertTrue(str(reply).strip())
            self.assertEqual(server.request_count, 1)
            self.assertEqual(server.last_request["authorization"], f"Bearer {model_providers.NO_KEY_PLACEHOLDER}")

    def test_test_connection_reports_provider_name(self) -> None:
        if not _port_available(OLLAMA_PORT):
            self.skipTest(f"port {OLLAMA_PORT} is already in use")
        with MockDeepSeekServer(port=OLLAMA_PORT):
            self.write_config(
                "LISTEN_LIST = [['2', '角色1']]\n"
                "DEEPSEEK_API_KEY = ''\n"
                f"DEEPSEEK_BASE_URL = '{OLLAMA_BASE_URL}'\n"
                f"MODEL = '{FLASH_MODEL}'\n"
            )
            ok, message = ai.test_connection("chat")
            self.assertTrue(ok, message)
            self.assertTrue(message.startswith("Ollama 本地 连接成功"), message)
            self.assertIn(FLASH_MODEL, message)

    def test_test_connection_deepseek_label_unchanged(self) -> None:
        # 不联网：只验证 DeepSeek 官方地址下的服务商名仍是 DeepSeek
        self.assertEqual(model_providers.provider_label_for_base(OFFICIAL_BASE_URL), "DeepSeek")
        # 远程服务商（非本地部署端口）没有 Key 时仍按原样报错
        with self.assertRaises(ai.AIError) as ctx:
            ai._client({"api_key": "", "base_url": "http://127.0.0.1:54321/v1", "model": FLASH_MODEL})
        self.assertIn("API Key", str(ctx.exception))


# --------------------------------------------------------------------------- Qt 设置页（offscreen）
if os.name == "nt" and os.path.isdir(r"C:\Windows\Fonts"):
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication  # noqa: E402
except Exception:  # pragma: no cover - PySide6 not installed
    QApplication = None  # type: ignore[assignment]


@unittest.skipIf(QApplication is None, "PySide6 not available")
class SettingsPageProviderUITests(_TempDataMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        super().setUp()
        self._old_ws = os.environ.get("WECHATBOT_WORKSPACE_ROOT")
        os.environ["WECHATBOT_WORKSPACE_ROOT"] = str(Path(self._tmp.name) / "Workspaces")
        self.write_config("LISTEN_LIST = [['2', '角色1']]\nDEEPSEEK_API_KEY = ''\nMODEL = 'deepseek-flash'\n")

        def _restore_ws() -> None:
            if self._old_ws is None:
                os.environ.pop("WECHATBOT_WORKSPACE_ROOT", None)
            else:
                os.environ["WECHATBOT_WORKSPACE_ROOT"] = self._old_ws

        self.addCleanup(_restore_ws)

    def _make_page(self):
        from types import SimpleNamespace

        from ui.pages.settings_page import SettingsPage

        page = SettingsPage(SimpleNamespace())
        self.addCleanup(page.deleteLater)
        return page

    def test_provider_dropdown_lists_all_presets_and_fetch_buttons_exist(self) -> None:
        page = self._make_page()
        combo = page._provider_combos["chat"]
        datas = [combo.itemData(i) for i in range(combo.count())]
        expected = [p["id"] for p in model_providers.PROVIDERS]
        self.assertEqual(datas, expected)
        self.assertEqual(combo.currentData(), "deepseek")
        self.assertEqual(page._base_edits["chat"].text(), OFFICIAL_BASE_URL)
        self.assertEqual(page._model_combos["chat"].currentText(), FLASH_MODEL)
        self.assertEqual(set(page._fetch_buttons), {"chat", "assistant", "vision", "online", "forum"})
        self.assertEqual(set(page._fetch_labels), {"chat", "assistant", "vision", "online", "forum"})
        self.assertEqual(page._fetch_buttons["chat"].text(), "获取模型列表")
        self.assertEqual(page._detect_provider("https://api.moonshot.cn/v1"), "moonshot")
        self.assertEqual(page._detect_provider("https://anything.deepseek.com"), "deepseek")

    def test_fetch_row_visible_in_normal_mode_hidden_in_basic(self) -> None:
        page = self._make_page()
        wrap, tier = page._extra_mode_widgets["model_preset:chat"]
        self.assertEqual(tier, "普通")
        self.assertFalse(wrap.isHidden())
        page._mode_buttons["小白"].click()
        self.assertTrue(wrap.isHidden())
        self.assertFalse(page._fetch_buttons["chat"].isVisibleTo(page))
        page._mode_buttons["普通"].click()
        self.assertFalse(wrap.isHidden())
        self.assertTrue(page._fetch_buttons["chat"].isVisibleTo(page))

    def test_switching_provider_updates_base_url_and_model_candidates(self) -> None:
        page = self._make_page()
        combo = page._provider_combos["chat"]
        base_edit = page._base_edits["chat"]
        model_combo = page._model_combos["chat"]

        combo.setCurrentIndex(combo.findData("openai"))
        self.assertEqual(base_edit.text(), "https://api.openai.com/v1")
        self.assertEqual(model_combo.currentText(), "gpt-4o")
        choices = [model_combo.itemText(i) for i in range(model_combo.count())]
        self.assertIn("gpt-4o-mini", choices)
        self.assertTrue(page._is_dirty())

        # 切到本地 Ollama：地址切换、模型清空（等待获取模型列表或手动输入）
        combo.setCurrentIndex(combo.findData("ollama"))
        self.assertEqual(base_edit.text(), "http://127.0.0.1:11434/v1")
        self.assertEqual(model_combo.currentText(), "")
        self.assertEqual(page._fetch_results["chat"][0], "idle")
        self.assertIn("本地模型无需 API Key", page._fetch_labels["chat"].text())

        # 模拟拿到 Ollama 的模型列表
        page._finish_fetch_models("chat", "http://127.0.0.1:11434/v1", ["qwen2.5:7b", "llama3.1:8b"])
        self.assertEqual(page._fetch_results["chat"][0], "ok")
        self.assertIn("已获取 2 个模型", page._fetch_labels["chat"].text())
        self.assertEqual(model_combo.currentText(), "qwen2.5:7b")
        items = [model_combo.itemText(i) for i in range(model_combo.count())]
        self.assertEqual(items, ["qwen2.5:7b", "llama3.1:8b"])
        self.assertNotIn("deepseek-flash", items)

        # 保存后可写入 config.py；本地地址无需 API Key
        self.assertTrue(page._save(silent=True))
        saved = config_store.load_config()
        self.assertEqual(saved["DEEPSEEK_BASE_URL"], "http://127.0.0.1:11434/v1")
        self.assertEqual(saved["MODEL"], "qwen2.5:7b")
        settings = config_store.get_model_settings("chat")
        self.assertEqual(settings["api_key"], "")
        self.assertTrue(model_providers.is_key_optional_base(settings["base_url"]))
        self.assertIn("Ollama", page._missing_key_message("chat"))

        # 切回 DeepSeek 官方：地址与候选模型恢复，视觉/联网强制的 flash 仍生效
        combo.setCurrentIndex(combo.findData("deepseek"))
        self.assertEqual(base_edit.text(), OFFICIAL_BASE_URL)
        self.assertIn(model_combo.currentText(), [FLASH_MODEL, PRO_MODEL])
        self.assertEqual(page._resolve_model_for_provider("vision", "deepseek", PRO_MODEL), FLASH_MODEL)
        self.assertEqual(page._resolve_model_for_provider("chat", "deepseek", PRO_MODEL), PRO_MODEL)

    def test_fetch_validation_errors_without_network(self) -> None:
        page = self._make_page()
        combo = page._provider_combos["chat"]
        # OpenAI 预设但没有 Key：直接提示，不发请求
        combo.setCurrentIndex(combo.findData("openai"))
        self.assertEqual(page._effective_base("chat"), "https://api.openai.com/v1")
        self.assertEqual(page._effective_key("chat"), "")
        page._on_fetch_models_clicked("chat")
        self.assertEqual(page._fetch_results["chat"][0], "error")
        self.assertIn("API Key", page._fetch_results["chat"][1])
        self.assertNotIn("chat", page._fetch_running)
        # 自定义 API 且地址为空：提示先填地址
        combo.setCurrentIndex(combo.findData("custom"))
        page._base_edits["chat"].clear()
        page._on_fetch_models_clicked("chat")
        self.assertEqual(page._fetch_results["chat"][0], "error")
        self.assertIn("API 地址", page._fetch_results["chat"][1])

    def test_fetch_button_runs_in_background_and_fills_combo(self) -> None:
        with MockDeepSeekServer() as server:
            self.write_config(
                "LISTEN_LIST = [['2', '角色1']]\n"
                "DEEPSEEK_API_KEY = 'sk-test-key'\n"
                f"DEEPSEEK_BASE_URL = '{server.url('/v1')}'\n"
                "MODEL = 'old-model-name'\n"
            )
            page = self._make_page()
            self.assertEqual(page._detect_provider(page._effective_base("chat")), "custom")
            self.assertEqual(page._model_combos["chat"].currentText(), "old-model-name")
            page._on_fetch_models_clicked("chat")
            deadline = time.time() + 15
            while "chat" in page._fetch_running and time.time() < deadline:
                QApplication.processEvents()
                time.sleep(0.02)
            QApplication.processEvents()
            self.assertNotIn("chat", page._fetch_running, "后台获取模型列表超时")
            state, message = page._fetch_results["chat"]
            self.assertEqual(state, "ok", message)
            self.assertIn("已获取", message)
            label = page._fetch_labels["chat"]
            self.assertIn("个模型", label.text())
            model_combo = page._model_combos["chat"]
            items = [model_combo.itemText(i) for i in range(model_combo.count())]
            self.assertIn(PRO_MODEL, items)
            # 原模型不在获取到的列表里 → 自动选中第一个可用模型
            self.assertEqual(model_combo.currentText(), sorted([FLASH_MODEL, PRO_MODEL], key=str.lower)[0])
            # 取到的模型列表按当前地址缓存，地址不变时继续可用
            self.assertEqual(page._fetched_models_for("chat"), sorted([FLASH_MODEL, PRO_MODEL], key=str.lower))
            self.assertTrue(page._is_dirty())
            self.assertEqual(page._fetch_buttons["chat"].text(), "获取模型列表")
            self.assertTrue(page._fetch_buttons["chat"].isEnabled())


if __name__ == "__main__":
    unittest.main()