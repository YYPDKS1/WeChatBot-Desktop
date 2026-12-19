# -*- coding: utf-8 -*-
"""Global Brain for WeChatBot Desktop (4.8.0).

The bot used to remember only a flat list of long-term facts plus a daily life
schedule.  That made it miss what was happening *right now*: it forgot the
unfinished plan, kept asking questions the user had already answered, and could
not tell "发九宫格" (send me photos) from "发九宫格朋友圈" (post a 9-grid Moment).

This module is the bot's single shared, cross-chat working memory:

* recent messages across chats (short rolling window);
* meaningful events / plans / promises / open loops;
* the currently running action (send photos / publish Moments) with cancel flags;
* a compact LLM-maintained summary injected into every chat, proactive message
  and Moments prompt.

Design goals: deterministic quick paths for action intent + cancellation
(so a long image generation can be interrupted in seconds), and a slower
background summary for natural global awareness.  It never sends messages or
touches WeChat itself.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from app import paths

BRAIN_FILENAME = "global_brain.json"
BRAIN_VERSION = 1
MAX_RECENT_MESSAGES = 40
MAX_EVENTS = 36
MAX_TEXT_CHARS = 700
MAX_SUMMARY_LIST = 5

_PROCESS_LOCK = threading.RLock()
_STAMP_RE = re.compile(r"^\s*\[\d{4}-\d{2}-\d{2}[^\]]*\]\s*")
_WS_RE = re.compile(r"\s+")

# --------------------------------------------------------------------------- paths/io
def brain_path(path: Path | str | None = None) -> Path:
    return Path(path) if path else paths.data_dir() / BRAIN_FILENAME


def default_brain() -> dict[str, Any]:
    return {
        "version": BRAIN_VERSION,
        "updated_at": 0.0,
        "summary_at": 0.0,
        "topics": [],
        "plans": [],
        "promises": [],
        "open_loops": [],
        "user_state": "",
        "bot_state": "",
        "current_focus": "",
        "relationship": "",
        "events": [],
        "recent_messages": [],
        "active_action": None,
        "last_action": None,
    }


def _as_epoch(value: Any, default: float | None = None) -> float:
    try:
        out = float(value)
        if out > 0:
            return out
    except (TypeError, ValueError):
        pass
    return float(time.time() if default is None else default)


def _clean_list(values: Any, limit: int = MAX_SUMMARY_LIST, max_chars: int = 80) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if isinstance(raw, dict):
            raw = raw.get("text") or raw.get("value") or ""
        text = _WS_RE.sub(" ", str(raw or "")).strip(" -•·\t")
        if not text:
            continue
        text = text[:max_chars].rstrip()
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def _clean_text(value: Any) -> str:
    return _WS_RE.sub(" ", str(value or "")).strip()


def _strip_stamp(text: str) -> str:
    return _STAMP_RE.sub("", str(text or "")).strip()


def normalize_brain(data: Any) -> dict[str, Any]:
    base = default_brain()
    if not isinstance(data, dict):
        return base
    base["version"] = BRAIN_VERSION
    base["updated_at"] = _as_epoch(data.get("updated_at"), 0.0)
    base["summary_at"] = _as_epoch(data.get("summary_at"), 0.0)
    for key in ("topics", "plans", "promises", "open_loops"):
        base[key] = _clean_list(data.get(key), limit=MAX_SUMMARY_LIST)
    for key in ("user_state", "bot_state", "current_focus", "relationship"):
        base[key] = _clean_text(data.get(key))[:400]
    events: list[dict[str, Any]] = []
    for raw in data.get("events") or []:
        if not isinstance(raw, dict):
            continue
        text = _clean_text(raw.get("text"))[:400]
        if not text:
            continue
        events.append({
            "t": _as_epoch(raw.get("t"), 0.0),
            "chat": str(raw.get("chat") or "").strip()[:60],
            "kind": str(raw.get("kind") or "event").strip()[:20] or "event",
            "text": text,
            "privacy": "group" if str(raw.get("privacy") or "").lower() == "group" else "private",
        })
    base["events"] = events[-MAX_EVENTS:]
    messages: list[dict[str, Any]] = []
    for raw in data.get("recent_messages") or []:
        if not isinstance(raw, dict):
            continue
        text = _clean_text(raw.get("text"))[:MAX_TEXT_CHARS]
        if not text:
            continue
        role = str(raw.get("role") or "user").strip().lower()
        if role not in ("user", "assistant"):
            role = "user"
        messages.append({
            "t": _as_epoch(raw.get("t"), 0.0),
            "chat": str(raw.get("chat") or "").strip()[:60],
            "role": role,
            "text": text,
            "privacy": "group" if str(raw.get("privacy") or "").lower() == "group" else "private",
        })
    base["recent_messages"] = messages[-MAX_RECENT_MESSAGES:]
    action = data.get("active_action")
    if isinstance(action, dict) and action.get("id"):
        base["active_action"] = _normalize_action(action)
    last = data.get("last_action")
    if isinstance(last, dict) and last.get("id"):
        base["last_action"] = _normalize_action(last)
    return base


def _normalize_action(action: Mapping[str, Any]) -> dict[str, Any]:
    out = {
        "id": str(action.get("id") or uuid.uuid4().hex),
        "type": str(action.get("type") or "photos")[:20],
        "chat": str(action.get("chat") or "")[:60],
        "detail": _clean_text(action.get("detail"))[:300],
        "count": int(action.get("count") or 0) if str(action.get("count") or "0").isdigit() else 0,
        "status": str(action.get("status") or "running")[:20],
        "started_at": _as_epoch(action.get("started_at"), 0.0),
        "cancel_requested": bool(action.get("cancel_requested")),
        "cancel_reason": _clean_text(action.get("cancel_reason"))[:160],
        "cancel_redirect": _clean_text(action.get("cancel_redirect"))[:40],
        "cancel_at": _as_epoch(action.get("cancel_at"), 0.0) if action.get("cancel_at") else 0.0,
        "finished_at": _as_epoch(action.get("finished_at"), 0.0) if action.get("finished_at") else 0.0,
        "privacy": "group" if str(action.get("privacy") or "").lower() == "group" else "private",
    }
    return out


def load_brain(path: Path | str | None = None) -> dict[str, Any]:
    target = brain_path(path)
    with _PROCESS_LOCK:
        try:
            with open(target, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            data = None
    return normalize_brain(data)


def save_brain(brain: Mapping[str, Any], path: Path | str | None = None) -> dict[str, Any]:
    target = brain_path(path)
    normalized = normalize_brain(dict(brain or {}))
    normalized["updated_at"] = _as_epoch(normalized.get("updated_at"), 0.0) or time.time()
    with _PROCESS_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(normalized, fh, ensure_ascii=False, indent=2)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except Exception:
                    pass
            os.replace(tmp, target)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
    return normalized


# --------------------------------------------------------------------------- event helpers
def _add_unique(items: list[str], text: str, *, limit: int = MAX_SUMMARY_LIST, max_chars: int = 100) -> None:
    text = _clean_text(text)[:max_chars]
    if not text:
        return
    key = text.casefold()
    if key in {x.casefold() for x in items}:
        return
    items.append(text)
    if len(items) > limit:
        del items[: len(items) - limit]


def _close_loops(brain: dict[str, Any], keywords: Iterable[str]) -> None:
    words = [str(w).strip() for w in keywords if str(w).strip()]
    if not words:
        return

    def keep(text: str) -> bool:
        low = str(text).casefold()
        return not any(w.casefold() in low for w in words)

    brain["open_loops"] = [x for x in (brain.get("open_loops") or []) if keep(x)]
    brain["promises"] = [x for x in (brain.get("promises") or []) if keep(x)]


def _append_event(brain: dict[str, Any], text: str, *, kind: str = "event", chat: str = "",
                  privacy: str = "private", ts: float | None = None) -> None:
    text = _clean_text(text)[:400]
    if not text:
        return
    now = _as_epoch(ts, time.time())
    events = brain.setdefault("events", [])
    if events and events[-1].get("text") == text and events[-1].get("chat") == chat:
        events[-1]["t"] = now
        return
    events.append({
        "t": now,
        "chat": str(chat or "")[:60],
        "kind": str(kind or "event")[:20],
        "text": text,
        "privacy": "group" if privacy == "group" else "private",
    })
    if len(events) > MAX_EVENTS:
        del events[: len(events) - MAX_EVENTS]


def record_event(text: str, *, kind: str = "event", chat: str = "", privacy: str = "private",
                 ts: float | None = None, plan: str | None = None, open_loop: str | None = None,
                 path: Path | str | None = None) -> dict[str, Any]:
    brain = load_brain(path)
    _append_event(brain, text, kind=kind, chat=chat, privacy=privacy, ts=ts)
    if plan:
        _add_unique(brain["plans"], plan)
    if open_loop:
        _add_unique(brain["open_loops"], open_loop)
    if kind in ("request", "plan", "promise", "action") and not brain.get("current_focus"):
        brain["current_focus"] = _clean_text(text)[:120]
    brain["updated_at"] = time.time()
    return save_brain(brain, path)


# --------------------------------------------------------------------------- message recording
_PLAN_RE = re.compile(
    r"(东钱湖|出来玩|出去玩|见面|约好|约了|一起去|来找我|来接我|等我|去.{0,4}(?:湖|公园|商场|吃饭|看电影|逛街|学校|家))"
)
_PHOTO_RE = re.compile(r"(自拍|照片|风景照|九宫格|九图)")
_PHOTO_ACTION_RE = re.compile(r"(发|拍|来|整).{0,8}" + _PHOTO_RE.pattern)
_MOMENT_RE = re.compile(r"(发|来|整|更新|去发|快去发|快发|帮我发|发个|发条|发一条).{0,8}朋友圈|朋友圈.{0,6}(发|更新|整)|发圈")
_CANCEL_PHOTO_RE = re.compile(
    r"不用发给我|不要发给我|别发给我|不用发我|不要发我|别发我|不用给我发|不要给我发|别给我发|不用发(?:了|啦)?$|不要发了|别发了|不发了|取消(?:吧)?|算了"
)


def _derive_events(brain: dict[str, Any], chat: str, role: str, text: str, privacy: str, ts: float) -> None:
    """Cheap, deterministic event extraction (works even while a long action runs)."""
    clean = _strip_stamp(text)
    if not clean or "触发主动发消息" in clean:
        return
    if role == "user":
        question_only = bool(_QUESTION_RE.search(clean)) and not bool(_IMPERATIVE_RE.search(clean))
        if _MOMENT_RE.search(clean) and not question_only:
            _add_unique(brain["open_loops"], "按对方要求发一条朋友圈", limit=6, max_chars=80)
            _add_unique(brain["topics"], "发朋友圈", limit=6, max_chars=40)
            _append_event(brain, f"对方让你发朋友圈：{clean[:120]}", kind="request", chat=chat, privacy=privacy, ts=ts)
        elif "九宫格" in clean:
            # "九宫格" alone is ambiguous; record the topic/open loop but do not
            # decide send-vs-Moments here — the action router resolves context.
            _add_unique(brain["topics"], "九宫格", limit=6, max_chars=40)
            _append_event(brain, f"对方提到九宫格：{clean[:120]}", kind="request", chat=chat, privacy=privacy, ts=ts)
        elif _PHOTO_ACTION_RE.search(clean):
            _add_unique(brain["topics"], "照片/自拍", limit=6, max_chars=40)
            _append_event(brain, f"对方想让你发照片：{clean[:120]}", kind="request", chat=chat, privacy=privacy, ts=ts)
        if _PLAN_RE.search(clean) and len(clean) <= 80:
            _add_unique(brain["plans"], clean[:80], limit=6, max_chars=80)
            _append_event(brain, f"你们的约定/计划：{clean[:120]}", kind="plan", chat=chat, privacy=privacy, ts=ts)
        if _CANCEL_PHOTO_RE.search(clean):
            _add_unique(brain["topics"], "取消/调整拍照", limit=6, max_chars=40)
            _append_event(brain, f"对方叫停/调整：{clean[:120]}", kind="correction", chat=chat, privacy=privacy, ts=ts)
    else:
        # Assistant side: record a small number of useful commitments without
        # turning every reply into an event.
        if re.search(r"(发好了|已经发了|发布好了|朋友圈已发|发完告诉你|等我.{0,6}(?:发|拍))", clean):
            _append_event(brain, f"你说：{clean[:120]}", kind="promise", chat=chat, privacy=privacy, ts=ts)


def _action_cancel_decision(action: Mapping[str, Any] | None, text: str) -> dict[str, Any] | None:
    """Intent-aware cancellation for the running action.

    "不用发给我" cancels a photo-send action but must NOT cancel a Moments post
    (posting to Moments is exactly what the user asked for).  "你去发朋友圈"
    while photos are being sent switches to Moments.
    """
    if not isinstance(action, Mapping) or action.get("status") != "running":
        return None
    clean = _strip_stamp(str(text or ""))
    if not clean:
        return None
    kind = str(action.get("type") or "")
    if kind == "moments":
        if re.search(r"(别|不要|不用|取消|停止|算了|不).{0,8}(发|更新)?朋友圈", clean) or re.search(
            r"(别发了|不发了|不要发了|不用发了|取消发|停止发|取消吧|算了|停一下|停下)", clean
        ):
            return {"cancel": True, "reason": "用户要求停止发朋友圈", "redirect": ""}
        return None
    if kind == "photos":
        if _CANCEL_PHOTO_RE.search(clean) or re.search(r"(别发了|不发了|不要发了|不用发了|停|停下)", clean):
            redirect = "moments" if re.search(r"朋友圈|发圈|发九宫格", clean) else ""
            return {"cancel": True, "reason": "用户不想接收这些照片", "redirect": redirect}
        if re.search(r"(去|你).{0,4}发.{0,4}朋友圈|朋友圈.{0,4}(发|更新)|发九宫格朋友圈", clean):
            return {"cancel": True, "reason": "用户改为要求发朋友圈", "redirect": "moments"}
    return None


def _apply_action_incoming(brain: dict[str, Any], chat: str, text: str, privacy: str, ts: float) -> dict[str, Any]:
    action = brain.get("active_action")
    decision = _action_cancel_decision(action, text)
    if not decision:
        return {"canceled": False}
    action = dict(action or {})
    action["cancel_requested"] = True
    action["cancel_reason"] = str(decision.get("reason") or "")[:160]
    action["cancel_redirect"] = str(decision.get("redirect") or "")[:40]
    action["cancel_at"] = ts
    brain["active_action"] = action
    _append_event(
        brain,
        f"对方要求调整：{_strip_stamp(text)[:120]}",
        kind="correction",
        chat=chat,
        privacy=privacy,
        ts=ts,
    )
    return {"canceled": True, "redirect": action.get("cancel_redirect", ""), "action_id": action.get("id", "")}


def note_incoming_message(chat: str, text: str, *, privacy: str = "private", ts: float | None = None,
                          path: Path | str | None = None) -> dict[str, Any]:
    """Record an incoming user message immediately and update cancel flags.

    Called from the listener thread *before* the message is queued, so a long
    photo / Moments generation can notice "不用发给我" or "你去发朋友圈" within
    seconds instead of after all images finish.
    """
    clean = _strip_stamp(clean_text_value(text))
    if not clean:
        return {"recorded": False, "canceled": False}
    now = _as_epoch(ts, time.time())
    brain = load_brain(path)
    _append_message(brain, chat, "user", clean, privacy=privacy, ts=now)
    _derive_events(brain, chat, "user", clean, privacy, now)
    decision = _apply_action_incoming(brain, chat, clean, privacy, now)
    brain["updated_at"] = now
    save_brain(brain, path)
    return {"recorded": True, **decision}


def clean_text_value(value: Any) -> str:
    return _strip_stamp(_clean_text(value))


def _append_message(brain: dict[str, Any], chat: str, role: str, text: str, *, privacy: str = "private",
                    ts: float | None = None, max_messages: int = MAX_RECENT_MESSAGES) -> None:
    clean = _clean_text(text)
    if not clean:
        return
    now = _as_epoch(ts, time.time())
    msgs = brain.setdefault("recent_messages", [])
    if msgs:
        last = msgs[-1]
        if (last.get("chat") == str(chat) and last.get("role") == role
                and last.get("text") == clean[:MAX_TEXT_CHARS] and abs(now - float(last.get("t") or 0)) < 15):
            last["t"] = now
            return
    msgs.append({
        "t": now,
        "chat": str(chat or "")[:60],
        "role": role if role in ("user", "assistant") else "user",
        "text": clean[:MAX_TEXT_CHARS],
        "privacy": "group" if privacy == "group" else "private",
    })
    if len(msgs) > max_messages:
        del msgs[: len(msgs) - max_messages]


def record_assistant_message(chat: str, text: str, *, privacy: str = "private", ts: float | None = None,
                             path: Path | str | None = None) -> None:
    """Record an outgoing reply (for the rolling working memory)."""
    clean = _strip_stamp(clean_text_value(text))
    if not clean or "工作区图片：" in clean and len(clean) > 400:
        clean = clean[:MAX_TEXT_CHARS]
    if not clean:
        return
    now = _as_epoch(ts, time.time())
    brain = load_brain(path)
    _append_message(brain, chat, "assistant", clean, privacy=privacy, ts=now)
    _derive_events(brain, chat, "assistant", clean, privacy, now)
    brain["updated_at"] = now
    save_brain(brain, path)


# --------------------------------------------------------------------------- action lifecycle
def begin_action(kind: str, chat: str, *, detail: str = "", count: int = 0, privacy: str = "private",
                 path: Path | str | None = None) -> dict[str, Any]:
    now = time.time()
    brain = load_brain(path)
    action = {
        "id": uuid.uuid4().hex,
        "type": str(kind or "photos")[:20],
        "chat": str(chat or "")[:60],
        "detail": _clean_text(detail)[:300],
        "count": int(count or 0) if str(count or "0").isdigit() else 0,
        "status": "running",
        "started_at": now,
        "cancel_requested": False,
        "cancel_reason": "",
        "cancel_redirect": "",
        "cancel_at": 0.0,
        "finished_at": 0.0,
        "privacy": "group" if privacy == "group" else "private",
    }
    brain["active_action"] = action
    brain["current_focus"] = (f"正在{'发一条九宫格朋友圈' if kind == 'moments' else '拍照发给对方'}"
                              + (f"：{action['detail']}" if action["detail"] else ""))[:160]
    _append_event(brain, f"开始行动：{action['detail'] or kind}", kind="action", chat=chat, privacy=privacy, ts=now)
    brain["updated_at"] = now
    save_brain(brain, path)
    return action


def get_active_action(path: Path | str | None = None) -> dict[str, Any] | None:
    action = load_brain(path).get("active_action")
    return dict(action) if isinstance(action, dict) and action.get("id") else None


def action_cancel_requested(action_id: str | None = None, path: Path | str | None = None) -> dict[str, Any]:
    """Return {'cancel': bool, 'redirect': str, 'reason': str} for the action."""
    action = load_brain(path).get("active_action")
    if not isinstance(action, dict) or action.get("status") != "running":
        return {"cancel": False, "redirect": "", "reason": ""}
    if action_id and str(action.get("id")) != str(action_id):
        return {"cancel": False, "redirect": "", "reason": ""}
    return {
        "cancel": bool(action.get("cancel_requested")),
        "redirect": str(action.get("cancel_redirect") or ""),
        "reason": str(action.get("cancel_reason") or ""),
    }


def update_action(action_id: str, *, path: Path | str | None = None, **fields: Any) -> dict[str, Any] | None:
    brain = load_brain(path)
    action = brain.get("active_action")
    if not isinstance(action, dict) or str(action.get("id")) != str(action_id):
        return None
    for key, value in fields.items():
        if key in action or key in ("detail", "count"):
            action[key] = value
    brain["active_action"] = action
    brain["updated_at"] = time.time()
    save_brain(brain, path)
    return dict(action)


def finish_action(action_id: str, *, status: str = "done", detail: str = "",
                  path: Path | str | None = None) -> dict[str, Any] | None:
    now = time.time()
    brain = load_brain(path)
    action = brain.get("active_action")
    if isinstance(action, dict) and str(action.get("id")) == str(action_id):
        finished = dict(action)
        finished["status"] = status
        finished["finished_at"] = now
        if detail:
            finished["detail"] = _clean_text(detail)[:300]
        brain["last_action"] = finished
        brain["active_action"] = None
        kind = str(finished.get("type") or "")
        chat = str(finished.get("chat") or "")
        privacy = str(finished.get("privacy") or "private")
        if status == "done":
            if kind == "moments":
                _append_event(brain, f"已发布朋友圈：{detail or finished.get('detail') or ''}".strip("："), kind="action_done",
                              chat=chat, privacy=privacy, ts=now)
                _close_loops(brain, ["朋友圈", "发圈", "九宫格", "九图"])
                _add_unique(brain["topics"], "刚发了朋友圈", limit=6, max_chars=40)
            else:
                _append_event(brain, f"照片已发送：{detail or finished.get('detail') or ''}".strip("："), kind="action_done",
                              chat=chat, privacy=privacy, ts=now)
                _close_loops(brain, ["发照片", "拍照", "自拍", "九宫格", "照片"])
            brain["current_focus"] = ""
        elif status == "canceled":
            _append_event(brain, f"已取消行动：{detail or finished.get('cancel_reason') or finished.get('detail') or ''}".strip("："),
                          kind="action_canceled", chat=chat, privacy=privacy, ts=now)
            if "照片" in str(finished.get("detail") or "") or kind == "photos":
                _close_loops(brain, ["发照片", "拍照", "自拍", "发九宫格"])
            brain["current_focus"] = ""
        else:
            _append_event(brain, f"行动失败：{detail or kind}", kind="action_error", chat=chat, privacy=privacy, ts=now)
            brain["current_focus"] = ""
    brain["updated_at"] = now
    save_brain(brain, path)
    return dict(brain.get("last_action") or {})


# --------------------------------------------------------------------------- action intent classifier
_PHOTO_NOUN_RE = re.compile(r"(自拍|照片|风景照|风景图|九宫格|九图)")
_SEND_TO_ME_RE = re.compile(
    r"(发给我|发我|给我发|发我看看|发给我看看|私发|发几张给我|发张给我|发个给我|发我几张|发我一张|发给我吧|发我吧|"
    r"给我(?:看|看看|吧|呀|啊|呗)?\s*$|发给我看|发我看看)"
)
_MOMENT_CURRENT_RE = re.compile(
    r"(发|来|整|更新|去发|快去发|快发|帮我发|发个|发条|发一条|发点|发一些).{0,10}朋友圈"
    r"|朋友圈.{0,8}(发|更新|整|来)"
    r"|(去|你).{0,6}发.{0,6}朋友圈"
    r"|发圈"
    r"|九宫格.{0,6}(朋友圈|发圈)"
    r"|(朋友圈|发圈).{0,8}九宫格"
)
_SHORT_FOLLOW_UP_RE = re.compile(
    r"^(快发一个|快发个|快发条|快发|发一个吧|发一个呗|发一个呀|发一个|发个呗|发个吧|发个|发条|发吧|发呗|发呀|发一下|"
    r"那你发|你发|你发吧|现在发|现在就发|去发|快去发|快去|快点的?|gkd)[!！。.~～]*$",
    re.I,
)
_QUESTION_RE = re.compile(r"(会不会|能不能|可以|会吗|能吗|行吗|好不好|要不要|是否).{0,8}(发|更新|整).{0,6}(朋友圈|九宫格|九图)|[?？]\s*$|吗\s*$")
_IMPERATIVE_RE = re.compile(r"(快发|去发|你去发|帮我发|现在就发|发一个|发吧|发呗|发呀|gkd|快点的?)", re.I)
_COUNT_RE = re.compile(r"(\d+|[一二两三四五六七八九])\s*[张个]?\s*(自拍|风景照?|照片|风景图)")
_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _num(value: str) -> int:
    value = str(value or "").strip()
    if value.isdigit():
        return int(value)
    return _CN_NUM.get(value, 0)


def _chat_recent(brain: Mapping[str, Any], chat: str, limit: int = 10) -> list[dict[str, Any]]:
    msgs = [m for m in (brain.get("recent_messages") or []) if not chat or m.get("chat") == chat]
    return msgs[-limit:]


def _moments_context(brain: Mapping[str, Any], chat: str, current: str) -> str:
    parts = [current]
    parts.extend(str(m.get("text") or "") for m in _chat_recent(brain, chat, 8))
    parts.extend(str(m.get("text") or "") for m in (brain.get("recent_messages") or [])[-16:])
    parts.extend(str(x or "") for x in (brain.get("topics") or []))
    parts.extend(str(x or "") for x in (brain.get("plans") or []))
    parts.extend(str(x or "") for x in (brain.get("promises") or []))
    parts.extend(str(x or "") for x in (brain.get("open_loops") or []))
    parts.append(str(brain.get("current_focus") or ""))
    parts.extend(str(e.get("text") or "") for e in (brain.get("events") or [])[-10:])
    return "\n".join(parts)


def _parse_moment_counts(current: str, *, want_9: bool) -> tuple[int, int]:
    counts: dict[str, int] = {}
    for raw_num, noun in _COUNT_RE.findall(current):
        n = _num(raw_num)
        if n <= 0:
            continue
        if "自拍" in noun:
            counts["selfie"] = n
        elif "风景" in noun:
            counts["landscape"] = n
        else:
            counts["photo"] = n
    selfie = counts.get("selfie", 0)
    landscape = counts.get("landscape", 0)
    if want_9:
        if selfie and landscape:
            total = selfie + landscape
            if total < 9:
                landscape += 9 - total
            return selfie, landscape
        if selfie:
            return selfie, max(0, 9 - selfie)
        if landscape:
            return max(0, 9 - landscape), landscape
        return 3, 6
    return 0, 0


def classify_action(text: str, *, chat: str = "", brain: Mapping[str, Any] | None = None,
                    is_auto: bool = False) -> dict[str, Any]:
    """Decide whether a message is a WeChat action request.

    Returns ``{"action": "moments"|"photos"|"none", ...}``.  "photos" keeps the
    existing deterministic photo-send flow; "moments" publishes to Moments.
    """
    state = normalize_brain(brain if brain is not None else load_brain())
    clean = _strip_stamp(_clean_text(text))
    if is_auto or not clean or "触发主动发消息" in clean:
        return {"action": "none", "reason": "auto/empty"}
    combined = "\n".join(str(m.get("text") or "") for m in _chat_recent(state, chat, 8)) + "\n" + clean
    context = _moments_context(state, chat, clean)
    has_moment_topic = bool(re.search(r"朋友圈|发圈", combined) or re.search(r"朋友圈|发圈", context))
    # User may already have said "发九宫格" as the very first message of this turn;
    # remove it from the context test so it only counts as Moments when 朋友圈 is present.
    context_without_current = "\n".join(str(m.get("text") or "") for m in _chat_recent(state, chat, 8))
    context_has_moments = bool(re.search(r"朋友圈|发圈", context_without_current)) or any(
        re.search(r"朋友圈|发圈", str(x or "")) for x in (
            (state.get("topics") or []) + (state.get("plans") or []) + (state.get("promises") or []) + (state.get("open_loops") or [])
        )
    ) or bool(re.search(r"朋友圈|发圈", str(state.get("current_focus") or "")))
    question = bool(_QUESTION_RE.search(clean)) and not bool(_IMPERATIVE_RE.search(clean))
    explicit_moment = bool(_MOMENT_CURRENT_RE.search(clean))
    send_to_me = bool(_SEND_TO_ME_RE.search(clean))
    mentions_9 = bool(re.search(r"九宫格|九图|9\s*[张图]|九张", clean + "\n" + context_without_current + "\n" + context))
    wants_9_in_context = mentions_9 or bool(
        any(re.search(r"九宫格|九图|九张|三张自拍|六张风景|6\s*张自拍|3\s*张风景", str(x or "")) for x in
            ((state.get("open_loops") or []) + (state.get("promises") or []) + (state.get("plans") or []) + (state.get("topics") or [])))
    )

    # "发九宫格" / "发九张" in a Moments conversation means a 9-grid Moment;
    # if the user explicitly says 发我/给我, it's a photo-send request.
    nine_requirement = bool(re.search(r"九宫格|九图|9\s*[张图]|九张", clean))
    short_followup = bool(_SHORT_FOLLOW_UP_RE.search(clean.replace(" ", "")))
    explicit_moment = explicit_moment or (bool(re.search(r"九宫格|九图|九张", clean)) and context_has_moments and not send_to_me)
    explicit_moment = explicit_moment or (short_followup and context_has_moments)
    if explicit_moment and not (question and not _IMPERATIVE_RE.search(clean)):
        want_9 = nine_requirement or (short_followup and wants_9_in_context) or (not nine_requirement and wants_9_in_context and context_has_moments)
        selfie, landscape = _parse_moment_counts(clean, want_9=want_9)
        privacy = "仅自己可见" if re.search(r"仅自己可见|私密|只自己可见|自己可见", clean) else ""
        return {
            "action": "moments",
            "count": 9 if want_9 else 1,
            "selfie_count": selfie,
            "landscape_count": landscape,
            "counts_explicit": bool(_COUNT_RE.search(clean)),
            "privacy": privacy,
            "reason": "moment-intent",
        }

    # Explicit send-to-me photo request (or ambiguous 九宫格 without Moments context)
    # is left to the existing deterministic photo-send handler.
    if send_to_me and _PHOTO_NOUN_RE.search(clean):
        return {"action": "photos", "reason": "send-to-me"}
    if re.search(r"九宫格|九图|九张", clean) and not context_has_moments:
        return {"action": "photos", "reason": "nine-grid-photos"}
    if _PHOTO_NOUN_RE.search(clean) and re.search(r"(发|拍|来).{0,6}(自拍|照片|风景)", clean):
        return {"action": "photos", "reason": "photo-request"}
    return {"action": "none", "reason": "chat"}


# --------------------------------------------------------------------------- prompt block
PRIVACY_NOTE = (
    "以上只是你本来就记得/正在经历的事，不是需要复述的资料；只在自然相关时用。"
    "不要在回复里提“全局大脑/记忆库/系统设定”，也不要在群里透露私聊内容。"
)

BEHAVIOR_GUIDE = """【行动与表达准则（重要）】
- 先听懂对方此刻真正想让你做什么，再回应；能直接做的事就直接做，不要反问已经说清楚的事，不要推脱、装傻或反复确认。
- 你有跨聊天的连续记忆：记得你们最近的约定和正在发生的事；在哪个聊天都保持一致，但不要逐条复述背景。
- 不要每条消息都汇报“我在上课/冲胶卷/记笔记”等生活状态；生活状态只是背景，只有自然相关时才带一句。
- 对方纠正你、催你或表达不满时，先立刻停下并调整；不要嘴硬，也不要继续原计划。
- 说话像真人：自然、有温度、有主见，长短随场景；不要客服腔、模板句或重复刚说过的话。
- 需要较长时间的操作（拍多张照片、发九宫格朋友圈）先说清楚你在做、大概要多久，做完给结果；做不到或失败时坦白说明。
- 不确定对方意图时，最多问一个关键问题；能从上下文判断就不要问。"""


def format_brain_block(chat: str = "", is_group: bool | None = None,
                       path: Path | str | None = None, max_chars: int = 1700) -> str:
    brain = load_brain(path)
    if not any(brain.get(k) for k in ("topics", "plans", "promises", "open_loops", "user_state",
                                      "bot_state", "current_focus", "relationship", "events", "active_action")):
        return ""
    if is_group is None:
        known = [m.get("privacy") for m in (brain.get("recent_messages") or []) if m.get("chat") == chat]
        is_group = any(p == "group" for p in known)
    lines: list[str] = ["【全局大脑：你们共同经历与正在发生的事】"]
    stamp = time.strftime("%Y-%m-%d %H:%M %A", time.localtime())
    lines.append(f"现在：{stamp}")
    action = brain.get("active_action")
    group_action = None
    if isinstance(action, dict) and action.get("status") == "running":
        if not is_group or (action.get("privacy") == "group" and str(action.get("chat") or "") == str(chat)):
            group_action = action
    if is_group:
        # Privacy: summary fields (topics/plans/user_state/...) have no per-chat
        # provenance, so never inject them into group chats.  Only group-scoped
        # events and a group action are visible here; global facts have their
        # own privacy note elsewhere.
        events = [e for e in (brain.get("events") or []) if e.get("privacy") == "group" and str(e.get("chat") or "") == str(chat)]
        group_msgs = [m for m in (brain.get("recent_messages") or []) if m.get("privacy") == "group" and str(m.get("chat") or "") == str(chat)][-4:]
        if not events and not group_action and not group_msgs:
            return ""
        if group_msgs and not events:
            lines.append("这个群里最近的对话：")
            for m in group_msgs:
                t = time.strftime("%H:%M", time.localtime(float(m.get("t") or 0)))
                who = "对方" if m.get("role") == "user" else "你"
                lines.append(f"- {t} {who}：{str(m.get('text') or '')[:160]}")
        if events:
            lines.append("这个群里最近发生的事：")
            for event in events[-6:]:
                t = time.strftime("%H:%M", time.localtime(float(event.get("t") or 0)))
                lines.append(f"- {t} {event.get('text')}")
        if group_action:
            detail = group_action.get("detail") or ("发九宫格朋友圈" if group_action.get("type") == "moments" else "拍照/发照片")
            lines.append(f"你正在做的事：{detail}")
        text = "\n".join(lines).strip()
        return text + "\n" + PRIVACY_NOTE
    if brain.get("topics"):
        lines.append("最近在聊：" + "；".join(brain["topics"]))
    if brain.get("plans"):
        lines.append("你们的约定/计划：" + "；".join(brain["plans"]))
    if brain.get("promises"):
        lines.append("还没兑现的承诺：" + "；".join(brain["promises"]))
    if brain.get("open_loops"):
        lines.append("还没做完的事：" + "；".join(brain["open_loops"]))
    if brain.get("user_state"):
        lines.append("对方近况：" + brain["user_state"])
    if brain.get("bot_state"):
        lines.append("你现在的状态/心思：" + brain["bot_state"])
    if brain.get("current_focus"):
        lines.append("当前重点：" + brain["current_focus"])
    if group_action:
        detail = group_action.get("detail") or ("发九宫格朋友圈" if group_action.get("type") == "moments" else "拍照/发照片")
        lines.append(f"你正在做的事：{detail}（对方如果叫停要立刻停）")
    events = list(brain.get("events") or [])
    if events:
        lines.append("最近发生的事：")
        for event in events[-8:]:
            t = time.strftime("%H:%M", time.localtime(float(event.get("t") or 0)))
            chat_name = event.get("chat") or ""
            where = f"[{chat_name}] " if chat_name and chat_name != chat else ""
            lines.append(f"- {t} {where}{event.get('text')}")
    text = "\n".join(lines).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text + "\n" + PRIVACY_NOTE


# --------------------------------------------------------------------------- LLM summary
def build_brain_update_messages(brain: Mapping[str, Any] | None = None,
                                recent_messages: Iterable[Mapping[str, Any]] | None = None,
                                facts_text: str = "", path: Path | str | None = None) -> list[dict[str, str]]:
    state = normalize_brain(dict(brain or (load_brain(path) if brain is None else {})))
    msgs = list(recent_messages if recent_messages is not None else (state.get("recent_messages") or []))[-40:]
    lines = []
    for m in msgs:
        if not isinstance(m, Mapping):
            continue
        text = _clean_text(m.get("text"))[:500]
        if not text:
            continue
        who = "对方" if m.get("role") == "user" else "你"
        chat = str(m.get("chat") or "")
        stamp = time.strftime("%H:%M", time.localtime(float(m.get("t") or 0)))
        lines.append(f"[{stamp}] [{chat}] {who}：{text}")
    transcript = "\n".join(lines) or "（暂无新对话）"
    existing = {
        "topics": state.get("topics") or [],
        "plans": state.get("plans") or [],
        "promises": state.get("promises") or [],
        "open_loops": state.get("open_loops") or [],
        "user_state": state.get("user_state") or "",
        "bot_state": state.get("bot_state") or "",
        "current_focus": state.get("current_focus") or "",
        "relationship": state.get("relationship") or "",
        "active_action": state.get("active_action"),
    }
    system_prompt = (
        "你是微信聊天机器人的“全局大脑”整理助手。请把最近跨聊天的对话整理成一份简短、可注入所有聊天的当前状态，"
        "让角色在不同聊天里保持连续、聪明、不重复。\n"
        "规则：\n"
        "1. 只根据给出的对话与已有状态整理，不编造；最近的消息优先，已结束/已取消的事及时移除；\n"
        "2. 保留正在进行的计划、约定、承诺、没做完的事，以及对方近况和角色当前心思；\n"
        "3. 不要记录密码、验证码、API Key、银行卡、身份证等敏感信息；\n"
        "4. 每条尽量短（每条不超过 40 字），最多 5 条 topics/plans/open_loops，promises 最多 3 条；\n"
        "6. 不要把角色自己在对话/主动消息里说的“已发/已完成/已发出九宫格/朋友圈/照片”直接当成事实；"
        "只有对方明确确认收到/看到，或确有真实执行成功记录（active_action/last_action=done），才写成已完成；"
        "否则保留为计划/未完成，并写明“还没发/未完成”。\n"
        "5. 只输出一个 JSON 对象，不要 Markdown/解释。格式：\n"
        '{"topics":[""],"plans":[""],"promises":[""],"open_loops":[""],"user_state":"",'
        '"bot_state":"","current_focus":"","relationship":"",'
        '"recent_events":[{"kind":"plan|request|promise|correction|action|event","text":"","visibility":"private|group"}]}\n'
        "recent_events 最多 6 条，写最近有意义的 1-2 句事件；visibility 按事件来源判断（群聊事件填 group，私聊填 private）。"
    )
    user_prompt = (
        f"已有状态：\n{json.dumps(existing, ensure_ascii=False)}\n\n"
        f"最近跨聊天对话：\n{transcript}\n\n"
        f"已知长期事实（仅供参照，不要照抄）：\n{facts_text[:1500] or '（无）'}\n\n"
        "请输出更新后的 JSON。"
    )
    return [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}]


def _extract_json_object(text: str) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.I)
    raw = re.sub(r"\s*```$", "", raw)
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    candidate = raw[start:end + 1]
    try:
        value = json.loads(candidate)
    except Exception:
        try:
            value = json.loads(candidate.replace("，", ",").replace("：", ":"))
        except Exception:
            return None
    return value if isinstance(value, dict) else None


def parse_brain_summary(text: str) -> dict[str, Any] | None:
    obj = _extract_json_object(text)
    if not obj:
        return None
    out: dict[str, Any] = {}
    for key in ("topics", "plans", "promises", "open_loops"):
        out[key] = _clean_list(obj.get(key), limit=MAX_SUMMARY_LIST)
    for key in ("user_state", "bot_state", "current_focus", "relationship"):
        out[key] = _clean_text(obj.get(key))[:300]
    events = []
    for raw in obj.get("recent_events") or []:
        if isinstance(raw, str):
            raw = {"text": raw}
        if not isinstance(raw, dict):
            continue
        text_value = _clean_text(raw.get("text"))[:240]
        if not text_value:
            continue
        events.append({
            "t": time.time(),
            "chat": str(raw.get("chat") or "").strip()[:60],
            "kind": str(raw.get("kind") or "event")[:20] or "event",
            "text": text_value,
            "privacy": "group" if str(raw.get("visibility") or raw.get("privacy") or "").lower() == "group" else "private",
        })
    out["recent_events"] = events[:6]
    return out


def apply_summary(summary: Mapping[str, Any], path: Path | str | None = None, *, ts: float | None = None) -> dict[str, Any]:
    brain = load_brain(path)
    now = _as_epoch(ts, time.time())
    for key in ("topics", "plans", "promises", "open_loops"):
        if key in summary:
            brain[key] = _clean_list(summary.get(key), limit=MAX_SUMMARY_LIST)
    for key in ("user_state", "bot_state", "current_focus", "relationship"):
        if key in summary:
            brain[key] = _clean_text(summary.get(key))[:300]
    for event in summary.get("recent_events") or []:
        if not isinstance(event, Mapping):
            continue
        text_value = _clean_text(event.get("text"))[:240]
        if not text_value:
            continue
        # Avoid duplicating heuristic events already recorded.
        if any(_clean_text(e.get("text")) == text_value for e in (brain.get("events") or [])[-20:]):
            continue
        _append_event(brain, text_value, kind=str(event.get("kind") or "event"), chat=str(event.get("chat") or ""),
                      privacy=str(event.get("privacy") or "private"), ts=now)
    brain["summary_at"] = now
    brain["updated_at"] = now
    return save_brain(brain, path)


def format_state_for_moments(chat: str = "", path: Path | str | None = None) -> str:
    """Compact global-brain block for Moments generation (safe, no raw private quotes)."""
    brain = load_brain(path)
    parts = []
    if brain.get("topics"):
        parts.append("最近在聊：" + "；".join(brain["topics"]))
    if brain.get("plans"):
        parts.append("近期计划：" + "；".join(brain["plans"]))
    if brain.get("open_loops"):
        parts.append("还没做完的事：" + "；".join(brain["open_loops"]))
    if brain.get("user_state"):
        parts.append("对方近况：" + brain["user_state"])
    if brain.get("current_focus"):
        parts.append("当前心思：" + brain["current_focus"])
    if not parts:
        return ""
    return "【你们最近的真实近况（写朋友圈时自然带一点，不要直接复述）】\n" + "\n".join(parts)


# --------------------------------------------------------------------------- cleanup/summary bookkeeping
def has_news_since_summary(brain: Mapping[str, Any], min_interval: float = 75.0, now: float | None = None) -> bool:
    now_epoch = time.time() if now is None else float(now)
    last = _as_epoch(brain.get("summary_at"), 0.0)
    if last <= 0:
        return bool(brain.get("recent_messages"))
    if now_epoch - last < min_interval:
        return False
    newest = max((_as_epoch(m.get("t"), 0.0) for m in (brain.get("recent_messages") or [])), default=0.0)
    return newest > last
