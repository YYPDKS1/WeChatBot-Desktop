# -*- coding: utf-8 -*-
"""Small local mock of the ComfyUI HTTP API for tests (no GPU, no network).

Supports the endpoints used by ``app.imagegen``:
  GET  /system_stats
  GET  /object_info/<node>
  POST /prompt            (Z-Image 720P or SeedVR2 2K workflow)
  GET  /history/<id>
  GET  /view
  POST /upload/image
  GET  /queue
"""
from __future__ import annotations

import io
import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

DEFAULT_MODELS = {
    "UNETLoader": [
        "z_image_turbo_bf16.safetensors",
        "z_image_int8_convrot.safetensors",
        "seedvr2_7b_int8_convrot.safetensors",
    ],
    "CLIPLoader": ["qwen_3_4b.safetensors"],
    "VAELoader": ["ae.safetensors", "seedvr2_ema_vae_fp16.safetensors"],
}


class MockComfyServer:
    def __init__(
        self,
        *,
        models: dict[str, list[str]] | None = None,
        version: str = "0.46.3-test",
        delay: float = 0.0,
        fail: str | None = None,
        history_delay: float = 0.0,
        system_stats_error: bool = False,
    ) -> None:
        self.models = {k: list(v) for k, v in (models or DEFAULT_MODELS).items()}
        self.version = version
        self.delay = float(delay)
        self.fail = fail  # "zimage" | "seedvr2" | None
        self.history_delay = float(history_delay)
        self.system_stats_error = system_stats_error
        self.prompts: list[dict[str, Any]] = []
        self.uploads: list[str] = []
        self.images: dict[str, bytes] = {}  # filename -> bytes
        self._history: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._running = 0
        self._tmp = Path(__file__).resolve().parent.parent / "scratch" / "mock_comfy_outputs"
        self._tmp.mkdir(parents=True, exist_ok=True)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # noqa: D401
                return

            def _send(self, code: int, payload: Any, content_type: str = "application/json") -> None:
                if isinstance(payload, bytes):
                    data = payload
                else:
                    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                from urllib.parse import parse_qs, urlparse

                u = urlparse(self.path)
                path = u.path
                if path == "/system_stats":
                    if outer.system_stats_error:
                        self._send(500, {"error": "mock system_stats failed"})
                        return
                    self._send(
                        200,
                        {
                            "system": {"comfyui_version": outer.version, "os": "nt"},
                            "devices": [{"name": "Mock GPU", "vram_total": 8 * 1024 ** 3, "vram_free": 4 * 1024 ** 3}],
                        },
                    )
                    return
                if path.startswith("/object_info/"):
                    node = path.split("/object_info/", 1)[1]
                    field = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name"}.get(node)
                    if not field:
                        self._send(404, {"error": "unknown node"})
                        return
                    values = outer.models.get(node, [])
                    self._send(200, {node: {"input": {"required": {field: [values]}}}})
                    return
                if path.startswith("/history/"):
                    pid = path.split("/history/", 1)[1]
                    time.sleep(outer.history_delay)
                    with outer._lock:
                        entry = outer._history.get(pid)
                    self._send(200, {pid: entry} if entry is not None else {})
                    return
                if path == "/view":
                    qs = parse_qs(u.query)
                    name = (qs.get("filename") or [""])[0]
                    data = outer.images.get(name)
                    if data is None:
                        self._send(404, {"error": "not found"})
                        return
                    self._send(200, data, "image/png")
                    return
                if path == "/queue":
                    self._send(200, {"queue_running": [[0, "prompt"]] if outer._running else [], "queue_pending": []})
                    return
                self._send(404, {"error": "not found"})

            def do_POST(self):  # noqa: N802
                from urllib.parse import urlparse

                u = urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length else b""
                if u.path == "/upload/image":
                    name = _save_upload(self.headers.get("Content-Type", ""), raw, outer)
                    if not name:
                        self._send(400, {"error": "bad upload"})
                        return
                    outer.uploads.append(name)
                    self._send(200, {"name": name, "subfolder": "", "type": "input"})
                    return
                if u.path == "/prompt":
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except Exception:
                        self._send(400, {"error": "bad json"})
                        return
                    workflow = body.get("prompt") or {}
                    with outer._lock:
                        outer.prompts.append(workflow)
                        pid = uuid.uuid4().hex
                    outer._make_history(pid, workflow)
                    self._send(200, {"prompt_id": pid, "number": 0, "node_errors": {}})
                    return
                self._send(404, {"error": "not found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ helpers
    def _make_history(self, pid: str, workflow: dict[str, Any]) -> None:
        outer = self
        is_zimage = any(str(n.get("class_type")) == "UNETLoader" and "z_image" in str(n.get("inputs", {}).get("unet_name", "")) for n in workflow.values())
        is_seed = any(str(n.get("class_type")) == "SeedVR2Preprocessing" or str(n.get("class_type")) == "SeedVR2Conditioning" for n in workflow.values())
        kind = "seedvr2" if is_seed else ("zimage" if is_zimage else "unknown")

        def work() -> None:
            outer._running += 1
            try:
                if outer.delay:
                    time.sleep(outer.delay)
                if outer.fail == kind or outer.fail == "all":
                    entry = {
                        "status": {
                            "status_str": "error",
                            "completed": False,
                            "messages": [
                                [
                                    "execution_error",
                                    {"node_type": "KSampler", "exception_message": f"mock {kind} failure"},
                                ]
                            ],
                        },
                        "outputs": {},
                    }
                    with outer._lock:
                        outer._history[pid] = entry
                    return
                from PIL import Image

                if kind == "zimage":
                    # Determine latent size from EmptySD3LatentImage or default 1280x720.
                    w, h = 1280, 720
                    for n in workflow.values():
                        if n.get("class_type") == "EmptySD3LatentImage":
                            w = int(n.get("inputs", {}).get("width") or w)
                            h = int(n.get("inputs", {}).get("height") or h)
                    img = Image.new("RGB", (w, h), (120, 80, 40))
                    name = f"mock_zimage_{pid[:8]}.png"
                    buf = io.BytesIO()
                    img.save(buf, "PNG")
                    data = buf.getvalue()
                    with outer._lock:
                        outer.images[name] = data
                        outer._history[pid] = {
                            "status": {"status_str": "success", "completed": True, "messages": []},
                            "outputs": {"10": {"images": [{"filename": name, "subfolder": "WeChatBot", "type": "output"}]}},
                        }
                    return
                if kind == "seedvr2":
                    # Use uploaded input image size * multiplier for output.
                    input_name = ""
                    multiplier = 2.0
                    for n in workflow.values():
                        ct = n.get("class_type")
                        if ct == "LoadImage":
                            input_name = str(n.get("inputs", {}).get("image") or "")
                        if ct == "ResizeImageMaskNode":
                            try:
                                multiplier = float(n.get("inputs", {}).get("resize_type.multiplier") or 2.0)
                            except Exception:
                                multiplier = 2.0
                    src = Path(input_name).name
                    img = Image.open(outer._tmp / src) if (outer._tmp / src).exists() else Image.new("RGB", (1280, 720), (0, 0, 0))
                    out = img.resize((int(round(img.width * multiplier)), int(round(img.height * multiplier))))
                    name = f"mock_seedvr2_{pid[:8]}.png"
                    buf = io.BytesIO()
                    out.save(buf, "PNG")
                    data = buf.getvalue()
                    with outer._lock:
                        outer.images[name] = data
                        outer._history[pid] = {
                            "status": {"status_str": "success", "completed": True, "messages": []},
                            "outputs": {"11": {"images": [{"filename": name, "subfolder": "WeChatBot", "type": "output"}]}},
                        }
                    return
                with outer._lock:
                    outer._history[pid] = {
                        "status": {"status_str": "error", "completed": False, "messages": []},
                        "outputs": {},
                    }
            finally:
                outer._running = max(0, outer._running - 1)

        threading.Thread(target=work, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass


def _save_upload(content_type: str, raw: bytes, server: MockComfyServer) -> str:
    boundary = ""
    m = re.search(r"boundary=([^;]+)", content_type or "")
    if m:
        boundary = m.group(1).strip().strip('"')
    if not boundary:
        return ""
    parts = raw.split(("--" + boundary).encode("utf-8"))
    for part in parts:
        if b'name="image"' not in part:
            continue
        header_end = part.find(b"\r\n\r\n")
        if header_end < 0:
            continue
        headers = part[:header_end].decode("utf-8", "replace")
        data = part[header_end + 4 :]
        if data.endswith(b"\r\n"):
            data = data[:-2]
        fm = re.search(r'filename="([^"]+)"', headers)
        if not fm:
            continue
        name = Path(fm.group(1)).name
        (server._tmp / name).write_bytes(data)
        return name
    return ""


if __name__ == "__main__":  # pragma: no cover - manual smoke helper
    srv = MockComfyServer()
    print("MockComfyServer:", srv.url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.close()
