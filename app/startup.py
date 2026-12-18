# -*- coding: utf-8 -*-
"""Windows 开机自动启动（HKCU Run 注册表项）辅助模块。

只在当前用户的注册表配置单元下写入::

    HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
        WeChatBot = "<启动命令>"

* 打包版（``sys.frozen``）的命令指向 ``WeChatBot.exe``；
* 源码运行时的命令指向 ``pythonw.exe`` + ``desktop_entry.py``，方便开发调试。

对外接口：

``get_auto_launch()``          读取注册表，返回是否已开启开机自启（bool）。
``set_auto_launch(enabled)``   开启/关闭开机自启，返回 ``(ok, message)``，不会抛异常。
``launch_command()``           当前运行方式对应的开机启动命令。
``get_auto_launch_command()``  读取当前已注册的命令（未设置时返回 ""）。
``auto_launch_hint()``         给设置页展示的说明文字（区分源码/打包模式）。
``is_auto_launch_supported()`` 当前系统是否支持（仅 Windows 且能访问 winreg）。

手动验证::

    python -m app.startup status
    python -m app.startup enable
    python -m app.startup disable
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from app import paths

try:  # pragma: no cover - 非 Windows 环境没有 winreg
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore[assignment]

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "WeChatBot"
RUN_KEY_DISPLAY = rf"HKEY_CURRENT_USER\{RUN_KEY_PATH}"

__all__ = [
    "RUN_KEY_PATH",
    "RUN_KEY_DISPLAY",
    "VALUE_NAME",
    "get_auto_launch",
    "get_auto_launch_command",
    "set_auto_launch",
    "launch_command",
    "auto_launch_hint",
    "is_auto_launch_supported",
    "main",
]


# --------------------------------------------------------------------------- helpers
def _winreg_available() -> bool:
    return os.name == "nt" and winreg is not None


def _registry_target(root: Any = None, path: str | None = None) -> tuple[Any, str]:
    return (
        winreg.HKEY_CURRENT_USER if root is None else root,  # type: ignore[union-attr]
        RUN_KEY_PATH if path is None else path,
    )


def _dev_entry() -> Path:
    """开发模式下的桌面入口脚本。"""
    return paths.resource_dir() / "desktop_entry.py"


def _python_executable() -> str:
    """开发模式下优先使用 pythonw.exe，避免开机登录时弹出黑色控制台窗口。"""
    exe = Path(sys.executable)
    if not paths.is_frozen():
        candidate = exe.with_name("pythonw.exe")
        if candidate.exists():
            return str(candidate)
    return str(exe)


def _normalize_command(command: str) -> str:
    return " ".join(str(command or "").split()).strip().lower()


def is_auto_launch_supported() -> bool:
    """当前环境是否支持开机自动启动。"""
    return _winreg_available()


def launch_command() -> str:
    """返回当前运行方式应写入 Run 键的启动命令（含引号）。"""
    if paths.is_frozen():
        # 打包版：WeChatBot.exe 直接启动桌面端（不走 --bot）。
        return f'"{sys.executable}"'
    entry = _dev_entry()
    return f'"{_python_executable()}" "{entry}"'


def auto_launch_hint() -> str:
    """设置页展示的说明（开发模式会明确提示指向源码入口）。"""
    if not is_auto_launch_supported():
        return "开机自动启动仅支持 Windows 系统。"
    if paths.is_frozen():
        return "登录 Windows 后会自动启动 WeChatBot。"
    return (
        "当前为源码运行模式：开机自启会通过 pythonw 启动源码目录中的 desktop_entry.py，"
        "请勿移动或删除该目录；打包版会指向 WeChatBot.exe。"
    )


# --------------------------------------------------------------------------- registry read
def get_auto_launch_command(*, root: Any = None, path: str | None = None) -> str:
    """读取当前注册的启动命令；未设置或读取失败时返回空字符串。"""
    if not _winreg_available():
        return ""
    key_root, key_path = _registry_target(root, path)
    try:
        with winreg.OpenKey(key_root, key_path, 0, winreg.KEY_READ) as key:  # type: ignore[union-attr]
            value, _value_type = winreg.QueryValueEx(key, VALUE_NAME)  # type: ignore[union-attr]
            return str(value or "").strip()
    except (FileNotFoundError, OSError):
        return ""
    except Exception:
        return ""


def get_auto_launch(*, root: Any = None, path: str | None = None) -> bool:
    """是否已开启开机自动启动。任何异常都按“未开启”处理，避免启动崩溃。"""
    return bool(get_auto_launch_command(root=root, path=path))


# --------------------------------------------------------------------------- registry write
def set_auto_launch(enabled: bool, *, root: Any = None, path: str | None = None) -> tuple[bool, str]:
    """开启/关闭开机自动启动。

    Returns:
        ``(ok, message)``：``message`` 为可直接展示给用户的中文提示。
        本函数不会抛出异常；注册表不可用或没有权限时返回 ``(False, 原因)``。
    """
    try:
        enabled = bool(enabled)
        if os.name != "nt":
            return False, "开机自动启动仅支持 Windows 系统。"
        if winreg is None:
            return False, "当前环境无法访问 Windows 注册表，开机自动启动不可用。"
        key_root, key_path = _registry_target(root, path)

        if enabled:
            if not paths.is_frozen():
                entry = _dev_entry()
                if not entry.exists():
                    return False, f"找不到桌面入口文件：{entry}，暂时无法设置开机自启。"
            command = launch_command()
            if not command:
                return False, "无法确定开机启动命令。"
            try:
                with winreg.CreateKeyEx(
                    key_root,
                    key_path,
                    0,
                    winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE,
                ) as key:
                    winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command)
                    stored, _value_type = winreg.QueryValueEx(key, VALUE_NAME)
            except PermissionError:
                return False, "开启开机自动启动失败：没有权限写入注册表。"
            except OSError as exc:
                return False, f"开启开机自动启动失败：{exc}"
            if str(stored or "").strip() != command:
                return False, "开启开机自动启动失败：写入注册表后校验结果不一致。"
            return True, "已开启开机自动启动。"

        # 关闭：删除 Run 键下的 WeChatBot 值；本来就不存在也算成功。
        try:
            with winreg.OpenKey(key_root, key_path, 0, winreg.KEY_SET_VALUE) as key:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    return True, "开机自动启动已经是关闭状态。"
        except FileNotFoundError:
            return True, "开机自动启动已经是关闭状态。"
        except PermissionError:
            return False, "关闭开机自动启动失败：没有权限修改注册表。"
        except OSError as exc:
            return False, f"关闭开机自动启动失败：{exc}"
        if get_auto_launch(root=key_root, path=key_path):
            return False, "关闭开机自动启动失败：注册表项仍然存在。"
        return True, "已关闭开机自动启动。"
    except Exception as exc:  # 任何意外都不应让设置页或程序启动崩溃
        return False, f"设置开机自动启动时出错：{exc}"


# --------------------------------------------------------------------------- manual CLI
def main(argv: list[str] | None = None) -> int:
    """命令行手动验证：status / enable / disable。"""
    args = list(sys.argv[1:] if argv is None else argv)
    action = (args[0] if args else "status").strip().lower()
    if action in ("status", "state", "get"):
        supported = is_auto_launch_supported()
        enabled = get_auto_launch()
        command = get_auto_launch_command()
        print(f"注册表位置: {RUN_KEY_DISPLAY}\\{VALUE_NAME}")
        print(f"系统支持: {'是' if supported else '否'}")
        print(f"当前状态: {'已开启' if enabled else '未开启'}")
        print(f"已注册命令: {command or '（无）'}")
        print(f"当前程序命令: {launch_command()}")
        print(f"说明: {auto_launch_hint()}")
        return 0
    if action in ("enable", "on", "true", "1"):
        ok, message = set_auto_launch(True)
    elif action in ("disable", "off", "false", "0"):
        ok, message = set_auto_launch(False)
    else:
        print(f"未知参数：{action}（可用：status / enable / disable）")
        return 2
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
