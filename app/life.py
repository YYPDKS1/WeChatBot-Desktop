# -*- coding: utf-8 -*-
"""模拟日常生活状态（4.6.0，"活人感"）。

角色每天有一份贴合人设的生活计划（作息、活动、心情、地点）和几件当天的小事；
所有聊天、主动消息和朋友圈共用同一份状态，让角色在不同聊天里表现出一致的
"今天在做什么、心情如何、刚刚发生了什么"。

本模块是纯后端工具，不依赖 UI、不直接调用网络：
:func:`build_life_plan_messages` 生成给 DeepSeek 的提示词，
:func:`get_current_life` 通过可注入的 ``llm_call``（接收 messages，返回文本）生成
当日计划并在无 AI/失败时回退到内置的真实生活模板；:func:`format_life_for_prompt`
把状态格式化成系统提示片段。

文件格式（version 1，本地时间）::

    {
      "version": 1,
      "date": "2026-12-18",
      "persona": "……",
      "plan": [
        {"start": "00:00", "end": "07:00", "activity": "睡觉",
         "mood": "睡得正香", "location": "卧室"}
      ],
      "events": [{"time": "07:40", "text": "早餐吃了一个热乎的包子"}],
      "current": {"start": "12:00", "end": "13:30", "activity": "吃午饭、午休",
                  "mood": "放松", "location": "食堂", "event": {"time": "12:30",
                  "text": "……", "recent": true}},
      "generated_at": 1700000000,
      "updated_at": 1700000000
    }

设置页面只读取 ``current.activity`` 与文件是否存在；Bot 通过 :func:`get_current_life`
与 :func:`format_life_for_prompt` 接入。读写使用原子替换 + 进程内锁 + 跨进程文件锁，
缺失/损坏/类型错误的文件会容错为空状态。
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping

from app import paths

logger = logging.getLogger(__name__)

try:  # filelock 是项目依赖；缺失时降级为进程内锁
    from filelock import FileLock
except Exception:  # pragma: no cover - 正常环境已安装
    FileLock = None  # type: ignore[assignment]

LIFE_FILENAME = "life_state.json"
LIFE_VERSION = 1
RECENT_EVENT_MINUTES = 180  # 3 小时内发生的小事标记为 recent
WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")

_PROCESS_LOCK = threading.RLock()
_HHMM_RE = re.compile(r"^(\d{1,2})[:：](\d{2})$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")

# 没有任何时间段覆盖当前时间时的兜底状态（例如计划有缺口/异常）。
_SLEEP_FALLBACK: dict[str, str] = {
    "start": "00:00",
    "end": "07:00",
    "activity": "睡觉",
    "mood": "睡得正香",
    "location": "卧室",
}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _resolve_path(path: Path | str | None = None) -> Path:
    if path is None:
        return paths.data_dir() / LIFE_FILENAME
    return Path(path).expanduser()


@contextlib.contextmanager
def _locked_file(path: Path):
    target = Path(path)
    lock_path = target.with_name(target.name + ".lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    with _PROCESS_LOCK:
        if FileLock is None:
            yield
            return
        with FileLock(str(lock_path), timeout=10):
            yield


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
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


def _read_json(path: Path) -> Any:
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError, TypeError):
        return None


def _normalize_whitespace(value: Any) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = text.replace("\ufeff", "").replace("\u200b", "")
    return re.sub(r"\s+", " ", text).strip()


def _as_datetime(value: Any = None) -> datetime:
    """把 None/datetime/date/epoch/ISO 字符串统一成本地 naive ``datetime``。"""
    if value is None:
        return datetime.now()
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            try:
                return value.astimezone().replace(tzinfo=None)
            except Exception:
                return value.replace(tzinfo=None)
        return value
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value))
        except (OverflowError, OSError, ValueError):
            return datetime.now()
    text = str(value).strip()
    if text:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone().replace(tzinfo=None)
            return parsed
        except Exception:
            pass
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
    return datetime.now()


def _to_epoch(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        if isinstance(value, (int, float)):
            number = float(value)
        else:
            text = str(value).strip()
            if not text:
                return default
            number = float(text)
        if number != number or number < 0:
            return default
        return int(number)
    except (TypeError, ValueError, OverflowError):
        return default


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    match = _DATE_RE.match(text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _normalize_date(value: Any) -> str:
    parsed = _parse_date(value)
    return parsed.strftime("%Y-%m-%d") if parsed else ""


def _weekday_name(when: datetime) -> str:
    return WEEKDAYS[when.weekday()]


def _weekday_text(weekday: Any, date_text: Any = "") -> str:
    if isinstance(weekday, bool):
        weekday = None
    if isinstance(weekday, int):
        return WEEKDAYS[weekday] if 0 <= weekday <= 6 else str(weekday)
    text = _normalize_whitespace(weekday)
    if text:
        return text
    parsed = _parse_date(date_text)
    return WEEKDAYS[parsed.weekday()] if parsed else ""


# ---------------------------------------------------------------------------
# 时间与生活块解析
# ---------------------------------------------------------------------------
def _parse_hhmm(value: Any, *, allow_24: bool = False) -> tuple[int, int] | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().replace("：", ":")
    match = _HHMM_RE.match(text)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    if minute < 0 or minute > 59:
        return None
    if hour == 24:
        if allow_24 and minute == 0:
            return (24, 0)
        return None
    if 0 <= hour < 24:
        return (hour, minute)
    return None


def _format_hhmm(value: tuple[int, int]) -> str:
    return f"{value[0]:02d}:{value[1]:02d}"


def _minutes(value: tuple[int, int]) -> int:
    return value[0] * 60 + value[1]


def _normalize_hhmm(value: Any, *, allow_24: bool = False) -> str:
    parsed = _parse_hhmm(value, allow_24=allow_24)
    return _format_hhmm(parsed) if parsed is not None else ""


def _normalize_block(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, Mapping):
        return None
    start = _parse_hhmm(raw.get("start", raw.get("from")), allow_24=False)
    end = _parse_hhmm(raw.get("end", raw.get("to")), allow_24=True)
    if start is None or end is None:
        return None
    if start == end:
        return None
    activity = _normalize_whitespace(
        raw.get("activity")
        if raw.get("activity") is not None
        else (raw.get("what") or raw.get("title") or "")
    )
    if not activity:
        return None
    mood = _normalize_whitespace(raw.get("mood") or "")
    location = _normalize_whitespace(
        raw.get("location") if raw.get("location") is not None else (raw.get("place") or "")
    )
    return {
        "start": _format_hhmm(start),
        "end": _format_hhmm(end),
        "activity": activity,
        "mood": mood,
        "location": location,
    }


def _normalize_blocks(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, (list, tuple)):
        return []
    blocks: list[dict[str, str]] = []
    for item in value:
        block = _normalize_block(item)
        if block is not None:
            blocks.append(block)
    blocks.sort(key=lambda b: (_minutes(_parse_hhmm(b["start"]) or (0, 0)), b["end"]))
    return blocks


def _normalize_events(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, (list, tuple)):
        return []
    events: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        when = _parse_hhmm(item.get("time", item.get("at")), allow_24=False)
        if when is None:
            continue
        text = _normalize_whitespace(
            item.get("text")
            if item.get("text") is not None
            else (item.get("event") or item.get("content") or "")
        )
        if not text:
            continue
        events.append({"time": _format_hhmm(when), "text": text})
    events.sort(key=lambda e: _minutes(_parse_hhmm(e["time"]) or (0, 0)))
    return events


def _normalize_current_event(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        text = _normalize_whitespace(
            value.get("text") if value.get("text") is not None else (value.get("event") or "")
        )
        if not text:
            return None
        when = _normalize_hhmm(value.get("time"), allow_24=False)
        event: dict[str, Any] = {"time": when, "text": text}
        if "recent" in value:
            event["recent"] = bool(value.get("recent"))
        return event
    if isinstance(value, str):
        text = _normalize_whitespace(value)
        return {"time": "", "text": text} if text else None
    return None


def _normalize_current(value: Any) -> dict[str, Any]:
    """规范化 ``current``（block + event）；允许手工状态的 block 缺少 start/end。"""
    if not isinstance(value, Mapping):
        return {}
    block = _normalize_block(value)
    if block is None:
        activity = _normalize_whitespace(value.get("activity") or "")
        if not activity:
            return {}
        block = {
            "start": _normalize_hhmm(value.get("start"), allow_24=False),
            "end": _normalize_hhmm(value.get("end"), allow_24=True),
            "activity": activity,
            "mood": _normalize_whitespace(value.get("mood") or ""),
            "location": _normalize_whitespace(value.get("location") or ""),
        }
    current: dict[str, Any] = dict(block)
    current["event"] = _normalize_current_event(value.get("event"))
    return current


# ---------------------------------------------------------------------------
# 状态读写
# ---------------------------------------------------------------------------
def default_life_state() -> dict[str, Any]:
    """空生活状态（尚未生成计划）。"""
    return {
        "version": LIFE_VERSION,
        "date": "",
        "persona": "",
        "plan": [],
        "events": [],
        "current": {},
        "generated_at": 0,
        "updated_at": 0,
    }


def default_state() -> dict[str, Any]:
    """别名：空生活状态。"""
    return default_life_state()


def _normalize_state(
    raw: Any,
    *,
    for_save: bool = False,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    now = int(time.time()) if now_epoch is None else int(now_epoch)
    source: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    plan = _normalize_blocks(
        source.get("plan") if source.get("plan") is not None else source.get("blocks")
    )
    events = _normalize_events(source.get("events"))
    current = _normalize_current(source.get("current"))
    generated_at = _to_epoch(source.get("generated_at"), 0)
    updated_at = _to_epoch(source.get("updated_at"), 0)
    if for_save:
        if generated_at <= 0:
            generated_at = now
        if updated_at <= 0:
            updated_at = max(generated_at, now)
    else:
        if generated_at <= 0 and updated_at > 0:
            generated_at = updated_at
        if updated_at <= 0 and generated_at > 0:
            updated_at = generated_at
    return {
        "version": LIFE_VERSION,
        "date": _normalize_date(source.get("date")),
        "persona": str(source.get("persona") or "").strip(),
        "plan": plan,
        "events": events,
        "current": current,
        "generated_at": generated_at,
        "updated_at": updated_at,
    }


def _load_state_from_disk(target: Path) -> dict[str, Any]:
    return _normalize_state(_read_json(target), for_save=False)


def load_life_state(path: Path | str | None = None) -> dict[str, Any]:
    """加载生活状态；缺失/损坏/类型错误时容错为空状态，不抛异常、不修改磁盘。"""
    return _load_state_from_disk(_resolve_path(path))


def save_life_state(
    state: Mapping[str, Any] | Any, path: Path | str | None = None
) -> dict[str, Any]:
    """原子保存生活状态并返回实际写入的规范化状态。

    会补齐版本号/缺失字段/缺失时间戳；保留显式提供的正数 ``generated_at`` /
    ``updated_at``。非对象输入按空状态保存。
    """
    target = _resolve_path(path)
    normalized = _normalize_state(state, for_save=True)
    with _locked_file(target):
        _atomic_write_json(target, normalized)
    return normalized


# ---------------------------------------------------------------------------
# 默认生活计划与提示词
# ---------------------------------------------------------------------------
def default_daily_plan(
    now: Any = None, *, date: Any = None
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """无 AI 时的真实生活模板（年轻学生/上班族的普通一天）。

    返回 ``(plan, events)``：10 个首尾相接的时间段覆盖 00:00–24:00，含睡觉、早餐、
    通勤、上课/工作、午饭、下午学习/工作、晚饭散步、晚间自由时间、洗漱与睡觉；
    4 件当天的小事。``now`` / ``date`` 仅用于兼容调用（当前模板固定，保证确定性）。
    """
    _ = _as_datetime(date if date is not None else now)
    plan = [
        {"start": "00:00", "end": "07:00", "activity": "睡觉", "mood": "睡得正香", "location": "卧室"},
        {"start": "07:00", "end": "08:00", "activity": "起床、洗漱、吃早餐", "mood": "还有点困，但慢慢清醒了", "location": "家里"},
        {"start": "08:00", "end": "09:00", "activity": "通勤/去学校", "mood": "平静，带着一点期待", "location": "地铁上"},
        {"start": "09:00", "end": "12:00", "activity": "上课/工作", "mood": "认真专注", "location": "教室/办公室"},
        {"start": "12:00", "end": "13:30", "activity": "吃午饭、午休", "mood": "放松", "location": "食堂/附近的小店"},
        {"start": "13:30", "end": "17:30", "activity": "下午学习/工作", "mood": "有点累，但还算充实", "location": "图书馆/工位"},
        {"start": "17:30", "end": "19:00", "activity": "晚饭后散步", "mood": "松弛下来", "location": "回家的路上/小区附近"},
        {"start": "19:00", "end": "22:00", "activity": "晚上自由时间（洗澡、看书/追剧）", "mood": "轻松惬意", "location": "家里"},
        {"start": "22:00", "end": "23:00", "activity": "洗漱、准备休息", "mood": "渐渐安静下来", "location": "卧室"},
        {"start": "23:00", "end": "24:00", "activity": "睡觉", "mood": "睡得安稳", "location": "卧室"},
    ]
    events = [
        {"time": "07:40", "text": "早餐吃了一个热乎的包子，豆浆有点烫"},
        {"time": "10:20", "text": "课间/工作间隙伸了个懒腰，窗外阳光不错"},
        {"time": "12:30", "text": "午饭吃了西红柿鸡蛋面，味道还不错"},
        {"time": "17:50", "text": "傍晚风有点凉，散步时看到天边晚霞很好看"},
    ]
    return [dict(block) for block in plan], [dict(event) for event in events]


def _format_previous(previous: Any) -> str:
    """把上一次/前一天的安排格式化成提示词片段（用于保持连贯、避免完全重复）。"""
    if previous is None:
        return ""
    plan: list[dict[str, str]] = []
    events: list[dict[str, str]] = []
    extra_text = ""
    date_text = ""
    if isinstance(previous, Mapping):
        date_text = _normalize_date(previous.get("date") or "")
        plan = _normalize_blocks(
            previous.get("plan") if previous.get("plan") is not None else previous.get("blocks")
        )
        events = _normalize_events(previous.get("events"))
        if not plan and not events:
            extra_text = _normalize_whitespace(
                previous.get("summary") or previous.get("text") or ""
            )
    elif isinstance(previous, str):
        extra_text = _normalize_whitespace(previous)
    elif isinstance(previous, (list, tuple)):
        mappings = [item for item in previous if isinstance(item, Mapping)]
        texts = [item for item in previous if isinstance(item, str)]
        # 列表里可能同时/分别放着时间段（带 start/end）与小事（带 time/text）。
        plan = _normalize_blocks(mappings)
        events = _normalize_events(mappings)
        extra_text = "；".join(text for text in (_normalize_whitespace(t) for t in texts) if text)
    else:
        extra_text = _normalize_whitespace(previous)

    lines: list[str] = []
    for block in plan[:12]:
        detail = f"- {block['start']}-{block['end']} {block['activity']}"
        extras: list[str] = []
        if block.get("mood"):
            extras.append(f"心情：{block['mood']}")
        if block.get("location"):
            extras.append(f"地点：{block['location']}")
        if extras:
            detail += f"（{'；'.join(extras)}）"
        lines.append(detail)
    for event in events[:8]:
        lines.append(f"- 小事 {event['time']}：{event['text']}")
    if extra_text:
        lines.append(f"- {extra_text[:500]}")
    if not lines:
        return ""
    title = "上一次的生活安排"
    if date_text:
        title += f"（{date_text}）"
    return title + "（仅用于保持连贯和避免完全重复，不要照搬）：\n" + "\n".join(lines)


def build_life_plan_messages(
    persona_prompt: Any,
    date_str: Any,
    weekday: Any,
    previous: Any = None,
) -> list[dict[str, str]]:
    """构建让 DeepSeek 生成当日生活计划的 messages。

    返回 ``[system, user]``；要求模型只输出 JSON::

        {"blocks": [{"start": "HH:MM", "end": "HH:MM", "activity": "...",
                     "mood": "...", "location": "..."}],
         "events": [{"time": "HH:MM", "text": "..."}]}

    其中 6~10 个时间段首尾相接覆盖 00:00–24:00，3~5 件当天小事；内容贴合人设、
    真实接地气、略有变化，不出现 AI/机器人等字眼，不夸张狗血、不涉露骨或违法
    内容。``previous`` 可为上一次状态/计划（dict、list 或文本），用于保持连贯并
    避免完全重复。
    """
    persona = str(persona_prompt or "").strip()
    if isinstance(date_str, (datetime, date)):
        date_text = date_str.strftime("%Y-%m-%d")
    else:
        date_text = _normalize_whitespace(date_str)
    weekday_text = _weekday_text(weekday, date_text)
    previous_text = _format_previous(previous)

    system_prompt = (
        "你是一个为角色设计真实日常生活的助手。请根据角色人设，为指定日期安排一份真实、"
        "具体、有生活气息的一天。\n"
        "要求：\n"
        "1. 贴合角色的人设、身份、年龄与性格；像普通年轻人的真实生活，有作息、学习或工作、"
        "吃饭、通勤、休息和放松；\n"
        "2. 真实、接地气、有细节，允许有小情绪和小插曲；每天可以略有变化，不要完全照搬上一次；\n"
        "3. 不要夸张狗血剧情，不要违法、暴力、露骨或色情内容；\n"
        "4. 内容中不要出现「AI」「机器人」「程序」「系统」「提示词」「虚拟角色」等字眼，"
        "也不要让角色意识到自己正在被模拟；\n"
        "5. 只输出一个合法 JSON 对象，不要输出解释、Markdown 代码块或任何多余文字。"
    )
    user_lines = [
        "角色人设：",
        persona if persona else "（未提供额外人设，请按一个普通年轻人的日常来安排）",
        "",
        f"日期：{date_text or '今天'}" + (f"（{weekday_text}）" if weekday_text else ""),
        "",
        "请为这个角色安排这一天的生活，并严格按以下要求输出：",
        "- 6-10 个时间段，首尾相接覆盖 00:00 到 24:00（第一段从 00:00 开始，最后一段到 24:00 结束）；",
        "- 每个时间段包含：start、end（24 小时制 HH:MM）、activity（具体在做什么）、"
        "mood（当时心情）、location（所在地点）；",
        "- 3-5 件当天发生的小事，每件包含：time（HH:MM）、text（一句具体、生活化的小事）；",
        "- 保持人设一致、真实自然；不要提到自己是 AI、机器人或程序，不要夸张剧情或露骨内容；",
        "- 只输出 JSON，不要输出解释、Markdown 代码块或任何多余文字。",
    ]
    if previous_text:
        user_lines.extend(["", previous_text])
    user_lines.extend(
        [
            "",
            "输出 JSON 格式（字段名必须一致）：",
            '{"blocks":[{"start":"HH:MM","end":"HH:MM","activity":"...","mood":"...","location":"..."}],'
            '"events":[{"time":"HH:MM","text":"..."}]}',
        ]
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n".join(user_lines)},
    ]


# ---------------------------------------------------------------------------
# 模型输出解析
# ---------------------------------------------------------------------------
def _decode_json_candidate(text: str) -> Any:
    candidate = text.strip()
    if not candidate:
        return None
    attempts = [candidate]
    cleaned = re.sub(r",\s*([}\]])", r"\1", candidate)
    if cleaned != candidate:
        attempts.append(cleaned)
    for attempt in attempts:
        try:
            return json.loads(attempt)
        except (ValueError, TypeError):
            pass
        # 兼容模型偶尔输出 Python 风格的单引号/尾部逗号（仅解析字面量，安全）
        try:
            import ast

            value = ast.literal_eval(attempt)
            if isinstance(value, (dict, list)):
                return value
        except (ValueError, SyntaxError, TypeError, MemoryError):
            pass
    return None


def _extract_json_value(raw: str) -> Any:
    text = str(raw or "").replace("\ufeff", "").strip()
    if not text:
        return None
    for match in re.finditer(r"```(?:json|JSON)?\s*(.*?)```", text, re.DOTALL):
        value = _decode_json_candidate(match.group(1))
        if value is not None:
            return value
    value = _decode_json_candidate(text)
    if value is not None:
        return value
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char not in "[{":
            continue
        try:
            value, _end = decoder.raw_decode(text, index)
        except (ValueError, TypeError):
            continue
        if isinstance(value, (dict, list)):
            return value
    return None


def parse_life_plan(text: Any) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """容错解析模型输出的当日计划，返回 ``(plan, events)``。

    支持 JSON 对象（``blocks``/``plan`` + ``events``）、Markdown 代码块、前后带
    解释文字的 JSON、尾随逗号；对时间格式与字段做校验、排序并过滤非法条目。
    若没有有效时间段（解析失败/格式错误/少于 2 段）则回退到
    :func:`default_daily_plan`；若时间段有效但缺少有效小事，则使用默认小事补齐。
    """
    fallback_plan, fallback_events = default_daily_plan()
    if isinstance(text, Mapping):
        value: Any = text
    elif isinstance(text, (list, tuple)):
        value = list(text)
    else:
        value = _extract_json_value(str(text)) if text is not None else None
    if value is None:
        return fallback_plan, fallback_events

    blocks_raw: Any = []
    events_raw: Any = []
    if isinstance(value, Mapping):
        for key in ("blocks", "plan", "schedule"):
            if value.get(key) is not None:
                blocks_raw = value.get(key)
                break
        for key in ("events", "small_events", "moments"):
            if value.get(key) is not None:
                events_raw = value.get(key)
                break
    elif isinstance(value, list):
        blocks_raw = value
    blocks = _normalize_blocks(blocks_raw)
    events = _normalize_events(events_raw)
    if len(blocks) < 2:
        return fallback_plan, fallback_events
    if not events:
        events = fallback_events
    return blocks, events


# ---------------------------------------------------------------------------
# 当前状态计算
# ---------------------------------------------------------------------------
def _pick_block(plan: list[dict[str, str]], now_minutes: int) -> dict[str, str] | None:
    """选出覆盖 ``now_minutes`` 的时间段（支持跨午夜区间；重叠时取较晚开始者）。"""
    chosen: dict[str, str] | None = None
    for block in plan:
        start = _parse_hhmm(block.get("start"), allow_24=False)
        end = _parse_hhmm(block.get("end"), allow_24=True)
        if start is None or end is None:
            continue
        start_min = _minutes(start)
        end_min = _minutes(end)
        if start_min == end_min:
            continue
        if start_min < end_min:
            active = start_min <= now_minutes < end_min
        else:  # 跨午夜，例如 23:00-07:00
            active = now_minutes >= start_min or now_minutes < end_min
        if active:
            chosen = block
    return chosen


def _pick_event(
    events: list[dict[str, str]], now_minutes: int
) -> dict[str, Any] | None:
    """选出时间不晚于当前时刻的最近一件小事，并标记是否发生在 3 小时内。"""
    latest: dict[str, str] | None = None
    latest_minutes = -1
    for event in events:
        parsed = _parse_hhmm(event.get("time"), allow_24=False)
        if parsed is None:
            continue
        event_minutes = _minutes(parsed)
        if event_minutes <= now_minutes and event_minutes >= latest_minutes:
            latest = event
            latest_minutes = event_minutes
    if latest is None:
        return None
    return {
        "time": latest["time"],
        "text": latest["text"],
        "recent": (now_minutes - latest_minutes) <= RECENT_EVENT_MINUTES,
    }


def _current_for(
    plan: list[dict[str, str]],
    events: list[dict[str, str]],
    now_dt: datetime,
) -> dict[str, Any]:
    now_minutes = now_dt.hour * 60 + now_dt.minute
    block = _pick_block(plan, now_minutes)
    if block is None:
        block = dict(_SLEEP_FALLBACK)
    current: dict[str, Any] = {
        "start": block.get("start", ""),
        "end": block.get("end", ""),
        "activity": block.get("activity", ""),
        "mood": block.get("mood", ""),
        "location": block.get("location", ""),
        "event": _pick_event(events, now_minutes),
    }
    return current


def get_current_life(
    persona_prompt: str = "",
    llm_call: Any = None,
    now: Any = None,
    path: Path | str | None = None,
    force_new_plan: bool = False,
) -> dict[str, Any]:
    """获取（必要时生成）当天生活状态，并计算/保存当前时间段与最近小事。

    * ``path`` 默认 ``<data>/life_state.json``；
    * 若已有状态且 ``date`` 是今天、计划有效且 ``force_new_plan=False``，直接复用
      计划，不会调用 ``llm_call``；
    * 否则（首次、跨天、计划为空、``force_new_plan=True``）：
        - ``llm_call`` 可调用时，用 :func:`build_life_plan_messages` 构造 messages
          并调用 ``llm_call(messages)``，再用 :func:`parse_life_plan` 解析；
        - 未提供 ``llm_call``、调用抛异常或返回不可用内容时，回退到
          :func:`default_daily_plan`；
    * 当前状态 = 覆盖当前时间的时间段（支持跨午夜；没有覆盖时回退"睡觉"）+ 最近
      一件时间不晚于当前的小事（3 小时内标记 ``recent=True``）；
    * 结果原子写回文件并返回规范化状态。本函数不会抛 AI/网络异常。
    """
    target = _resolve_path(path)
    if now is None:
        # 与 time.time() 保持一致，便于调用方/测试统一控制时钟
        current_ts = time.time()
        try:
            now_dt = datetime.fromtimestamp(current_ts)
        except (OverflowError, OSError, ValueError):
            now_dt = datetime.now()
        now_epoch = int(now_dt.timestamp())
    else:
        now_dt = _as_datetime(now)
        now_epoch = int(now_dt.timestamp())
    today = now_dt.strftime("%Y-%m-%d")
    weekday_text = _weekday_name(now_dt)
    persona_text = str(persona_prompt or "").strip()

    with _locked_file(target):
        state = _load_state_from_disk(target)

    existing_plan = state.get("plan") or []
    need_new_plan = (
        bool(force_new_plan)
        or state.get("date") != today
        or not existing_plan
    )
    if need_new_plan:
        previous = state if (existing_plan or state.get("events")) else None
        prompt_persona = persona_text or state.get("persona") or ""
        messages = build_life_plan_messages(
            prompt_persona, today, weekday_text, previous=previous
        )
        plan: list[dict[str, str]] | None = None
        events: list[dict[str, str]] | None = None
        raw_text: Any = None
        if callable(llm_call):
            try:
                raw_text = llm_call(messages)
            except Exception as exc:
                logger.warning("生成每日生活计划失败，使用默认计划: %s", exc)
                raw_text = None
        if raw_text is not None:
            try:
                plan, events = parse_life_plan(raw_text)
            except Exception as exc:  # pragma: no cover - parse 本身很宽容
                logger.warning("解析每日生活计划失败，使用默认计划: %s", exc)
                plan, events = None, None
        if plan is None or events is None:
            plan, events = default_daily_plan(now_dt)
        state["plan"] = plan
        state["events"] = events
        state["date"] = today
        state["generated_at"] = now_epoch

    if persona_text:
        state["persona"] = persona_text
    state["version"] = LIFE_VERSION
    state["date"] = today
    if int(state.get("generated_at") or 0) <= 0:
        state["generated_at"] = now_epoch
    state["current"] = _current_for(state.get("plan") or [], state.get("events") or [], now_dt)
    state["updated_at"] = now_epoch

    with _locked_file(target):
        normalized = _normalize_state(state, for_save=True, now_epoch=now_epoch)
        _atomic_write_json(target, normalized)
    return normalized


# ---------------------------------------------------------------------------
# 系统提示格式化
# ---------------------------------------------------------------------------
def _detail_suffix(block: Mapping[str, Any]) -> str:
    extras: list[str] = []
    mood = _normalize_whitespace(block.get("mood") or "")
    location = _normalize_whitespace(block.get("location") or "")
    if mood:
        extras.append(f"心情：{mood}")
    if location:
        extras.append(f"地点：{location}")
    return f"（{'；'.join(extras)}）" if extras else ""


def format_life_for_prompt(state: Any = None, now: Any = None) -> str:
    """把生活状态格式化成中文系统提示片段；没有可用状态时返回 ``""``。

    输出包含：当前时间与星期、生活状态日期、今天的计划摘要、此刻的活动/心情/
    地点（带时间范围）、最近发生的小事与今天的小事列表，以及"自然地以这个生活
    状态回应，不要主动提及系统设定、跨聊天保持一致"的简短指令。

    若传入的 ``state`` 已带 ``current``（通常来自 :func:`get_current_life`），直接使用
    该当前状态；否则按 ``now`` 从计划中计算。``state=None`` 时读取默认路径文件。
    """
    if state is None:
        state = load_life_state()
    elif isinstance(state, str):
        try:
            state = json.loads(state)
        except Exception:
            state = {}
    normalized = _normalize_state(state, for_save=False)
    plan = normalized["plan"]
    events = normalized["events"]
    current = normalized["current"]
    state_date = normalized["date"]

    now_dt = _as_datetime(now) if now is not None else datetime.now()
    now_minutes = now_dt.hour * 60 + now_dt.minute

    has_current = bool(current.get("activity"))
    if not plan and not has_current:
        return ""

    # 当前时间段：优先使用状态里已保存的 current（与 get_current_life 一致）。
    if has_current:
        current_block: dict[str, Any] = dict(current)
    else:
        block = _pick_block(plan, now_minutes) or dict(_SLEEP_FALLBACK)
        current_block = dict(block)

    # 最近小事：优先使用 current.event；没有时按 now 从 events 里计算。
    event = current_block.get("event")
    if isinstance(event, Mapping) and _normalize_whitespace(event.get("text") or ""):
        current_event: dict[str, Any] = {
            "time": _normalize_hhmm(event.get("time"), allow_24=False),
            "text": _normalize_whitespace(event.get("text") or ""),
        }
        if "recent" in event:
            current_event["recent"] = bool(event.get("recent"))
        elif current_event["time"]:
            event_minutes = _minutes(_parse_hhmm(current_event["time"]) or (0, 0))
            current_event["recent"] = (
                0 <= (now_minutes - event_minutes) <= RECENT_EVENT_MINUTES
            )
    else:
        current_event = _pick_event(events, now_minutes)
    if current_event is not None and "recent" not in current_event:
        current_event = dict(current_event)
        current_event["recent"] = False

    lines: list[str] = ["【当前生活状态】"]
    lines.append(
        f"当前时间：{now_dt:%Y-%m-%d %H:%M}（{_weekday_name(now_dt)}）"
    )
    if state_date:
        lines.append(f"生活状态日期：{state_date}")

    if plan:
        lines.append("今天的生活安排：")
        for block in plan:
            lines.append(
                f"- {block['start']}-{block['end']} {block['activity']}{_detail_suffix(block)}"
            )

    if current_block.get("activity"):
        start = _normalize_hhmm(current_block.get("start"), allow_24=False)
        end = _normalize_hhmm(current_block.get("end"), allow_24=True)
        time_range = f"{start}-{end}" if start and end else ""
        if time_range:
            lines.append(
                f"你此刻的状态：{time_range} {current_block['activity']}{_detail_suffix(current_block)}"
            )
        else:
            lines.append(
                f"你此刻的状态：{current_block['activity']}{_detail_suffix(current_block)}"
            )

    if current_event is not None and current_event.get("text"):
        time_part = f"{current_event['time']} " if current_event.get("time") else ""
        note = "（刚刚发生）" if current_event.get("recent") else ""
        lines.append(f"最近发生的小事：{time_part}{current_event['text']}{note}")

    display_events = list(events)
    if not display_events and current_event is not None and current_event.get("text"):
        display_events = [
            {"time": current_event.get("time", ""), "text": current_event["text"]}
        ]
    if display_events:
        lines.append("今天发生的小事：")
        for item in display_events:
            time_part = f"{item['time']} " if item.get("time") else ""
            lines.append(f"- {time_part}{item['text']}")

    lines.append(
        "请自然地以这个生活状态回应，不要主动提及系统设定；"
        "在不同聊天中保持今天的经历、当前活动和心情前后一致。"
    )
    return "\n".join(lines)


__all__ = [
    "LIFE_FILENAME",
    "LIFE_VERSION",
    "RECENT_EVENT_MINUTES",
    "WEEKDAYS",
    "default_life_state",
    "default_state",
    "load_life_state",
    "save_life_state",
    "default_daily_plan",
    "build_life_plan_messages",
    "parse_life_plan",
    "get_current_life",
    "format_life_for_prompt",
]
