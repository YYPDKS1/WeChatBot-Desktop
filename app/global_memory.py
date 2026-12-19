# -*- coding: utf-8 -*-
"""跨聊天全局记忆（4.6.0）。

功能定位
--------
Bot 可以定期把不同私聊/群聊里值得长期记住的人和事汇总成一份共享事实列表，
保存在 ``<data>/global_memory.json``，并在所有聊天的系统提示里注入；这样角色
不会"换个聊天就忘了"。

本模块是纯后端工具：不依赖 UI、不直接调用网络；DeepSeek 提示词构建与结果解析
由 :func:`build_extraction_messages` / :func:`parse_extracted_facts` 提供，调用方
（bot）负责在后台线程里发起请求。

文件格式（version 1）::

    {
      "version": 1,
      "facts": [
        {"id": "gm_...", "text": "...", "source": "chat-extract",
         "created_at": 1700000000, "updated_at": 1700000000, "importance": 5}
      ],
      "updated_at": 1700000000
    }

写入使用原子替换 + 进程内锁 + 跨进程文件锁；损坏/缺失/类型错误的文件会被容错
读取为空状态，不会让 Bot 崩溃。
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
import uuid
from pathlib import Path
from typing import Any, Iterable, Mapping

from app import paths

logger = logging.getLogger(__name__)

try:  # filelock 是项目依赖（app/config_store.py 等在用）；缺失时降级为进程内锁
    from filelock import FileLock
except Exception:  # pragma: no cover - 正常环境已安装
    FileLock = None  # type: ignore[assignment]

MEMORY_FILENAME = "global_memory.json"
MEMORY_VERSION = 1
DEFAULT_MAX_FACTS = 80
DEFAULT_IMPORTANCE = 5
MIN_IMPORTANCE = 1
MAX_IMPORTANCE = 10
OBSOLETE_FACT_PATTERNS = (
    "不愿用AI生成",
    "不愿用 AI 生成",
    "坚持自拍要自己拍",
    "自己拍不愿意用",
)

MAX_EXTRACTED_FACTS = 10
DEFAULT_MAX_CHARS = 1800
PROMPT_HEADER = "【全局记忆（跨聊天共享）】"

_PROCESS_LOCK = threading.RLock()

# 明显的敏感信息：密码/验证码/银行卡/身份证、常见英文凭据关键词、API Key 形态。
_SECRET_KEYWORD_RE = re.compile(
    r"(?:"
    r"密码|口令|验证码|校验码|动态码|支付密码|登录密码|"
    r"银行卡|信用卡|储蓄卡|卡号|身份证|证件号|护照号|"
    r"password|passwd|passcode|pin\s*code|pin码|cvv|安全码|"
    r"verification\s*code|verify\s*code|one[\s_-]*time\s*(?:code|password)|otp|"
    r"bank\s*card|credit\s*card|card\s*number|"
    r"id\s*card|identity\s*card|id\s*number|social\s*security|"
    r"api[\s_-]*key|access[\s_-]*token|secret[\s_-]*key|bearer\s+[A-Za-z0-9._-]{8,}"
    r")",
    re.IGNORECASE,
)
# 16~19 位连续/分组数字（银行卡、身份证等）与 18 位身份证（末位可为 X）。
_LONG_NUMBER_RE = re.compile(r"(?<!\d)(?:\d[ -]?){15,18}\d(?!\d)")
_ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_SK_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _resolve_path(path: Path | str | None = None) -> Path:
    if path is None:
        return paths.data_dir() / MEMORY_FILENAME
    return Path(path).expanduser()


@contextlib.contextmanager
def _locked_file(path: Path):
    """进程内 + 跨进程锁；FileLock 缺失时仅使用进程内 RLock。"""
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
    if isinstance(value, str):
        text = value.replace("\ufeff", "").replace("\u200b", "")
    else:
        text = str(value)
    return re.sub(r"\s+", " ", text).strip()


def _dedupe_key(text: Any) -> str:
    return _normalize_whitespace(text).casefold()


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
        if number != number or number < 0:  # NaN / negative epoch
            return default
        return int(number)
    except (TypeError, ValueError, OverflowError):
        return default


def _normalize_importance(value: Any, default: int = DEFAULT_IMPORTANCE) -> int:
    base = default if isinstance(default, int) and not isinstance(default, bool) else DEFAULT_IMPORTANCE
    base = max(MIN_IMPORTANCE, min(MAX_IMPORTANCE, base))
    if isinstance(value, bool) or value is None:
        return base
    try:
        if isinstance(value, (int, float)):
            number = int(float(value))
        else:
            text = str(value).strip()
            if not text:
                return base
            number = int(float(text))
    except (TypeError, ValueError, OverflowError):
        return base
    return max(MIN_IMPORTANCE, min(MAX_IMPORTANCE, number))


def _merge_sources(*sources: Any) -> str:
    """合并来源标记（逗号/分号分隔）并去重，保留首次出现顺序。"""
    tokens: list[str] = []
    seen: set[str] = set()
    for source in sources:
        if source is None:
            continue
        for part in re.split(r"[,;，；]+", str(source)):
            token = part.strip()
            if token and token.casefold() not in seen:
                seen.add(token.casefold())
                tokens.append(token)
    return ", ".join(tokens)


def _new_fact_id(used: set[str]) -> str:
    while True:
        candidate = f"gm_{uuid.uuid4().hex[:16]}"
        if candidate not in used:
            return candidate


def _looks_like_secret(text: Any) -> bool:
    """识别明显的密码/验证码/证件号/银行卡/API Key 等敏感内容。"""
    value = _normalize_whitespace(text)
    if not value:
        return False
    if _SECRET_KEYWORD_RE.search(value):
        return True
    if _LONG_NUMBER_RE.search(value) or _ID_CARD_RE.search(value):
        return True
    if _SK_KEY_RE.search(value):
        return True
    return False


# ---------------------------------------------------------------------------
# 状态规范化 / 读取 / 写入
# ---------------------------------------------------------------------------
def default_global_memory() -> dict[str, Any]:
    """空全局记忆状态。"""
    return {"version": MEMORY_VERSION, "facts": [], "updated_at": 0}


def default_state() -> dict[str, Any]:
    """别名：空全局记忆状态。"""
    return default_global_memory()


def _normalize_fact(
    raw: Mapping[str, Any], *, now_epoch: int, for_save: bool
) -> dict[str, Any] | None:
    text = _normalize_whitespace(
        raw.get("text")
        if raw.get("text") is not None
        else (raw.get("content") if raw.get("content") is not None else raw.get("fact"))
    )
    if not text:
        return None
    raw_id = raw.get("id")
    fact_id = str(raw_id).strip() if raw_id is not None and not isinstance(raw_id, bool) else ""
    source = str(raw.get("source") or "").strip()
    created_at = _to_epoch(raw.get("created_at"), 0)
    updated_at = _to_epoch(raw.get("updated_at"), 0)
    if for_save:
        if created_at <= 0:
            created_at = now_epoch
        if updated_at <= 0:
            updated_at = created_at
    else:
        if created_at <= 0 and updated_at > 0:
            created_at = updated_at
        if updated_at <= 0 and created_at > 0:
            updated_at = created_at
    importance = _normalize_importance(raw.get("importance"), DEFAULT_IMPORTANCE)
    return {
        "id": fact_id,
        "text": text,
        "source": source,
        "created_at": created_at,
        "updated_at": updated_at,
        "importance": importance,
    }


def _normalize_state(
    raw: Any,
    *,
    for_save: bool = False,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """返回严格符合 schema 的全局记忆状态（丢弃非法条目）。"""
    now = int(time.time()) if now_epoch is None else int(now_epoch)
    source: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    raw_facts = source.get("facts")
    facts: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    if isinstance(raw_facts, (list, tuple)):
        for item in raw_facts:
            if not isinstance(item, Mapping):
                continue
            fact = _normalize_fact(item, now_epoch=now, for_save=for_save)
            if fact is None:
                continue
            fact_id = fact["id"]
            if not fact_id or fact_id in used_ids:
                fact_id = _new_fact_id(used_ids)
                fact["id"] = fact_id
            used_ids.add(fact_id)
            facts.append(fact)
    updated_at = _to_epoch(source.get("updated_at"), 0)
    if for_save and updated_at <= 0:
        updated_at = now
    return {"version": MEMORY_VERSION, "facts": facts, "updated_at": updated_at}


def _load_state_from_disk(target: Path) -> dict[str, Any]:
    return _normalize_state(_read_json(target), for_save=False)


def load_global_memory(path: Path | str | None = None) -> dict[str, Any]:
    """加载全局记忆，返回规范化的状态字典。

    文件不存在、JSON 损坏、顶层不是对象或字段类型错误时都容错为空状态
    （``version=1, facts=[], updated_at=0``），不会抛异常，也不会修改磁盘。
    """
    return _load_state_from_disk(_resolve_path(path))


def save_global_memory(
    state: Mapping[str, Any] | Any, path: Path | str | None = None
) -> dict[str, Any]:
    """原子保存全局记忆状态并返回实际写入的规范化状态。

    会补齐 ``version``、缺失/非法字段、缺失的 ID 与时间戳；保留显式提供的
    正数 ``updated_at``（新建/缺失时使用当前时间）。非对象输入按空状态保存。
    """
    target = _resolve_path(path)
    normalized = _normalize_state(state, for_save=True)
    with _locked_file(target):
        _atomic_write_json(target, normalized)
    return normalized


# ---------------------------------------------------------------------------
# 事实操作
# ---------------------------------------------------------------------------
def list_facts(
    path: Path | str | None = None, limit: int | None = None
) -> list[dict[str, Any]]:
    """返回事实列表：按 ``importance`` 降序，其次 ``updated_at`` 降序。"""
    facts = load_global_memory(path)["facts"]
    facts.sort(key=lambda fact: (-fact["importance"], -fact["updated_at"]))
    if limit is not None:
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = None
        if count is not None:
            facts = facts[: max(0, count)]
    return [dict(fact) for fact in facts]


def _item_text(item: Any) -> str:
    if isinstance(item, Mapping):
        for key in ("text", "content", "fact", "memory"):
            value = item.get(key)
            if value is not None:
                return _normalize_whitespace(value)
        return ""
    if isinstance(item, str):
        return _normalize_whitespace(item)
    return ""


def add_facts(
    items: Iterable[Any] | str | Mapping[str, Any] | None,
    source: str = "",
    importance: int = DEFAULT_IMPORTANCE,
    path: Path | str | None = None,
    max_facts: int = DEFAULT_MAX_FACTS,
) -> list[dict[str, Any]]:
    """添加若干全局事实，返回本次新增（非重复）的事实列表。

    * ``items`` 可为字符串或 ``{"text": ..., "importance": ..., "source": ...}``；
    * 文本会压缩空白；按规范化并 case-fold 后的文本去重；
    * 重复项不新增，但会合并 ``source``、把 ``importance`` 提升到较大值，并刷新
      ``updated_at``；
    * 空文本、非字符串/对象项、明显敏感信息（密码/验证码/银行卡/身份证/API Key
      等）会被跳过；
    * 事实数超过 ``max_facts`` 时按"重要度最低、最旧"优先裁剪。
    """
    target = _resolve_path(path)
    base_importance = _normalize_importance(importance, DEFAULT_IMPORTANCE)
    source_text = str(source or "").strip()
    if items is None:
        return []
    if isinstance(items, (str, Mapping)):
        raw_items: list[Any] = [items]
    else:
        try:
            raw_items = list(items)
        except TypeError:
            return []
    try:
        max_count = int(max_facts)
    except (TypeError, ValueError):
        max_count = DEFAULT_MAX_FACTS
    if max_count <= 0:
        max_count = DEFAULT_MAX_FACTS

    added: list[dict[str, Any]] = []
    with _locked_file(target):
        state = _load_state_from_disk(target)
        facts: list[dict[str, Any]] = state["facts"]
        # Conflict resolution: a new item may name old facts it supersedes.
        replace_texts: list[str] = []
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            raw_replaces = item.get("replaces")
            if raw_replaces is None:
                raw_replaces = item.get("replace") if item.get("replace") is not None else item.get("supersedes")
            if isinstance(raw_replaces, str):
                raw_replaces = [raw_replaces]
            if isinstance(raw_replaces, (list, tuple)):
                for value in raw_replaces:
                    text_value = _normalize_whitespace(value)
                    if text_value:
                        replace_texts.append(text_value)
        if replace_texts:
            def _superseded(fact: Mapping[str, Any]) -> bool:
                old_text = _normalize_whitespace(fact.get("text"))
                old_key = _dedupe_key(old_text)
                for replacement in replace_texts:
                    if _dedupe_key(replacement) == old_key:
                        return True
                    if len(replacement) >= 6 and replacement.casefold() in old_text.casefold():
                        return True
                return False
            facts = [fact for fact in facts if not _superseded(fact)]
        by_key: dict[str, dict[str, Any]] = {_dedupe_key(f["text"]): f for f in facts}
        used_ids: set[str] = {f["id"] for f in facts}
        now_epoch = int(time.time())

        for item in raw_items:
            if isinstance(item, Mapping):
                text = _item_text(item)
                raw_importance = item.get("importance")
                item_importance = (
                    _normalize_importance(raw_importance, base_importance)
                    if raw_importance is not None
                    else base_importance
                )
                item_source = str(item.get("source") or "").strip() or source_text
            elif isinstance(item, str):
                text = _normalize_whitespace(item)
                item_importance = base_importance
                item_source = source_text
            else:
                continue
            if not text or _looks_like_secret(text):
                continue

            key = text.casefold()
            existing = by_key.get(key)
            if existing is not None:
                existing["updated_at"] = max(now_epoch, int(existing["updated_at"]) + 1)
                existing["source"] = _merge_sources(existing.get("source"), item_source)
                existing["importance"] = max(int(existing["importance"]), item_importance)
                continue

            fact: dict[str, Any] = {
                "id": _new_fact_id(used_ids),
                "text": text,
                "source": item_source,
                "created_at": now_epoch,
                "updated_at": now_epoch,
                "importance": item_importance,
            }
            used_ids.add(fact["id"])
            facts.append(fact)
            by_key[key] = fact
            added.append(fact)

        if len(facts) > max_count:
            ranked = sorted(
                facts,
                key=lambda fact: (
                    int(fact["importance"]),
                    int(fact["updated_at"]),
                    int(fact["created_at"]),
                ),
            )
            keep_ids = {fact["id"] for fact in ranked[len(facts) - max_count :]}
            facts = [fact for fact in facts if fact["id"] in keep_ids]

        state["facts"] = facts
        state["updated_at"] = max(now_epoch, int(state.get("updated_at") or 0) + 1)
        normalized = _normalize_state(state, for_save=True, now_epoch=now_epoch)
        _atomic_write_json(target, normalized)
    return added


def drop_obsolete_facts(path: Path | str | None = None, patterns: Iterable[str] | None = None,
                        *, backup: bool = True) -> list[dict[str, Any]]:
    """Remove facts made obsolete by a product behaviour change.

    Backs up the existing file (``.bak_cleanup_<timestamp>``) before writing.
    Returns the removed facts.  This is intentionally narrow: only facts matching
    an explicit obsolete pattern are removed; normal memories are untouched.
    """
    target = _resolve_path(path)
    words = [str(p).strip() for p in (patterns if patterns is not None else OBSOLETE_FACT_PATTERNS) if str(p).strip()]
    if not words:
        return []
    removed: list[dict[str, Any]] = []
    with _locked_file(target):
        state = _load_state_from_disk(target)
        facts = state.get("facts") or []
        keep: list[dict[str, Any]] = []
        for fact in facts:
            text_value = str(fact.get("text") or "")
            if any(word.casefold() in text_value.casefold() for word in words):
                removed.append(dict(fact))
            else:
                keep.append(fact)
        if not removed:
            return []
        if backup:
            try:
                stamp = time.strftime("%Y%m%d_%H%M%S")
                backup_path = target.with_name(target.name + f".bak_cleanup_{stamp}")
                backup_path.write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
            except Exception:
                pass
        state["facts"] = keep
        now_epoch = int(time.time())
        state["updated_at"] = max(now_epoch, int(state.get("updated_at") or 0) + 1)
        _atomic_write_json(target, _normalize_state(state, for_save=True, now_epoch=now_epoch))
    return removed


def remove_fact(fact_id: Any, path: Path | str | None = None) -> bool:
    """按 ID 删除一条事实；不存在返回 ``False``。"""
    if fact_id is None or isinstance(fact_id, bool):
        return False
    target_id = str(fact_id).strip()
    if not target_id:
        return False
    target = _resolve_path(path)
    with _locked_file(target):
        state = _load_state_from_disk(target)
        facts = state["facts"]
        remaining = [fact for fact in facts if fact["id"] != target_id]
        if len(remaining) == len(facts):
            return False
        state["facts"] = remaining
        now_epoch = int(time.time())
        state["updated_at"] = max(now_epoch, int(state.get("updated_at") or 0) + 1)
        normalized = _normalize_state(state, for_save=True, now_epoch=now_epoch)
        _atomic_write_json(target, normalized)
    return True


def clear_global_memory(path: Path | str | None = None) -> dict[str, Any]:
    """清空全部全局事实（保留文件与 schema），返回清空后的状态。"""
    target = _resolve_path(path)
    now_epoch = int(time.time())
    state = {"version": MEMORY_VERSION, "facts": [], "updated_at": now_epoch}
    with _locked_file(target):
        _atomic_write_json(target, state)
    return dict(state)


# ---------------------------------------------------------------------------
# 提示词注入 / 提取提示词 / 解析
# ---------------------------------------------------------------------------
def format_global_memory_for_prompt(
    path: Path | str | None = None,
    max_facts: int = 30,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """格式化为系统提示用的全局记忆块；没有事实时返回空字符串。

    形如::

        【全局记忆（跨聊天共享）】
        1. ...
        2. ...

    按重要度/更新时间排序；受 ``max_facts`` 与 ``max_chars`` 限制（总长度不超过
    ``max_chars``）。
    """
    try:
        fact_limit = int(max_facts)
    except (TypeError, ValueError):
        fact_limit = 30
    if fact_limit <= 0:
        return ""
    try:
        char_limit = int(max_chars)
    except (TypeError, ValueError):
        char_limit = DEFAULT_MAX_CHARS
    if char_limit <= 0:
        return ""

    facts = list_facts(path, limit=fact_limit)
    if not facts:
        return ""
    header = PROMPT_HEADER
    if len(header) > char_limit:
        return header[:char_limit]

    lines = [header]
    used = len(header)
    for index, fact in enumerate(facts, 1):
        prefix = f"{index}. "
        remaining = char_limit - used - 1  # 换行符
        if remaining <= len(prefix):
            break
        text = fact["text"]
        line = prefix + text
        if len(line) > remaining:
            if index == 1 and remaining - len(prefix) > 1:
                room = remaining - len(prefix)
                line = prefix + text[: room - 1].rstrip() + "…"
            else:
                break
        lines.append(line)
        used += 1 + len(line)
    return "\n".join(lines)


def _existing_fact_texts(existing_facts: Any) -> list[str]:
    if existing_facts is None:
        return []
    if isinstance(existing_facts, Mapping):
        raw = existing_facts.get("facts")
        if raw is None:
            raw = existing_facts.get("items") or []
    elif isinstance(existing_facts, str):
        raw = [existing_facts]
    else:
        try:
            raw = list(existing_facts)
        except TypeError:
            return []
    texts: list[str] = []
    for item in raw:
        text = _item_text(item)
        if text:
            texts.append(text)
    return texts


def _format_new_items(new_items: Any) -> list[str]:
    if new_items is None:
        return []
    if isinstance(new_items, (str, Mapping)):
        raw = [new_items]
    else:
        try:
            raw = list(new_items)
        except TypeError:
            return []
    lines: list[str] = []
    for item in raw:
        if isinstance(item, Mapping):
            chat = _normalize_whitespace(
                item.get("chat") or item.get("conversation") or item.get("group") or ""
            )
            sender = _normalize_whitespace(
                item.get("sender") or item.get("from") or item.get("name") or ""
            )
            when = _normalize_whitespace(
                item.get("time") or item.get("timestamp") or item.get("at") or ""
            )
            text = _normalize_whitespace(
                item.get("text")
                if item.get("text") is not None
                else (item.get("content") or item.get("message") or "")
            )
        elif isinstance(item, str):
            chat = sender = when = ""
            text = _normalize_whitespace(item)
        else:
            continue
        if not text:
            continue
        meta: list[str] = []
        if when:
            meta.append(f"[{when}]")
        if chat:
            meta.append(f"聊天：{chat}")
        if sender:
            meta.append(f"发送者：{sender}")
        prefix = (" ".join(meta) + " ") if meta else ""
        lines.append(f"- {prefix}{text}")
    return lines


def build_extraction_messages(
    existing_facts: Any, new_items: Any, max_new: int = 5
) -> list[dict[str, str]]:
    """构建让 DeepSeek 从新聊天记录中提取长期全局事实的 messages。

    返回 ``[{"role": "system", ...}, {"role": "user", ...}]``；只要求模型输出
    JSON 数组 ``[{"text": "简洁事实", "importance": 1-10}]``。提取范围：人物与
    关系、偏好与习惯、承诺与约定、正在进行的长期事件/计划、重要日期、长期设定；
    排除一次性闲聊/情绪与密码、验证码、银行卡、身份证等敏感信息，并避免与已有
    事实重复。``max_new`` 限制最多提取条数（1~10）。
    """
    try:
        limit = int(max_new)
    except (TypeError, ValueError):
        limit = 5
    limit = max(1, min(MAX_EXTRACTED_FACTS, limit))

    existing = _existing_fact_texts(existing_facts)
    new_lines = _format_new_items(new_items)
    existing_block = (
        "\n".join(f"- {text}" for text in existing) if existing else "（暂无已有事实）"
    )
    new_block = "\n".join(new_lines) if new_lines else "（本次没有新的聊天内容）"

    system_prompt = (
        "你是跨聊天全局记忆整理助手。请从新的聊天记录中提取值得长期记住、且能在不同聊天之间共享的事实。\n"
        "只提取稳定、可复用、长期有效的信息：\n"
        "1. 人物与关系（谁是谁、和角色是什么关系、称呼、性格特点）；\n"
        "2. 偏好与习惯（喜欢/讨厌的食物、作息、爱好、说话方式）；\n"
        "3. 承诺与约定（答应过的事、共同计划、纪念日、重要日期）；\n"
        "4. 正在进行的长期事件或计划（考试、旅行、工作/学习安排、长期项目）；\n"
        "5. 角色自身的长期设定（身份、住处、日常状态等稳定信息）。\n"
        "不要提取：一次性的寒暄、临时情绪、当天的零碎安排、重复内容、无依据的猜测或编造。\n"
        "严禁提取密码、验证码、银行卡号、身份证号、API Key 等敏感信息。\n"
        "不要把角色自己在回复/主动消息里声称“已发/已发朋友圈/已发九宫格/已发送照片/已完成”直接当作事实；"
        "除非用户明确确认收到/看到，或确有真实执行记录，否则宁可记为“答应/计划/未完成”，绝不要把没发写成已发。\n"
        "事实会随时间变化：如果新消息推翻了已有事实（例如对方现在愿意用 AI 生成自拍、已经完成/取消了某个约定），"
        "请输出新的正确事实，并在 replaces 中填写被推翻的旧事实原文（或其中一段能唯一识别的片段）；"
        "不要把已经过时/矛盾的旧事实继续保留。\n"
        f"最多输出 {limit} 条；只输出 JSON 数组，不要输出解释、Markdown 代码块或任何前后缀。\n"
        'JSON 数组元素格式：{"text": "一句简洁的中文事实陈述", "importance": 1到10的整数, "replaces": ["旧事实原文或片段（可选）"]}。'
        "importance 表示长期重要程度（1=不太重要，10=非常重要）。"
    )
    user_prompt = (
        f"请从下面的新聊天记录中提取最多 {limit} 条新的长期事实；已有事实不要重复。\n\n"
        f"已有全局事实：\n{existing_block}\n\n"
        f"新的聊天记录：\n{new_block}\n\n"
        "只输出 JSON 数组，例如："
        '[{"text": "小明是角色的大学室友，喜欢打篮球", "importance": 7}]；'
        '若推翻旧事实则加 "replaces": ["旧事实片段"]。'
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def _decode_json_candidate(text: str) -> Any:
    candidate = text.strip()
    if not candidate:
        return None
    attempts = [candidate]
    # 容忍模型偶尔输出的尾随逗号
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
    """从模型回复中尽力找出 JSON 值（支持 fenced、前后解释文字、尾随逗号）。"""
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


def _facts_from_json_value(value: Any) -> list[dict[str, Any]] | None:
    """把解析出的 JSON 值转成事实列表；不是可识别结构时返回 None。"""
    items: list[Any] | None = None
    if isinstance(value, list):
        items = value
    elif isinstance(value, Mapping):
        for key in ("facts", "items", "memories", "results"):
            raw = value.get(key)
            if isinstance(raw, list):
                items = raw
                break
        if items is None and any(k in value for k in ("text", "content", "fact")):
            items = [value]
        if items is None:
            return None
    else:
        return None

    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, Mapping):
            text = _normalize_whitespace(
                item.get("text")
                if item.get("text") is not None
                else (
                    item.get("content")
                    if item.get("content") is not None
                    else item.get("fact")
                )
            )
            importance = _normalize_importance(
                item.get("importance"), DEFAULT_IMPORTANCE
            )
        elif isinstance(item, str):
            text = _normalize_whitespace(item)
            importance = DEFAULT_IMPORTANCE
        else:
            continue
        if not text or _looks_like_secret(text):
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        fact: dict[str, Any] = {"text": text, "importance": importance}
        if isinstance(item, Mapping):
            raw_replaces = item.get("replaces")
            if raw_replaces is None:
                raw_replaces = item.get("replace") if item.get("replace") is not None else item.get("supersedes")
            if isinstance(raw_replaces, str):
                raw_replaces = [raw_replaces]
            if isinstance(raw_replaces, (list, tuple)):
                replaces = [_normalize_whitespace(x) for x in raw_replaces if _normalize_whitespace(x)]
                if replaces:
                    fact["replaces"] = replaces[:5]
        result.append(fact)
        if len(result) >= MAX_EXTRACTED_FACTS:
            break
    return result


def _facts_from_broken_json(raw: str) -> list[dict[str, Any]]:
    """JSON 被截断/轻微损坏时，用正则抢救 ``"text"`` / ``"importance"`` 对。"""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in re.finditer(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"', raw):
        raw_text = match.group(1)
        try:
            text = json.loads(f'"{raw_text}"')
        except Exception:
            text = raw_text
        text = _normalize_whitespace(text)
        if not text or _looks_like_secret(text):
            continue
        tail = raw[match.end() : match.end() + 120]
        importance_match = re.search(r'"importance"\s*:\s*(\d{1,2})', tail)
        importance = (
            _normalize_importance(importance_match.group(1), DEFAULT_IMPORTANCE)
            if importance_match
            else DEFAULT_IMPORTANCE
        )
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append({"text": text, "importance": importance})
        if len(result) >= MAX_EXTRACTED_FACTS:
            break
    return result


_LINE_MARKER_RE = re.compile(r"^\s*(?:[-*•·]|\d+[.、)）])\s*")
_LINE_LABEL_RE = re.compile(r"^(?:事实|记忆|要点|全局事实)\s*\d*\s*[:：]\s*")
_STRUCTURE_HINTS = (
    "```",
    "{",
    "}",
    "[",
    "]",
    '"facts"',
    '"text"',
    '"importance"',
    '"items"',
)


def _facts_from_lines(raw: str) -> list[dict[str, Any]]:
    """当模型没有按 JSON 输出时，把每行当作一条事实作为兜底。"""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in str(raw or "").splitlines():
        text = line.strip()
        if not text:
            continue
        lowered = text.lower()
        if any(hint in lowered for hint in _STRUCTURE_HINTS):
            continue
        text = _LINE_MARKER_RE.sub("", text).strip()
        text = _LINE_LABEL_RE.sub("", text).strip()
        text = text.strip().strip('"\'“”‘’`').strip()
        if not text or text in ("[", "]", "{", "}"):
            continue
        if text.endswith(("：", ":")) and len(text) <= 30:
            continue
        importance = DEFAULT_IMPORTANCE
        parts = re.match(r"^(.*?)\s*[|｜]\s*(\d{1,2})\s*$", text)
        if parts:
            text = parts.group(1).strip()
            importance = _normalize_importance(parts.group(2), DEFAULT_IMPORTANCE)
        text = _normalize_whitespace(text)
        if not text or _looks_like_secret(text):
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append({"text": text, "importance": importance})
        if len(result) >= MAX_EXTRACTED_FACTS:
            break
    return result


def parse_extracted_facts(text: Any) -> list[dict[str, Any]]:
    """容错解析模型输出的事实列表，返回 ``[{"text": str, "importance": int}]``。

    支持：JSON 数组、Markdown 代码块、``{"facts": [...]}``、前后带解释文字的
    JSON、被截断的 JSON（抢救 ``"text"`` 字段）、以及非 JSON 的逐行文本兜底。
    结果最多 10 条；文本压缩空白、去重、过滤明显敏感信息；importance 限制在 1~10
    （缺失/非法时取 5）。空输入或无法提取时返回 ``[]``。
    """
    if text is None:
        return []
    if isinstance(text, Mapping):
        facts = _facts_from_json_value(text)
        return facts or []
    if isinstance(text, (list, tuple)):
        facts = _facts_from_json_value(list(text))
        return facts or []
    if not isinstance(text, str):
        return []
    if not text.strip():
        return []
    value = _extract_json_value(text)
    if value is not None:
        facts = _facts_from_json_value(value)
        if facts is not None:
            # 被截断的 JSON 数组可能只让 raw_decode 读到第一个对象；此时用
            # 正则把后续 "text"/"importance" 抢救出来。
            rescued = _facts_from_broken_json(text)
            if len(rescued) > len(facts):
                return rescued
            return facts
    rescued = _facts_from_broken_json(text)
    if rescued:
        return rescued
    return _facts_from_lines(text)


__all__ = [
    "MEMORY_FILENAME",
    "MEMORY_VERSION",
    "DEFAULT_MAX_FACTS",
    "DEFAULT_IMPORTANCE",
    "MAX_EXTRACTED_FACTS",
    "PROMPT_HEADER",
    "default_global_memory",
    "default_state",
    "load_global_memory",
    "save_global_memory",
    "add_facts",
    "list_facts",
    "remove_fact",
    "clear_global_memory",
    "format_global_memory_for_prompt",
    "build_extraction_messages",
    "parse_extracted_facts",
    "OBSOLETE_FACT_PATTERNS",
    "drop_obsolete_facts",
]
