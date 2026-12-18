# -*- coding: utf-8 -*-
"""Scheduled reminders stored in recurring_reminders.json."""
from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime, timedelta
from typing import Any

from filelock import FileLock

from app import paths
from app.config_store import load_config


class ReminderError(ValueError):
    pass


def _lock() -> FileLock:
    return FileLock(str(paths.reminders_file()) + ".lock")


def _listen_users() -> list[str]:
    cfg = load_config()
    return [str(item[0]) for item in cfg.get("LISTEN_LIST", []) if isinstance(item, (list, tuple)) and len(item) >= 2]


def _read() -> list[dict[str, Any]]:
    path = paths.reminders_file()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _write(items: list[dict[str, Any]]) -> None:
    path = paths.reminders_file()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=4), encoding="utf-8")
    shutil.move(str(tmp), str(path))


def validate_reminder(item: dict[str, Any], *, require_listen_user: bool = True) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ReminderError("提醒数据格式不正确")
    rtype = str(item.get("reminder_type", "")).strip()
    user_id = str(item.get("user_id", "")).strip()
    content = str(item.get("content", "")).strip()
    if rtype not in ("recurring", "one-off"):
        raise ReminderError("提醒类型必须是重复提醒或一次性提醒")
    if not user_id:
        raise ReminderError("请选择要提醒的微信好友或群聊")
    if len(user_id) > 50:
        raise ReminderError("用户名称过长")
    if require_listen_user and user_id not in _listen_users():
        raise ReminderError(f"「{user_id}」不在监听列表中，Bot 不会发送这条提醒")
    if not content:
        raise ReminderError("提醒内容不能为空")
    if len(content) > 200:
        raise ReminderError("提醒内容不能超过 200 个字符")
    if rtype == "recurring":
        time_str = str(item.get("time_str", "")).strip()
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", time_str):
            raise ReminderError("重复提醒时间格式应为 HH:MM（24 小时制）")
        hour, minute = time_str.split(":")
        return {
            "reminder_type": "recurring",
            "user_id": user_id,
            "time_str": f"{int(hour):02d}:{int(minute):02d}",
            "content": content,
        }
    target = str(item.get("target_datetime_str", "")).strip()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01]) ([01]\d|2[0-3]):[0-5]\d", target):
        raise ReminderError("一次性提醒时间格式应为 YYYY-MM-DD HH:MM")
    try:
        datetime.strptime(target, "%Y-%m-%d %H:%M")
    except ValueError:
        raise ReminderError("一次性提醒日期不是有效日期")
    return {
        "reminder_type": "one-off",
        "user_id": user_id,
        "target_datetime_str": target,
        "content": content,
    }


def list_reminders() -> list[dict[str, Any]]:
    raw = _read()
    result: list[dict[str, Any]] = []
    now = datetime.now()
    for item in raw:
        if not isinstance(item, dict):
            continue
        enriched = dict(item)
        rtype = item.get("reminder_type")
        expired = False
        next_time = ""
        if rtype == "recurring":
            time_str = str(item.get("time_str", ""))
            try:
                hour, minute = [int(x) for x in time_str.split(":")]
                candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if candidate <= now:
                    candidate += timedelta(days=1)
                next_time = candidate.strftime("%Y-%m-%d %H:%M")
            except Exception:
                next_time = ""
        elif rtype == "one-off":
            target = str(item.get("target_datetime_str", ""))
            try:
                dt = datetime.strptime(target, "%Y-%m-%d %H:%M")
                expired = dt <= now
                next_time = target
            except Exception:
                expired = True
        enriched["expired"] = expired
        enriched["next_time"] = next_time
        enriched["user_valid"] = str(item.get("user_id", "")) in _listen_users()
        result.append(enriched)

    def sort_key(item: dict[str, Any]) -> tuple[int, str]:
        if item.get("expired"):
            return (1, item.get("next_time", ""))
        return (0, item.get("next_time", ""))

    result.sort(key=sort_key)
    return result


def add_reminder(item: dict[str, Any]) -> dict[str, Any]:
    clean = validate_reminder(item)
    if clean["reminder_type"] == "one-off":
        if datetime.strptime(clean["target_datetime_str"], "%Y-%m-%d %H:%M") <= datetime.now():
            raise ReminderError("一次性提醒时间必须晚于当前时间")
    with _lock():
        data = _read()
        # Replace an exact duplicate rather than storing it twice.
        data = [x for x in data if not (x.get("user_id") == clean["user_id"] and x.get("content") == clean["content"] and x.get("time_str") == clean.get("time_str") and x.get("target_datetime_str") == clean.get("target_datetime_str"))]
        data.append(clean)
        _write(data)
    return clean


def update_reminder(index: int, item: dict[str, Any]) -> dict[str, Any]:
    clean = validate_reminder(item)
    with _lock():
        data = _read()
        if index < 0 or index >= len(data):
            raise ReminderError("这条提醒已经不存在了")
        data[index] = clean
        _write(data)
    return clean


def delete_reminder(index: int) -> None:
    with _lock():
        data = _read()
        if index < 0 or index >= len(data):
            raise ReminderError("这条提醒已经不存在了")
        data.pop(index)
        _write(data)


def save_all(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        raise ReminderError("提醒数据格式不正确")
    clean = [validate_reminder(item) for item in items]
    with _lock():
        _write(clean)
    return clean


def next_occurrence_text(item: dict[str, Any]) -> str:
    rtype = item.get("reminder_type")
    if rtype == "recurring":
        return f"每天 {item.get('time_str', '')}"
    return str(item.get("target_datetime_str", ""))


def group_by_type(items: list[dict[str, Any]]) -> dict[str, list[tuple[int, dict[str, Any]]]]:
    """Keep original indices so edit/delete target the right stored entry."""
    raw = _read()
    groups: dict[str, list[tuple[int, dict[str, Any]]]] = {"recurring": [], "one-off": []}
    # list_reminders sorts; map by identity content to retain index.
    used: set[int] = set()
    for item in items:
        rtype = item.get("reminder_type")
        if rtype not in groups:
            continue
        found = None
        for idx, candidate in enumerate(raw):
            if idx in used:
                continue
            if candidate.get("reminder_type") == rtype and candidate.get("user_id") == item.get("user_id") and candidate.get("content") == item.get("content") and candidate.get("time_str") == item.get("time_str") and candidate.get("target_datetime_str") == item.get("target_datetime_str"):
                found = idx
                break
        if found is not None:
            used.add(found)
            groups[rtype].append((found, item))
    return groups
