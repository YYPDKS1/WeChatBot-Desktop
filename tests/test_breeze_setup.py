# -*- coding: utf-8 -*-
"""Tests for one-click Breeze TTS 2 runtime download & deploy (app.breeze_setup).

All network access goes to a local HTTP server in a background thread; no real
GitHub / ModelScope / Hugging Face connection is made.
"""
from __future__ import annotations

import hashlib
import http.server
import io
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import breeze_setup  # noqa: E402


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class _Handler(http.server.BaseHTTPRequestHandler):
    files: dict[str, bytes] = {}
    slow_paths: dict[str, float] = {}
    log: list[tuple[str, str | None]] = []

    def log_message(self, *args):  # noqa: D401 - silence test server
        pass

    def do_GET(self):  # noqa: N802
        cls = type(self)
        path = urllib.parse.urlparse(self.path).path
        rng = self.headers.get("Range")
        cls.log.append((path, rng))
        if path not in cls.files:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = cls.files[path]
        if path in cls.slow_paths:
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            step = 16 * 1024
            try:
                for i in range(0, len(data), step):
                    self.wfile.write(data[i:i + step])
                    self.wfile.flush()
                    time.sleep(cls.slow_paths[path])
            except Exception:
                pass
            return
        m = re.match(r"bytes=(\d+)-", rng or "")
        if m:
            start = int(m.group(1))
            if start >= len(data):
                self.send_response(416)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class BreezeSetupTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="wechatbot_breeze_setup_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "breeze"
        self.root.mkdir(parents=True, exist_ok=True)
        _Handler.files = {}
        _Handler.slow_paths = {}
        _Handler.log = []
        self._old_backoff = breeze_setup._RETRY_BACKOFF
        breeze_setup._RETRY_BACKOFF = 0.0
        self.addCleanup(self._restore)

    def _restore(self):
        breeze_setup._RETRY_BACKOFF = self._old_backoff

    # -- helpers -----------------------------------------------------------
    def _add_runtime_zip(self, path="/rt.zip", prefix="pkg-v0.1.7/") -> tuple[bytes, breeze_setup.DownloadSpec]:
        blob = _make_zip(
            {
                prefix + "breeze-server.exe": b"SERVER-EXE-BYTES" * 200,
                prefix + "libbreeze.dll": b"LIB-DLL-BYTES" * 200,
                prefix + "README.md": b"readme",
                prefix + "docs/server.md": b"docs",
            }
        )
        _Handler.files[path] = blob
        spec = breeze_setup.DownloadSpec(
            phase="runtime",
            title="测试运行程序",
            filename="rt.zip",
            urls=(self.base + path,),
            size=len(blob),
            sha256=hashlib.sha256(blob).hexdigest(),
        )
        return blob, spec

    def _add_model(self, path="/model.gguf", size=300_000) -> tuple[bytes, breeze_setup.DownloadSpec]:
        blob = bytes((i * 7 + 13) % 256 for i in range(size))
        _Handler.files[path] = blob
        spec = breeze_setup.DownloadSpec(
            phase="model",
            title="测试模型",
            filename="breeze-tts-2-q8_0.gguf",
            urls=(self.base + path,),
            size=len(blob),
            sha256=hashlib.sha256(blob).hexdigest(),
        )
        return blob, spec

    # -- status ------------------------------------------------------------
    def test_status_reports_missing_runtime_and_model(self):
        st = breeze_setup.breeze_install_status(self.root)
        self.assertFalse(st["installed"])
        self.assertEqual(st["missing"], ["runtime", "model"])
        self.assertFalse(st["runtime_ok"])
        self.assertFalse(st["model_ok"])
        self.assertEqual(st["missing_runtime_files"], ["breeze-server.exe", "libbreeze.dll"])
        self.assertEqual(st["dir"], str(self.root))
        self.assertGreater(st["download_bytes"], 0)
        self.assertFalse(st["has_partial"])

    def test_status_installed_when_files_exist(self):
        (self.root / "breeze-server.exe").write_bytes(b"exe")
        (self.root / "libbreeze.dll").write_bytes(b"dll")
        models = self.root / "models"
        models.mkdir()
        (models / "breeze-tts-2-q8_0.gguf").write_bytes(b"gguf")
        st = breeze_setup.breeze_install_status(self.root)
        self.assertTrue(st["installed"])
        self.assertEqual(st["missing"], [])
        self.assertTrue(st["runtime_ok"])
        self.assertTrue(st["model_ok"])
        self.assertTrue(st["model"].endswith("breeze-tts-2-q8_0.gguf"))

    def test_status_partial_download_detected(self):
        part = self.root / ".download" / (breeze_setup.RUNTIME_ZIP_NAME + ".part")
        part.parent.mkdir(parents=True)
        part.write_bytes(b"x" * 1234)
        st = breeze_setup.breeze_install_status(self.root)
        self.assertTrue(st["has_partial"])
        self.assertEqual(st["partial_bytes"], 1234)

    # -- install -----------------------------------------------------------
    def test_install_downloads_extracts_and_deploys_with_progress(self):
        rt_blob, rt_spec = self._add_runtime_zip()
        model_blob, model_spec = self._add_model()
        events: list[dict] = []
        result = breeze_setup.install_breeze_tts(
            progress=events.append, cancel=threading.Event(),
            root=self.root, runtime_spec=rt_spec, model_spec=model_spec,
        )
        self.assertTrue(result["installed"])
        self.assertFalse(result["cancelled"])
        self.assertEqual((self.root / "breeze-server.exe").read_bytes(), b"SERVER-EXE-BYTES" * 200)
        self.assertEqual((self.root / "libbreeze.dll").read_bytes(), b"LIB-DLL-BYTES" * 200)
        self.assertEqual((self.root / "models" / "breeze-tts-2-q8_0.gguf").read_bytes(), model_blob)
        self.assertTrue((self.root / "docs" / "server.md").is_file())
        # zip and .part are cleaned up
        self.assertFalse((self.root / ".download").exists())
        self.assertFalse((self.root / "models" / "breeze-tts-2-q8_0.gguf.part").exists())
        # real-time progress events
        statuses = [e.get("status") for e in events]
        self.assertIn("downloading", statuses)
        self.assertIn("verifying", statuses)
        self.assertIn("extracting", statuses)
        self.assertEqual(statuses[-1], "done")
        phases = {e.get("phase") for e in events if e.get("status") == "downloading"}
        self.assertEqual(phases, {"runtime", "model"})
        # downloading events carry bytes/speed for the live UI
        dl = [e for e in events if e.get("status") == "downloading" and e.get("phase") == "model"]
        self.assertTrue(any((e.get("done") or 0) > 0 for e in dl))
        self.assertTrue(all(e.get("total") == len(model_blob) for e in dl))
        # overall progress grows monotonically
        overall = [e.get("overall_total") for e in events if e.get("overall_total")]
        self.assertTrue(all(t == len(rt_blob) + len(model_blob) for t in overall))

    def test_install_skips_runtime_when_already_present(self):
        (self.root / "breeze-server.exe").write_bytes(b"exe")
        (self.root / "libbreeze.dll").write_bytes(b"dll")
        model_blob, model_spec = self._add_model()
        _, rt_spec = self._add_runtime_zip()
        events: list[dict] = []
        result = breeze_setup.install_breeze_tts(
            progress=events.append, cancel=threading.Event(),
            root=self.root, runtime_spec=rt_spec, model_spec=model_spec,
        )
        self.assertTrue(result["installed"])
        phases = {e.get("phase") for e in events}
        self.assertNotIn("runtime", phases)
        self.assertIn("model", phases)
        self.assertNotIn("/rt.zip", [p for p, _ in _Handler.log])

    def test_install_skips_everything_when_already_installed(self):
        (self.root / "breeze-server.exe").write_bytes(b"exe")
        (self.root / "libbreeze.dll").write_bytes(b"dll")
        (self.root / "models").mkdir()
        (self.root / "models" / "breeze-tts-2-q8_0.gguf").write_bytes(b"gguf")
        _, rt_spec = self._add_runtime_zip()
        _, model_spec = self._add_model()
        result = breeze_setup.install_breeze_tts(root=self.root, runtime_spec=rt_spec, model_spec=model_spec)
        self.assertTrue(result["installed"])
        self.assertEqual(_Handler.log, [])

    def test_resume_from_existing_part_uses_range(self):
        rt_blob, rt_spec = self._add_runtime_zip()
        model_blob, model_spec = self._add_model()
        part = self.root / ".download" / "rt.zip.part"
        part.parent.mkdir(parents=True)
        cut = len(rt_blob) // 3
        part.write_bytes(rt_blob[:cut])
        events: list[dict] = []
        result = breeze_setup.install_breeze_tts(
            progress=events.append, cancel=threading.Event(),
            root=self.root, runtime_spec=rt_spec, model_spec=model_spec,
        )
        self.assertTrue(result["installed"])
        self.assertEqual((self.root / "breeze-server.exe").read_bytes(), b"SERVER-EXE-BYTES" * 200)
        rt_req = [(p, r) for p, r in _Handler.log if p == "/rt.zip"]
        self.assertEqual(rt_req[0][1], f"bytes={cut}-")
        dl = [e for e in events if e.get("phase") == "runtime" and e.get("status") == "downloading"]
        self.assertTrue(dl)
        self.assertEqual(dl[0]["done"], cut)

    def test_fallback_to_next_source_and_bad_checksum_retry(self):
        rt_blob, rt_spec = self._add_runtime_zip()
        model_blob, model_spec = self._add_model()
        # 第一个源内容错误（同长度但 SHA-256 不匹配），第二个源正确
        _Handler.files["/bad_model.gguf"] = b"\x00" * len(model_blob)
        bad_spec = breeze_setup.DownloadSpec(
            phase="model",
            title="测试模型",
            filename=model_spec.filename,
            urls=(self.base + "/missing.gguf", self.base + "/bad_model.gguf", self.base + "/model.gguf"),
            size=len(model_blob),
            sha256=model_spec.sha256,
        )
        events: list[dict] = []
        result = breeze_setup.install_breeze_tts(
            progress=events.append, cancel=threading.Event(),
            root=self.root, runtime_spec=rt_spec, model_spec=bad_spec,
        )
        self.assertTrue(result["installed"])
        self.assertEqual((self.root / "models" / model_spec.filename).read_bytes(), model_blob)
        paths = [p for p, _ in _Handler.log]
        self.assertIn("/missing.gguf", paths)
        self.assertIn("/bad_model.gguf", paths)
        self.assertIn("/model.gguf", paths)
        self.assertTrue(any("校验失败" in str(e.get("note") or "") for e in events))

    def test_all_sources_unavailable_raises(self):
        rt_blob, _ = self._add_runtime_zip()
        model_blob, model_spec = self._add_model()
        bad_rt = breeze_setup.DownloadSpec(
            phase="runtime", title="测试运行程序", filename="rt.zip",
            urls=(self.base + "/nope1.zip", self.base + "/nope2.zip"),
            size=len(rt_blob), sha256=rt_spec_sha(rt_blob),
        )
        with self.assertRaises(breeze_setup.BreezeSetupError) as ctx:
            breeze_setup.install_breeze_tts(
                cancel=threading.Event(), root=self.root, runtime_spec=bad_rt, model_spec=model_spec,
            )
        self.assertIn("下载", str(ctx.exception))
        self.assertFalse((self.root / "breeze-server.exe").exists())

    def test_cancel_mid_download_keeps_partial_for_resume(self):
        rt_blob = _make_zip({"pkg/breeze-server.exe": os.urandom(400_000), "pkg/libbreeze.dll": os.urandom(400_000)})
        _Handler.files["/slow_rt.zip"] = rt_blob
        _Handler.slow_paths["/slow_rt.zip"] = 0.01
        slow_spec = breeze_setup.DownloadSpec(
            phase="runtime", title="测试运行程序", filename="rt.zip",
            urls=(self.base + "/slow_rt.zip",), size=len(rt_blob), sha256=hashlib.sha256(rt_blob).hexdigest(),
        )
        _, model_spec = self._add_model()
        cancel = threading.Event()
        events: list[dict] = []

        def on_progress(info: dict) -> None:
            events.append(dict(info))
            if info.get("status") == "downloading" and (info.get("done") or 0) >= 64 * 1024:
                cancel.set()

        t0 = time.time()
        result = breeze_setup.install_breeze_tts(
            progress=on_progress, cancel=cancel, root=self.root, runtime_spec=slow_spec, model_spec=model_spec,
        )
        self.assertLess(time.time() - t0, 20.0)
        self.assertTrue(result["cancelled"])
        self.assertFalse(result["installed"])
        part = self.root / ".download" / "rt.zip.part"
        self.assertTrue(part.is_file())
        self.assertGreater(part.stat().st_size, 0)
        self.assertLess(part.stat().st_size, len(rt_blob))
        self.assertFalse((self.root / "breeze-server.exe").exists())
        self.assertTrue(any(e.get("status") == "cancelled" for e in events))

    def test_cancel_event_already_set_returns_cancelled(self):
        _, rt_spec = self._add_runtime_zip()
        _, model_spec = self._add_model()
        cancel = threading.Event()
        cancel.set()
        result = breeze_setup.install_breeze_tts(cancel=cancel, root=self.root, runtime_spec=rt_spec, model_spec=model_spec)
        self.assertTrue(result["cancelled"])
        self.assertEqual(_Handler.log, [])

    def test_insufficient_disk_space_raises_before_download(self):
        _, rt_spec = self._add_runtime_zip()
        _, model_spec = self._add_model()
        old = breeze_setup._free_bytes
        breeze_setup._free_bytes = lambda _p: 1000  # type: ignore[assignment]
        try:
            with self.assertRaises(breeze_setup.BreezeSetupError) as ctx:
                breeze_setup.install_breeze_tts(root=self.root, runtime_spec=rt_spec, model_spec=model_spec)
        finally:
            breeze_setup._free_bytes = old  # type: ignore[assignment]
        self.assertIn("磁盘剩余空间不足", str(ctx.exception))
        self.assertEqual(_Handler.log, [])

    def test_extract_skips_path_traversal_entries(self):
        blob = _make_zip(
            {
                "pkg/breeze-server.exe": b"exe",
                "pkg/../../evil.txt": b"evil",
                "pkg/libbreeze.dll": b"dll",
                "other/ignored.txt": b"ignored",
            }
        )
        zpath = Path(self._tmp.name) / "evil.zip"
        zpath.write_bytes(blob)
        written = breeze_setup._extract_runtime(zpath, self.root)
        self.assertTrue((self.root / "breeze-server.exe").is_file())
        self.assertTrue((self.root / "libbreeze.dll").is_file())
        self.assertFalse((Path(self._tmp.name) / "evil.txt").exists())
        self.assertFalse((self.root / "ignored.txt").exists())
        self.assertTrue(all(str(self.root) in w for w in written))

    def test_format_helpers(self):
        self.assertEqual(breeze_setup.format_size(512), "512 B")
        self.assertEqual(breeze_setup.format_size(1024 * 1024 * 2.5), "2.5 MB")
        self.assertEqual(breeze_setup.format_size(1024 ** 3 * 3.5), "3.50 GB")
        self.assertEqual(breeze_setup.format_duration(45), "45 秒")
        self.assertEqual(breeze_setup.format_duration(125), "2 分 05 秒")
        self.assertEqual(breeze_setup.format_duration(3725), "1 小时 02 分")
        self.assertEqual(breeze_setup.format_duration("bad"), "未知")
        self.assertEqual(breeze_setup.format_duration(-3), "未知")


def rt_spec_sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


if __name__ == "__main__":
    unittest.main()