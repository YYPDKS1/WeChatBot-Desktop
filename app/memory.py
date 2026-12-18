# -*- coding: utf-8 -*-
"""Core memories and temporary memory logs."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from filelock import FileLock

from app import paths
from app.config_store import load_config

_RESERVED = {
    "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5",
    "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4",
    "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


class MemoryError_(ValueError):
    pass


def sanitize_name(value: str) -> str:
    """Match the naming rule used by bot.py for memory files."""
    if not value:
        return "default_user"
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", str(value)).strip(" .")
    if safe.upper() in _RESERVED:
        safe = f"user_{safe}"
    if not safe:
        safe = "default_user"
    if len(safe) > 100:
        safe = safe[:50]
    return safe


def _memory_path(filename: str) -> Path:
    name = (filename or "").strip()
    if not name.endswith("_core_memory.json"):
        raise MemoryError_("无效的记忆文件名")
    if any(sep in name for sep in ("/", "\\", "..")) or re.search(r'[<>:"|?*\x00-\x1f]', name):
        raise MemoryError_("无效的记忆文件名")
    root = paths.core_memory_dir().resolve()
    target = (root / name).resolve()
    if target.parent != root:
        raise MemoryError_("无效的记忆文件名")
    return target


def _lock(filename: str) -> FileLock:
    return FileLock(str(_memory_path(filename)) + ".lock")


def list_core_memory_files() -> list[dict[str, Any]]:
    root = paths.core_memory_dir()
    root.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    for file in root.glob("*_core_memory.json"):
        if not file.is_file():
            continue
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            count = len(data) if isinstance(data, list) else 0
        except Exception:
            count = 0
        stat = file.stat()
        base = file.name[: -len("_core_memory.json")]
        rows.append(
            {
                "filename": file.name,
                "display_name": base.replace("_", " · "),
                "memory_count": count,
                "size": stat.st_size,
                "last_modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
                "mtime_ts": stat.st_mtime,
            }
        )
    rows.sort(key=lambda r: r["mtime_ts"], reverse=True)
    return rows


def get_core_memory(filename: str) -> list[dict[str, Any]]:
    path = _memory_path(filename)
    if not path.exists():
        raise MemoryError_("记忆文件不存在")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise MemoryError_(f"记忆文件解析失败：{exc}")
    if not isinstance(data, list):
        return []
    clean: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        clean.append(
            {
                "timestamp": str(item.get("timestamp", item.get("time", ""))),
                "summary": str(item.get("summary", "")),
                "importance": _clamp_importance(item.get("importance", 3)),
            }
        )
    return clean


def _clamp_importance(value: Any) -> int:
    try:
        num = int(value)
    except Exception:
        num = 3
    return max(1, min(10, num))


def normalize_memories(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        raise MemoryError_("记忆数据必须是列表")
    clean: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise MemoryError_(f"第 {idx + 1} 条记忆格式不正确")
        summary = str(item.get("summary", "")).strip()
        if not summary:
            raise MemoryError_(f"第 {idx + 1} 条记忆的摘要不能为空")
        timestamp = str(item.get("timestamp", item.get("time", ""))).strip()
        if not timestamp:
            timestamp = datetime.now().strftime("%Y-%m-%d %A %H:%M")
        try:
            importance = int(item.get("importance", 3))
        except Exception:
            raise MemoryError_(f"第 {idx + 1} 条记忆的重要度必须是 1-10 的整数")
        if not 1 <= importance <= 10:
            raise MemoryError_(f"第 {idx + 1} 条记忆的重要度必须是 1-10 的整数")
        clean.append({"timestamp": timestamp, "summary": summary, "importance": importance})
    return clean


def save_core_memory(filename: str, memories: list[dict[str, Any]]) -> list[dict[str, Any]]:
    path = _memory_path(filename)
    clean = normalize_memories(memories)
    with _lock(filename):
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    return clean


def delete_core_memory(filename: str) -> None:
    path = _memory_path(filename)
    if not path.exists():
        raise MemoryError_("记忆文件不存在")
    path.unlink()


def create_core_memory_file(user: str) -> str:
    """Create (or return) the core memory file for a listened WeChat user."""
    cfg = load_config()
    prompt_name = ""
    for item in cfg.get("LISTEN_LIST", []):
        if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[0]) == user:
            prompt_name = str(item[1])
            break
    if not prompt_name:
        prompt_name = user
    filename = f"{sanitize_name(user)}_{sanitize_name(prompt_name)}_core_memory.json"
    path = _memory_path(filename)
    if not path.exists():
        path.write_text("[]", encoding="utf-8")
    return filename


def find_core_memory_for_prompt(prompt_name: str) -> str | None:
    suffix = f"_{sanitize_name(prompt_name)}_core_memory.json"
    for file in paths.core_memory_dir().glob("*_core_memory.json"):
        if file.name.endswith(suffix):
            return file.name
    return None


def format_core_memory_for_prompt(filename: str) -> str:
    try:
        memories = get_core_memory(filename)
    except Exception:
        return ""
    lines: list[str] = []
    for memory in memories:
        lines.append(
            f"## 记忆片段 [{memory['timestamp']}]\n"
            f"**重要度**: {memory['importance']}\n"
            f"**摘要**: {memory['summary']}\n"
        )
    return "\n".join(lines)


# --- Temporary memory logs -------------------------------------------------
def _temp_path(filename: str) -> Path:
    name = (filename or "").strip()
    if not name.endswith(".txt") or any(sep in name for sep in ("/", "\\", "..")) or re.search(r'[<>:"|?*\x00-\x1f]', name):
        raise MemoryError_("无效的临时记忆文件名")
    root = paths.memory_temp_dir().resolve()
    target = (root / name).resolve()
    if target.parent != root:
        raise MemoryError_("无效的临时记忆文件名")
    return target


def list_temp_logs() -> list[dict[str, Any]]:
    root = paths.memory_temp_dir()
    root.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    for file in root.glob("*.txt"):
        if not file.is_file():
            continue
        stat = file.stat()
        try:
            text = file.read_text(encoding="utf-8", errors="replace")
        except Exception:
            text = ""
        preview = " ".join(text.split())[:100]
        base = file.stem
        rows.append(
            {
                "filename": file.name,
                "display_name": base.replace("_", " · "),
                "size": stat.st_size,
                "lines": len(text.splitlines()),
                "preview": preview,
                "last_modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
                "mtime_ts": stat.st_mtime,
            }
        )
    rows.sort(key=lambda r: r["mtime_ts"], reverse=True)
    return rows


def get_temp_log(filename: str) -> str:
    path = _temp_path(filename)
    if not path.exists():
        raise MemoryError_("临时记忆文件不存在")
    return path.read_text(encoding="utf-8", errors="replace")


def delete_temp_log(filename: str) -> None:
    path = _temp_path(filename)
    if path.exists():
        path.unlink()


def clear_temp_logs() -> int:
    count = 0
    for file in paths.memory_temp_dir().glob("*.txt"):
        try:
            file.unlink()
            count += 1
        except OSError:
            pass
    return count
