# -*- coding: utf-8 -*-
"""Read, validate and atomically update config.py while preserving comments."""
from __future__ import annotations

import ast
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from filelock import FileLock

from app import paths
from app.deepseek import (
    DEFAULT_MODEL,
    FLASH_MODEL,
    OFFICIAL_BASE_URL,
    PRO_MODEL,
    is_deepseek_base,
    resolve_key as _resolve_shared_key,
)
from app.config_schema import (
    DEFAULTS,
    FIELD_MAP,
    FIELDS,
    HIDDEN_KEYS,
    Field,
)

LINE_RE = re.compile(r"^(\s*)([A-Za-z_]\w*)(\s*=\s*)(.*?)(\r?\n)?$")
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
URL_RE = re.compile(r"^https?://", re.I)


class ConfigError(ValueError):
    """User-facing configuration validation error."""


def _lock_path() -> str:
    return str(paths.config_path()) + ".lock"


def _parse_config_text(text: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = LINE_RE.match(line)
        if not m:
            continue
        key = m.group(2)
        rhs = m.group(4).strip()
        if not rhs:
            continue
        try:
            data[key] = ast.literal_eval(rhs)
        except Exception:
            # Tolerate values that are not valid Python literals by keeping the
            # raw text; fields validated by the UI will reject them later.
            data[key] = rhs
    return data


def load_raw_config() -> dict[str, Any]:
    """Load exactly what is in config.py (no defaults merged)."""
    cfg_path = paths.config_path()
    if not cfg_path.exists():
        return {}
    try:
        text = cfg_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = cfg_path.read_text(encoding="gbk", errors="replace")
    return _parse_config_text(text)


def load_config() -> dict[str, Any]:
    """Load config merged over defaults, with safe per-key types."""
    raw = load_raw_config()
    cfg: dict[str, Any] = dict(DEFAULTS)
    cfg.update(raw)
    # Normalize fields that have strict types so a manually edited file cannot
    # crash the UI.  Invalid values fall back to the default silently here;
    # explicit saves report errors.
    for field_def in FIELDS:
        try:
            cfg[field_def.key] = coerce_value(field_def, cfg.get(field_def.key, field_def.default))
        except ConfigError:
            cfg[field_def.key] = field_def.default
    cfg["LISTEN_LIST"] = normalize_listen_list(cfg.get("LISTEN_LIST"))
    cfg["CHAT_TYPE_OVERRIDES"] = normalize_chat_type_overrides(cfg.get("CHAT_TYPE_OVERRIDES"))
    try:
        cfg["CONFIG_SCHEMA_VERSION"] = int(cfg.get("CONFIG_SCHEMA_VERSION", DEFAULTS.get("CONFIG_SCHEMA_VERSION", 2)))
    except Exception:
        cfg["CONFIG_SCHEMA_VERSION"] = DEFAULTS.get("CONFIG_SCHEMA_VERSION", 2)
    return cfg


def normalize_chat_type_overrides(value: Any) -> dict[str, str]:
    """Accept only explicit friend/group overrides; unknown values are ignored."""
    result: dict[str, str] = {}
    if isinstance(value, dict):
        for name, kind in value.items():
            clean_name = str(name).strip()
            clean_kind = str(kind).strip().lower()
            if not clean_name:
                continue
            if clean_kind in ("group", "群聊", "群"):
                result[clean_name] = "group"
            elif clean_kind in ("friend", "private", "私聊"):
                result[clean_name] = "friend"
    return result


def _validate_chat_type_overrides(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigError("聊天类型映射格式不正确")
    result: dict[str, str] = {}
    for name, kind in value.items():
        clean_name = str(name).strip()
        clean_kind = str(kind).strip().lower()
        if not clean_name:
            raise ConfigError("聊天类型映射中存在空名称")
        if clean_kind in ("group", "群聊", "群"):
            result[clean_name] = "group"
        elif clean_kind in ("friend", "private", "私聊"):
            result[clean_name] = "friend"
        elif clean_kind in ("", "auto", "自动", "自动识别"):
            continue
        else:
            raise ConfigError(f"聊天「{clean_name}」的类型只能是群聊或私聊")
    return result


def get_chat_type_overrides() -> dict[str, str]:
    return normalize_chat_type_overrides(load_config().get("CHAT_TYPE_OVERRIDES"))


def save_chat_type_overrides(overrides: dict[str, str]) -> dict[str, str]:
    clean = _validate_chat_type_overrides(overrides)
    save_config({"CHAT_TYPE_OVERRIDES": clean})
    return clean


def normalize_listen_list(value: Any) -> list[list[str]]:
    result: list[list[str]] = []
    if not isinstance(value, (list, tuple)):
        return result
    for item in value:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            nick = str(item[0]).strip()
            prompt = str(item[1]).strip()
            if nick and prompt:
                result.append([nick, prompt])
    return result


def coerce_value(field_def: Field, value: Any) -> Any:
    """Validate/convert one value according to its schema field."""
    key = field_def.key
    label = field_def.label
    kind = field_def.kind

    if value is None:
        value = "" if kind not in ("bool",) else False

    if kind == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "on", "是"):
            return True
        if text in ("0", "false", "no", "off", "否", ""):
            return False
        raise ConfigError(f"「{label}」应为开启或关闭")

    if kind == "select":
        options = tuple(str(option) for option in (field_def.options or ()))
        text = str(value).strip()
        if text not in options:
            if options:
                raise ConfigError(f"「{label}」只能是：{' / '.join(options)}")
            raise ConfigError(f"「{label}」不是有效选项")
        return text

    if kind == "int":
        try:
            if isinstance(value, bool):
                raise ValueError
            if isinstance(value, float):
                if not value.is_integer():
                    raise ValueError
                num = int(value)
            else:
                text = str(value).strip()
                if not re.fullmatch(r"[+-]?\d+", text):
                    raise ValueError
                num = int(text)
        except (ValueError, TypeError):
            raise ConfigError(f"「{label}」必须是整数")
        if field_def.min is not None and num < field_def.min:
            raise ConfigError(f"「{label}」不能小于 {int(field_def.min)}")
        if field_def.max is not None and num > field_def.max:
            raise ConfigError(f"「{label}」不能大于 {int(field_def.max)}")
        return num

    if kind == "float":
        try:
            if isinstance(value, bool):
                raise ValueError
            num = float(str(value).strip()) if not isinstance(value, (int, float)) else float(value)
        except (ValueError, TypeError):
            raise ConfigError(f"「{label}」必须是数字")
        if field_def.min is not None and num < field_def.min - 1e-9:
            raise ConfigError(f"「{label}」不能小于 {field_def.min:g}")
        if field_def.max is not None and num > field_def.max + 1e-9:
            raise ConfigError(f"「{label}」不能大于 {field_def.max:g}")
        return num

    if kind == "time":
        text = str(value).strip()
        m = TIME_RE.match(text)
        if not m:
            raise ConfigError(f"「{label}」时间格式应为 HH:MM，例如 22:00")
        return f"{int(m.group(1)):02d}:{m.group(2)}"

    if kind == "csv":
        if isinstance(value, (list, tuple)):
            items = [str(x).strip() for x in value]
        else:
            text = str(value).replace("，", ",")
            items = [x.strip() for x in re.split(r"[,\n;；]+", text)]
        return [x for x in items if x]

    if kind in ("secret", "str", "text"):
        text = str(value)
        if kind == "secret":
            return text.strip()
        if kind == "str":
            text = text.strip()
        else:
            text = text.strip()
        if key.endswith("_BASE_URL") and text and not URL_RE.match(text):
            raise ConfigError(f"「{label}」需要以 http:// 或 https:// 开头")
        if key in ("EMOJI_DIR", "MEMORY_TEMP_DIR", "CORE_MEMORY_DIR"):
            _validate_relative_dir(text, label)
        if key == "MOMENTS_DAILY_TIMES":
            return _validate_moments_times(text, label)
        return text

    return value


def _validate_moments_times(value: str, label: str) -> str:
    """Validate/normalize ``MOMENTS_DAILY_TIMES`` ("09:00, 20:00").

    Accepts English/Chinese commas, semicolons and whitespace as separators;
    returns normalized ``HH:MM`` items (single-digit hours are zero-padded),
    de-duplicated in the original order, at most 8 items.
    """
    parts = [part for part in re.split(r"[,，;；\s]+", value or "") if part]
    if not parts:
        raise ConfigError(f"「{label}」至少填写一个时间，例如 09:00, 20:00")
    normalized: list[str] = []
    for part in parts:
        match = TIME_RE.match(part)
        if not match:
            raise ConfigError(f"「{label}」格式应为 HH:MM，用逗号分隔，例如 09:00, 20:00（无法识别：{part}）")
        item = f"{int(match.group(1)):02d}:{match.group(2)}"
        if item not in normalized:
            normalized.append(item)
    if len(normalized) > 8:
        raise ConfigError(f"「{label}」最多 8 个时间点")
    return ", ".join(normalized)


def _validate_relative_dir(value: str, label: str) -> None:
    if not value:
        raise ConfigError(f"「{label}」不能为空")
    p = Path(value)
    if p.is_absolute() or ".." in p.parts or re.search(r'[<>:"|?*]', value):
        raise ConfigError(f"「{label}」必须是数据目录内的相对路径")


def validate_values(values: dict[str, Any], *, include_listen_list: bool = False) -> dict[str, Any]:
    """Validate a partial or full update dict and return normalized values."""
    clean: dict[str, Any] = {}
    # Fields driven by the settings form.
    for field_def in FIELDS:
        key = field_def.key
        if key in values:
            clean[key] = coerce_value(field_def, values[key])
    # Hidden keys can only be updated explicitly (reset, tests, migrations).
    for key in HIDDEN_KEYS:
        if key in values:
            if key in ("PORT",):
                try:
                    port = int(values[key])
                    if not 1 <= port <= 65535:
                        raise ValueError
                    clean[key] = port
                except Exception:
                    raise ConfigError("端口必须在 1-65535 之间")
            elif key == "ENABLE_LOGIN_PASSWORD":
                clean[key] = coerce_value(Field(key, "启用登录密码", "bool"), values[key])
            elif key == "CHAT_TYPE_OVERRIDES":
                clean[key] = _validate_chat_type_overrides(values[key])
            elif key == "CONFIG_SCHEMA_VERSION":
                try:
                    clean[key] = int(values[key])
                except Exception:
                    raise ConfigError("配置结构版本必须是整数")
            else:
                clean[key] = str(values[key])
    if "PORT" in clean:
        _validate_relative_dir  # no-op to keep linters quiet
    if include_listen_list and "LISTEN_LIST" in values:
        clean["LISTEN_LIST"] = normalize_listen_list(values["LISTEN_LIST"])

    # Cross-field sanity checks.
    def _pair_ok(a: str, b: str, desc: str) -> None:
        if a in clean and b in clean and clean[a] > clean[b]:
            raise ConfigError(f"{desc}：下限不能大于上限")

    _pair_ok("MIN_COUNTDOWN_HOURS", "MAX_COUNTDOWN_HOURS", "主动消息间隔")
    _pair_ok("RANDOM_TYPING_SPEED_MIN", "RANDOM_TYPING_SPEED_MAX", "随机打字延迟")
    _pair_ok("PRE_SEND_DELAY_MIN", "PRE_SEND_DELAY_MAX", "发送前等待")
    if clean.get("ENABLE_GROUP_AT_REPLY") is False and clean.get("ENABLE_GROUP_KEYWORD_REPLY") is True and "GROUP_KEYWORD_LIST" in clean and not clean["GROUP_KEYWORD_LIST"]:
        raise ConfigError("已开启关键词回复，但触发关键词列表为空")
    return clean


def _update_text(text: str, updates: dict[str, Any]) -> str:
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    remaining = dict(updates)
    out: list[str] = []
    for line in lines:
        m = LINE_RE.match(line)
        if m and not line.lstrip().startswith("#"):
            key = m.group(2)
            if key in remaining:
                indent, _, eq, _old, _nl = m.groups()
                out.append(f"{indent}{key}{eq}{repr(remaining.pop(key))}")
                continue
        out.append(line)
    if remaining:
        if out and out[-1].strip():
            out.append("")
        out.append("# 自动补充的配置项")
        for key, value in remaining.items():
            out.append(f"{key} = {repr(value)}")
    # Preserve a trailing newline without accumulating blank lines.
    return newline.join(out).rstrip("\r\n") + newline


def save_config(values: dict[str, Any], *, include_listen_list: bool = False) -> dict[str, Any]:
    """Validate and atomically persist values.  Returns the normalized updates."""
    cfg_path = paths.config_path()
    clean = validate_values(values, include_listen_list=include_listen_list)
    if not clean:
        return {}
    paths.data_dir().mkdir(parents=True, exist_ok=True)
    with FileLock(_lock_path()):
        if not cfg_path.exists():
            text = _default_config_text()
        else:
            text = cfg_path.read_text(encoding="utf-8-sig")
        new_text = _update_text(text, clean)
        # Backup the previous working configuration.
        if cfg_path.exists():
            try:
                shutil.copy2(cfg_path, cfg_path.with_suffix(".py.bak"))
            except OSError:
                pass
        fd, tmp_name = tempfile.mkstemp(prefix="config_", suffix=".py", dir=str(paths.data_dir()))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(new_text)
            os.replace(tmp_name, cfg_path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass
    return clean


def _default_config_text() -> str:
    header = (
        "# -*- coding: utf-8 -*-\n"
        "# WeChatBot 配置文件\n"
        "# 由桌面端自动维护；也可以手动编辑，保存前会自动校验并备份。\n\n"
    )
    order = list(DEFAULTS.keys())
    for extra in ("MEMORY_TEMP_DIR", "CORE_MEMORY_DIR", "ENABLE_LOGIN_PASSWORD", "LOGIN_PASSWORD", "PORT"):
        if extra not in order:
            order.append(extra)
    body = "\n".join(f"{key} = {repr(DEFAULTS.get(key))}" for key in order)
    return header + body + "\n"


def write_default_config() -> None:
    cfg_path = paths.config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(_lock_path()):
        cfg_path.write_text(_default_config_text(), encoding="utf-8")


def _derive_chat_type_overrides() -> dict[str, str]:
    """Best-effort classification of existing conversations during upgrade.

    Old versions stored group messages without a group prefix, so the only
    signal left in chat_contexts.json is the conversation name / prefix.  New
    group messages are classified from the live message metadata; this is just
    a helpful initial value that the user can override in the UI.
    """
    import json

    result: dict[str, str] = {}
    try:
        ctx_path = paths.chat_contexts_file()
        if ctx_path.exists():
            data = json.loads(ctx_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for user, entries in data.items():
                    name = str(user)
                    is_group = "群" in name or "群聊" in name
                    if not is_group and isinstance(entries, list):
                        for entry in entries:
                            content = str(entry.get("content", "")) if isinstance(entry, dict) else ""
                            if "[群聊消息-" in content:
                                is_group = True
                                break
                    if is_group:
                        result[name] = "group"
    except Exception:
        pass
    return result


def _write_config_updates(cfg_path: Path, updates: dict[str, Any]) -> None:
    with FileLock(_lock_path()):
        text = cfg_path.read_text(encoding="utf-8-sig")
        new_text = _update_text(text, updates)
        fd, tmp_name = tempfile.mkstemp(prefix="config_", suffix=".py", dir=str(paths.data_dir()))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(new_text)
            os.replace(tmp_name, cfg_path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass


def ensure_config_complete() -> dict[str, Any]:
    """Append missing keys, run schema migrations, and return the loaded config.

    Safe to call on app start.  Existing user choices are preserved except for
    the 4.0.1 speed migration, which updates legacy default timings so older
    installations also become responsive after upgrading.
    """
    cfg_path = paths.config_path()
    paths.data_dir().mkdir(parents=True, exist_ok=True)
    if not cfg_path.exists():
        write_default_config()
        return load_config()
    raw = load_raw_config()
    updates: dict[str, Any] = {k: v for k, v in DEFAULTS.items() if k not in raw}

    try:
        schema_version = int(raw.get("CONFIG_SCHEMA_VERSION", 1) or 1)
    except Exception:
        schema_version = 1
    if schema_version < 2:
        # v4.0.1: fast response defaults for older installations.
        updates.update(
            {
                "ENABLE_HUMAN_DELAY": False,
                "PRE_SEND_DELAY_MIN": 0.2,
                "PRE_SEND_DELAY_MAX": 0.6,
                "MAX_SEGMENT_DELAY": 1.5,
                "QUEUE_WAITING_TIME": 2,
                "AVERAGE_TYPING_SPEED": 0.08,
                "RANDOM_TYPING_SPEED_MIN": 0.02,
                "RANDOM_TYPING_SPEED_MAX": 0.05,
                "ENABLE_ONLINE_FAST_FILTER": True,
                "ONLINE_DETECTION_KEYWORDS": list(DEFAULTS["ONLINE_DETECTION_KEYWORDS"]),
                "CONFIG_SCHEMA_VERSION": 2,
            }
        )
        old_online_tokens = raw.get("ONLINE_API_MAX_TOKEN")
        if isinstance(old_online_tokens, (int, float)) and old_online_tokens > 600:
            updates["ONLINE_API_MAX_TOKEN"] = 600
        if "CHAT_TYPE_OVERRIDES" not in raw:
            derived = _derive_chat_type_overrides()
            if derived:
                updates["CHAT_TYPE_OVERRIDES"] = derived
        elif raw.get("CHAT_TYPE_OVERRIDES") is None:
            updates["CHAT_TYPE_OVERRIDES"] = {}

    needs_provider_backup = False
    if schema_version < 3:
        # v4.2.0: every feature switches to DeepSeek's official API.  Existing
        # third-party keys are NOT valid at api.deepseek.com, so they are cleared
        # (a backup of the old config is written first).  A key is preserved only
        # when the corresponding old base URL already pointed at DeepSeek.
        def _old_base(key: str) -> str:
            return str(raw.get(key, "") or "")

        def _key_update(base_key: str, key_key: str) -> str:
            if is_deepseek_base(_old_base(base_key)) and str(raw.get(key_key, "") or "").strip():
                return str(raw.get(key_key, "")).strip()
            return ""

        updates.update(
            {
                "DEEPSEEK_BASE_URL": OFFICIAL_BASE_URL,
                "DEEPSEEK_API_KEY": _key_update("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY"),
                "MODEL": raw.get("MODEL") if str(raw.get("MODEL", "")).strip() in (FLASH_MODEL, PRO_MODEL) else FLASH_MODEL,
                "MOONSHOT_BASE_URL": OFFICIAL_BASE_URL,
                "MOONSHOT_API_KEY": _key_update("MOONSHOT_BASE_URL", "MOONSHOT_API_KEY"),
                "MOONSHOT_MODEL": FLASH_MODEL,
                "ASSISTANT_BASE_URL": OFFICIAL_BASE_URL,
                "ASSISTANT_API_KEY": _key_update("ASSISTANT_BASE_URL", "ASSISTANT_API_KEY"),
                "ASSISTANT_MODEL": FLASH_MODEL,
                "ONLINE_BASE_URL": OFFICIAL_BASE_URL,
                "ONLINE_API_KEY": _key_update("ONLINE_BASE_URL", "ONLINE_API_KEY"),
                "ONLINE_MODEL": FLASH_MODEL,
                "FORUM_BASE_URL": OFFICIAL_BASE_URL,
                "FORUM_API_KEY": _key_update("FORUM_BASE_URL", "FORUM_API_KEY"),
                "FORUM_MODEL": FLASH_MODEL,
                "ENABLE_FORUM_CUSTOM_MODEL": False,
                "CONFIG_SCHEMA_VERSION": 3,
            }
        )
        needs_provider_backup = True

    if updates:
        if needs_provider_backup:
            try:
                backup_path = cfg_path.with_name("config.py.pre_deepseek.bak")
                if not backup_path.exists():
                    shutil.copy2(cfg_path, backup_path)
            except Exception:
                pass
        _write_config_updates(cfg_path, updates)
    return load_config()


def reset_defaults() -> dict[str, Any]:
    """Reset settings to defaults while preserving users, logins and paths."""
    current = load_config()
    updates = {f.key: f.default for f in FIELDS}
    updates.pop("LISTEN_LIST", None)
    # Keep the user's listening list and hidden infrastructure keys.
    for key in HIDDEN_KEYS:
        if key in current:
            updates[key] = current[key]
    return save_config(updates)


def save_listen_list(listen_list: list[list[str]]) -> list[list[str]]:
    clean = normalize_listen_list(listen_list)
    seen: set[str] = set()
    result: list[list[str]] = []
    for nick, prompt in clean:
        if nick in seen:
            raise ConfigError(f"监听的微信昵称重复：{nick}")
        seen.add(nick)
        if not prompt:
            raise ConfigError(f"「{nick}」还没有选择对应的 Prompt")
        result.append([nick, prompt])
    save_config({"LISTEN_LIST": result}, include_listen_list=True)
    return result


def get_model_settings(group: str = "chat") -> dict[str, Any]:
    """Return normalized API settings for a model card."""
    cfg = load_config()
    mapping = {
        "chat": ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY", "MODEL", "TEMPERATURE", "MAX_TOKEN"),
        "assistant": ("ASSISTANT_BASE_URL", "ASSISTANT_API_KEY", "ASSISTANT_MODEL", "ASSISTANT_TEMPERATURE", "ASSISTANT_MAX_TOKEN"),
        "vision": ("MOONSHOT_BASE_URL", "MOONSHOT_API_KEY", "MOONSHOT_MODEL", "MOONSHOT_TEMPERATURE", "MAX_TOKEN"),
        "online": ("ONLINE_BASE_URL", "ONLINE_API_KEY", "ONLINE_MODEL", "ONLINE_API_TEMPERATURE", "ONLINE_API_MAX_TOKEN"),
        "forum": ("FORUM_BASE_URL", "FORUM_API_KEY", "FORUM_MODEL", "FORUM_TEMPERATURE", "FORUM_MAX_TOKEN"),
    }
    base_key, key_key, model_key, temp_key, token_key = mapping[group]
    base_url = cfg.get(base_key, "")
    api_key = cfg.get(key_key, "")
    model = cfg.get(model_key, "")
    # All DeepSeek features can share the single chat DeepSeek key, base URL and
    # (when empty) model.  A per-card key/base/model still overrides when set.
    shared_key = str(cfg.get("DEEPSEEK_API_KEY", "") or "").strip()
    shared_base = str(cfg.get("DEEPSEEK_BASE_URL", "") or "").strip()
    shared_model = str(cfg.get("MODEL", "") or "").strip()
    if group == "forum":
        if not cfg.get("ENABLE_FORUM_CUSTOM_MODEL", False):
            base_url = shared_base
            api_key = shared_key
            model = shared_model
            temp_key = "TEMPERATURE"
            token_key = "MAX_TOKEN"
        else:
            api_key = _resolve_shared_key(api_key, shared_key)
            base_url = base_url or shared_base
            model = model or shared_model
    else:
        if group == "vision":
            default_model = FLASH_MODEL
        elif group == "online":
            default_model = FLASH_MODEL
        else:
            default_model = shared_model or DEFAULT_MODEL
        # The vision/online/usability cards fall back to the shared DeepSeek key;
        # they are not allowed to silently inherit a non-flash chat model because
        # image input and DeepSeek server tools require deepseek-flash.
        api_key = _resolve_shared_key(api_key, shared_key)
        base_url = base_url or shared_base or OFFICIAL_BASE_URL
        if group in ("vision", "online"):
            model = model or default_model
            # DeepSeek image understanding and server web tools require Flash.
            if is_deepseek_base(base_url) and model != FLASH_MODEL:
                model = FLASH_MODEL
        else:
            model = model or shared_model or DEFAULT_MODEL
    return {
        "base_url": str(base_url or "").strip(),
        "api_key": str(api_key or "").strip(),
        "model": str(model or "").strip(),
        "temperature": cfg.get(temp_key, 0.7),
        "max_tokens": cfg.get(token_key, 2000),
        "reasoning_effort": str(cfg.get("REASONING_EFFORT", "") or "").strip() if group == "chat" else "",
    }


def active_assistant_settings() -> dict[str, Any]:
    cfg = load_config()
    if cfg.get("ENABLE_ASSISTANT_MODEL"):
        return get_model_settings("assistant")
    return get_model_settings("chat")


def active_vision_settings() -> dict[str, Any]:
    return get_model_settings("vision")


def active_online_settings() -> dict[str, Any]:
    cfg = load_config()
    if cfg.get("ENABLE_ONLINE_API"):
        return get_model_settings("online")
    return get_model_settings("chat")


def active_forum_settings() -> dict[str, Any]:
    return get_model_settings("forum")


def public_config() -> dict[str, Any]:
    """Config for the UI (all values, including API keys for local editing)."""
    cfg = load_config()
    return cfg
