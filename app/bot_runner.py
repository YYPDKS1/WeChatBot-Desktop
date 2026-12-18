# -*- coding: utf-8 -*-
"""Start, monitor and stop the WeChat bot subprocess without any browser UI."""
from __future__ import annotations

import importlib.util
import os
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from app import paths
from app.config_store import load_config
from app.control_server import ControlServer, strip_ansi
from app.wechat_env import available_backends, detect_wechat

_BOT_LOG_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:,\d+)?\s+-\s+(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+-\s+(.*)$"
)
_LEVEL_HINT_RE = re.compile(r"\b(ERROR|CRITICAL|WARNING|WARN|INFO|DEBUG)\b", re.I)
_HEARTBEAT_TIMEOUT = 20.0
# 最新微信后端（wechatauto）首次初始化需读取数据库密钥并校准界面，约 10-20 秒；
# 若先探测旧版 wxautox4 失败再切换后端，启动总耗时会更长，因此留足余量。
_START_TIMEOUT = 75.0


class BotPreflightError(Exception):
    def __init__(self, issues: list[dict[str, str]]):
        super().__init__("; ".join(i["message"] for i in issues))
        self.issues = issues


class BotRunner:
    def __init__(self, data_dir: Path | str | None = None, entry_path: Path | str | None = None) -> None:
        self.data_dir = Path(data_dir).resolve() if data_dir else paths.data_dir()
        self.entry_path = Path(entry_path).resolve() if entry_path else None
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._state = "stopped"
        self._detail = ""
        self._started_at: float | None = None
        self._last_heartbeat: float | None = None
        self._heartbeat_seen = False
        self._heartbeat_stale_logged = False
        self._start_warned = False
        self._nickname = ""
        self._online: bool | None = None
        self._exit_code: int | None = None
        self._restart_times: list[float] = []
        self._logs: deque[dict[str, Any]] = deque(maxlen=4000)
        self._seq = 0
        self._token = secrets.token_hex(16)
        self._control = ControlServer(
            token=self._token,
            on_log=lambda text: self._add_log(text, source="bot"),
            on_heartbeat=self._on_heartbeat,
        )
        self._log_file = paths.logs_dir() / "desktop.log"
        self._last_cleanup: float = 0.0

    # ------------------------------------------------------------------ logs
    def _append_disk_log(self, entry: dict[str, Any]) -> None:
        try:
            self._log_file.parent.mkdir(parents=True, exist_ok=True)
            if self._log_file.exists() and self._log_file.stat().st_size > 4 * 1024 * 1024:
                backup = self._log_file.with_suffix(".log.1")
                try:
                    if backup.exists():
                        backup.unlink()
                    self._log_file.rename(backup)
                except OSError:
                    pass
            with self._log_file.open("a", encoding="utf-8") as fh:
                fh.write(f"{entry['time']} [{entry['level']}] [{entry['source']}] {entry['message']}\n")
        except Exception:
            pass

    def _add_log(
        self,
        text: str,
        *,
        source: str = "system",
        level: str | None = None,
        when: str | None = None,
    ) -> None:
        clean = strip_ansi(str(text or "")).rstrip("\r\n")
        if not clean.strip():
            return
        lines = clean.splitlines() or [clean]
        for line in lines:
            parsed_level = level
            parsed_time = when
            message = line
            match = _BOT_LOG_RE.match(line)
            if match:
                parsed_time = match.group(1)
                parsed_level = parsed_level or match.group(2).upper()
                message = match.group(3)
            elif parsed_level is None:
                hint = _LEVEL_HINT_RE.search(line)
                parsed_level = hint.group(1).upper() if hint else ("ERROR" if "Traceback" in line else "INFO")
                if parsed_level == "WARN":
                    parsed_level = "WARNING"
            entry = {
                "time": parsed_time or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "level": (parsed_level or "INFO").upper(),
                "source": source,
                "message": message.strip(),
            }
            with self._lock:
                self._seq += 1
                entry["seq"] = self._seq
                self._logs.append(entry)
            self._append_disk_log(entry)

    def _add_batch(self, lines: Iterable[str], *, source: str = "bot") -> None:
        for line in lines:
            self._add_log(line, source=source)

    def get_logs(self, since_seq: int = 0, limit: int = 800) -> list[dict[str, Any]]:
        with self._lock:
            rows = [dict(item) for item in self._logs if int(item.get("seq", 0)) > since_seq]
        if limit and len(rows) > limit:
            rows = rows[-limit:]
        return rows

    def recent_logs(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = [dict(item) for item in list(self._logs)[-limit:]]
        return rows

    def latest_log_seq(self) -> int:
        with self._lock:
            return self._seq

    # -------------------------------------------------------------- lifecycle
    def _entry_command(self) -> list[str]:
        if getattr(sys, "frozen", False):
            return [sys.executable, "--bot"]
        entry = self.entry_path
        if entry is None:
            entry = paths.resource_dir() / "desktop_entry.py"
        if not entry.exists():
            raise FileNotFoundError(f"找不到桌面入口文件：{entry}")
        return [sys.executable, str(entry), "--bot"]

    def preflight(self) -> list[dict[str, str]]:
        """Return issues: level error blocks start, warning is informational."""
        issues: list[dict[str, str]] = []
        cfg = load_config()
        if not str(cfg.get("DEEPSEEK_API_KEY", "")).strip():
            issues.append({"level": "error", "code": "api_key", "message": "还没有填写 DeepSeek API Key，请先到「设置 → 模型」填写 DeepSeek 官方 API Key。"})
        listen = cfg.get("LISTEN_LIST", [])
        if not listen:
            issues.append({"level": "error", "code": "listen_list", "message": "监听列表是空的，请先到「监听与用户」添加要回复的微信好友或群聊。"})
        missing = []
        for item in listen:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                p = paths.prompts_dir() / f"{item[1]}.md"
                if not p.exists():
                    missing.append(f"{item[0]} → {item[1]}")
        if missing:
            issues.append({"level": "error", "code": "prompt_missing", "message": "这些用户对应的提示词文件不存在：" + "；".join(missing[:4])})
        backends = available_backends()
        if not any(backends.values()):
            issues.append(
                {
                    "level": "error",
                    "code": "wx_library",
                    "message": "未找到微信控制组件（wechatauto / wxautox4_wechatbot / wxauto4），请重新安装应用。",
                }
            )
        wechat = detect_wechat()
        if wechat.get("level") in ("warning", "error"):
            issues.append(
                {
                    "level": "error" if wechat.get("level") == "error" else "warning",
                    "code": "wechat",
                    "message": wechat.get("message", ""),
                }
            )
        return issues

    def start(self, *, automatic: bool = False) -> tuple[bool, str]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True, "Bot 已经在运行"
            if self._state in ("starting", "stopping"):
                return False, f"Bot 正在{('启动' if self._state == 'starting' else '停止')}，请稍候"
            if not automatic:
                self._restart_times = []
        issues = [i for i in self.preflight() if i.get("level") == "error"]
        if issues:
            raise BotPreflightError(issues)
        try:
            self._control.start()
        except Exception as exc:
            self._add_log(f"启动本地通信端口失败：{exc}", source="system", level="ERROR")
            return False, f"启动本地通信端口失败：{exc}"
        env = os.environ.copy()
        env.update(
            {
                "WECHATBOT_DATA_DIR": str(self.data_dir),
                "WECHATBOT_CONTROL_PORT": str(self._control.port),
                "WECHATBOT_CONTROL_TOKEN": self._token,
                "WECHATBOT_DESKTOP": "1",
                "PROJECT_NAME": "iwyxdxl/WeChatBot_WXAUTO_SE",
                "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8",
                "PYTHONUNBUFFERED": "1",
            }
        )
        try:
            cmd = self._entry_command()
            creationflags = 0
            if os.name == "nt":
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                cmd,
                # wxautox4_wechatbot validates its project licence against
                # marker files in the working directory (LICENSE,
                # config_editor.py, diagnostic_standalone/diagnostic_tool.py).
                # The packaged build bundles those next to the app resources;
                # all mutable paths use WECHATBOT_DATA_DIR instead.
                cwd=str(paths.resource_dir()),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
        except Exception as exc:
            self._add_log(f"启动 Bot 进程失败：{exc}", source="system", level="ERROR")
            return False, f"启动 Bot 进程失败：{exc}"
        with self._lock:
            self._proc = proc
            self._state = "starting"
            self._detail = "正在初始化微信接口…"
            self._started_at = time.time()
            self._last_heartbeat = None
            self._heartbeat_seen = False
            self._heartbeat_stale_logged = False
            self._start_warned = False
            self._exit_code = None
            self._nickname = ""
            self._online = None
        self._add_log("正在启动 Bot 进程…", source="system")
        reader = threading.Thread(target=self._read_stdout, args=(proc,), name="BotStdoutReader", daemon=True)
        reader.start()
        with self._lock:
            self._reader = reader
        return True, "Bot 启动中"

    def _read_stdout(self, proc: subprocess.Popen[str]) -> None:
        try:
            stream = proc.stdout
            if stream is None:
                return
            for line in stream:
                if line:
                    self._add_log(line, source="bot")
        except Exception:
            pass

    def _on_heartbeat(self, data: dict[str, Any]) -> None:
        now = time.time()
        first = False
        with self._lock:
            self._last_heartbeat = now
            self._heartbeat_stale_logged = False
            if not self._heartbeat_seen:
                self._heartbeat_seen = True
                first = True
            if isinstance(data.get("nickname"), str) and data.get("nickname"):
                self._nickname = data["nickname"]
            if "online" in data:
                self._online = bool(data.get("online"))
            if self._state == "starting":
                self._state = "running"
                self._detail = "运行中"
        if first:
            who = self._nickname or "已登录微信"
            self._add_log(f"Bot 心跳已连通 · {who}", source="system")

    def stop(self, timeout: float = 7.0) -> tuple[bool, str]:
        with self._lock:
            proc = self._proc
            if proc is None:
                self._state = "stopped"
                self._detail = ""
                return True, "Bot 未在运行"
            if proc.poll() is not None:
                self._proc = None
                self._state = "stopped"
                self._detail = ""
                return True, "Bot 未在运行"
            self._state = "stopping"
            self._detail = "正在停止 Bot…"
        self._add_log("正在停止 Bot…", source="system")
        try:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._add_log("Bot 未响应停止信号，正在强制结束…", source="system", level="WARNING")
                proc.kill()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
        except Exception as exc:
            self._add_log(f"停止 Bot 时出错：{exc}", source="system", level="ERROR")
        with self._lock:
            self._proc = None
            self._state = "stopped"
            self._detail = ""
            self._started_at = None
            self._last_heartbeat = None
            self._heartbeat_seen = False
        self._add_log("Bot 已停止", source="system")
        return True, "已停止"

    def restart(self) -> tuple[bool, str]:
        self.stop()
        time.sleep(0.4)
        return self.start()

    def poll(self) -> dict[str, Any]:
        now = time.time()
        exit_detail = None
        restart_requested = False
        with self._lock:
            proc = self._proc
            state = self._state
            if proc is not None:
                code = proc.poll()
                if code is not None:
                    self._exit_code = code
                    self._proc = None
                    if state == "stopping":
                        self._state = "stopped"
                        self._detail = ""
                        exit_detail = ("stopped", code)
                    elif code == 75:
                        # The bot asks for an in-app restart (scheduled restart or
                        # the /重启 chat command).  Re-spawn it, with a loop guard.
                        self._restart_times = [t for t in self._restart_times if now - t < 180]
                        if len(self._restart_times) >= 3:
                            self._state = "error"
                            self._detail = "Bot 连续重启，已停止自动重启"
                            exit_detail = ("restart_limit", code)
                        else:
                            self._restart_times.append(now)
                            self._state = "stopped"
                            self._detail = ""
                            self._started_at = None
                            restart_requested = True
                    else:
                        self._state = "error"
                        self._detail = f"Bot 进程已退出（退出码 {code}）"
                        exit_detail = ("exit", code)
                    if code != 75:
                        self._started_at = None
            if self._state == "starting" and self._started_at:
                elapsed = now - self._started_at
                if elapsed > _START_TIMEOUT and not self._heartbeat_seen and not self._start_warned:
                    self._start_warned = True
                    self._detail = "等待微信响应超时，请在日志中查看原因"
                    self._add_log("Bot 启动超过 40 秒仍未收到心跳，可能微信未登录或界面被占用。", source="system", level="WARNING")
            if self._state == "running" and self._last_heartbeat:
                if now - self._last_heartbeat > _HEARTBEAT_TIMEOUT and not self._heartbeat_stale_logged:
                    self._heartbeat_stale_logged = True
                    self._add_log("超过 20 秒没有收到 Bot 心跳，请检查微信窗口和日志。", source="system", level="WARNING")
        if restart_requested:
            self._add_log("Bot 请求重启，正在重新启动…", source="system")
            time.sleep(0.4)
            try:
                ok, message = self.start(automatic=True)
                if not ok:
                    with self._lock:
                        self._state = "error"
                        self._detail = message
                    self._add_log(f"自动重启失败：{message}", source="system", level="ERROR")
            except Exception as exc:
                with self._lock:
                    self._state = "error"
                    self._detail = f"自动重启失败：{exc}"
                self._add_log(f"自动重启失败：{exc}", source="system", level="ERROR")
            return self.status()
        if exit_detail:
            kind, code = exit_detail
            if kind == "exit":
                self._add_log(f"Bot 进程已退出（退出码 {code}）。如非手动停止，请查看上方日志。", source="system", level="ERROR" if code else "WARNING")
            elif kind == "restart_limit":
                self._add_log("Bot 在 3 分钟内连续请求重启超过 3 次，已停止自动重启。请检查日志。", source="system", level="ERROR")
            else:
                self._add_log("Bot 进程已退出。", source="system")
        return self.status()

    def status(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            alive = self._proc is not None and self._proc.poll() is None
            started_at = self._started_at
            heartbeat_age = (now - self._last_heartbeat) if self._last_heartbeat else None
            return {
                "state": self._state,
                "running": alive and self._state in ("starting", "running"),
                "starting": self._state == "starting",
                "process_alive": alive,
                "pid": self._proc.pid if self._proc is not None else None,
                "started_at": datetime.fromtimestamp(started_at).strftime("%Y-%m-%d %H:%M:%S") if started_at else "",
                "uptime_seconds": int(now - started_at) if started_at else 0,
                "last_heartbeat_age": round(heartbeat_age, 1) if heartbeat_age is not None else None,
                "heartbeat_ok": bool(heartbeat_age is not None and heartbeat_age < _HEARTBEAT_TIMEOUT),
                "nickname": self._nickname,
                "online": self._online,
                "detail": self._detail,
                "exit_code": self._exit_code,
                "log_seq": self._seq,
            }

    def shutdown(self) -> None:
        try:
            self.stop(timeout=4.0)
        finally:
            self._control.stop()


def bot_runner_for_tests(data_dir: str, entry_path: str) -> BotRunner:
    runner = BotRunner(data_dir=data_dir, entry_path=entry_path)
    return runner
