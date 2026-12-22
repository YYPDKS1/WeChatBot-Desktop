# -*- coding: utf-8 -*-
"""Application paths and one-time data seeding.

Development mode keeps the traditional project layout (config.py, prompts/, ... in
the repository root).  The packaged desktop build stores user data in
``%LOCALAPPDATA%\\WeChatBot`` so that app updates never overwrite prompts,
memories, chat histories or API settings.  A portable build can opt in by
placing a ``portable.flag`` file next to the executable or setting
``WECHATBOT_DATA_DIR``.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_NAME = "WeChatBot"
APP_DISPLAY_NAME = "WeChatBot"
APP_VERSION = "4.10.1"
APP_ID = "WeChatBot.Desktop"

_THIS_FILE = Path(__file__).resolve()
_PROJECT_ROOT = _THIS_FILE.parent.parent


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def executable_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return _PROJECT_ROOT


def resource_dir() -> Path:
    """Directory containing bundled read-only resources (icons, defaults)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)).resolve()
    return _PROJECT_ROOT


def _default_frozen_data_dir() -> Path:
    if os.environ.get("WECHATBOT_PORTABLE") == "1" or (executable_dir() / "portable.flag").exists():
        return executable_dir() / "data"
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / APP_NAME
    return Path.home() / f".{APP_NAME.lower()}"


def data_dir() -> Path:
    override = os.environ.get("WECHATBOT_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if is_frozen():
        return _default_frozen_data_dir()
    return _PROJECT_ROOT


def config_path() -> Path:
    return data_dir() / "config.py"


def prompts_dir() -> Path:
    return data_dir() / "prompts"


def emojis_dir() -> Path:
    return data_dir() / "emojis"


def memory_temp_dir() -> Path:
    # Keep in sync with the values stored in config.py.
    return data_dir() / "Memory_Temp"


def core_memory_dir() -> Path:
    return data_dir() / "CoreMemory"


def forum_data_dir() -> Path:
    return data_dir() / "forum_data"


def forum_avatar_dir() -> Path:
    return forum_data_dir() / "avatar"


def logs_dir() -> Path:
    return data_dir() / "logs"


def backups_dir() -> Path:
    return data_dir() / "backups"


def sessions_file() -> Path:
    return data_dir() / "desktop_sessions.json"


def app_settings_file() -> Path:
    return data_dir() / "desktop_settings.json"


def chat_contexts_file() -> Path:
    return data_dir() / "chat_contexts.json"


def reminders_file() -> Path:
    return data_dir() / "recurring_reminders.json"


def user_timers_file() -> Path:
    return data_dir() / "user_timers.json"


def _seed_defaults_if_needed() -> None:
    """Copy bundled default data into the data directory on first run.

    In development the project root already holds the live data.  In a packaged
    build the installer ships a snapshot of the user's data under ``defaults``;
    this function copies it once, never overwriting existing files.
    """
    if not is_frozen():
        return
    target = data_dir()
    seed = resource_dir() / "defaults"
    target.mkdir(parents=True, exist_ok=True)
    if not seed.is_dir():
        return
    for item in seed.iterdir():
        dest = target / item.name
        try:
            if item.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                for sub in item.rglob("*"):
                    if sub.is_dir():
                        continue
                    rel = sub.relative_to(item)
                    out = dest / rel
                    if out.exists():
                        continue
                    out.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(sub, out)
            else:
                if not dest.exists():
                    shutil.copy2(item, dest)
        except OSError:
            # A read-only or partially populated data dir should not prevent
            # the app from starting; required directories are created below.
            pass


def ensure_data_layout() -> None:
    """Create the writable layout and seed defaults when necessary."""
    _seed_defaults_if_needed()
    target = data_dir()
    target.mkdir(parents=True, exist_ok=True)
    for folder in (
        prompts_dir(),
        emojis_dir(),
        memory_temp_dir(),
        core_memory_dir(),
        forum_data_dir(),
        forum_avatar_dir(),
        logs_dir(),
        backups_dir(),
    ):
        folder.mkdir(parents=True, exist_ok=True)
    # config.py is mandatory.  If it is missing (for example the user deleted
    # it) fall back to the schema defaults instead of crashing.
    if not config_path().exists():
        try:
            from app.config_store import write_default_config

            write_default_config()
        except Exception:
            pass
    for name in ("chat_contexts.json", "recurring_reminders.json"):
        p = target / name
        if not p.exists():
            p.write_text("{}" if name == "chat_contexts.json" else "[]", encoding="utf-8")
    ui_state = target / "ui_state.json"
    if not ui_state.exists():
        ui_state.write_text("{}", encoding="utf-8")


def display_path(path: Path | str) -> str:
    """User-facing path relative to the data directory when possible."""
    p = Path(path)
    try:
        return str(p.resolve().relative_to(data_dir()))
    except Exception:
        return str(p)
