# -*- coding: utf-8 -*-
"""Entry for the bot worker process (`WeChatBot.exe --bot`)."""
from __future__ import annotations

import importlib.util
import os
import sys
import traceback
from pathlib import Path

from app import paths


def _load_config_module() -> None:
    cfg_path = paths.config_path()
    if not cfg_path.exists():
        paths.ensure_data_layout()
    spec = importlib.util.spec_from_file_location("config", str(cfg_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载配置文件：{cfg_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["config"] = module
    spec.loader.exec_module(module)


def run_bot() -> int:
    # Paths and environment must be ready before bot.py imports config and wx.
    paths.ensure_data_layout()
    os.environ["WECHATBOT_DATA_DIR"] = str(paths.data_dir())
    os.environ.setdefault("PROJECT_NAME", "iwyxdxl/WeChatBot_WXAUTO_SE")
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    # Ensure local modules resolve in development and in the frozen bundle.
    root = str(paths.resource_dir())
    data = str(paths.data_dir())
    for entry in (data, root):
        if entry and entry not in sys.path:
            sys.path.insert(0, entry)
    # The proprietary wx library checks its licence against marker files in the
    # current working directory.  Run from the resource dir (which bundles
    # LICENSE / config_editor.py / diagnostic_standalone) while every mutable
    # data path remains rooted at WECHATBOT_DATA_DIR.
    try:
        if os.path.isdir(root):
            os.chdir(root)
    except Exception:
        pass

    # A windowed PyInstaller build may not have stdio handles when launched
    # directly; redirect to a file so print()/logging never crash.
    if sys.stdout is None or sys.stderr is None:
        log_dir = paths.logs_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        stream = open(log_dir / "bot_stdio.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream

    try:
        _load_config_module()
    except Exception:
        traceback.print_exc()
        return 2

    try:
        import bot  # type: ignore

        bot.main()
        return 0
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(str(code))
        return 1
    except KeyboardInterrupt:
        return 0
    except Exception:
        traceback.print_exc()
        return 1
