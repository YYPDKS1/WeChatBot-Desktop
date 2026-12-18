# -*- coding: utf-8 -*-
"""Pure helpers for automatic WeChat Moments (4.6.0).

This module contains no GUI / WeChat / network code so the scheduling, state and
prompt logic can be unit-tested independently from bot.py.  bot.py owns the
scheduler thread, DeepSeek calls, ComfyUI image calls and wx.PublishMoment.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping

try:  # filelock is a project dependency (used by app/config_store.py)
    from filelock import FileLock
except Exception:  # pragma: no cover - fallback for minimal test environments
    FileLock = None

DEFAULT_MOMENTS_PROMPT = (
    "以账号主人的第一人称，写一条自然、真实、有生活气息的朋友圈，60~150字；"
    "内容可围绕日常随想、天气、美食、阅读、音乐、散步等；"
    "不要营销、不要标题、不要话题标签、不要重复以前发过的内容。"
)
DEFAULT_DAILY_TIMES = "09:00, 20:00"
DEFAULT_MAX_PER_DAY = 2
DEFAULT_PRIVACY = "公开"
DEFAULT_USE_IMAGE = False
DEFAULT_CATCH_UP_MINUTES = 30

PRIVACY_PUBLIC = "公开"
PRIVACY_PRIVATE = "仅自己可见"
VALID_PRIVACIES = (PRIVACY_PUBLIC, PRIVACY_PRIVATE)

TRIGGER_TTL_SECONDS = 600
# UI 写入时允许 5 分钟时钟偏差；Bot 侧同样容忍小幅未来时间，避免刚写入的触发被误删。
TRIGGER_MAX_CLOCK_SKEW_SECONDS = 300
MAX_DAILY_TIMES = 8
MAX_MOMENT_TEXT_LENGTH = 1500
KEEP_DAYS = 14
MAX_RECENT_POSTS = 20
MAX_PROCESSED_TRIGGERS = 100

DEFAULTS = {
    "ENABLE_AUTO_MOMENTS": False,
    "MOMENTS_DAILY_TIMES": DEFAULT_DAILY_TIMES,
    "MOMENTS_MAX_PER_DAY": DEFAULT_MAX_PER_DAY,
    "MOMENTS_PRIVACY": DEFAULT_PRIVACY,
    "MOMENTS_PROMPT": DEFAULT_MOMENTS_PROMPT,
    "MOMENTS_USE_IMAGE": DEFAULT_USE_IMAGE,
    "MOMENTS_CATCH_UP_MINUTES": DEFAULT_CATCH_UP_MINUTES,
}

_TIME_RE = re.compile(r"^(\d{1,2})[:：](\d{2})$")
_SLOT_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
_LABEL_RE = re.compile(
    r"^(?:朋友圈(?:文案|内容)?|文案|配文|内容|正文)\s*[:：]\s*"
)
_QUOTE_PAIRS = (
    ('"', '"'),
    ("'", "'"),
    ("“", "”"),
    ("‘", "’"),
    ("「", "」"),
    ("『", "』"),
    ("`", "`"),
)

_PROCESS_STATE_LOCK = threading.RLock()


# --------------------------------------------------------------------------- time


def _as_datetime(value: Any = None) -> datetime:
    if value is None:
        return datetime.now()
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value))
        except (OverflowError, OSError, ValueError):
            return datetime.now()
    try:
        return datetime.fromisoformat(str(value))
    except Exception:
        return datetime.now()


def _as_epoch(value: Any = None) -> float:
    if value is None:
        return time.time()
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time()).timestamp()
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return time.time()


# --------------------------------------------------------------------------- schedule


def parse_daily_times(value: Any) -> list[tuple[int, int]]:
    """Parse a configured daily-time string into sorted unique ``(hour, minute)``.

    Accepts English/Chinese commas, semicolons and whitespace as separators;
    invalid tokens are skipped.  At most 8 valid unique times are returned.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        parts = list(value)
    elif isinstance(value, str):
        parts = [item for item in re.split(r"[,，;；\s]+", value.strip()) if item]
    else:
        parts = [item for item in re.split(r"[,，;；\s]+", str(value).strip()) if item]

    seen: set[tuple[int, int]] = set()
    for part in parts:
        if isinstance(part, (tuple, list)) and len(part) >= 2:
            try:
                hour, minute = int(part[0]), int(part[1])
            except (TypeError, ValueError):
                continue
            if 0 <= hour < 24 and 0 <= minute < 60:
                seen.add((hour, minute))
            continue
        match = _TIME_RE.match(str(part).strip())
        if not match:
            continue
        hour, minute = int(match.group(1)), int(match.group(2))
        if 0 <= hour < 24 and 0 <= minute < 60:
            seen.add((hour, minute))
    return sorted(seen)[:MAX_DAILY_TIMES]


def _coerce_times(times: Any) -> list[tuple[int, int]]:
    if times is None:
        return []
    if isinstance(times, str):
        return parse_daily_times(times)
    output: set[tuple[int, int]] = set()
    try:
        iterator = list(times)
    except TypeError:
        return []
    for item in iterator:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            try:
                hour, minute = int(item[0]), int(item[1])
            except (TypeError, ValueError):
                continue
            if 0 <= hour < 24 and 0 <= minute < 60:
                output.add((hour, minute))
        else:
            output.update(parse_daily_times(str(item)))
    return sorted(output)[:MAX_DAILY_TIMES]


def format_daily_time(hour: int, minute: int) -> str:
    return f"{int(hour):02d}:{int(minute):02d}"


def format_daily_times(times: Any) -> list[str]:
    """Return ``["HH:MM", ...]`` for parsed times (sorted, unique, max 8)."""
    return [format_daily_time(h, m) for h, m in _coerce_times(times)]


def slot_key(when: Any, hour: int, minute: int) -> str:
    """Local schedule slot key: ``YYYY-MM-DD HH:MM``."""
    return _as_datetime(when).strftime("%Y-%m-%d") + f" {format_daily_time(hour, minute)}"


def parse_slot_key(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not _SLOT_RE.match(text):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def due_slots(
    now: Any,
    times: Any,
    catch_up_minutes: int = DEFAULT_CATCH_UP_MINUTES,
    done_slots: Iterable[str] | None = None,
) -> list[str]:
    """Return today's due slot keys (ascending) within the catch-up window.

    A slot is due when its scheduled local datetime is not in the future and
    ``now - scheduled <= catch_up_minutes``.  Slots already in ``done_slots``
    are excluded.  Today only: daily times are not carried across midnight.
    """
    now_dt = _as_datetime(now)
    try:
        catch_up = max(0, int(catch_up_minutes))
    except (TypeError, ValueError):
        catch_up = DEFAULT_CATCH_UP_MINUTES
    done = {str(item) for item in (done_slots or [])}
    due: list[str] = []
    for hour, minute in _coerce_times(times):
        scheduled = now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if scheduled > now_dt:
            continue
        age_seconds = (now_dt - scheduled).total_seconds()
        if age_seconds > catch_up * 60:
            continue
        key = scheduled.strftime("%Y-%m-%d %H:%M")
        if key not in done:
            due.append(key)
    return sorted(due)


def plan_due_slots(
    now: Any,
    times: Any,
    catch_up_minutes: int = DEFAULT_CATCH_UP_MINUTES,
    done_slots: Iterable[str] | None = None,
    max_per_day: int | None = None,
    auto_today_count: int = 0,
) -> dict[str, Any]:
    """Pick at most one due slot; earlier due slots are returned as ``skipped``.

    Returns ``{"due": [...], "chosen": slot|None, "skipped": [...],
    "limit_reached": bool}``.  When the daily limit is reached nothing is
    chosen and no due slot is marked (the caller simply does not publish).
    """
    due = due_slots(now, times, catch_up_minutes, done_slots)
    limit_reached = False
    if max_per_day is not None:
        try:
            limit = int(max_per_day)
        except (TypeError, ValueError):
            limit = DEFAULT_MAX_PER_DAY
        try:
            count = int(auto_today_count or 0)
        except (TypeError, ValueError):
            count = 0
        if count >= limit:
            limit_reached = True
    if not due:
        return {"due": [], "chosen": None, "skipped": [], "limit_reached": limit_reached}
    if limit_reached:
        return {"due": due, "chosen": None, "skipped": [], "limit_reached": True}
    return {
        "due": due,
        "chosen": due[-1],
        "skipped": due[:-1],
        "limit_reached": False,
    }


def count_auto_posts_today(state: Mapping[str, Any] | None, now: Any) -> int:
    """Count successful *auto* Moments posts whose publish time is today."""
    now_dt = _as_datetime(now)
    target_date = now_dt.date()
    count = 0
    for post in (state or {}).get("recent_posts") or []:
        if not isinstance(post, Mapping):
            continue
        if str(post.get("source") or "auto") != "auto":
            continue
        try:
            posted_at = datetime.fromtimestamp(float(post.get("time") or 0))
        except (TypeError, ValueError, OSError, OverflowError):
            continue
        if posted_at.date() == target_date:
            count += 1
    return count


def recent_post_texts(state: Mapping[str, Any] | None, limit: int = 5) -> list[str]:
    """Return up to ``limit`` most recent published texts (oldest -> newest)."""
    posts = [p for p in ((state or {}).get("recent_posts") or []) if isinstance(p, Mapping)]
    try:
        count = max(0, int(limit))
    except (TypeError, ValueError):
        count = 5
    texts: list[str] = []
    for post in posts[-count:]:
        text = str(post.get("text") or "").strip()
        if text:
            texts.append(text)
    return texts


# --------------------------------------------------------------------------- state


def default_state(now: Any = None) -> dict[str, Any]:
    return {
        "version": 1,
        "slots_done": [],
        "recent_posts": [],
        "last_post_at": 0.0,
        "last_post_text": "",
        "last_error": "",
        "last_error_at": 0.0,
        "processed_triggers": [],
        "trigger_in_progress": None,
    }


def _normalize_trigger_id(trigger_id: Any) -> str:
    return str(trigger_id or "").strip()


def normalize_state(state: Mapping[str, Any] | None, now: Any = None) -> dict[str, Any]:
    """Return a normalized/pruned copy of a Moments state mapping.

    * ``slots_done`` is sorted/unique and entries older than 14 days are dropped.
    * ``recent_posts`` keeps at most 20 posts and drops posts older than 14 days.
    * ``processed_triggers`` is a bounded list (latest 100).
    """
    now_epoch = _as_epoch(now)
    now_dt = _as_datetime(now)
    cutoff_date = now_dt.date() - timedelta(days=KEEP_DAYS)
    cutoff_epoch = now_epoch - KEEP_DAYS * 86400

    src: Mapping[str, Any] = state if isinstance(state, Mapping) else {}
    result = default_state(now)

    try:
        result["version"] = int(src.get("version") or 1)
    except (TypeError, ValueError):
        result["version"] = 1

    done: set[str] = set()
    for item in src.get("slots_done") or []:
        text = str(item or "").strip()
        parsed = parse_slot_key(text)
        if parsed is None or parsed.date() < cutoff_date:
            continue
        done.add(text)
    result["slots_done"] = sorted(done)

    posts: list[dict[str, Any]] = []
    for item in src.get("recent_posts") or []:
        if not isinstance(item, Mapping):
            continue
        try:
            when_epoch = float(item.get("time") or 0)
        except (TypeError, ValueError):
            continue
        if when_epoch < cutoff_epoch:
            continue
        source = str(item.get("source") or "auto").strip().lower()
        if source not in ("auto", "trigger"):
            source = "auto"
        posts.append(
            {
                "time": when_epoch,
                "slot": str(item.get("slot") or ""),
                "text": str(item.get("text") or ""),
                "privacy": normalize_privacy(item.get("privacy"), DEFAULT_PRIVACY),
                "image": str(item.get("image") or ""),
                "source": source,
            }
        )
    posts.sort(key=lambda p: float(p.get("time") or 0))
    result["recent_posts"] = posts[-MAX_RECENT_POSTS:]

    def _num(key: str) -> float:
        try:
            return float(src.get(key) or 0)
        except (TypeError, ValueError):
            return 0.0

    result["last_post_at"] = _num("last_post_at")
    result["last_post_text"] = str(src.get("last_post_text") or "")
    result["last_error"] = str(src.get("last_error") or "")
    result["last_error_at"] = _num("last_error_at")

    processed_src = src.get("processed_triggers") or []
    processed: list[str] = []
    if isinstance(processed_src, Mapping):
        ordered = sorted(
            processed_src.items(),
            key=lambda kv: float(kv[1] or 0) if str(kv[1] or "").replace(".", "", 1).isdigit() else 0.0,
        )
        processed = [_normalize_trigger_id(k) for k, _ in ordered if _normalize_trigger_id(k)]
    elif isinstance(processed_src, (list, tuple, set)):
        processed = [_normalize_trigger_id(item) for item in processed_src if _normalize_trigger_id(item)]
    # unique while preserving the order (oldest -> newest, matching append order)
    deduped: list[str] = []
    for trigger_id in processed:
        if trigger_id not in deduped:
            deduped.append(trigger_id)
    result["processed_triggers"] = deduped[-MAX_PROCESSED_TRIGGERS:]

    ip = src.get("trigger_in_progress")
    if isinstance(ip, Mapping):
        ip_id = _normalize_trigger_id(ip.get("id"))
        if ip_id:
            mode = str(ip.get("mode") or "auto").strip().lower()
            if mode not in ("auto", "private"):
                mode = "auto"
            result["trigger_in_progress"] = {
                "id": ip_id,
                "mode": mode,
                "started_at": _as_epoch(ip.get("started_at") or now_epoch),
            }
    elif isinstance(ip, str) and ip.strip():
        result["trigger_in_progress"] = {
            "id": ip.strip(),
            "mode": "auto",
            "started_at": now_epoch,
        }
    return result


def prune_state(state: Mapping[str, Any] | None, now: Any = None) -> dict[str, Any]:
    """Alias for :func:`normalize_state` (prunes old slots/posts)."""
    return normalize_state(state, now)


@contextlib.contextmanager
def _locked_file(path: Path):
    path = Path(path)
    lock_path = path.with_name(path.name + ".lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    with _PROCESS_STATE_LOCK:
        if FileLock is None:
            yield
            return
        with FileLock(str(lock_path), timeout=10):
            yield


def _atomic_write_json(path: Path | str, payload: Mapping[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp_name, target)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass


def _read_json(path: Path | str) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError, TypeError):
        return None


def load_state(path: Path | str, now: Any = None) -> dict[str, Any]:
    """Load ``moments_state.json`` safely; missing/corrupt file -> default state."""
    target = Path(path)
    with _locked_file(target):
        data = _read_json(target)
    return normalize_state(data if isinstance(data, Mapping) else None, now)


def save_state(path: Path | str, state: Mapping[str, Any], now: Any = None) -> dict[str, Any]:
    """Atomically save a normalized state under an inter-process file lock."""
    target = Path(path)
    normalized = normalize_state(state, now)
    with _locked_file(target):
        _atomic_write_json(target, normalized)
    return normalized


def is_trigger_processed(state: Mapping[str, Any] | None, trigger_id: Any) -> bool:
    tid = _normalize_trigger_id(trigger_id)
    return bool(tid and tid in ((state or {}).get("processed_triggers") or []))


def mark_trigger_processed(state: dict[str, Any], trigger_id: Any) -> bool:
    """Add *trigger_id* to the bounded processed list; return True if newly added."""
    tid = _normalize_trigger_id(trigger_id)
    if not tid:
        return False
    processed = list(state.get("processed_triggers") or [])
    newly = tid not in processed
    if newly:
        processed.append(tid)
    state["processed_triggers"] = processed[-MAX_PROCESSED_TRIGGERS:]
    return newly


def recover_trigger_in_progress(state: dict[str, Any]) -> str | None:
    """Recover an interrupted trigger: mark it processed (never republish) and clear.

    Called on scheduler tick / startup.  Because a crash may have happened after
    PublishMoment was clicked, the safe choice is to treat the interrupted
    trigger as done/uncertain.
    """
    ip = state.get("trigger_in_progress")
    trigger_id = ""
    if isinstance(ip, Mapping):
        trigger_id = _normalize_trigger_id(ip.get("id"))
    elif isinstance(ip, str):
        trigger_id = ip.strip()
    if not trigger_id:
        state["trigger_in_progress"] = None
        return None
    mark_trigger_processed(state, trigger_id)
    state["trigger_in_progress"] = None
    return trigger_id


# --------------------------------------------------------------------------- trigger file


def parse_trigger(data: Any) -> dict[str, Any] | None:
    """Validate trigger structure (without freshness check)."""
    if not isinstance(data, Mapping):
        return None
    trigger_id = _normalize_trigger_id(data.get("id"))
    if not trigger_id:
        return None
    mode = str(data.get("mode") or "auto").strip().lower()
    if mode not in ("auto", "private"):
        return None
    try:
        created_at = float(data.get("created_at"))
    except (TypeError, ValueError):
        return None
    if created_at <= 0:
        return None
    return {"id": trigger_id, "mode": mode, "created_at": created_at}


def trigger_is_fresh(trigger: Mapping[str, Any] | None, now: Any = None, ttl: int = TRIGGER_TTL_SECONDS) -> bool:
    if not isinstance(trigger, Mapping):
        return False
    try:
        created_at = float(trigger.get("created_at"))
        ttl_value = float(ttl)
    except (TypeError, ValueError):
        return False
    age = _as_epoch(now) - created_at
    return -TRIGGER_MAX_CLOCK_SKEW_SECONDS <= age <= ttl_value


def read_trigger(path: Path | str, now: Any = None) -> dict[str, Any] | None:
    """Read/validate a fresh manual trigger (<=600s); otherwise return None."""
    target = Path(path)
    with _locked_file(target):
        raw = _read_json(target)
    trigger = parse_trigger(raw)
    if trigger is None or not trigger_is_fresh(trigger, now):
        return None
    return trigger


def write_trigger(
    path: Path | str,
    mode: str = "auto",
    trigger_id: str | None = None,
    created_at: Any = None,
) -> dict[str, Any]:
    """Atomically write a trigger file (used by UI/tests)."""
    mode_value = str(mode or "auto").strip().lower()
    if mode_value not in ("auto", "private"):
        raise ValueError("mode must be 'auto' or 'private'")
    target = Path(path)
    payload = {
        "id": _normalize_trigger_id(trigger_id) or uuid.uuid4().hex,
        "mode": mode_value,
        "created_at": _as_epoch(created_at),
    }
    with _locked_file(target):
        _atomic_write_json(target, payload)
    return payload


def clear_trigger(path: Path | str, expected_id: Any = None) -> bool:
    """Delete the trigger file; with ``expected_id`` only if the id still matches.

    Returns True when the file is absent/removed, False when a different valid
    trigger replaced it (leave the new one for the next tick).
    """
    target = Path(path)
    expected = _normalize_trigger_id(expected_id)
    with _locked_file(target):
        if expected:
            raw = _read_json(target)
            if not isinstance(raw, Mapping):
                return False if target.exists() else True
            current_id = _normalize_trigger_id(raw.get("id"))
            if current_id and current_id != expected:
                return False
        try:
            target.unlink()
            return True
        except FileNotFoundError:
            return True
        except OSError:
            return False


# --------------------------------------------------------------------------- prompt / text


def normalize_privacy(value: Any, default: str = DEFAULT_PRIVACY) -> str:
    text = str(value or "").strip()
    if text in VALID_PRIVACIES:
        return text
    lowered = text.lower()
    if lowered in ("public", "公开", "friends", "所有朋友可见"):
        return PRIVACY_PUBLIC
    if lowered in ("private", "self", "仅自己可见", "私密", "onlyme"):
        return PRIVACY_PRIVATE
    fallback = str(default or DEFAULT_PRIVACY).strip()
    return fallback if fallback in VALID_PRIVACIES else PRIVACY_PUBLIC


def build_moment_prompt(
    configured_prompt: Any,
    now: Any,
    recent_texts: Iterable[str] | None = None,
    *,
    life_context: Any = "",
    global_memory: Any = "",
) -> list[dict[str, str]]:
    """Build DeepSeek chat messages for a new Moments post.

    ``life_context`` / ``global_memory`` are optional extension points for
    task-22 (shared life state + global memory); empty values keep the prompt
    minimal.  Recent post texts are included to reduce repetition.
    """
    system_prompt = str(configured_prompt or "").strip() or DEFAULT_MOMENTS_PROMPT
    now_dt = _as_datetime(now)
    weekday = "一二三四五六日"[now_dt.weekday()]
    lines = [f"现在是 {now_dt:%Y-%m-%d %H:%M}（星期{weekday}）。请写一条新的朋友圈正文。"]
    recent = [str(text).strip() for text in (recent_texts or []) if str(text).strip()]
    if recent:
        lines.append("最近已经发过的朋友圈（不要重复或明显雷同）：")
        for text in recent[-5:]:
            lines.append(f"- {text[:500]}")
    else:
        lines.append("最近还没有发布过朋友圈，可以自由创作。")
    life_text = str(life_context or "").strip()
    if life_text:
        lines.append("【当前生活状态】")
        lines.append(life_text[:2000])
    memory_text = str(global_memory or "").strip()
    if memory_text:
        lines.append("【长期记忆（供保持人设与前后一致参考）】")
        lines.append(memory_text[:3000])
    lines.append("只输出朋友圈正文，不要输出解释、引号、标题或话题标签。")
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n".join(lines)},
    ]


def _strip_outer_quotes(text: str) -> str:
    changed = True
    while changed and len(text) >= 2:
        changed = False
        for left, right in _QUOTE_PAIRS:
            if text.startswith(left) and text.endswith(right) and len(text) >= len(left) + len(right):
                text = text[len(left): -len(right)].strip()
                changed = True
                break
    return text


def clean_moment_text(raw: Any) -> str:
    """Clean model output: quotes, ``文案：`` label, code fences, whitespace.

    Returns ``""`` when nothing remains (caller must reject/retry); output is
    capped at 1500 characters.
    """
    if raw is None:
        return ""
    text = str(raw).replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    for _ in range(4):
        before = text
        # Markdown code fence wrapping (also after stripping a "文案：" label)
        text = re.sub(r"^\s*```[a-zA-Z0-9_-]*\s*\n?", "", text)
        text = re.sub(r"\n?```\s*$", "", text).strip()
        text = _strip_outer_quotes(text)
        text = _LABEL_RE.sub("", text, count=1).strip()
        text = _strip_outer_quotes(text)
        if text == before:
            break
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return ""
    if len(text) > MAX_MOMENT_TEXT_LENGTH:
        text = text[:MAX_MOMENT_TEXT_LENGTH].rstrip()
    return text
