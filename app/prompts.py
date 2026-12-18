# -*- coding: utf-8 -*-
"""Character prompt files stored as Markdown under <data>/prompts."""
from __future__ import annotations

import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from app import paths
from app.config_store import ConfigError, load_config, save_listen_list

_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ALLOWED_NAME = re.compile(r"^[\w\u4e00-\u9fff ·\-（）()]+$")


class PromptError(ValueError):
    pass


def _normalize_name(name: str) -> str:
    raw = (name or "").strip()
    if raw.lower().endswith(".md"):
        raw = raw[:-3]
    raw = raw.strip()
    if not raw:
        raise PromptError("提示词名称不能为空")
    if len(raw) > 60:
        raise PromptError("提示词名称不能超过 60 个字符")
    if raw.startswith(".") or raw in (".", ".."):
        raise PromptError("提示词名称不能以点开头")
    if _BAD_NAME_CHARS.search(raw) or not _ALLOWED_NAME.match(raw):
        raise PromptError("名称只能包含中文、字母、数字、空格、下划线、短横线、点或括号")
    if raw.upper() in {
        "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4",
        "COM5", "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3",
        "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    }:
        raise PromptError("这个名称是系统保留名，请换一个")
    return raw


def prompt_path(name: str) -> Path:
    clean = _normalize_name(name)
    root = paths.prompts_dir().resolve()
    target = (root / f"{clean}.md").resolve()
    if root not in target.parents:
        raise PromptError("非法的提示词路径")
    return target


def list_prompt_names() -> list[str]:
    folder = paths.prompts_dir()
    folder.mkdir(parents=True, exist_ok=True)
    names: list[str] = []
    for item in folder.glob("*.md"):
        if item.is_file():
            names.append(item.stem)
    return sorted(names, key=lambda x: x.lower())


def _assignments() -> dict[str, list[str]]:
    cfg = load_config()
    result: dict[str, list[str]] = {}
    for item in cfg.get("LISTEN_LIST", []):
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            result.setdefault(str(item[1]), []).append(str(item[0]))
    return result


def list_prompts() -> list[dict[str, Any]]:
    assignments = _assignments()
    rows: list[dict[str, Any]] = []
    for path in sorted(paths.prompts_dir().glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = path.read_text(encoding="gbk", errors="replace")
        stat = path.stat()
        rows.append(
            {
                "name": path.stem,
                "filename": path.name,
                "content": text,
                "char_count": len(text),
                "mtime": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
                "mtime_ts": stat.st_mtime,
                "assigned_users": assignments.get(path.stem, []),
            }
        )
    return rows


def get_prompt_content(name: str) -> str:
    path = prompt_path(name)
    if not path.exists():
        raise PromptError("提示词文件不存在")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="gbk", errors="replace")


def create_prompt(name: str, content: str) -> str:
    clean = _normalize_name(name)
    path = prompt_path(clean)
    if path.exists():
        raise PromptError(f"提示词「{clean}」已存在")
    paths.prompts_dir().mkdir(parents=True, exist_ok=True)
    path.write_text(content or "", encoding="utf-8", newline="\n")
    return clean


def save_prompt(name: str, content: str) -> None:
    path = prompt_path(name)
    if not path.exists():
        raise PromptError("提示词文件不存在，可能已被删除")
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(content or "", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def duplicate_prompt(name: str, new_name: str | None = None) -> str:
    clean = _normalize_name(name)
    content = get_prompt_content(clean)
    if not new_name:
        base = f"{clean} 副本"
        candidate = base
        index = 2
        while prompt_path(candidate).exists():
            candidate = f"{base} {index}"
            index += 1
        new_name = candidate
    return create_prompt(new_name, content)


def delete_prompt(name: str) -> None:
    clean = _normalize_name(name)
    users = _assignments().get(clean, [])
    if users:
        raise PromptError(f"「{clean}」正在被 {', '.join(users)} 使用，请先在监听列表中更换或移除。")
    path = prompt_path(clean)
    if not path.exists():
        raise PromptError("提示词文件不存在")
    path.unlink()


def rename_prompt(old_name: str, new_name: str) -> str:
    """Rename a prompt and update users, core memories, forum data and avatars."""
    old_clean = _normalize_name(old_name)
    new_clean = _normalize_name(new_name)
    if old_clean == new_clean:
        return old_clean
    old_path = prompt_path(old_clean)
    new_path = prompt_path(new_clean)
    if not old_path.exists():
        raise PromptError("原提示词不存在")
    if new_path.exists():
        raise PromptError(f"提示词「{new_clean}」已存在")
    old_path.rename(new_path)

    # Update the listening table so no user loses their mapping.
    cfg = load_config()
    listen = [list(item) for item in cfg.get("LISTEN_LIST", []) if isinstance(item, (list, tuple)) and len(item) >= 2]
    changed = False
    for item in listen:
        if str(item[1]) == old_clean:
            item[1] = new_clean
            changed = True
    if changed:
        try:
            save_listen_list(listen)
        except ConfigError:
            # Roll back the file rename if config cannot be saved.
            new_path.rename(old_path)
            raise

    # Best-effort migration of data files keyed by character name.
    _migrate_character_files(old_clean, new_clean)
    return new_clean


def _migrate_character_files(old: str, new: str) -> None:
    import json

    def safe(value: str) -> str:
        value = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", value).strip(" .")
        return value[:100] or "default_user"

    # Core memory filenames follow <user>_<prompt>_core_memory.json.
    try:
        old_mem_suffix = f"_{safe(old)}_core_memory.json"
        new_mem_suffix = f"_{safe(new)}_core_memory.json"
        for file in paths.core_memory_dir().glob("*_core_memory.json"):
            if file.name.endswith(old_mem_suffix):
                target = file.with_name(file.name[: -len(old_mem_suffix)] + new_mem_suffix)
                if not target.exists():
                    file.rename(target)
    except Exception:
        pass

    # Forum data + avatar.
    try:
        from app import forum

        rename = getattr(forum, "rename_character", None)
        if callable(rename):
            rename(old, new)
        else:
            src = paths.forum_data_dir() / f"forum_data_{old}.json"
            dst = paths.forum_data_dir() / f"forum_data_{new}.json"
            if src.exists() and not dst.exists():
                src.rename(dst)
    except Exception:
        pass


def ensure_prompt_for_character(name: str) -> str:
    """Return prompt content or create a helpful starter for a brand-new character."""
    try:
        return get_prompt_content(name)
    except PromptError:
        raise


def assignments() -> dict[str, list[str]]:
    return _assignments()


def prompt_choices() -> list[str]:
    return list_prompt_names()
