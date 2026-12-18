# -*- coding: utf-8 -*-
"""Small JSON stores for desktop preferences and in-app test chat sessions."""
from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app import paths

_LOCK = threading.RLock()

DEFAULT_UI_SETTINGS: dict[str, Any] = {
    "theme": "light",
    "close_to_tray": True,
    "auto_start_bot": False,
    "auto_launch_at_login": False,
    "window_geometry": "",
    "last_prompt": "",
    "last_session_id": "",
    "last_wechat_user": "",
    "sidebar_visible": True,
    "onboarding_done": False,
}


def _read(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# --- desktop settings ------------------------------------------------------
def load_ui_settings() -> dict[str, Any]:
    data = _read(paths.app_settings_file(), {})
    result = dict(DEFAULT_UI_SETTINGS)
    if isinstance(data, dict):
        result.update({k: v for k, v in data.items() if k in DEFAULT_UI_SETTINGS})
    return result


def save_ui_settings(updates: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        current = load_ui_settings()
        for key, value in updates.items():
            if key in DEFAULT_UI_SETTINGS:
                current[key] = value
        _write(paths.app_settings_file(), current)
        return current


# --- test chat sessions ----------------------------------------------------
def _sessions() -> list[dict[str, Any]]:
    data = _read(paths.sessions_file(), [])
    if not isinstance(data, list):
        return []
    return [s for s in data if isinstance(s, dict) and s.get("id")]


def _save_sessions(sessions: list[dict[str, Any]]) -> None:
    _write(paths.sessions_file(), sessions[:60])


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def list_sessions() -> list[dict[str, Any]]:
    rows = _sessions()
    rows.sort(key=lambda s: s.get("updated_at", ""), reverse=True)
    out: list[dict[str, Any]] = []
    for s in rows:
        messages = s.get("messages", [])
        preview = ""
        for m in reversed(messages):
            if m.get("role") in ("user", "assistant"):
                preview = str(m.get("content", ""))[:90]
                if not preview and m.get("image"):
                    preview = "[图片]"
                break
        out.append(
            {
                "id": s.get("id", ""),
                "title": s.get("title") or "新对话",
                "prompt_name": s.get("prompt_name", ""),
                "created_at": s.get("created_at", ""),
                "updated_at": s.get("updated_at", ""),
                "message_count": len(messages),
                "preview": preview,
            }
        )
    return out


def get_session(session_id: str) -> dict[str, Any] | None:
    for s in _sessions():
        if s.get("id") == session_id:
            return s
    return None


def create_session(prompt_name: str = "", title: str = "新对话") -> dict[str, Any]:
    session = {
        "id": uuid.uuid4().hex[:12],
        "title": title,
        "prompt_name": prompt_name,
        "created_at": _now(),
        "updated_at": _now(),
        "messages": [],
    }
    with _LOCK:
        sessions = _sessions()
        sessions.insert(0, session)
        _save_sessions(sessions)
    return session


def update_session(session_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    with _LOCK:
        sessions = _sessions()
        for s in sessions:
            if s.get("id") == session_id:
                for key in ("title", "prompt_name", "messages"):
                    if key in updates:
                        s[key] = updates[key]
                s["updated_at"] = _now()
                _save_sessions(sessions)
                return s
    return None


def append_message(
    session_id: str,
    role: str,
    content: str,
    *,
    error: bool = False,
    image: str = "",
) -> dict[str, Any] | None:
    """Append one chat message.

    ``image`` is an optional workspace-relative image path (e.g.
    ``images/画图_20261216_160651_5357.png``); it is stored only when non-empty so
    older sessions/messages keep their exact shape.
    """
    with _LOCK:
        sessions = _sessions()
        for s in sessions:
            if s.get("id") != session_id:
                continue
            messages = list(s.get("messages", []))
            message: dict[str, Any] = {"role": role, "content": content, "time": _now(), "error": bool(error)}
            image_rel = str(image or "").strip()
            if image_rel:
                message["image"] = image_rel
            messages.append(message)
            s["messages"] = messages
            s["updated_at"] = _now()
            if role == "user" and (s.get("title") in ("", "新对话") or not s.get("title")):
                clean = " ".join(content.split())
                s["title"] = (clean[:24] + "…") if len(clean) > 24 else clean or "新对话"
            _save_sessions(sessions)
            return s
    return None


def delete_session(session_id: str) -> None:
    with _LOCK:
        sessions = [s for s in _sessions() if s.get("id") != session_id]
        _save_sessions(sessions)


def clear_sessions() -> None:
    with _LOCK:
        _save_sessions([])


def rename_session(session_id: str, title: str) -> None:
    title = (title or "").strip()[:60] or "新对话"
    update_session(session_id, {"title": title})
