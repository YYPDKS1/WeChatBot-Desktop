# -*- coding: utf-8 -*-
"""Loopback IPC endpoint used by the bot subprocess for logs and heartbeats.

This is not a web UI.  It binds to 127.0.0.1 on an ephemeral port and accepts
only two tiny endpoints from the bot process (optionally guarded by a
per-session token).
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


class _Handler(BaseHTTPRequestHandler):
    server_version = "WeChatBotControl/1.0"

    @property
    def owner(self) -> "ControlServer":
        return self.server.owner  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self) -> bool:
        token = self.owner.token
        if not token:
            return True
        supplied = self.headers.get("X-Bot-Token", "")
        return supplied == token

    def do_GET(self) -> None:  # noqa: N802
        if self.path.split("?", 1)[0] == "/health":
            self._send_json(200, {"ok": True, "app": "WeChatBot"})
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path not in ("/api/log", "/bot_heartbeat"):
            self._send_json(404, {"error": "not found"})
            return
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > 4 * 1024 * 1024:
                self._send_json(413, {"error": "payload too large"})
                return
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
        except Exception as exc:
            self._send_json(400, {"error": f"bad request: {exc}"})
            return
        if path == "/api/log":
            self.owner.handle_log_payload(data)
            self._send_json(200, {"status": "success"})
            return
        self.owner.handle_heartbeat(data)
        self._send_json(200, {"status": "heartbeat_received"})


class ControlServer:
    def __init__(
        self,
        token: str,
        on_log: Callable[[str], None],
        on_heartbeat: Callable[[dict[str, Any]], None],
    ) -> None:
        self.token = token
        self._on_log = on_log
        self._on_heartbeat = on_heartbeat
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    def start(self) -> int:
        if self._httpd is not None:
            return self.port
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.owner = self  # type: ignore[attr-defined]
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="BotControlServer", daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def handle_log_payload(self, data: dict[str, Any]) -> None:
        entries: list[Any] = []
        if isinstance(data, dict):
            if isinstance(data.get("logs"), list):
                entries = data["logs"]
            elif data.get("log") is not None:
                entries = [data["log"]]
        for entry in entries:
            if entry is None:
                continue
            text = entry if isinstance(entry, str) else json.dumps(entry, ensure_ascii=False)
            text = strip_ansi(text)
            if text.strip():
                try:
                    self._on_log(text)
                except Exception:
                    pass

    def handle_heartbeat(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            data = {}
        try:
            self._on_heartbeat(data)
        except Exception:
            pass
