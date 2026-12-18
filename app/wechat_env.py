# -*- coding: utf-8 -*-
"""Read-only WeChat desktop environment detection (registry + process list)."""
from __future__ import annotations

import importlib.util
import os
import platform
from pathlib import Path
from typing import Any

import psutil

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows
    winreg = None  # type: ignore[assignment]


def _registry_version() -> str:
    if winreg is None:
        return ""
    candidates = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Weixin"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\WeChat"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Weixin"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Weixin"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\WeChat"),
    ]
    for root, subkey in candidates:
        try:
            with winreg.OpenKey(root, subkey) as key:
                value, _ = winreg.QueryValueEx(key, "DisplayVersion")
                if value:
                    return str(value)
        except OSError:
            continue
    return ""


def _wechat_processes() -> list[dict[str, Any]]:
    processes: list[dict[str, Any]] = []
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            name = (proc.info.get("name") or "").strip()
            if name.lower() in ("weixin.exe", "wechat.exe", "weixin", "wechat"):
                processes.append({"pid": proc.info.get("pid"), "name": name, "exe": proc.info.get("exe") or ""})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return processes


def _version_tuple(version: str) -> tuple[int, int, int]:
    try:
        parts = [int(x) for x in str(version or "").split(".")[:3]]
        while len(parts) < 3:
            parts.append(0)
        return tuple(parts[:3])  # type: ignore[return-value]
    except Exception:
        return (0, 0, 0)


def available_backends() -> dict[str, bool]:
    """Which WeChat control backends are importable in this install."""
    wxbot_file = Path(__file__).resolve().parent.parent / "wxbot.py"

    def _spec(name: str) -> bool:
        try:
            return importlib.util.find_spec(name) is not None
        except Exception:
            return False

    return {
        # Legacy 4.1.2 / 4.1.x UIA backend (authorised WeChatBot wheel).
        "wxautox4_wechatbot": _spec("wxautox4_wechatbot"),
        # Latest WeChat (4.1.12+ / 4.2.x): database listener + UIA/OCR sender.
        "wxbot": _spec("wechatauto") and (_spec("wxbot") or wxbot_file.exists()),
        "wxauto4": _spec("wxauto4"),
    }


def detect_wechat() -> dict[str, Any]:
    version = ""
    try:
        version = _registry_version()
    except Exception:
        version = ""
    processes = _wechat_processes()
    running = bool(processes)
    installed = bool(version or running)
    vt = _version_tuple(version)
    backends = available_backends()
    has_latest = bool(backends.get("wxbot"))
    has_legacy = bool(backends.get("wxautox4_wechatbot"))

    component = ""
    if vt >= (4, 2, 0):
        component = "wechatauto（最新版）"
    elif vt >= (4, 1, 12):
        component = "wechatauto / wxautox4（自动）"
    elif str(version).startswith("4.1.2"):
        component = "wxautox4 WeChatBot 版"
    elif installed:
        component = "wechatauto（需升级微信）"
    else:
        component = "等待环境"

    if not installed:
        level = "error"
        message = "未检测到微信客户端，请先安装并登录微信 4.2.x（最新版）或 4.1.12+。"
    elif not running:
        level = "warning"
        message = f"检测到微信 {version or '（版本未知）'}，但当前没有运行；请先登录电脑微信。"
    elif vt >= (4, 1, 12):
        # 4.1.12+ and 4.2.x use the DB-polling listener + UIA/OCR sender backend.
        if not has_latest:
            level = "error"
            message = (
                f"微信 {version} 需要 wechatauto 最新版后端，但当前安装缺少该组件；"
                "请重新安装本应用（或运行修复安装）。"
            )
        else:
            level = "ok"
            if vt >= (4, 2, 0):
                message = (
                    f"微信 {version} 已就绪，使用 wechatauto 数据库监听 + UIA/OCR 发送；"
                    "已适配最新版微信（不会自动降级微信版本）。"
                )
            else:
                message = (
                    f"微信 {version} 已就绪，将自动选择 wechatauto 或 wxautox4 后端；"
                    "如升级到 4.2.x 会自动使用 wechatauto 最新版后端。"
                )
    elif str(version).startswith("4.1.2"):
        if not (has_legacy or backends.get("wxauto4")):
            level = "error"
            message = f"微信 {version} 需要旧版 wxautox4 组件，但当前安装缺少该组件；请重新安装本应用。"
        else:
            level = "ok"
            message = (
                f"微信 {version} 已就绪，使用 wxautox4 WeChatBot 版（旧版微信兼容路径）。"
                "建议升级微信到 4.2.x 以使用 wechatauto 后端。"
            )
    elif vt >= (4, 0, 0):
        level = "warning"
        message = (
            f"微信 {version} 未在支持范围内：4.1.12+ / 4.2.x 使用 wechatauto，4.1.2.x 使用 wxautox4。"
            "建议升级微信到最新 4.2.x。"
        )
    else:
        level = "warning"
        message = f"微信 {version or '（版本未知）'} 版本过旧；请升级到微信 4.2.x（最新版）或 4.1.12+。"

    return {
        "installed": installed,
        "running": running,
        "version": version,
        "level": level,
        "message": message,
        "component": component,
        "backends": backends,
        "processes": processes,
        "platform": platform.platform(),
    }

def find_weixin_exe() -> str:
    candidates = [
        r"C:\Program Files\Tencent\Weixin\Weixin.exe",
        r"C:\Program Files (x86)\Tencent\Weixin\Weixin.exe",
        r"C:\Program Files\Tencent\WeChat\WeChat.exe",
        r"C:\Program Files (x86)\Tencent\WeChat\WeChat.exe",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    for proc in _wechat_processes():
        if proc.get("exe"):
            return str(proc["exe"])
    return ""
