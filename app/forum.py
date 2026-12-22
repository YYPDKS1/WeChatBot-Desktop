# -*- coding: utf-8 -*-
"""角色论坛后端（原生桌面端使用，不依赖 Flask / Qt）。

本模块是从旧版 ``config_editor.py`` 中移植并清理后的角色论坛逻辑：

* 数据目录来自 :mod:`app.paths`（``forum_data_dir()`` / ``forum_avatar_dir()`` /
  ``prompts_dir()``），不再假设项目根目录。
* 模型配置来自 :mod:`app.config_store`（``active_forum_settings()`` /
  ``active_online_settings()``），不再解析整份 config.py。
* 所有函数都是同步普通函数，返回可 JSON 序列化的 dict / list；用户输入有误时
  抛出带中文提示的 :class:`ValueError`；AI 不可用或调用失败时抛出
  :class:`AIUnavailableError` / :class:`AIError`。
* AI 调用只有一个接缝 :func:`_chat_completion`，默认走 DeepSeek 官方 API
  （共享 ``DEEPSEEK_API_KEY`` / base / model 回退由 :mod:`app.config_store` 处理，
  ``thinking`` 默认关闭；联网热点使用服务端 ``deepseek_web_search`` 工具），测试可以
  monkeypatch 它，不需要真实 API Key（非 AI 路径完全不读取 Key）。

数据格式与旧版完全兼容：``forum_data_<角色>.json`` 内含
``{"posts": [...], "npcs": [...], "liked_feed": [...]}``；NPC 配置位于
``forum_data/npc_config.json``。细节见 ``docs/FORUM_BACKEND.md``。
"""
from __future__ import annotations

import json
import logging
import mimetypes
import os
import random
import re
import tempfile
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from app import deepseek as deepseek_api
from app import model_providers
from app import paths
from app.config_store import active_forum_settings, active_online_settings, load_config

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
MAX_POSTS = 100                 # 每个角色最多保留的帖子数（与旧版一致）
MAX_POST_CONTENT = 2000         # 单条帖子内容上限
MAX_COMMENT_LENGTH = 500        # 单条评论/回复上限（旧版回复上限 500 字）
MAX_AVATAR_BYTES = 5 * 1024 * 1024  # 旧版前端限制 5MB，这里由后端强制
MAX_CHARACTER_NAME_LENGTH = 80
AVATAR_EXTENSIONS = ("png", "jpg", "jpeg", "gif", "webp")
AVATAR_MIME_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}

# 所有论坛数据文件/头像的读-改-写都在这个可重入锁内完成；AI 网络请求不持锁。
_DATA_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# AI 调用接缝
# ---------------------------------------------------------------------------
try:  # 与桌面端 app.ai 的错误类型保持兼容，UI 用 except app.ai.AIError 也能捕获。
    from app.ai import AIError as _SharedAIError
except Exception:  # pragma: no cover - app.ai / openai 不可用时退化为 RuntimeError
    class _SharedAIError(RuntimeError):  # type: ignore[no-redef]
        """Fallback base error when app.ai cannot be imported."""


class AIError(_SharedAIError):
    """AI 调用失败（网络错误、鉴权失败、返回格式异常等）。"""


class AIUnavailableError(AIError):
    """没有可用的模型配置（缺少 API Key / Base URL / 模型名，或缺少 openai 依赖）。"""


def _friendly_ai_error(exc: Exception) -> str:
    """把上游异常转成用户可读的中文提示（优先复用 app.ai 的映射）。"""
    try:
        from app.ai import _friendly_error as _app_friendly_error

        friendly = _app_friendly_error(exc)
        text = str(friendly).strip()
        if text:
            return text
    except Exception:
        pass
    return f"AI 调用失败：{exc}"


_CONTENT_FILTER_MESSAGE = "内容被安全策略过滤，请调整提示词后重试"
_CONTENT_FILTER_MARKERS = (
    "content_filter",
    "content filter",
    "sensitive",
    "safety",
    "moderation",
    "敏感",
    "违规",
)


def _completion_error_message(completion: Any) -> str:
    """提取 DeepSeek 等兼容接口在 HTTP 200 响应体里返回的错误。

    官方接口偶发以 200 返回 ``{"error": {"message": ..., "code": ...}}``
    （OpenAI SDK 会解析成 ``choices=None/[]`` 且把 ``error`` 放进模型额外字段）。
    返回用户可读的中文提示；没有错误时返回空字符串。
    """
    error: Any = getattr(completion, "error", None)
    if error is None:
        extra = getattr(completion, "model_extra", None)
        if isinstance(extra, Mapping):
            error = extra.get("error")
    if not error:
        return ""
    message = ""
    code = ""
    if isinstance(error, Mapping):
        message = str(error.get("message") or "").strip()
        code = str(error.get("code") or error.get("type") or "").strip()
    else:
        message = str(error).strip()
    lowered = f"{message} {code}".lower()
    if any(marker in lowered for marker in _CONTENT_FILTER_MARKERS):
        return _CONTENT_FILTER_MESSAGE
    detail = message or code or "未知错误"
    if code and code != message and code.lower() not in detail.lower():
        detail = f"{detail}（{code}）"
    return f"AI 服务返回错误：{detail}"


def _to_float(value: Any, default: float | None) -> float | None:
    if isinstance(value, bool):
        return default
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_nonneg_int(value: Any, default: int = 0) -> int:
    """把旧数据里可能缺失/类型混乱的计数字段安全转成非负整数。"""
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        if value != value:  # NaN
            return default
        return max(0, int(value))
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[+-]?\d+", text):
            return max(0, int(text))
    return default


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "是")
    return False


def _chat_completion(
    prompt: str,
    *,
    settings: Mapping[str, Any] | None = None,
    timeout: float = 30.0,
    max_tokens: int | None = None,
    temperature: float | None = None,
    model: str | None = None,
    tools: list[dict[str, Any]] | None = None,
    thinking: bool = False,
) -> str:
    """唯一的 AI 调用接缝：OpenAI 兼容的 ``chat.completions``（DeepSeek 官方优先）。

    DeepSeek 请求（官方 base 或 ``deepseek*`` 模型，判定见
    :func:`app.deepseek.uses_deepseek_features`）会通过 ``extra_body`` 发送
    ``thinking``（默认 disabled）和 ``tools``（``deepseek_web_search`` /
    ``deepseek_read_url`` 服务端工具）；其他自定义 OpenAI 兼容 base 不会收到
    DeepSeek 专用字段。

    Parameters
    ----------
    prompt:
        单条 user 提示词（纯文本）。
    settings:
        模型配置字典（``base_url`` / ``api_key`` / ``model`` / ``temperature`` /
        ``max_tokens``）。默认使用 :func:`app.config_store.active_forum_settings`。
    timeout / max_tokens / temperature / model:
        可选的显式覆盖值；不传时使用 ``settings`` 中的值。
    tools:
        可选的 DeepSeek 服务端工具声明列表，例如
        ``[{"type": "deepseek_web_search"}]``；非 DeepSeek base 会被忽略。
    thinking:
        是否启用 DeepSeek 思考模式；默认 ``False``（关闭，保证回复速度）。

    Returns
    -------
    str
        模型回复文本（已 strip，可能为空字符串）。

    Raises
    ------
    ValueError
        ``prompt`` 为空或不是字符串。
    AIUnavailableError
        缺少 API Key / Base URL / 模型名，或未安装 ``openai``。
    AIError
        HTTP / 网络 / 鉴权 / 返回格式异常、DeepSeek HTTP 200 响应体内的错误、
        内容被安全策略过滤（``content_filter``）等。原始异常保存在 ``__cause__``。
    """
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("AI 提示词不能为空")
    if settings is None:
        settings = active_forum_settings()
    if not isinstance(settings, Mapping):
        raise AIUnavailableError("模型配置格式错误，请检查设置")

    base_url = str(settings.get("base_url") or "").strip()
    api_key = str(settings.get("api_key") or "").strip()
    model_name = str(model if model is not None else (settings.get("model") or "")).strip()
    if not api_key:
        # 4.10.0：本地部署（Ollama / LM Studio / vLLM 或 localhost 地址）允许不填 API Key
        if base_url and model_providers.is_key_optional_base(base_url):
            api_key = model_providers.NO_KEY_PLACEHOLDER
        else:
            raise AIUnavailableError("尚未配置可用的模型 API Key，请先在设置中填写")
    if not base_url:
        raise AIUnavailableError("尚未配置模型 API 地址（Base URL），请先在设置中填写")
    if not model_name:
        raise AIUnavailableError("尚未配置模型名称，请先在设置中填写")

    temperature_value = _to_float(
        temperature if temperature is not None else settings.get("temperature"), 0.7
    )
    if temperature_value is None:
        temperature_value = 0.7
    max_tokens_value = _to_nonneg_int(
        max_tokens if max_tokens is not None else settings.get("max_tokens"), 2000
    )
    if max_tokens_value <= 0:
        max_tokens_value = 2000
    timeout_value = _to_float(timeout, 30.0)
    if not timeout_value or timeout_value <= 0:
        timeout_value = 30.0

    try:
        import openai  # 延迟导入：非 AI 路径不要求安装 openai
    except ImportError as exc:  # pragma: no cover - 环境已装 openai，保留防御
        raise AIUnavailableError("缺少 openai 依赖，请先安装 requirements.txt 中的依赖") from exc

    create_kwargs: dict[str, Any] = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature_value,
        "max_tokens": max_tokens_value,
        "timeout": timeout_value,
    }
    # DeepSeek 专用字段（thinking/tools）只发给 DeepSeek 官方 base 或 deepseek* 模型；
    # 自定义 OpenAI 兼容服务不会收到这些字段。
    extra_body = deepseek_api.deepseek_extra(
        base_url, model=model_name, tools=tools, thinking=bool(thinking)
    )
    if extra_body:
        create_kwargs["extra_body"] = extra_body

    try:
        client = openai.OpenAI(base_url=base_url, api_key=api_key, timeout=timeout_value)
        completion = client.chat.completions.create(**create_kwargs)
    except AIError:
        raise
    except Exception as exc:
        raise AIError(_friendly_ai_error(exc)) from exc

    # DeepSeek 可能以 HTTP 200 返回 {"error": {...}}（SDK 解析为 choices=None/[]）。
    error_message = _completion_error_message(completion)
    if error_message:
        raise AIError(error_message)

    choices = getattr(completion, "choices", None)
    if not choices:
        raise AIError("AI 返回格式异常：响应中没有 choices")
    try:
        choice = choices[0]
        finish_reason = getattr(choice, "finish_reason", None)
        message = getattr(choice, "message", None)
        content = getattr(message, "content", None)
        refusal = getattr(message, "refusal", None)
    except Exception as exc:
        raise AIError(f"AI 返回格式异常：{exc}") from exc
    if finish_reason in ("content_filter", "sensitive") or (content is None and bool(refusal)):
        raise AIError(_CONTENT_FILTER_MESSAGE)
    if content is None:
        return ""
    text = str(content)
    try:  # 去掉部分推理模型输出的 ... 块（复用 app.ai 的清理逻辑）
        from app.ai import strip_think

        text = strip_think(text)
    except Exception:
        pass
    return text.strip()


# ---------------------------------------------------------------------------
# 角色名 / Prompt 相关
# ---------------------------------------------------------------------------
_BAD_NAME_CHARS = '<>:"/\\|?*'


def validate_character_name(character_name: str) -> str:
    """校验并规范化角色名（即 prompts/<角色名>.md 的文件名主干）。

    角色名会被用于数据文件名与头像文件名，因此拒绝路径分隔符、Windows 非法
    字符、控制字符、开头/结尾点号以及 ``..``，从根本上杜绝路径穿越。
    返回去除首尾空白后的角色名；不合法时抛出中文 :class:`ValueError`。
    """
    if not isinstance(character_name, str):
        raise ValueError("角色名必须是文本")
    name = character_name.strip()
    if not name:
        raise ValueError("角色名不能为空")
    if len(name) > MAX_CHARACTER_NAME_LENGTH:
        raise ValueError(f"角色名不能超过 {MAX_CHARACTER_NAME_LENGTH} 个字符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ValueError("角色名不能包含控制字符")
    if any(ch in _BAD_NAME_CHARS for ch in name):
        raise ValueError('角色名不能包含 \\ / : * ? " < > | 等字符')
    if name.startswith(".") or name.endswith("."):
        raise ValueError("角色名不能以点号开头或结尾")
    if ".." in name:
        raise ValueError("角色名不能包含 ..")
    return name


def _prompt_file(character_name: str) -> Path:
    name = validate_character_name(character_name)
    base = paths.prompts_dir()
    path = base / f"{name}.md"
    try:
        if path.resolve().parent != base.resolve():
            raise ValueError("角色名无效")
    except OSError:  # pragma: no cover - 极端文件系统错误
        raise ValueError("角色名无效")
    return path


def load_character_prompt(character_name: str) -> str | None:
    """读取 ``<data>/prompts/<角色名>.md``；不存在或读取失败时返回 ``None``。"""
    path = _prompt_file(character_name)
    try:
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        logger.warning("读取角色设定失败 %s: %s", path, exc)
        return None


def _require_character_prompt(character_name: str) -> tuple[str, str]:
    """返回 ``(规范化角色名, prompt 文本)``；文件缺失或为空时抛 ValueError。"""
    name = validate_character_name(character_name)
    text = load_character_prompt(name)
    if text is None:
        raise ValueError(f"找不到角色「{name}」的设定文件（prompts/{name}.md）")
    if not text.strip():
        raise ValueError(f"角色「{name}」的设定文件为空（prompts/{name}.md）")
    return name, text


def _listen_list_entries() -> list[tuple[str, str]]:
    """读取配置中的 LISTEN_LIST，返回 ``[(微信昵称, prompt名), ...]``。"""
    try:
        cfg = load_config()
    except Exception as exc:  # pragma: no cover - 配置损坏时列表仍应可用
        logger.warning("读取 LISTEN_LIST 失败: %s", exc)
        return []
    raw = cfg.get("LISTEN_LIST") or []
    result: list[tuple[str, str]] = []
    if not isinstance(raw, (list, tuple)):
        return result
    for item in raw:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            nick = str(item[0]).strip()
            prompt = str(item[1]).strip()
            if prompt:
                result.append((nick, prompt))
    return result


def list_characters(*, only_listen: bool = False) -> list[dict[str, Any]]:
    """列出 ``<data>/prompts/*.md``，每个 prompt 视为一个角色。

    返回列表（按角色名排序）：

    ``{name, prompt_file, prompt_path, prompt_chars, in_listen_list,
    listen_nicknames, post_count, like_count, liked_feed_count, avatar}``

    ``avatar`` 为 ``{filename, path, mime_type}`` 或 ``None``。
    ``only_listen=True`` 时只返回被 LISTEN_LIST 引用的 prompt。
    """
    prompts_dir = paths.prompts_dir()
    entries: list[dict[str, Any]] = []
    if not prompts_dir.is_dir():
        return entries
    listen_map: dict[str, list[str]] = {}
    for nick, prompt in _listen_list_entries():
        listen_map.setdefault(prompt, [])
        if nick and nick not in listen_map[prompt]:
            listen_map[prompt].append(nick)

    try:
        candidates = sorted(prompts_dir.iterdir(), key=lambda p: p.name.casefold())
    except OSError as exc:
        logger.warning("读取 prompts 目录失败 %s: %s", prompts_dir, exc)
        return []

    for path in candidates:
        try:
            if not path.is_file() or path.suffix.lower() != ".md":
                continue
        except OSError:
            continue
        try:
            name = validate_character_name(path.stem)
        except ValueError as exc:
            logger.warning("跳过无法作为角色名的 prompt 文件 %s: %s", path.name, exc)
            continue
        try:
            prompt_text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            prompt_text = ""
        data = load_forum_data(name)
        posts = data["posts"]
        avatar = get_avatar(name)
        entries.append(
            {
                "name": name,
                "prompt_file": path.name,
                "prompt_path": str(path),
                "prompt_chars": len(prompt_text),
                "in_listen_list": name in listen_map,
                "listen_nicknames": list(listen_map.get(name, [])),
                "post_count": len(posts),
                "like_count": sum(1 for p in posts if p.get("liked_by_me")),
                "liked_feed_count": len(data["liked_feed"]),
                "avatar": (
                    {
                        "filename": avatar["filename"],
                        "path": avatar["path"],
                        "mime_type": avatar["mime_type"],
                    }
                    if avatar["exists"]
                    else None
                ),
            }
        )
    if only_listen:
        entries = [entry for entry in entries if entry["in_listen_list"]]
    return entries


def list_character_names(*, only_listen: bool = False) -> list[str]:
    """只返回角色名列表（顺序与 :func:`list_characters` 一致）。"""
    return [entry["name"] for entry in list_characters(only_listen=only_listen)]


# ---------------------------------------------------------------------------
# 路径 / JSON / ID 基础工具
# ---------------------------------------------------------------------------
def _ensure_forum_dirs() -> tuple[Path, Path]:
    data_dir = paths.forum_data_dir()
    avatar_dir = paths.forum_avatar_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    avatar_dir.mkdir(parents=True, exist_ok=True)
    return data_dir, avatar_dir


def _safe_join(base: Path, filename: str) -> Path:
    """在 ``base`` 下拼接文件名，并验证解析后的父目录仍是 ``base``。"""
    path = base / filename
    try:
        if path.resolve().parent != base.resolve():
            raise ValueError("角色名无效")
    except OSError:  # pragma: no cover - 极端文件系统错误
        raise ValueError("角色名无效")
    return path


def forum_data_path(character_name: str) -> Path:
    """返回 ``<data>/forum_data/forum_data_<角色>.json`` 的路径（不创建目录/文件）。"""
    name = validate_character_name(character_name)
    return _safe_join(paths.forum_data_dir(), f"forum_data_{name}.json")


def _forum_data_file(character_name: str) -> Path:
    name = validate_character_name(character_name)
    _ensure_forum_dirs()
    return _safe_join(paths.forum_data_dir(), f"forum_data_{name}.json")


def _atomic_write_json(path: Path, data: Any) -> None:
    """原子写入 JSON（同目录临时文件 + os.replace），避免半截文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.stem + "_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.stem + "_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


def _quarantine_corrupt_file(path: Path, reason: str) -> None:
    """把损坏的 JSON 文件改名备份，避免后续写入直接覆盖用户数据。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = path.with_name(f"{path.name}.corrupt-{stamp}")
    for counter in range(2, 100):
        if not backup.exists():
            break
        backup = path.with_name(f"{path.name}.corrupt-{stamp}-{counter}")
    try:
        os.replace(path, backup)
        logger.warning("数据文件损坏（%s），已备份为 %s", reason, backup)
    except OSError as exc:
        logger.warning("数据文件损坏（%s），备份失败（%s）: %s", reason, exc, path)


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    """读取 JSON 对象；文件不存在返回 ``None``；损坏时备份并返回 ``None``。"""
    try:
        if not path.is_file():
            return None
        raw_text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("读取数据文件失败 %s: %s", path, exc)
        return None
    try:
        data = json.loads(raw_text)
    except (json.JSONDecodeError, ValueError) as exc:
        _quarantine_corrupt_file(path, f"JSON 解析失败：{exc}")
        return None
    if not isinstance(data, dict):
        _quarantine_corrupt_file(path, "顶层不是 JSON 对象")
        return None
    return data


def _unique_id(base: str, used: set[str]) -> str:
    """生成不与 ``used`` 冲突的 ID：冲突时追加 ``_2``、``_3`` …"""
    candidate = base
    counter = 2
    while candidate in used:
        candidate = f"{base}_{counter}"
        counter += 1
    return candidate


def _assign_ids(items: list[dict[str, Any]], legacy_prefix: str) -> list[str]:
    """为旧数据补全/去重 ID（确定性，多次读取结果一致）。

    * 已有且首次出现的 ID 原样保留；
    * 重复 ID 的后续项改名为 ``<id>_2``、``<id>_3`` …；
    * 缺失 ID 的项补为 ``<legacy_prefix>_<原下标+1>``。
    """
    raw_ids: list[str] = []
    for item in items:
        rid = item.get("id")
        text = str(rid).strip() if rid is not None else ""
        raw_ids.append(text)
    used: set[str] = {rid for rid in raw_ids if rid}
    seen: set[str] = set()
    result: list[str] = []
    for index, rid in enumerate(raw_ids):
        if rid and rid not in seen:
            seen.add(rid)
            result.append(rid)
        elif rid:
            new_id = _unique_id(rid, used)
            used.add(new_id)
            result.append(new_id)
        else:
            new_id = _unique_id(f"{legacy_prefix}_{index + 1}", used)
            used.add(new_id)
            result.append(new_id)
    return result


def _stable_stat(seed: str, low: int, high: int) -> int:
    """由字符串稳定生成范围内的伪随机数（用于给旧喜欢项补齐统计值）。"""
    if high <= low:
        return low
    value = zlib.crc32(seed.encode("utf-8")) & 0xFFFFFFFF
    return low + int(value % (high - low + 1))


# ---------------------------------------------------------------------------
# 旧数据规范化（兼容缺失字段、脏类型、重复 ID）
# ---------------------------------------------------------------------------
def _normalize_comments(raw_comments: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_comments, list):
        return []
    items = [c for c in raw_comments if isinstance(c, dict)]
    ids = _assign_ids(items, "comment_legacy")
    result: list[dict[str, Any]] = []
    for comment, cid in zip(items, ids):
        norm = dict(comment)
        norm["id"] = cid
        content = comment.get("content")
        norm["content"] = "" if content is None else str(content)
        npc_name = comment.get("npc_name")
        norm["npc_name"] = "" if npc_name is None else str(npc_name)
        timestamp = comment.get("timestamp")
        norm["timestamp"] = "" if timestamp is None else str(timestamp)
        author = comment.get("author")
        norm["author"] = author.strip() if isinstance(author, str) and author.strip() else "npc"
        parent = comment.get("parent_id")
        if parent is None or not str(parent).strip():
            norm.pop("parent_id", None)
        else:
            norm["parent_id"] = str(parent).strip()
        result.append(norm)
    return result


def _normalize_post(post: dict[str, Any], post_id: str) -> dict[str, Any]:
    norm = dict(post)
    norm["id"] = post_id
    content = post.get("content")
    norm["content"] = "" if content is None else str(content)
    timestamp = post.get("timestamp")
    norm["timestamp"] = "" if timestamp is None else str(timestamp)
    norm["likes"] = _to_nonneg_int(post.get("likes"), 0)
    norm["liked_by_me"] = _to_bool(post.get("liked_by_me", False))
    norm["comments"] = _normalize_comments(post.get("comments"))
    return norm


def _normalize_posts(raw_posts: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_posts, list):
        return []
    items = [p for p in raw_posts if isinstance(p, dict)]
    ids = _assign_ids(items, "post_legacy")
    return [_normalize_post(post, pid) for post, pid in zip(items, ids)]


def _normalize_liked_feed(raw_feed: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_feed, list):
        return []
    items = [item for item in raw_feed if isinstance(item, dict)]
    ids = _assign_ids(items, "liked_legacy")
    result: list[dict[str, Any]] = []
    for item, item_id in zip(items, ids):
        norm = dict(item)
        norm["id"] = item_id
        author = item.get("author")
        author_text = str(author).strip() if author is not None else ""
        norm["author"] = author_text or "博主"
        content = item.get("content")
        norm["content"] = "" if content is None else str(content)
        timestamp = item.get("timestamp")
        norm["timestamp"] = "" if timestamp is None else str(timestamp)
        # 旧数据可能缺少统计字段：用稳定伪随机值补齐（不再每次随机变化）。
        norm["likes"] = _to_nonneg_int(
            item.get("likes"), _stable_stat(f"{item_id}:likes", 20, 500)
        )
        norm["replies"] = _to_nonneg_int(
            item.get("replies"), _stable_stat(f"{item_id}:replies", 0, 120)
        )
        result.append(norm)
    return result


def _normalize_forum_data(raw: Any, character_name: str) -> dict[str, Any]:
    source = raw if isinstance(raw, dict) else {}
    raw_posts = source.get("posts")
    raw_npcs = source.get("npcs")
    raw_feed = source.get("liked_feed")
    data: dict[str, Any] = {
        "posts": _normalize_posts(raw_posts),
        "npcs": [n for n in raw_npcs if isinstance(n, dict)] if isinstance(raw_npcs, list) else [],
        "liked_feed": _normalize_liked_feed(raw_feed),
    }
    # 保留未来/未知的顶层字段，避免升级时丢数据。
    for key, value in source.items():
        if key not in data:
            data[key] = value
    return data


def load_forum_data(character_name: str) -> dict[str, Any]:
    """加载并规范化论坛数据（永不因缺文件/坏 JSON 抛异常）。

    返回 ``{'posts': [...], 'npcs': [...], 'liked_feed': [...]}``（保留额外顶层键）。
    损坏的 JSON 文件会被改名为 ``forum_data_<角色>.json.corrupt-<时间>`` 后返回空数据。
    """
    name = validate_character_name(character_name)
    with _DATA_LOCK:
        path = _safe_join(paths.forum_data_dir(), f"forum_data_{name}.json")
        raw = _read_json_dict(path)
        return _normalize_forum_data(raw, name)


def save_forum_data(character_name: str, data: dict[str, Any]) -> dict[str, Any]:
    """规范化并原子写入论坛数据，返回实际写入的规范化数据。"""
    name = validate_character_name(character_name)
    if not isinstance(data, dict):
        raise ValueError("论坛数据格式错误，应为对象")
    normalized = _normalize_forum_data(data, name)
    with _DATA_LOCK:
        _ensure_forum_dirs()
        _atomic_write_json(_safe_join(paths.forum_data_dir(), f"forum_data_{name}.json"), normalized)
    return normalized


# ---------------------------------------------------------------------------
# 帖子读取 / 排序
# ---------------------------------------------------------------------------
def _natural_id_key(value: Any) -> tuple[tuple[int, Any], ...]:
    """把形如 ``post_1700000000000_2`` 的 ID 拆成可比较的自然序键。

    这样同毫秒冲突后缀 ``_2``、``_10`` 能按创建顺序（而非字典序）排列。
    混合类型通过 ``(tag, value)`` 保证同位置不会比较 int 与 str。
    """
    text = str(value or "")
    parts = re.split(r"(\d+)", text)
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in parts)


def _post_sort_key(post: Mapping[str, Any]) -> tuple[str, tuple[tuple[int, Any], ...]]:
    return (str(post.get("timestamp") or ""), _natural_id_key(post.get("id")))


def _sort_posts(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按时间倒序（新的在前）；时间相同时按 ID 自然序倒序，结果稳定。"""
    return sorted(posts, key=_post_sort_key, reverse=True)


def _coerce_post_id(post_id: Any) -> str:
    if isinstance(post_id, bool) or post_id is None:
        raise ValueError("帖子 ID 无效")
    if isinstance(post_id, int):
        text = str(post_id)
    elif isinstance(post_id, str):
        text = post_id.strip()
    else:
        raise ValueError("帖子 ID 无效")
    if not text:
        raise ValueError("帖子 ID 无效")
    return text


def _coerce_optional_id(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label} 无效")
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, int):
        return str(value)
    raise ValueError(f"{label} 无效")


def _find_post(posts: list[dict[str, Any]], post_id: str) -> dict[str, Any] | None:
    for post in posts:
        if str(post.get("id")) == post_id:
            return post
    return None


def _validate_content(value: Any, label: str, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是文本")
    text = value.strip()
    if not text:
        raise ValueError(f"{label}不能为空")
    if len(text) > max_length:
        raise ValueError(f"{label}不能超过 {max_length} 字")
    return text


def get_forum_posts(character_name: str, limit: int | None = None) -> list[dict[str, Any]]:
    """获取角色帖子，按时间倒序（新 → 旧）。

    ``limit=None`` 返回全部；否则必须为正整数。所有帖子已补齐
    ``id / content / timestamp / likes / liked_by_me / comments`` 字段。
    """
    name = validate_character_name(character_name)
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit 必须是正整数")
    with _DATA_LOCK:
        data = load_forum_data(name)
    posts = _sort_posts(data["posts"])
    return posts[:limit] if limit is not None else posts


def get_forum_post(character_name: str, post_id: Any) -> dict[str, Any]:
    """获取单条帖子；不存在时抛 ``ValueError("帖子不存在")``。"""
    name = validate_character_name(character_name)
    pid = _coerce_post_id(post_id)
    with _DATA_LOCK:
        data = load_forum_data(name)
    post = _find_post(data["posts"], pid)
    if post is None:
        raise ValueError("帖子不存在")
    return post


def get_character_forum_posts(character_name: str, limit: int | None = 20) -> list[dict[str, Any]]:
    """旧版兼容别名：默认取最新 20 条；``limit`` 为 None/0/负数时返回全部。"""
    effective = limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else None
    return get_forum_posts(character_name, limit=effective)


def delete_forum_post(character_name: str, post_id: Any) -> dict[str, Any]:
    """删除帖子；不存在时抛 ``ValueError("帖子不存在")``。"""
    name = validate_character_name(character_name)
    pid = _coerce_post_id(post_id)
    with _DATA_LOCK:
        data = load_forum_data(name)
        posts = data["posts"]
        remaining = [post for post in posts if post["id"] != pid]
        if len(remaining) == len(posts):
            raise ValueError("帖子不存在")
        data["posts"] = remaining
        save_forum_data(name, data)
    return {"message": "删除成功", "post_id": pid}


def delete_forum_post_by_id(character_name: str, post_id: Any) -> bool:
    """旧版兼容：删除成功返回 True，帖子不存在返回 False（不抛异常）。"""
    try:
        delete_forum_post(character_name, post_id)
        return True
    except ValueError as exc:
        if str(exc) == "帖子不存在":
            return False
        raise


# ---------------------------------------------------------------------------
# 评论 / 线程
# ---------------------------------------------------------------------------
def _validate_author(author: Any) -> str:
    if not isinstance(author, str):
        raise ValueError("评论作者必须是文本")
    text = author.strip()
    if not text:
        raise ValueError("评论作者不能为空")
    if len(text) > 20:
        raise ValueError("评论作者不能超过 20 个字符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("评论作者不能包含控制字符")
    return text


def _validate_display_name(value: Any, label: str = "评论作者") -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是文本")
    text = value.strip()
    if not text:
        raise ValueError(f"{label}不能为空")
    if len(text) > 50:
        raise ValueError(f"{label}不能超过 50 个字符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError(f"{label}不能包含控制字符")
    return text


def ensure_comment_ids_in_post(post: dict[str, Any]) -> dict[str, Any]:
    """为帖子评论补全/去重 ID 与默认字段（原地修改并返回该帖子）。"""
    if not isinstance(post, dict):
        raise ValueError("帖子数据格式错误")
    post["comments"] = _normalize_comments(post.get("comments"))
    return post


def _append_comment(
    post: dict[str, Any],
    content: str,
    *,
    author: str,
    author_display: str,
    parent_id: str | None = None,
) -> dict[str, Any]:
    """向已加载的帖子追加评论（调用方需持有 ``_DATA_LOCK`` 并负责保存）。"""
    post["comments"] = _normalize_comments(post.get("comments"))
    used = {comment["id"] for comment in post["comments"]}
    now = datetime.now()
    comment: dict[str, Any] = {
        "id": _unique_id(f"comment_{int(time.time() * 1000)}", used),
        "npc_name": author_display,
        "content": content,
        "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
        "author": author,
    }
    if parent_id:
        comment["parent_id"] = parent_id
    post["comments"].append(comment)
    return comment


def add_forum_comment(
    character_name: str,
    post_id: Any,
    content: str,
    author_display_name: str | None = None,
) -> dict[str, Any]:
    """为帖子添加一条普通评论（``author='self'``，旧版兼容）。

    返回新评论；帖子不存在或内容不合法时抛 ``ValueError``。
    """
    name = validate_character_name(character_name)
    pid = _coerce_post_id(post_id)
    text = _validate_content(content, "评论内容", max_length=MAX_COMMENT_LENGTH)
    display = _validate_display_name(
        author_display_name if author_display_name is not None else f"{name} 的小号"
    )
    with _DATA_LOCK:
        data = load_forum_data(name)
        post = _find_post(data["posts"], pid)
        if post is None:
            raise ValueError("帖子不存在")
        comment = _append_comment(post, text, author="self", author_display=display)
        save_forum_data(name, data)
    return comment


def add_forum_comment_with_parent(
    character_name: str,
    post_id: Any,
    content: str,
    author: str,
    author_display: str,
    parent_comment_id: Any = None,
) -> dict[str, Any]:
    """为帖子添加一条评论，支持父评论。

    ``author`` 通常为 ``'me'`` / ``'character'`` / ``'npc'``；评论 ID 在帖子内
    保证唯一（修复旧版同毫秒生成重复 ID 的问题）。
    """
    name = validate_character_name(character_name)
    pid = _coerce_post_id(post_id)
    text = _validate_content(content, "评论内容", max_length=MAX_COMMENT_LENGTH)
    author_text = _validate_author(author)
    display = _validate_display_name(author_display)
    parent = _coerce_optional_id(parent_comment_id, "父评论 ID")
    with _DATA_LOCK:
        data = load_forum_data(name)
        post = _find_post(data["posts"], pid)
        if post is None:
            raise ValueError("帖子不存在")
        post["comments"] = _normalize_comments(post.get("comments"))
        if parent is not None and not any(c["id"] == parent for c in post["comments"]):
            raise ValueError("要回复的评论不存在")
        comment = _append_comment(
            post, text, author=author_text, author_display=display, parent_id=parent
        )
        save_forum_data(name, data)
    return comment


def build_comment_tree(comments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把扁平评论列表组装成树（供“推文和回复”页面使用）。

    返回根评论列表（每项带 ``children``，不修改入参）。父评论缺失的评论当作
    根评论；自引用/环会被安全断开，保证每条评论恰好出现一次。
    """
    if not isinstance(comments, list):
        return []
    nodes: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        cid = str(comment.get("id") or "").strip()
        if not cid or cid in nodes:
            continue
        node = dict(comment)
        node["children"] = []
        nodes[cid] = node
        order.append(cid)

    roots: list[dict[str, Any]] = []
    for cid in order:
        node = nodes[cid]
        parent_id = node.get("parent_id")
        parent = nodes.get(str(parent_id)) if parent_id is not None else None
        if parent is not None and parent is not node:
            parent["children"].append(node)
        else:
            if parent is node:
                node["parent_id"] = None
            roots.append(node)

    # 处理环：从根节点出发标记可达节点，剩余节点断开父链后提升为根。
    reachable: set[int] = set()
    stack: list[dict[str, Any]] = list(roots)
    while stack:
        node = stack.pop()
        if id(node) in reachable:
            continue
        reachable.add(id(node))
        for child in node["children"]:
            if id(child) not in reachable:
                stack.append(child)
    for cid in order:
        node = nodes[cid]
        if id(node) in reachable:
            continue
        parent_id = node.get("parent_id")
        parent = nodes.get(str(parent_id)) if parent_id is not None else None
        if parent is not None:
            parent["children"] = [child for child in parent["children"] if child is not node]
        node["parent_id"] = None
        roots.append(node)
        stack = [node]
        while stack:
            current = stack.pop()
            if id(current) in reachable:
                continue
            reachable.add(id(current))
            for child in current["children"]:
                if id(child) not in reachable:
                    stack.append(child)
    return roots


def get_thread_posts(character_name: str) -> list[dict[str, Any]]:
    """获取包含评论的帖子（按时间倒序；用于“推文和回复”页）。"""
    name = validate_character_name(character_name)
    with _DATA_LOCK:
        data = load_forum_data(name)
    threads = [post for post in data["posts"] if post.get("comments")]
    return _sort_posts(threads)


def get_forum_threads(character_name: str) -> list[dict[str, Any]]:
    """旧接口别名，等价于 :func:`get_thread_posts`（返回列表）。"""
    return get_thread_posts(character_name)


# ---------------------------------------------------------------------------
# 点赞
# ---------------------------------------------------------------------------
def _coerce_like_state(like_state: Any) -> bool | None:
    if like_state is None:
        return None
    if isinstance(like_state, bool):
        return like_state
    if isinstance(like_state, int) and like_state in (0, 1):
        return bool(like_state)
    raise ValueError("点赞状态必须是 true 或 false")


def toggle_like_forum_post(
    character_name: str, post_id: Any, like_state: Any = None
) -> dict[str, Any]:
    """点赞/取消点赞。``like_state=None`` 切换，``True``/``False`` 显式设置。

    返回 ``{'likes': int, 'liked_by_me': bool, 'post_id': str}``；帖子不存在或
    状态参数非法时抛 ``ValueError``。``likes`` 不会小于 0。
    """
    name = validate_character_name(character_name)
    pid = _coerce_post_id(post_id)
    state = _coerce_like_state(like_state)
    with _DATA_LOCK:
        data = load_forum_data(name)
        post = _find_post(data["posts"], pid)
        if post is None:
            raise ValueError("帖子不存在")
        current = bool(post.get("liked_by_me", False))
        new_state = (not current) if state is None else state
        likes = _to_nonneg_int(post.get("likes"), 0)
        if new_state != current:
            post["likes"] = likes + 1 if new_state else max(0, likes - 1)
            post["liked_by_me"] = new_state
            save_forum_data(name, data)
        else:
            post["likes"] = likes
            post["liked_by_me"] = current
        result = {
            "likes": int(post["likes"]),
            "liked_by_me": bool(post["liked_by_me"]),
            "post_id": pid,
        }
    return result


def set_forum_post_like(character_name: str, post_id: Any, liked: bool) -> dict[str, Any]:
    """显式设置点赞状态；``liked`` 必须是 bool。"""
    if not isinstance(liked, bool):
        raise ValueError("点赞状态必须是 true 或 false")
    return toggle_like_forum_post(character_name, post_id, like_state=liked)


def like_forum_post(
    character_name: str, post_id: Any, like_state: Any = None
) -> dict[str, Any]:
    """旧路由名兼容：行为与 :func:`toggle_like_forum_post` 相同。"""
    return toggle_like_forum_post(character_name, post_id, like_state=like_state)


def get_liked_forum_posts(character_name: str) -> list[dict[str, Any]]:
    """返回“我点赞的帖子”，按时间倒序。"""
    name = validate_character_name(character_name)
    with _DATA_LOCK:
        data = load_forum_data(name)
    liked = [post for post in data["posts"] if post.get("liked_by_me")]
    return _sort_posts(liked)


def get_likes(character_name: str) -> list[dict[str, Any]]:
    """旧接口别名，等价于 :func:`get_liked_forum_posts`（返回列表）。"""
    return get_liked_forum_posts(character_name)


# ---------------------------------------------------------------------------
# 角色回复（用户回复帖子 + 角色 AI 回复）
# ---------------------------------------------------------------------------
_REPLY_PREFIX_RE = re.compile(r"^回复\s*[:：]\s*")


def generate_character_conversation_reply(
    character_name: str, post_content: str, user_message: str
) -> str:
    """基于角色设定，生成角色对用户回复的 AI 回复文本。

    行为对齐旧版：没有可用 Key 时返回 ``"收到啦～"``，调用失败时返回
    ``"了解！"``，空回复返回 ``"收到啦～"``；结果最多 100 字。
    角色设定文件缺失或回复内容为空时抛 ``ValueError``。
    """
    name, character_prompt = _require_character_prompt(character_name)
    message = _validate_content(user_message, "回复内容", max_length=MAX_COMMENT_LENGTH)
    original_post = "" if post_content is None else str(post_content)
    time_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    prompt = f"""
你是“{name}”，以下是你的角色设定：
{character_prompt}

场景：你的小号在社交平台发了一条动态，下面有一条来自用户的回复。请以你的人设与语气，回复用户的这条话。

原始动态：{original_post}
用户的话：{message}

要求：
1. 中文回复，口语化，贴近真实社交平台风格
2. 35字以内，尽量一到两句
3. 可以自然使用emoji但不要太多
4. 直接输出回复文本，不要任何前后缀
"""
    settings = active_forum_settings()
    max_tokens = min(_to_nonneg_int(settings.get("max_tokens"), 2000) or 2000, 120)
    try:
        raw = _chat_completion(
            prompt,
            settings=settings,
            timeout=20,
            max_tokens=max_tokens,
            thinking=False,
        )
    except AIUnavailableError as exc:
        logger.info("角色回复未调用 AI（%s），使用占位回复", exc)
        return "收到啦～"
    except Exception as exc:
        logger.warning("生成角色会话回复失败: %s", exc)
        return "了解！"

    reply = _REPLY_PREFIX_RE.sub("", ("" if raw is None else str(raw)).strip())
    reply = reply.replace("\\", "\n").strip()
    if not reply:
        return "收到啦～"
    return reply[:100].strip()


def reply_to_post(
    character_name: str,
    post_id: Any,
    content: str,
    parent_comment_id: Any = None,
) -> dict[str, Any]:
    """用户回复帖子并生成角色 AI 回复。

    流程：校验帖子/父评论 → 生成 AI 回复（不持锁）→ 原子写入“我的评论”与
    “角色回复”两条评论（各自拥有唯一 ID，AI 评论的 ``parent_id`` 指向我的评论）。

    返回 ``{'my_comment': {...}, 'ai_comment': {...}, 'post_id': str}``。
    帖子不存在、父评论不存在、内容为空/过长、角色设定缺失时抛 ``ValueError``。
    AI 失败不会丢失用户回复（回复内容会退化为 ``"收到啦～"`` 或 ``"了解！"``）。
    """
    name = validate_character_name(character_name)
    pid = _coerce_post_id(post_id)
    text = _validate_content(content, "回复内容", max_length=MAX_COMMENT_LENGTH)
    parent = _coerce_optional_id(parent_comment_id, "父评论 ID")

    # 1) 先读取上下文并校验；不持锁进行 AI 调用。
    with _DATA_LOCK:
        data = load_forum_data(name)
        post = _find_post(data["posts"], pid)
        if post is None:
            raise ValueError("帖子不存在，无法回复")
        post_content = post["content"]
        if parent is not None and not any(c["id"] == parent for c in post["comments"]):
            raise ValueError("要回复的评论不存在")

    ai_text = generate_character_conversation_reply(name, post_content, text)
    ai_text = (ai_text or "").strip() or "收到啦～"
    if len(ai_text) > MAX_COMMENT_LENGTH:
        ai_text = ai_text[:MAX_COMMENT_LENGTH].strip()

    # 2) 重新读取并写入两条评论（防止 AI 调用期间帖子被删除/修改）。
    with _DATA_LOCK:
        data = load_forum_data(name)
        post = _find_post(data["posts"], pid)
        if post is None:
            raise ValueError("帖子不存在，无法回复")
        post["comments"] = _normalize_comments(post.get("comments"))
        if parent is not None and not any(c["id"] == parent for c in post["comments"]):
            raise ValueError("要回复的评论不存在")
        my_comment = _append_comment(
            post, text, author="me", author_display="我", parent_id=parent
        )
        ai_comment = _append_comment(
            post,
            ai_text,
            author="character",
            author_display=f"{name} 的小号",
            parent_id=my_comment["id"],
        )
        save_forum_data(name, data)

    return {"my_comment": my_comment, "ai_comment": ai_comment, "post_id": pid}


# ---------------------------------------------------------------------------
# AI 发帖（旧版 check_should_post_forum / refresh_forum）
# ---------------------------------------------------------------------------
def _build_forum_post_prompt(
    character_prompt: str,
    time_str: str,
    recent_content: str,
    online_hot_brief: str = "",
) -> str:
    """构建“小号发动态”提示词（沿用旧版文案；联网时融合热点）。"""
    if online_hot_brief:
        return f"""
你有一个瞒着用户的小号推特账号，人设中的朋友圈人物都知道这个账号并会互动，你会在这里发一些比较真实的想法和日常。

角色设定：
{character_prompt}

当前时间：{time_str}
{recent_content}

今日热点参考（可选择性融合，避免机械复述，可以结合相关话题氛围发表个人感受）：
{online_hot_brief}

内容类型和tag使用：
1. 普通动态 - 直接发内容，不需要特殊标记
2. 备忘录类 - 用 #备忘录 tag
3. 情感宣泄 - 用 #心情 #想法 等tag
4. 日常记录 - 用 #日常 #生活 等tag
5. 重要事件 - 用 #记录 #重要 等tag
6. 热点评论 - 结合热点话题发表个人看法，可用相关tag

请根据角色性格和当前状态，可以结合今日热点话题（如果感兴趣），生成一条自然的推特动态。

要求：
- 情感表达直接、真实
- 具有活人感、可以适当结合网络热梗
- 短句不用句号
- 可以使用相关的tag（用#开头）
- 内容长度适中，像真实的推特发言
- 此次输出按一句或者一段话，正常标点符号，不需要加反斜线
- 不要重复最近发过的内容
- 如果要评论热点，请结合个人角色特点和感受，不要流水账式复述

直接输出动态内容，不需要"内容："前缀。
"""
    return f"""
你有一个瞒着用户的小号推特账号，人设中的朋友圈人物都知道这个账号并会互动，你会在这里发一些比较真实的想法和日常。

角色设定：
{character_prompt}

当前时间：{time_str}
{recent_content}

内容类型和tag使用：
1. 普通动态 - 直接发内容，不需要特殊标记
2. 备忘录类 - 用 #备忘录 tag
3. 情感宣泄 - 用 #心情 #想法 等tag
4. 日常记录 - 用 #日常 #生活 等tag
5. 重要事件 - 用 #记录 #重要 等tag

请根据角色性格和当前状态，随机选择一种内容类型，生成一条自然的推特动态。

要求：
- 情感表达直接、真实
- 具有活人感、可以适当结合网络热梗
- 短句不用句号
- 可以使用相关的tag（用#开头）
- 内容长度适中，像真实的推特发言
- 此次输出按一句或者一段话，正常标点符号，不需要加反斜线
- 不要重复最近发过的内容

直接输出动态内容，不需要"内容："前缀。
"""


_POST_PREFIX_RE = re.compile(r"^内容\s*[:：]\s*")


def _clean_post_content(reply: str) -> str:
    """清理 AI 动态内容：去“内容：”前缀、占位符，处理反斜线并限制长度。"""
    content = ("" if reply is None else str(reply)).strip()
    content = _POST_PREFIX_RE.sub("", content)
    content = content.replace("[具体的动态内容]", "").strip()
    content = content.replace("\\", "\n").strip()
    if len(content) > MAX_POST_CONTENT:
        content = content[:MAX_POST_CONTENT].strip()
    return content


def _online_search_available() -> bool:
    """联网热点是否可用。

    ``ENABLE_ONLINE_API`` 必须开启，并且在线模型卡片能解析出 API Key——Key 可以
    来自 ``ONLINE_API_KEY``，也可以来自共享的 ``DEEPSEEK_API_KEY``（由
    :func:`app.config_store.active_online_settings` 统一回退）。
    """
    try:
        cfg = load_config()
    except Exception as exc:  # pragma: no cover - 配置异常时跳过联网
        logger.warning("读取联网配置失败，跳过热点检索: %s", exc)
        return False
    if not bool(cfg.get("ENABLE_ONLINE_API", False)):
        return False
    try:
        settings = active_online_settings()
    except Exception as exc:  # pragma: no cover - 配置异常时跳过联网
        logger.warning("读取联网模型配置失败，跳过热点检索: %s", exc)
        return False
    return bool(str(settings.get("api_key") or "").strip())


def _fetch_online_hot_topics(
    *, count_text: str = "3-5条", max_lines: int = 5, max_tokens_cap: int = 300
) -> str:
    """使用 DeepSeek 服务端联网搜索工具获取今日热点摘要。

    只需要 ``ENABLE_ONLINE_API`` 开启（Key 可来自共享 ``DEEPSEEK_API_KEY``，不再要求
    单独的 ``ONLINE_API_KEY``）。DeepSeek 请求会用 ``deepseek-flash``（服务端联网工具
    目前只支持该模型）并带上 ``deepseek_web_search`` 工具；未启用/无 Key/工具调用失败
    时返回空字符串，**绝不阻断**发帖或喜欢动态生成。
    """
    try:
        cfg = load_config()
    except Exception as exc:  # pragma: no cover - 配置异常时跳过联网
        logger.warning("读取联网配置失败，跳过热点检索: %s", exc)
        return ""
    if not bool(cfg.get("ENABLE_ONLINE_API", False)):
        return ""
    online_prompt = (
        f"请用简洁要点汇总'今天'中文互联网主要新闻与热点（{count_text}），不要涉及政治敏感话题和政治人物。"
        "偏向话题与趋势，不要细节长文；每条不超过30字；"
        "只输出纯文本多行，不要编号、不要任何额外解释。"
    )
    try:
        settings = dict(active_online_settings())
        model_name = str(settings.get("model") or "").strip()
        if (
            deepseek_api.uses_deepseek_features(settings.get("base_url"), model_name)
            and model_name != deepseek_api.FLASH_MODEL
        ):
            # DeepSeek 服务端联网工具仅支持 deepseek-flash。
            settings["model"] = deepseek_api.FLASH_MODEL
        cap = min(_to_nonneg_int(settings.get("max_tokens"), 2000) or 2000, max_tokens_cap)
        text = _chat_completion(
            online_prompt,
            settings=settings,
            timeout=20,
            max_tokens=cap,
            tools=[dict(deepseek_api.WEB_SEARCH_TOOL)],
            thinking=False,
        )
    except Exception as exc:
        logger.warning("联网热点检索失败，将使用常规生成: %s", exc)
        return ""
    lines = [line.strip() for line in ("" if text is None else str(text)).splitlines() if line.strip()]
    return "\n".join(lines[:max_lines])


def generate_forum_post(
    character_name: str,
    *,
    use_online: bool | None = None,
    online_chance: float = 0.5,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """调用 AI 生成一条角色小号动态（旧版 ``check_should_post_forum`` 的核心）。

    Parameters
    ----------
    character_name:
        角色名（prompt 主干）。
    use_online:
        ``None``（默认）按旧版行为以 ``online_chance`` 概率尝试联网热点；
        ``True`` 强制尝试（仍需 ``ENABLE_ONLINE_API`` 开启且有可用 Key，Key 可共享
        ``DEEPSEEK_API_KEY``）；``False`` 禁用联网。联网热点使用 DeepSeek 服务端
        ``deepseek_web_search`` 工具（模型自动纠正为 ``deepseek-flash``）。
    online_chance:
        0~1 之间的联网尝试概率（仅 ``use_online=None`` 时生效）。
    rng:
        可注入的随机源（测试用；默认使用 ``random`` 模块）。

    Returns
    -------
    dict
        ``{'should_post': bool, 'content': str, 'used_online': bool}``。
        AI 回复清洗后长度 ≤ 5 时 ``should_post=False``、``content=""``。

    Raises
    ------
    ValueError
        角色名/角色设定/参数不合法。
    AIUnavailableError / AIError
        未配置模型或 AI 调用失败（不会像旧版那样伪造占位动态）。
    """
    name, character_prompt = _require_character_prompt(character_name)
    if use_online is not None and not isinstance(use_online, bool):
        raise ValueError("use_online 必须是布尔值或 None")
    chance = _to_float(online_chance, None)
    if chance is None or chance < 0 or chance > 1:
        raise ValueError("online_chance 必须在 0 到 1 之间")
    random_source = rng if rng is not None else random

    # 联网热点使用 DeepSeek 服务端 web_search 工具；Key 可来自共享 DEEPSEEK_API_KEY。
    online_enabled = _online_search_available()
    if use_online is None:
        should_try_online = online_enabled and random_source.random() < chance
    else:
        should_try_online = use_online and online_enabled

    # 最近发过的内容（最多 3 条）用于避免重复。
    recent_posts = get_forum_posts(name, limit=5)
    recent_snippets = [post["content"] for post in recent_posts[:3] if post["content"]]
    recent_content = ""
    if recent_snippets:
        recent_content = "\n最近发过的内容：\n" + "\n".join(
            f"- {content}" for content in recent_snippets
        )

    online_hot_brief = ""
    if should_try_online:
        online_hot_brief = _fetch_online_hot_topics(
            count_text="3-5条", max_lines=5, max_tokens_cap=300
        )

    time_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    prompt = _build_forum_post_prompt(character_prompt, time_str, recent_content, online_hot_brief)
    settings = active_forum_settings()
    raw = _chat_completion(prompt, settings=settings, timeout=30, thinking=False)
    content = _clean_post_content(raw)
    should_post = len(content) > 5
    return {
        "should_post": should_post,
        "content": content if should_post else "",
        "used_online": bool(online_hot_brief),
    }


def check_should_post_forum(
    character_name: str,
    *,
    use_online: bool | None = None,
    online_chance: float = 0.5,
    rng: random.Random | None = None,
) -> tuple[bool, str]:
    """旧版兼容封装：返回 ``(should_post, content)``。

    与旧版不同：AI 不可用/失败时不再返回随机占位内容，而是抛出
    :class:`AIError`（由上层给出友好提示）。
    """
    result = generate_forum_post(
        character_name, use_online=use_online, online_chance=online_chance, rng=rng
    )
    return result["should_post"], result["content"]


def refresh_forum(
    character_name: str,
    *,
    generate_npcs: bool = True,
    use_online: bool | None = None,
    online_chance: float = 0.5,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """“看新动态”：AI 生成一条新帖并写入（等价旧版 ``/api/forum/refresh``）。

    成功返回 ``{'has_new_content': True, 'post': {...}}``；AI 认为没有可发内容时
    返回 ``{'has_new_content': False, 'message': '暂时没有新的论坛动态'}``。
    ``generate_npcs=True`` 时按 NPC 配置生成 NPC 评论（旧版行为）。
    AI/角色设定错误会向上抛出（ValueError / AIError / AIUnavailableError）。
    """
    name = validate_character_name(character_name)
    result = generate_forum_post(
        name, use_online=use_online, online_chance=online_chance, rng=rng
    )
    if not result["should_post"]:
        return {"has_new_content": False, "message": "暂时没有新的论坛动态"}
    post = add_forum_post(name, result["content"], generate_npcs=generate_npcs, rng=rng)
    return {"has_new_content": True, "post": post}


# ---------------------------------------------------------------------------
# 手动发帖 / NPC 评论补生成
# ---------------------------------------------------------------------------
def add_forum_post(
    character_name: str,
    content: str,
    *,
    generate_npcs: bool = True,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """添加一条帖子（手动发帖或 AI 刷新共用），返回新帖子。

    * ``likes`` 随机 5~50（旧版行为），``liked_by_me=False``；
    * ``generate_npcs=True`` 时按 NPC 配置生成 NPC 评论（未配置 NPC 则跳过）；
      NPC 生成失败不会阻止发帖；
    * 每个角色最多保留最新 100 条帖子；
    * 帖子 ID 在文件内唯一（毫秒时间戳 + 冲突后缀，修复旧版同秒重复）。
    """
    name = validate_character_name(character_name)
    text = _validate_content(content, "帖子内容", max_length=MAX_POST_CONTENT)
    random_source = rng if rng is not None else random

    npc_comments: list[dict[str, Any]] = []
    if generate_npcs:
        try:
            from app import npc as npc_module

            npc_comments = npc_module.generate_npc_comments(name, text, rng=rng)
        except Exception as exc:
            logger.warning("生成 NPC 评论失败，已跳过: %s", exc)
            npc_comments = []

    with _DATA_LOCK:
        data = load_forum_data(name)
        posts = data["posts"]
        used = {post["id"] for post in posts}
        now = datetime.now()
        new_post: dict[str, Any] = {
            "id": _unique_id(f"post_{int(time.time() * 1000)}", used),
            "content": text,
            "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
            "likes": random_source.randint(5, 50),
            "liked_by_me": False,
            "comments": _normalize_comments(npc_comments),
        }
        posts.append(new_post)
        if len(posts) > MAX_POSTS:
            posts = sorted(posts, key=_post_sort_key)[-MAX_POSTS:]
        data["posts"] = posts
        save_forum_data(name, data)
    return new_post


def generate_npc_comments_for_post(
    character_name: str,
    post_id: Any,
    *,
    replace: bool = False,
    reply_probability: float | None = None,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """为已有帖子手动生成 NPC 评论并追加（旧版没有的便捷入口）。

    ``replace=True`` 时先移除该帖已有的 NPC 评论（``author == 'npc'``，旧数据中
    缺 author 的评论也视为 NPC 评论），再写入新生成的评论；``me`` / ``character``
    的评论不受影响。返回本次新增的评论列表（带唯一 ID）。
    """
    name = validate_character_name(character_name)
    pid = _coerce_post_id(post_id)
    from app import npc as npc_module

    with _DATA_LOCK:
        data = load_forum_data(name)
        post = _find_post(data["posts"], pid)
        if post is None:
            raise ValueError("帖子不存在")
        post_content = post["content"]

    generated = npc_module.generate_npc_comments(
        name, post_content, reply_probability=reply_probability, rng=rng
    )
    with _DATA_LOCK:
        data = load_forum_data(name)
        post = _find_post(data["posts"], pid)
        if post is None:
            raise ValueError("帖子不存在")
        post["comments"] = _normalize_comments(post.get("comments"))
        removed = False
        if replace:
            before = len(post["comments"])
            post["comments"] = [c for c in post["comments"] if c.get("author") != "npc"]
            removed = len(post["comments"]) != before
        used = {c["id"] for c in post["comments"]}
        added: list[dict[str, Any]] = []
        for index, comment in enumerate(generated):
            if not isinstance(comment, dict):
                continue
            entry = dict(comment)
            raw_id = str(entry.get("id") or "").strip()
            if not raw_id or raw_id in used:
                raw_id = _unique_id(f"comment_{int(time.time() * 1000)}_{index}", used)
            used.add(raw_id)
            entry["id"] = raw_id
            entry.setdefault("author", "npc")
            entry.setdefault("npc_name", "NPC")
            entry.setdefault("content", "")
            entry.setdefault("timestamp", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            post["comments"].append(entry)
            added.append(entry)
        if added or removed:
            save_forum_data(name, data)
    return added


# ---------------------------------------------------------------------------
# 喜欢动态（AI 生成的外部博文）
# ---------------------------------------------------------------------------
def _build_likes_feed_prompt(
    character_name: str, character_prompt: str, online_hot_brief: str = ""
) -> str:
    if online_hot_brief:
        return f"""
你在做内容聚合，给角色“{character_name}”挑选他会喜欢的3条中文博文（每条不超过60字）。
角色设定：
{character_prompt}

今日热点（仅作参考，避免机械复述，可融合相关话题与氛围）：
{online_hot_brief}

请严格按以下要求输出：
1) 仅输出三行内容，不要任何额外说明或序号
2) 每行格式：作者名 - 文本内容（可含#话题）
3) 不要使用反斜线 \\, 不要用 \\n 或 \\\\ 分隔，直接正常标点与空格
4) 不要使用引号或代码块
"""
    return f"""
你在做内容聚合，给角色“{character_name}”挑选他会喜欢的3条中文博文（每条不超过60字）。
角色设定：
{character_prompt}

如果具备联网能力，请结合当日热门趋势或资讯做简洁融合；否则输出贴合其性格与日常审美的生活化内容。

请严格按以下要求输出：
1) 仅输出三行内容，不要任何额外说明或序号
2) 每行格式：作者名 - 文本内容（可含#话题）
3) 不要使用反斜线 \\, 不要用 \\n 或 \\\\ 分隔，直接正常标点与空格
4) 不要使用引号或代码块
"""


def generate_likes_feed_items(
    character_name: str,
    use_online: bool = False,
    *,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """调用 AI 生成最多 3 条“角色会喜欢的外部博文”（不落盘）。

    返回 ``[{author, content, timestamp, likes, replies}, ...]``；
    ``use_online=True``、配置开启联网且在线模型可用（可共享 DeepSeek Key）时，先用
    DeepSeek 服务端联网工具取热点摘要再生成（工具失败自动回退本地提示词）。
    角色设定缺失、无可用模型或 AI 调用失败时抛出异常（``ValueError`` /
    ``AIUnavailableError`` / ``AIError``），不再返回旧版的无 Key 占位内容。
    """
    name, character_prompt = _require_character_prompt(character_name)
    random_source = rng if rng is not None else random
    time_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    online_hot_brief = ""
    if use_online and _online_search_available():
        online_hot_brief = _fetch_online_hot_topics(
            count_text="5-8条", max_lines=8, max_tokens_cap=500
        )

    prompt = _build_likes_feed_prompt(name, character_prompt, online_hot_brief)
    settings = active_forum_settings()
    max_tokens = min(_to_nonneg_int(settings.get("max_tokens"), 2000) or 2000, 400)
    raw = _chat_completion(
        prompt, settings=settings, timeout=25, max_tokens=max_tokens, thinking=False
    )
    reply = ("" if raw is None else str(raw)).strip()
    if not reply:
        raise AIError("AI 返回了空内容，请稍后重试")

    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    items: list[dict[str, Any]] = []
    for line in lines[:3]:
        if " - " in line:
            author, content = line.split(" - ", 1)
        elif "-" in line:
            author, content = line.split("-", 1)
        else:
            author, content = "博主", line
        author_text = author.strip()[:20] or "博主"
        safe_content = content.replace("\\", "").strip()
        if not safe_content:
            continue
        items.append(
            {
                "author": author_text,
                "content": safe_content,
                "timestamp": time_str,
                "likes": random_source.randint(20, 500),
                "replies": random_source.randint(0, 120),
            }
        )
    if not items:
        fallback_content = reply.replace("\\", "").strip()[:60]
        if not fallback_content:
            raise AIError("AI 返回了空内容，请稍后重试")
        items = [
            {
                "author": "博主",
                "content": fallback_content,
                "timestamp": time_str,
                "likes": random_source.randint(20, 500),
                "replies": random_source.randint(0, 120),
            }
        ]
    return items


def get_likes_feed(character_name: str) -> list[dict[str, Any]]:
    """获取 AI 生成的“喜欢动态”列表，按时间倒序（新的在前）。

    旧数据缺失的 ``id / likes / replies`` 会被稳定补齐（不会每次变化）；
    不修改磁盘文件。
    """
    name = validate_character_name(character_name)
    with _DATA_LOCK:
        data = load_forum_data(name)
    return sorted(
        data["liked_feed"],
        key=lambda item: (str(item.get("timestamp") or ""), _natural_id_key(item.get("id"))),
        reverse=True,
    )


def refresh_likes_feed(
    character_name: str,
    *,
    use_online: bool | None = None,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """生成并追加新的喜欢动态（等价旧版 ``/api/forum/refresh_likes``）。

    ``use_online=None`` 时按配置 ``ENABLE_ONLINE_API`` 与可用 Key（可共享
    ``DEEPSEEK_API_KEY``）决定是否尝试联网；``True``/``False`` 可显式覆盖。成功返回
    ``{'has_new_content': True, 'items': [...]}``；AI 无结果时返回
    ``{'has_new_content': False, 'message': '暂时没有新的喜欢'}``。
    AI 错误向上抛出。
    """
    name = validate_character_name(character_name)
    if use_online is None:
        use_online_flag = _online_search_available()
    elif isinstance(use_online, bool):
        use_online_flag = use_online
    else:
        raise ValueError("use_online 必须是布尔值或 None")
    items = generate_likes_feed_items(name, use_online=use_online_flag, rng=rng)
    if not items:
        return {"has_new_content": False, "message": "暂时没有新的喜欢"}
    random_source = rng if rng is not None else random
    now_ms = int(time.time() * 1000)
    with _DATA_LOCK:
        data = load_forum_data(name)
        feed = data["liked_feed"]
        used = {item["id"] for item in feed}
        stored: list[dict[str, Any]] = []
        for index, item in enumerate(items):
            entry = dict(item)
            entry["id"] = _unique_id(f"liked_{now_ms}_{index}", used)
            used.add(entry["id"])
            entry.setdefault("likes", random_source.randint(20, 500))
            entry.setdefault("replies", random_source.randint(0, 120))
            feed.append(entry)
            stored.append(entry)
        data["liked_feed"] = feed
        save_forum_data(name, data)
    return {"has_new_content": True, "items": stored}


def delete_likes_feed_item(character_name: str, item_id: Any) -> dict[str, Any]:
    """删除喜欢动态中的一项；不存在时抛 ``ValueError("未找到该喜欢项")``。"""
    name = validate_character_name(character_name)
    if isinstance(item_id, bool) or item_id is None:
        raise ValueError("喜欢项 ID 无效")
    text = str(item_id).strip()
    if not text:
        raise ValueError("喜欢项 ID 无效")
    with _DATA_LOCK:
        data = load_forum_data(name)
        feed = data["liked_feed"]
        remaining = [item for item in feed if item["id"] != text]
        if len(remaining) == len(feed):
            raise ValueError("未找到该喜欢项")
        data["liked_feed"] = remaining
        save_forum_data(name, data)
    return {"message": "已移除", "item_id": text}


# ---------------------------------------------------------------------------
# 头像
# ---------------------------------------------------------------------------
def _avatar_candidates(character_name: str) -> list[Path]:
    name = validate_character_name(character_name)
    avatar_dir = paths.forum_avatar_dir()
    return [_safe_join(avatar_dir, f"{name}_avatar.{ext}") for ext in AVATAR_EXTENSIONS]


def avatar_path(character_name: str) -> Path | None:
    """返回角色头像文件路径；没有头像返回 ``None``（不创建目录/文件）。"""
    for candidate in _avatar_candidates(character_name):
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def get_avatar(character_name: str) -> dict[str, Any]:
    """获取头像元信息（不返回二进制内容，原生 UI 可直接用 ``path`` 加载图片）。

    返回 ``{'exists': bool, 'character': str, 'filename': str|None,
    'path': str|None, 'mime_type': str|None}``；头像不存在不抛异常。
    """
    name = validate_character_name(character_name)
    path = avatar_path(name)
    if path is None:
        return {
            "exists": False,
            "character": name,
            "filename": None,
            "path": None,
            "mime_type": None,
        }
    ext = path.suffix.lower().lstrip(".")
    mime_type = AVATAR_MIME_TYPES.get(ext) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return {
        "exists": True,
        "character": name,
        "filename": path.name,
        "path": str(path),
        "mime_type": mime_type,
    }


def _detect_image_extension(payload: bytes) -> str | None:
    """根据文件魔数识别图片格式，返回 ``png/jpg/gif/webp`` 或 ``None``。"""
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if payload.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if payload.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "webp"
    return None


def _format_size_limit(max_bytes: int) -> str:
    if max_bytes >= 1024 * 1024:
        megabytes = max_bytes / (1024 * 1024)
        if float(megabytes).is_integer():
            return f"{int(megabytes)}MB"
        return f"{megabytes:.1f}MB"
    if max_bytes >= 1024:
        return f"{max_bytes / 1024:.1f}KB"
    return f"{max_bytes} 字节"


def upload_avatar(
    character_name: str,
    data: bytes | bytearray | None = None,
    filename: str | None = None,
    *,
    source_path: str | os.PathLike[str] | None = None,
    max_bytes: int = MAX_AVATAR_BYTES,
) -> dict[str, Any]:
    """上传角色头像（保存为 ``<data>/forum_data/avatar/<角色>_avatar.<ext>``）。

    两种调用方式（二选一）：

    * ``upload_avatar("角色1", data=png_bytes, filename="avatar.png")``
    * ``upload_avatar("角色1", source_path=r"C:\\...\\avatar.png")``

    后端会校验扩展名、文件大小（默认 5MB）和图片魔数，并以**实际图片格式**
    决定最终扩展名（例如 PNG 内容即使名为 ``x.jpg`` 也会保存为 ``.png``）。
    旧头像（其他扩展名）会被替换。

    返回 ``{'message', 'character', 'filename', 'path', 'mime_type', 'size'}``；
    输入不合法抛 ``ValueError``。
    """
    name = validate_character_name(character_name)
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("头像大小上限无效")
    if data is not None and source_path is not None:
        raise ValueError("请只提供 data 或 source_path 中的一种")
    if data is None and source_path is None:
        raise ValueError("没有提供头像文件")

    if source_path is not None:
        try:
            source = Path(source_path).expanduser()
        except TypeError as exc:
            raise ValueError("头像文件路径无效") from exc
        try:
            if not source.is_file():
                raise ValueError("找不到头像文件")
            size = source.stat().st_size
        except ValueError:
            raise
        except OSError as exc:
            raise ValueError(f"读取头像文件失败：{exc}") from exc
        if size <= 0:
            raise ValueError("头像文件为空")
        if size > max_bytes:
            raise ValueError(f"头像文件不能超过 {_format_size_limit(max_bytes)}")
        try:
            payload = source.read_bytes()
        except OSError as exc:
            raise ValueError(f"读取头像文件失败：{exc}") from exc
        if filename is None:
            filename = source.name
    else:
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("头像数据必须是二进制内容")
        payload = bytes(data)
        if not payload:
            raise ValueError("头像文件为空")
        if len(payload) > max_bytes:
            raise ValueError(f"头像文件不能超过 {_format_size_limit(max_bytes)}")
        if filename is None:
            raise ValueError("缺少文件名，无法判断图片格式")

    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("文件名无效")
    extension = filename.rsplit(".", 1)[1].lower() if "." in filename else ""
    if extension not in AVATAR_EXTENSIONS:
        raise ValueError("不支持的文件格式，请上传 PNG、JPG、JPEG、GIF 或 WebP 格式的图片")
    detected = _detect_image_extension(payload)
    if detected is None:
        raise ValueError("文件内容不是有效的图片，请上传 PNG、JPG、GIF 或 WebP 格式的图片")

    canonical = "jpg" if detected == "jpeg" else detected
    target_name = f"{name}_avatar.{canonical}"
    with _DATA_LOCK:
        _ensure_forum_dirs()
        avatar_dir = paths.forum_avatar_dir()
        target = _safe_join(avatar_dir, target_name)
        for old_candidate in _avatar_candidates(name):
            if old_candidate != target and old_candidate.is_file():
                try:
                    old_candidate.unlink()
                except OSError as exc:
                    logger.warning("删除旧头像失败 %s: %s", old_candidate, exc)
        _atomic_write_bytes(target, payload)
    return {
        "message": "头像上传成功",
        "character": name,
        "filename": target_name,
        "path": str(target),
        "mime_type": AVATAR_MIME_TYPES.get(canonical, "application/octet-stream"),
        "size": len(payload),
    }


def delete_avatar(character_name: str) -> dict[str, Any]:
    """删除角色头像；不存在时抛 ``ValueError("头像不存在")``。"""
    name = validate_character_name(character_name)
    removed: list[Path] = []
    with _DATA_LOCK:
        for candidate in _avatar_candidates(name):
            try:
                if candidate.is_file():
                    candidate.unlink()
                    removed.append(candidate)
            except OSError as exc:
                raise ValueError(f"删除头像失败：{exc}") from exc
    if not removed:
        raise ValueError("头像不存在")
    return {"message": "头像删除成功", "character": name}


# ---------------------------------------------------------------------------
# 角色改名迁移（供 app.prompts.rename_prompt 调用）
# ---------------------------------------------------------------------------
def rename_character(old_name: str, new_name: str) -> dict[str, Any]:
    """角色改名时迁移论坛数据文件与头像。

    由 :func:`app.prompts.rename_prompt` 在 prompt 文件改名后调用：把
    ``forum_data_<旧>.json`` 重命名为 ``forum_data_<新>.json``，并把
    ``<旧>_avatar.<ext>`` 迁移为 ``<新>_avatar.<ext>``。喜欢动态、帖子等都在
    数据文件内一并迁移；``npc_config.json`` 与角色名无关，不需要迁移。

    返回 ``{'renamed': bool, 'old': str, 'new': str, 'migrated': [str, ...]}``。
    ``migrated`` 可能包含 ``'data'`` 与 ``'avatar.<ext>'``。新旧同名时直接返回
    ``renamed=False``；目标数据文件已存在而源数据也存在时抛 ``ValueError``
    （避免覆盖）；头像目标已存在时跳过该头像并记录警告。
    """
    old = validate_character_name(old_name)
    new = validate_character_name(new_name)
    if old == new:
        return {"renamed": False, "old": old, "new": new, "migrated": []}
    migrated: list[str] = []
    with _DATA_LOCK:
        data_dir, avatar_dir = _ensure_forum_dirs()
        old_data = _safe_join(data_dir, f"forum_data_{old}.json")
        new_data = _safe_join(data_dir, f"forum_data_{new}.json")
        if old_data.exists() and new_data.exists():
            raise ValueError(f"角色「{new}」的论坛数据已存在，无法迁移")
        if old_data.exists():
            os.replace(old_data, new_data)
            migrated.append("data")
        old_avatars = [
            candidate
            for candidate in (_safe_join(avatar_dir, f"{old}_avatar.{ext}") for ext in AVATAR_EXTENSIONS)
            if candidate.is_file()
        ]
        if old_avatars and avatar_path(new) is not None:
            logger.warning("角色「%s」已有头像，跳过头像迁移", new)
        else:
            for old_avatar in old_avatars:
                ext = old_avatar.suffix.lower().lstrip(".")
                new_avatar = _safe_join(avatar_dir, f"{new}_avatar.{ext}")
                if new_avatar.exists():
                    logger.warning("目标头像已存在，跳过迁移: %s", new_avatar)
                    continue
                os.replace(old_avatar, new_avatar)
                migrated.append(f"avatar.{ext}")
    return {"renamed": bool(migrated), "old": old, "new": new, "migrated": migrated}


# ---------------------------------------------------------------------------
# NPC 模块的惰性导出（方便 UI 只 import app.forum）
# ---------------------------------------------------------------------------
_NPC_REEXPORTS = frozenset(
    {
        "DEFAULT_NPC_SETTINGS",
        "LANGUAGE_STYLES",
        "RELATIONSHIPS",
        "MAX_NPCS",
        "DEFAULT_REPLY_PROBABILITY",
        "npc_config_path",
        "get_npc_settings",
        "load_npc_config",
        "save_npc_config",
        "save_npc_settings",
        "normalize_npc_settings",
        "generate_npc_comments",
        "generate_configured_npc_comments",
        "generate_smart_npc_reply",
        "generate_fallback_reply",
    }
)


def __getattr__(name: str) -> Any:
    if name in _NPC_REEXPORTS:
        from app import npc as npc_module

        return getattr(npc_module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    # exceptions & constants
    "AIError",
    "AIUnavailableError",
    "MAX_POSTS",
    "MAX_POST_CONTENT",
    "MAX_COMMENT_LENGTH",
    "MAX_AVATAR_BYTES",
    "AVATAR_EXTENSIONS",
    # characters & prompts
    "validate_character_name",
    "list_characters",
    "list_character_names",
    "load_character_prompt",
    # data
    "forum_data_path",
    "load_forum_data",
    "save_forum_data",
    # posts
    "get_forum_posts",
    "get_forum_post",
    "get_character_forum_posts",
    "add_forum_post",
    "delete_forum_post",
    "delete_forum_post_by_id",
    # threads & comments
    "get_thread_posts",
    "get_forum_threads",
    "build_comment_tree",
    "ensure_comment_ids_in_post",
    "add_forum_comment",
    "add_forum_comment_with_parent",
    "generate_character_conversation_reply",
    "reply_to_post",
    "generate_npc_comments_for_post",
    # likes
    "toggle_like_forum_post",
    "set_forum_post_like",
    "like_forum_post",
    "get_liked_forum_posts",
    "get_likes",
    # AI post
    "generate_forum_post",
    "check_should_post_forum",
    "refresh_forum",
    # likes feed
    "generate_likes_feed_items",
    "get_likes_feed",
    "refresh_likes_feed",
    "delete_likes_feed_item",
    # avatar
    "avatar_path",
    "get_avatar",
    "upload_avatar",
    "delete_avatar",
    # character rename (used by app.prompts.rename_prompt)
    "rename_character",
    # NPC re-exports
    *_NPC_REEXPORTS,
]
