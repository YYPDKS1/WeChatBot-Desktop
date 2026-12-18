# -*- coding: utf-8 -*-
"""Local mock DeepSeek API server + temp data-dir helpers (no real network/key).

Designed for tests and end-to-end QA scripts::

    from tests.mock_deepseek import mock_deepseek_env

    with mock_deepseek_env() as env:
        env.server.queue_reply("你好，我是 Mock DeepSeek。")
        ...  # call app.ai / bot / forum with WECHATBOT_DATA_DIR pointing at env.data_dir

What the mock implements
------------------------
* ``POST /chat/completions`` and ``POST /v1/chat/completions`` (plus ``GET /models``)
* non-streaming JSON and SSE streaming (``stream: true`` -> chunks + ``[DONE]``)
* DeepSeek server tools: ``deepseek_web_search`` / ``deepseek_read_url`` produce a
  deterministic reply whose message carries ``annotations`` and
  ``server_tool_calls`` (both on the message and on the top-level response)
* image content blocks (``{"type": "image_url", ...}``) produce a deterministic
  image-description reply (configurable)
* every request is recorded (JSON, raw body, headers, auth token, detection info)
* configurable replies / reply factory / one-shot error queue / persistent errors

The data-dir helper points every base URL at the local mock with a set of test
keys (shared ``DEEPSEEK_API_KEY`` by default; per-card keys stay empty so the
shared-key fallback is exercised).  Real project data is never read or touched.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.deepseek import (  # noqa: E402
    FLASH_MODEL,
    OFFICIAL_BASE_URL,
    PRO_MODEL,
    READ_URL_TOOL,
    SERVER_TOOL_TYPES,
    WEB_SEARCH_TOOL,
)

TEST_API_KEY = "sk-mock-deepseek-key"
HOST = "127.0.0.1"
DEFAULT_REPLY = "这是来自本地 Mock DeepSeek 的测试回复。"
DEFAULT_IMAGE_REPLY = "发送了表情包：测试表情很无语"
DEFAULT_WEB_SEARCH_REPLY = (
    "根据 DeepSeek 联网搜索结果：今天多云转晴，气温 12~20℃。"
    "来源：示例新闻（https://example.com/news/weather）"
)
DEFAULT_READ_URL_REPLY = "已通过 DeepSeek 读取网页《测试文章》：主要内容是 Mock 网页数据。"
DEFAULT_ERROR_MESSAGE = "Mock DeepSeek error"

_URL_RE = re.compile(r"https?://[^\s<>\"'，。；、）)\]]+")
_IMAGE_BLOCK_TYPES = ("image_url", "image", "input_image")
_CHAT_PATHS = ("/chat/completions", "/v1/chat/completions")
_MODELS_PATHS = ("/models", "/v1/models")


# --------------------------------------------------------------------------- helpers
def _find_image_blocks(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return all image content blocks found in ``messages``."""
    images: list[dict[str, Any]] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                block_type = str(block.get("type", ""))
                if block_type in _IMAGE_BLOCK_TYPES or "image_url" in block:
                    images.append(block)
    return images


def _message_text(payload: dict[str, Any]) -> str:
    parts: list[str] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
    return "\n".join(parts)


def _tool_types(payload: dict[str, Any]) -> list[str]:
    raw = payload.get("tools")
    types: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                value = item.get("type") or (item.get("function") or {}).get("name")
                if value:
                    types.append(str(value))
    return types


def _detect_request(payload: Any) -> dict[str, Any]:
    """Summarise the DeepSeek features present in a request body."""
    if not isinstance(payload, dict):
        payload = {}
    tools = _tool_types(payload)
    server_tools = [t for t in tools if t in SERVER_TOOL_TYPES]
    images = _find_image_blocks(payload)
    return {
        "model": str(payload.get("model") or FLASH_MODEL),
        "stream": bool(payload.get("stream")),
        "tool_types": tools,
        "server_tools": server_tools,
        "has_image": bool(images),
        "image_count": len(images),
        "thinking": payload.get("thinking"),
    }


def _coerce_spec(value: Any) -> dict[str, Any] | None:
    """Normalise a queued/factory reply into a response spec dict."""
    if isinstance(value, str):
        return {"content": value}
    if isinstance(value, dict) and "content" in value:
        return dict(value)
    return None


# --------------------------------------------------------------------------- server
class MockDeepSeekServer:
    """Threaded local DeepSeek-compatible HTTP server.

    Start with :meth:`start` (or use it as a context manager) and point base
    URLs at :attr:`base_url`.  All mutable reply/error settings are read on each
    request, so they can be changed between calls.
    """

    def __init__(
        self,
        host: str = HOST,
        port: int = 0,
        *,
        default_reply: str = DEFAULT_REPLY,
        image_reply: str = DEFAULT_IMAGE_REPLY,
        web_search_reply: str | None = None,
        read_url_reply: str | None = None,
        tool_reply: str | None = None,
        stream_chunk_size: int = 4,
        stream_delay: float = 0.0,
        reply_factory: Callable[[dict[str, Any]], Any] | None = None,
        error_status: int | None = None,
        error_message: str = DEFAULT_ERROR_MESSAGE,
        error_body: dict[str, Any] | None = None,
    ) -> None:
        self.host = host
        self._requested_port = int(port)
        self.default_reply = default_reply
        self.image_reply = image_reply
        self.web_search_reply = web_search_reply
        self.read_url_reply = read_url_reply
        self.tool_reply = tool_reply
        self.stream_chunk_size = max(1, int(stream_chunk_size))
        self.stream_delay = float(stream_delay)
        self.reply_factory = reply_factory

        self._error_status = error_status
        self._error_message = str(error_message)
        self._error_body = dict(error_body) if isinstance(error_body, dict) else None
        self._error_queue: deque[dict[str, Any]] = deque()
        self._replies: deque[Any] = deque()
        self._requests: list[dict[str, Any]] = []
        self._last_response: dict[str, Any] | None = None
        self._lock = threading.RLock()
        self._id_counter = 0
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int | None = None
        self._started = False

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> "MockDeepSeekServer":
        if self._started:
            return self
        mock = self

        class _Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

            def handle_error(self, request: Any, client_address: Any) -> None:  # noqa: D401
                # Keep test output clean when a client closes early (e.g. stream cancel).
                return

        self._httpd = _Server((self.host, self._requested_port), _MockDeepSeekHandler)
        self._httpd.mock = mock  # type: ignore[attr-defined]
        self._port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.02},
            name="MockDeepSeekServer",
            daemon=True,
        )
        self._thread.start()
        self._started = True
        return self

    def stop(self) -> None:
        httpd, thread = self._httpd, self._thread
        self._httpd = None
        self._thread = None
        self._started = False
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)

    def __enter__(self) -> "MockDeepSeekServer":
        return self.start()

    def __exit__(self, *exc_info: Any) -> None:
        self.stop()

    # ------------------------------------------------------------------ properties
    @property
    def started(self) -> bool:
        return self._started

    @property
    def port(self) -> int:
        if self._port is None:
            raise RuntimeError("MockDeepSeekServer has not been started yet")
        return self._port

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def url(self, path: str = "/chat/completions") -> str:
        base = self.base_url.rstrip("/")
        return base + (path if path.startswith("/") else f"/{path}")

    @property
    def requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._requests]

    @property
    def last_request(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._requests[-1]) if self._requests else None

    @property
    def request_count(self) -> int:
        with self._lock:
            return len(self._requests)

    @property
    def last_response(self) -> dict[str, Any] | None:
        with self._lock:
            return self._last_response

    @property
    def model_ids(self) -> tuple[str, ...]:
        return (FLASH_MODEL, PRO_MODEL)

    # ------------------------------------------------------------------ test controls
    def reset(self) -> "MockDeepSeekServer":
        """Clear recorded requests, pending replies/errors and transient state."""
        with self._lock:
            self._requests.clear()
            self._replies.clear()
            self._error_queue.clear()
            self._error_status = None
            self._error_message = DEFAULT_ERROR_MESSAGE
            self._error_body = None
            self._last_response = None
            self.reply_factory = None
        return self

    def clear_requests(self) -> None:
        with self._lock:
            self._requests.clear()

    def queue_reply(self, *replies: Any) -> "MockDeepSeekServer":
        """Queue explicit replies (str or spec dict) consumed FIFO."""
        with self._lock:
            for reply in replies:
                self._replies.append(reply)
        return self

    def clear_replies(self) -> None:
        with self._lock:
            self._replies.clear()

    def queue_error(
        self,
        status: int = 500,
        message: str | None = None,
        body: dict[str, Any] | None = None,
    ) -> "MockDeepSeekServer":
        """Queue a one-shot HTTP error for the next request(s)."""
        with self._lock:
            self._error_queue.append(
                {
                    "status": int(status),
                    "message": str(message or DEFAULT_ERROR_MESSAGE),
                    "body": dict(body) if isinstance(body, dict) else None,
                }
            )
        return self

    def set_error(
        self,
        status: int = 500,
        message: str | None = None,
        body: dict[str, Any] | None = None,
    ) -> "MockDeepSeekServer":
        """Make every following request fail with *status* until cleared."""
        with self._lock:
            self._error_status = int(status)
            self._error_message = str(message or DEFAULT_ERROR_MESSAGE)
            self._error_body = dict(body) if isinstance(body, dict) else None
        return self

    def clear_error(self) -> None:
        with self._lock:
            self._error_status = None
            self._error_message = DEFAULT_ERROR_MESSAGE
            self._error_body = None
            self._error_queue.clear()

    # ------------------------------------------------------------------ internals
    def _next_id(self, prefix: str = "chatcmpl-mock") -> str:
        with self._lock:
            self._id_counter += 1
            return f"{prefix}-{self._id_counter}"

    def _next_error(self) -> dict[str, Any] | None:
        with self._lock:
            if self._error_queue:
                return self._error_queue.popleft()
            if self._error_status is not None:
                return {
                    "status": int(self._error_status),
                    "message": self._error_message,
                    "body": self._error_body,
                }
            return None

    def _record(
        self,
        path: str,
        headers: dict[str, str],
        payload: Any,
        raw: bytes,
    ) -> dict[str, Any]:
        lower_headers = {str(k).lower(): str(v) for k, v in headers.items()}
        auth = lower_headers.get("authorization", "")
        api_key = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else ""
        record = {
            "index": 0,
            "method": "POST",
            "path": path,
            "headers": lower_headers,
            "authorization": auth,
            "api_key": api_key,
            "json": payload if isinstance(payload, dict) else {},
            "raw": raw.decode("utf-8", "replace"),
            "detected": _detect_request(payload),
            "time": time.time(),
        }
        with self._lock:
            record["index"] = len(self._requests) + 1
            self._requests.append(record)
        return record

    def _tool_spec(
        self,
        payload: dict[str, Any],
        tools: list[str],
        detected: dict[str, Any],
    ) -> dict[str, Any]:
        has_web = "deepseek_web_search" in tools
        has_read = "deepseek_read_url" in tools
        urls = _URL_RE.findall(_message_text(payload))
        annotations: list[dict[str, Any]] = []
        server_tool_calls: list[dict[str, Any]] = []

        if has_web:
            text = self.web_search_reply or DEFAULT_WEB_SEARCH_REPLY
            annotations.append(
                {
                    "type": "url_citation",
                    "url": "https://example.com/news/weather",
                    "title": "示例新闻 · 天气",
                    "start_index": 0,
                    "end_index": max(1, min(len(text), 24)),
                }
            )
            server_tool_calls.append(
                {
                    "id": self._next_id("call_mock_search"),
                    "type": "deepseek_web_search",
                    "name": "deepseek_web_search",
                    "status": "completed",
                }
            )
        if has_read:
            target_url = urls[0] if urls else "https://example.com/article"
            read_text = self.read_url_reply or DEFAULT_READ_URL_REPLY
            annotations.append(
                {
                    "type": "url_citation",
                    "url": target_url,
                    "title": "示例网页 · 测试文章",
                    "start_index": 0,
                    "end_index": max(1, min(len(read_text), 24)),
                }
            )
            server_tool_calls.append(
                {
                    "id": self._next_id("call_mock_read"),
                    "type": "deepseek_read_url",
                    "name": "deepseek_read_url",
                    "status": "completed",
                }
            )

        if self.tool_reply:
            content = self.tool_reply
        elif has_web and has_read:
            content = (
                (self.web_search_reply or DEFAULT_WEB_SEARCH_REPLY)
                + " "
                + (self.read_url_reply or DEFAULT_READ_URL_REPLY)
            )
        elif has_web:
            content = self.web_search_reply or DEFAULT_WEB_SEARCH_REPLY
        else:
            content = self.read_url_reply or DEFAULT_READ_URL_REPLY
        return {
            "content": content,
            "annotations": annotations,
            "server_tool_calls": server_tool_calls,
        }

    def _build_reply(self, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        detected = _detect_request(payload)
        with self._lock:
            factory = self.reply_factory
            queued = self._replies.popleft() if self._replies else None
        spec: dict[str, Any] | None = None
        if factory is not None:
            try:
                spec = _coerce_spec(factory(payload))
            except Exception as exc:  # keep the server responsive for test debugging
                spec = {"content": f"Mock reply_factory error: {exc}"}
        if spec is None and queued is not None:
            spec = _coerce_spec(queued)
        if spec is None:
            tools = detected["server_tools"]
            if tools:
                spec = self._tool_spec(payload, tools, detected)
            elif detected["has_image"]:
                spec = {"content": self.image_reply}
            else:
                spec = {"content": self.default_reply}
        spec = dict(spec or {})
        spec.setdefault("content", "")
        return spec, detected

    def _completion_response(self, payload: dict[str, Any], spec: dict[str, Any], detected: dict[str, Any]) -> dict[str, Any]:
        content = str(spec.get("content", ""))
        model = str(payload.get("model") or FLASH_MODEL)
        message: dict[str, Any] = {"role": "assistant", "content": content}
        annotations = spec.get("annotations") or []
        server_tool_calls = spec.get("server_tool_calls") or []
        if annotations:
            message["annotations"] = annotations
        if server_tool_calls:
            message["server_tool_calls"] = server_tool_calls
        prompt_tokens = max(1, len(json.dumps(payload.get("messages") or [], ensure_ascii=False)) // 4)
        completion_tokens = max(1, len(content))
        body: dict[str, Any] = {
            "id": self._next_id("chatcmpl-mock"),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": str(spec.get("finish_reason") or "stop"),
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
        if annotations:
            body["annotations"] = annotations
        if server_tool_calls:
            body["server_tool_calls"] = server_tool_calls
        with self._lock:
            self._last_response = body
        return body

    def _stream_payloads(self, payload: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, Any]]:
        content = str(spec.get("content", ""))
        model = str(payload.get("model") or FLASH_MODEL)
        created = int(time.time())
        chunk_id = self._next_id("chatcmpl-mock")
        size = self.stream_chunk_size
        pieces = [content[i : i + size] for i in range(0, len(content), size)] or [""]
        chunks: list[dict[str, Any]] = []
        for index, piece in enumerate(pieces):
            delta: dict[str, Any] = {"content": piece}
            if index == 0:
                delta["role"] = "assistant"
            chunks.append(
                {
                    "id": chunk_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                }
            )
        chunks.append(
            {
                "id": chunk_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
        )
        with self._lock:
            self._last_response = {"stream": True, "chunks": chunks, "model": model}
        return chunks


# --------------------------------------------------------------------------- HTTP handler
class _MockDeepSeekHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MockDeepSeek/1.0"
    sys_version = ""

    @property
    def mock(self) -> MockDeepSeekServer:
        return self.server.mock  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - silence test logs
        return

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path in _MODELS_PATHS:
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {"id": FLASH_MODEL, "object": "model", "owned_by": "deepseek"},
                        {"id": PRO_MODEL, "object": "model", "owned_by": "deepseek"},
                    ],
                },
            )
            return
        if path in ("/health", ""):
            self._send_json(200, {"status": "ok", "service": "mock-deepseek", "base_url": self.mock.base_url})
            return
        self._send_json(404, {"error": {"message": f"Not found: {self.path}", "type": "invalid_request_error", "code": "not_found"}})

    # ------------------------------------------------------------------ POST
    def do_POST(self) -> None:  # noqa: N802
        mock = self.mock
        try:
            path = urlparse(self.path).path.rstrip("/") or "/"
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                length = 0
            raw = self.rfile.read(length) if length > 0 else b""
            payload: dict[str, Any] = {}
            if raw:
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                    if isinstance(parsed, dict):
                        payload = parsed
                except Exception:
                    payload = {}
            if path not in _CHAT_PATHS:
                mock._record(path, dict(self.headers.items()), payload, raw)
                self._send_json(
                    404,
                    {"error": {"message": f"Not found: {self.path}", "type": "invalid_request_error", "code": "not_found"}},
                )
                return
            mock._record(path, dict(self.headers.items()), payload, raw)
            error = mock._next_error()
            if error is not None:
                status = int(error.get("status") or 500)
                body = error.get("body")
                if not isinstance(body, dict):
                    body = {
                        "error": {
                            "message": str(error.get("message") or DEFAULT_ERROR_MESSAGE),
                            "type": "invalid_request_error" if 400 <= status < 500 else "server_error",
                            "param": None,
                            "code": f"mock_error_{status}",
                        }
                    }
                self._send_json(status, body)
                return
            spec, _detected = mock._build_reply(payload)
            if payload.get("stream") is True:
                self._send_stream(mock, payload, spec)
            else:
                body = mock._completion_response(payload, spec, _detected)
                self._send_json(200, body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:  # never leave the client hanging
            try:
                self._send_json(500, {"error": {"message": f"MockDeepSeek internal error: {exc}", "type": "server_error", "code": "mock_internal_error"}})
            except Exception:
                pass

    # ------------------------------------------------------------------ writers
    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def _write_chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):X}\r\n".encode("ascii") + data + b"\r\n")
        self.wfile.flush()

    def _send_stream(self, mock: MockDeepSeekServer, payload: dict[str, Any], spec: dict[str, Any]) -> None:
        chunks = mock._stream_payloads(payload, spec)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for chunk in chunks:
                line = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                self._write_chunk(line)
                if mock.stream_delay > 0:
                    time.sleep(mock.stream_delay)
            self._write_chunk(b"data: [DONE]\n\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True


# --------------------------------------------------------------------------- env helpers
def start_mock_server(**kwargs: Any) -> MockDeepSeekServer:
    """Create and start a :class:`MockDeepSeekServer`."""
    return MockDeepSeekServer(**kwargs).start()


def build_mock_config_values(
    base_url: str,
    *,
    api_key: str = TEST_API_KEY,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a complete config dict pointing all DeepSeek cards at *base_url*.

    Starts from ``app.config_schema.DEFAULTS`` (every key in config.py) so the
    generated config is directly usable by bot.py / forum / settings code.
    Per-card keys stay empty so the shared-key fallback is exercised.
    """
    from app.config_schema import DEFAULTS

    base = str(base_url).rstrip("/")
    values: dict[str, Any] = dict(DEFAULTS)
    values.update(
        {
            "LISTEN_LIST": [["测试好友", "角色1"], ["测试群", "群"]],
            "DEEPSEEK_API_KEY": api_key,
            "DEEPSEEK_BASE_URL": base,
            "MODEL": FLASH_MODEL,
            "MOONSHOT_BASE_URL": base,
            "MOONSHOT_API_KEY": "",
            "MOONSHOT_MODEL": FLASH_MODEL,
            "ENABLE_IMAGE_RECOGNITION": True,
            "ENABLE_EMOJI_RECOGNITION": True,
            "ENABLE_ASSISTANT_MODEL": True,
            "ASSISTANT_BASE_URL": base,
            "ASSISTANT_API_KEY": "",
            "ASSISTANT_MODEL": FLASH_MODEL,
            "ENABLE_ONLINE_API": True,
            "ONLINE_BASE_URL": base,
            "ONLINE_API_KEY": "",
            "ONLINE_MODEL": FLASH_MODEL,
            "ENABLE_ONLINE_FAST_FILTER": True,
            "ENABLE_URL_FETCHING": True,
            "ENABLE_FORUM_CUSTOM_MODEL": False,
            "FORUM_BASE_URL": base,
            "FORUM_API_KEY": "",
            "FORUM_MODEL": FLASH_MODEL,
            "FORUM_TEMPERATURE": 1.0,
            "FORUM_MAX_TOKEN": 1200,
            "CHAT_TYPE_OVERRIDES": {"测试群": "group"},
            "CONFIG_SCHEMA_VERSION": 3,
            # Quiet defaults for bot/forum QA runs (overridable via ``overrides``).
            "ENABLE_AUTO_MESSAGE": False,
            "ENABLE_SCHEDULED_RESTART": False,
            "ENABLE_EMOJI_SENDING": False,
            "ENABLE_HUMAN_DELAY": False,
            "QUEUE_WAITING_TIME": 2,
        }
    )
    if overrides:
        values.update(overrides)
    return values


def write_config_file(data_dir: Path, values: dict[str, Any]) -> Path:
    """Write a complete config.py from *values* (repr literals, UTF-8)."""
    lines = [
        "# -*- coding: utf-8 -*-",
        "# Mock DeepSeek test config (generated by tests/mock_deepseek.py)",
        "",
    ]
    for key, value in values.items():
        lines.append(f"{key} = {value!r}")
    path = Path(data_dir) / "config.py"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def build_temp_data_dir(
    base_url: str,
    *,
    api_key: str = TEST_API_KEY,
    overrides: dict[str, Any] | None = None,
    root: Path | str | None = None,
) -> Path:
    """Create a temp data dir (config.py, prompts, memory/log dirs) for mock runs.

    Does not modify ``WECHATBOT_DATA_DIR``; use :func:`mock_deepseek_env` when the
    environment variable should be set/restored automatically, or set it yourself.
    """
    base = str(base_url).rstrip("/")
    data_dir = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="wechatbot_mock_ds_"))
    data_dir.mkdir(parents=True, exist_ok=True)
    for folder in ("prompts", "CoreMemory", "Memory_Temp", "emojis", "forum_data", "forum_data/avatar", "logs", "backups"):
        (data_dir / folder).mkdir(parents=True, exist_ok=True)
    values = build_mock_config_values(base, api_key=api_key, overrides=overrides)
    write_config_file(data_dir, values)

    prompts = {
        "角色1": "# 角色1\n你是测试角色，回答自然、简短，像日常微信聊天。\n",
        "群": "# 群聊\n你是群聊里的测试角色，说话简短自然。\n",
    }
    for name, text in prompts.items():
        target = data_dir / "prompts" / f"{name}.md"
        if not target.exists():
            target.write_text(text, encoding="utf-8")

    (data_dir / "recurring_reminders.json").write_text("[]", encoding="utf-8")
    (data_dir / "chat_contexts.json").write_text("{}", encoding="utf-8")
    (data_dir / "ui_state.json").write_text("{}", encoding="utf-8")
    (data_dir / "desktop_settings.json").write_text("{}", encoding="utf-8")
    (data_dir / "user_timers.json").write_text("{}", encoding="utf-8")
    return data_dir


@dataclass
class MockDeepSeekEnv:
    """Handles yielded by :func:`mock_deepseek_env`."""

    server: MockDeepSeekServer
    data_dir: Path
    base_url: str

    @property
    def config_path(self) -> Path:
        return self.data_dir / "config.py"

    def read_config_text(self) -> str:
        return self.config_path.read_text(encoding="utf-8")


@contextmanager
def mock_deepseek_env(
    *,
    api_key: str = TEST_API_KEY,
    config_overrides: dict[str, Any] | None = None,
    server_kwargs: dict[str, Any] | None = None,
):
    """Start a mock server, build a temp data dir and set WECHATBOT_DATA_DIR.

    Example::

        with mock_deepseek_env() as env:
            env.server.queue_reply("连接正常")
            ok, message = app.ai.test_connection("chat")

    The previous ``WECHATBOT_DATA_DIR`` is restored and the temp dir + server are
    torn down on exit.
    """
    server = MockDeepSeekServer(**(server_kwargs or {})).start()
    tmp = tempfile.TemporaryDirectory(prefix="wechatbot_mock_ds_")
    old_env = os.environ.get("WECHATBOT_DATA_DIR")
    try:
        data_dir = build_temp_data_dir(
            server.base_url,
            api_key=api_key,
            overrides=config_overrides,
            root=Path(tmp.name) / "data",
        )
        os.environ["WECHATBOT_DATA_DIR"] = str(data_dir)
        yield MockDeepSeekEnv(server=server, data_dir=data_dir, base_url=server.base_url)
    finally:
        if old_env is None:
            os.environ.pop("WECHATBOT_DATA_DIR", None)
        else:
            os.environ["WECHATBOT_DATA_DIR"] = old_env
        server.stop()
        tmp.cleanup()


__all__ = [
    "DEFAULT_ERROR_MESSAGE",
    "DEFAULT_IMAGE_REPLY",
    "DEFAULT_READ_URL_REPLY",
    "DEFAULT_REPLY",
    "DEFAULT_WEB_SEARCH_REPLY",
    "FLASH_MODEL",
    "MockDeepSeekEnv",
    "MockDeepSeekServer",
    "OFFICIAL_BASE_URL",
    "PRO_MODEL",
    "READ_URL_TOOL",
    "TEST_API_KEY",
    "WEB_SEARCH_TOOL",
    "build_mock_config_values",
    "build_temp_data_dir",
    "mock_deepseek_env",
    "start_mock_server",
    "write_config_file",
]
