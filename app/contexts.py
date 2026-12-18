# -*- coding: utf-8 -*-
"""WeChat conversation histories (chat_contexts.json) for the native UI."""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from filelock import FileLock

from app import paths

_TS_RE = re.compile(r"\[(\d{4}-\d{2}-\d{2})(?:\s+[A-Za-z\u4e00-\u9fff]+)?\s+(\d{2}:\d{2}:\d{2})\]\s*")
_AUTO_PREFIX = "触发主动发消息："
# Bot stores triggered group messages as:
#   [群聊消息-来自群'群名'-发送者:群昵称]:正文
_GROUP_PREFIX_RE = re.compile(r"^\[群聊消息-(?:来自群'([^']*)'-)?(?:发送者:([^\]]*))?\]:\s*")


def _overrides() -> dict[str, str]:
    try:
        from app.config_store import get_chat_type_overrides

        return get_chat_type_overrides()
    except Exception:
        return {}


def get_chat_type(user: str, entries: list[dict[str, Any]] | None = None) -> str:
    """Classify a WeChat conversation as ``group`` or ``friend``.

    Priority: explicit override -> group prefix in stored content -> common
    group-name heuristic.  Messages received after 4.0.1 are classified from
    live sender metadata inside bot.py, so the heuristic is only a UI fallback
    for older data.
    """
    name = str(user or "")
    overrides = _overrides()
    if name in overrides:
        return overrides[name]
    if entries is None:
        try:
            entries = _read_all().get(name, [])
        except Exception:
            entries = []
    for entry in entries or []:
        if isinstance(entry, dict) and "[群聊消息-" in str(entry.get("content", "")):
            return "group"
    if "群" in name or "群聊" in name:
        return "group"
    return "friend"


def _parse_group_prefix(text: str) -> tuple[str | None, str]:
    match = _GROUP_PREFIX_RE.match(text or "")
    if not match:
        return None, text
    sender = (match.group(2) or "").strip() or None
    return sender, (text[match.end():] or "").strip()


class ContextError(ValueError):
    pass


def _lock() -> FileLock:
    return FileLock(str(paths.chat_contexts_file()) + ".lock")


def _read_all() -> dict[str, list[dict[str, Any]]]:
    path = paths.chat_contexts_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    clean: dict[str, list[dict[str, Any]]] = {}
    for user, items in data.items():
        if isinstance(items, list):
            clean[str(user)] = [m for m in items if isinstance(m, dict)]
    return clean


def _write_all(data: dict[str, list[dict[str, Any]]]) -> None:
    path = paths.chat_contexts_file()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8")
    shutil.move(str(tmp), str(path))


def _display_content(raw: str, role: str) -> list[dict[str, Any]]:
    """Turn a stored context entry into display-ready message bubbles."""
    text = (raw or "").strip()
    if not text:
        return []
    if role == "user" and text.startswith(_AUTO_PREFIX):
        body = text[len(_AUTO_PREFIX):]
        m = _TS_RE.search(body)
        when = ""
        if m:
            when = f"{m.group(1)} {m.group(2)[:5]}"
        return [{"role": "system", "kind": "auto", "text": "角色主动发起了对话", "time": when}]

    if role == "user":
        matches = list(_TS_RE.finditer(text))
        if not matches:
            sender, clean_text = _parse_group_prefix(text)
            return [{"role": "user", "text": clean_text or "（空消息）", "time": "", "kind": "text", "sender": sender}]
        out: list[dict[str, Any]] = []
        prefix = text[: matches[0].start()].strip()
        if prefix:
            sender, clean_prefix = _parse_group_prefix(prefix)
            out.append({"role": "user", "text": clean_prefix, "time": "", "kind": "text", "sender": sender})
        for idx, match in enumerate(matches):
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
            body = text[match.end():end].strip()
            if not body:
                continue
            sender, body = _parse_group_prefix(body)
            is_auto = body.startswith(_AUTO_PREFIX)
            if is_auto:
                body = body[len(_AUTO_PREFIX):].strip()
            if not body:
                # Old versions could store an empty group @ mention as just the prefix.
                body = "（空消息）"
            out.append(
                {
                    "role": "user",
                    "text": body,
                    "time": f"{match.group(1)} {match.group(2)[:5]}",
                    "kind": "auto" if is_auto else "text",
                    "sender": sender,
                }
            )
        return out or [{"role": "user", "text": text, "time": "", "kind": "text", "sender": None}]

    return [{"role": "assistant", "text": text, "time": "", "kind": "text"}]


def _entry_time(entry: dict[str, Any]) -> str:
    content = str(entry.get("content", ""))
    matches = _TS_RE.findall(content)
    if matches:
        date, clock = matches[-1]
        return f"{date} {clock[:5]}"
    return ""


def _entry_last_ts(entry: dict[str, Any]) -> str:
    content = str(entry.get("content", ""))
    matches = _TS_RE.findall(content)
    if matches:
        date, clock = matches[-1]
        return f"{date} {clock}"
    return ""


def _preview_of(entry: dict[str, Any]) -> str:
    content = str(entry.get("content", ""))
    if content.startswith(_AUTO_PREFIX):
        return "角色主动发起了对话"
    content = _TS_RE.sub("", content).strip()
    content = re.sub(r"^\[[^\]]{1,20}\]\s*", "", content)
    _sender, stripped = _parse_group_prefix(content)
    if stripped != content:
        content = stripped
    content = re.sub(r"\s+", " ", content).strip()
    return content


def list_contexts() -> list[dict[str, Any]]:
    data = _read_all()
    overrides = _overrides()
    rows: list[dict[str, Any]] = []
    for user, entries in data.items():
        if not entries:
            continue
        last_ts = ""
        last_text = ""
        last_role = ""
        for entry in entries:
            ts = _entry_last_ts(entry)
            if ts:
                last_ts = ts
            last_text = _preview_of(entry)
            last_role = str(entry.get("role", ""))
        rows.append(
            {
                "user": user,
                "message_count": len(entries),
                "preview": last_text[:80],
                "last_time": last_ts[:16] if last_ts else "",
                "last_role": last_role,
                "chat_type": get_chat_type(user, entries),
            }
        )
    rows.sort(key=lambda r: r["last_time"] or "", reverse=True)
    return rows


def get_context(user: str) -> list[dict[str, Any]]:
    data = _read_all()
    if user not in data:
        raise ContextError(f"没有找到「{user}」的聊天上下文")
    return data[user]


def get_context_display(user: str) -> dict[str, Any]:
    entries = get_context(user)
    messages: list[dict[str, Any]] = []
    for entry in entries:
        role = str(entry.get("role", "user"))
        content = str(entry.get("content", ""))
        if role == "assistant":
            messages.append({"role": "assistant", "text": content.strip(), "time": _entry_time(entry), "kind": "text"})
        else:
            messages.extend(_display_content(content, "user"))
    return {"user": user, "entries": entries, "messages": messages, "chat_type": get_chat_type(user, entries)}


def normalize_context(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(entries, list):
        raise ContextError("上下文必须是消息列表")
    merged: list[dict[str, Any]] = []
    for idx, item in enumerate(entries):
        if not isinstance(item, dict):
            raise ContextError(f"第 {idx + 1} 条消息格式不正确")
        role = str(item.get("role", "")).strip()
        if role not in ("user", "assistant"):
            raise ContextError(f"第 {idx + 1} 条消息的角色必须是 user 或 assistant")
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ContextError(f"第 {idx + 1} 条消息内容不能为空")
        if merged and merged[-1]["role"] == role:
            merged[-1]["content"] = merged[-1]["content"].rstrip() + "\n" + content.strip()
        else:
            merged.append({"role": role, "content": content.strip()})
    if not merged:
        raise ContextError("至少保留一条消息")
    return merged


def save_context(user: str, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clean = normalize_context(entries)
    with _lock():
        data = _read_all()
        if user not in data:
            raise ContextError(f"用户「{user}」不在聊天上下文中")
        data[user] = clean
        _write_all(data)
    return clean


def clear_context(user: str) -> None:
    with _lock():
        data = _read_all()
        if user not in data:
            raise ContextError(f"用户「{user}」不在聊天上下文中")
        del data[user]
        _write_all(data)


def clear_all_contexts() -> int:
    with _lock():
        data = _read_all()
        count = len(data)
        _write_all({})
        return count


def context_prompt_name(user: str) -> str:
    """Prompt file currently assigned to a chat user, if any."""
    from app.config_store import load_config

    cfg = load_config()
    for item in cfg.get("LISTEN_LIST", []):
        if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[0]) == user:
            return str(item[1])
    return ""


def context_overview() -> list[dict[str, Any]]:
    """Richer rows for the sidebar and chat page."""
    cfg_users: dict[str, str] = {}
    from app.config_store import load_config

    for item in load_config().get("LISTEN_LIST", []):
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            cfg_users[str(item[0])] = str(item[1])
    rows = list_contexts()
    for row in rows:
        row["prompt_name"] = cfg_users.get(row["user"], "")
        row["listening"] = row["user"] in cfg_users
    return rows
