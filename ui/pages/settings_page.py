# -*- coding: utf-8 -*-
"""设置页：模型卡片、消息与群聊、记忆与提醒、程序与数据、关于。

设计要点
--------
* 左侧为分类子导航（模型 / 消息与群聊 / 记忆与提醒 / 程序与数据 / 关于），
  右侧每个分类一个独立的滚动区域，切换分类不会丢失未保存的内容。
* 所有功能均由 DeepSeek 官方 API 实现：只需填写一次对话模型的 DeepSeek API Key，
  辅助 / 视觉 / 联网 / 论坛卡片留空即可共用（``app.config_store`` 负责 fallback）。
* 所有 ``app.config_schema.FIELDS`` 字段都由表单接管；保存时把完整字段集合交给
  ``app.config_store.save_config`` 校验并写回 config.py，API Key、自定义地址与
  模型名、隐藏键以及 LISTEN_LIST 都会原样保留。
* 模型卡片（对话 / 辅助 / 视觉 / 联网 / 论坛）提供服务商预设（DeepSeek 官方 +
  自定义）、可编辑模型下拉框、API Key 显示/隐藏切换以及后台线程连接测试；
  模型页末尾另有「图像生成（本地 ComfyUI）」卡片（Z-Image-Turbo 720P → SeedVR2 2K），
  支持用当前表单值测试本机 ComfyUI 连接（不上传云端、不调用外部生图 API）。
* 程序与数据分类提供数据目录、聊天工作区（``app.workspaces``）、备份 / 恢复 /
  旧版导入 / 恢复默认设置，以及托盘、启动伴随与开机自启（``app.startup``）和主题切换。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QTime, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut, QPixmap
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from app import ai, config_store, data_ops, imagegen, model_providers, paths, settings_modes, startup, store, workspaces
# 4.10.0：声音模块预设选项（音色风格预设，设置页一键套用）
from app.voice import VOICE_PRESETS

try:  # 4.7.0 自动检测更新后端（Lead 并行实现；缺失时回退读取 update_state.json）
    from app import updater as update_api
except Exception:  # pragma: no cover - updater.py may not exist during parallel development
    update_api = None  # type: ignore[assignment]

from app.config_schema import (
    DEFAULTS,
    FIELD_MAP,
    FIELDS,
    GROUP_MAP,
    GROUP_MODEL_CHOICES,
    Field,
)
from app.config_store import ConfigError
from app.deepseek import FLASH_MODEL, uses_deepseek_features
from app.wechat_env import detect_wechat
from ui.dialogs import alert, confirm, error, info
from ui.icons import IconLabel
from ui.theme import theme
from ui.widgets import (
    AppButton,
    Dot,
    FormField,
    IconButton,
    LogoMark,
    PageHeader,
    ToggleRow,
    ToggleSwitch,
    clear_layout,
    hline,
    make_label,
    repolish,
)
from ui.workers import run_task

# --------------------------------------------------------------------------- constants
PROJECT_URL = "https://github.com/YYPDKS1/WeChatBot-Desktop"
KOURI_URL = "https://github.com/KouriChat/KouriChat"
LICENSE_URL = "https://www.gnu.org/licenses/gpl-3.0.html"
APP_TITLE = "WeChatBot Desktop"

# 自动发朋友圈（4.6.0）：设置页只负责写/删待执行请求与读取状态，不直接操作微信。
MOMENTS_TRIGGER_TTL_SECONDS = 600  # 10 分钟内有效
MOMENTS_TRIGGER_FILE = "moments_trigger.json"
MOMENTS_STATE_FILE = "moments_state.json"

# 活人感与全局记忆 / 自动通过好友申请（4.6.0）：设置页只读状态文件做展示。
LIFE_STATE_FILE = "life_state.json"
GLOBAL_MEMORY_FILE = "global_memory.json"
FRIEND_ACCEPT_STATE_FILE = "friend_accept_state.json"

# 自动检测更新（4.7.0）：状态文件与 GitHub 仓库（只读展示；检查逻辑由 app/updater.py + MainWindow 实现）。
UPDATE_STATE_FILE = "update_state.json"
UPDATE_REPO = "YYPDKS1/WeChatBot-Desktop"
UPDATE_RELEASES_URL = f"https://github.com/{UPDATE_REPO}/releases"

# 子导航分类： (id, 标题, 图标, 说明)
CATEGORIES: tuple[tuple[str, str, str, str], ...] = (
    ("models", "模型", "cpu", "DeepSeek 模型卡片与本地 ComfyUI 图像生成"),
    ("message", "消息与群聊", "messages-square", "群聊触发、表情包、主动消息、朋友圈、活人感/全局记忆、好友申请与链接读取"),
    ("memory", "记忆与提醒", "brain", "记忆整理、保留数量与定时提醒"),
    ("system", "程序与数据", "hard-drive", "聊天指令与自动重启、自动检测更新、数据备份恢复、启动与托盘"),
    ("about", "关于", "info", "版本信息、自动检测更新、开源许可与隐私说明"),
)

# show_section() 的别名映射；未列出的值回退到「模型」。
SECTION_ALIASES: dict[str, str] = {
    "models": "models",
    "model": "models",
    "chat": "models",
    "assistant": "models",
    "vision": "models",
    "online": "models",
    "forum": "models",
    "imagegen": "models",
    "image_gen": "models",
    "image": "models",
    "comfy": "models",
    "comfyui": "models",
    "message": "message",
    "messages": "message",
    "group": "message",
    "emoji": "message",
    "auto": "message",
    "moments": "message",
    "moment": "message",
    "life": "message",
    "lifesim": "message",
    "voice": "message",
    "tts": "message",
    "breeze": "message",
    "global_memory": "message",
    "friendaccept": "message",
    "friend_accept": "message",
    "friends": "message",
    "fetch": "message",
    "memory": "memory",
    "reminders": "memory",
    "reminder": "memory",
    "system": "system",
    "data": "system",
    "startup": "system",
    "tray": "system",
    "backup": "system",
    "update": "system",
    "updates": "system",
    "updater": "system",
    "auto_update": "system",
    "about": "about",
    "legal": "about",
}

# 模型卡片元数据：每个组里哪些字段是地址 / Key / 模型 / 温度 / Token，以及启用开关。
# 4.10.0：默认仍推荐 DeepSeek 官方，但每张卡片都可以通过「服务商」切换到任意 OpenAI 兼容接口；
# 只有对话模型的 Key 是必填的（本地部署的 Ollama 等可留空），其余卡片留空时共用对话模型的 Key。
MODEL_CARD_META: dict[str, dict[str, Any]] = {
    "chat": {
        "icon": "message-circle",
        "pill": "主模型",
        "enable": None,
        "enable_keys": (),
        "base": "DEEPSEEK_BASE_URL",
        "key": "DEEPSEEK_API_KEY",
        "model": "MODEL",
        "temp": "TEMPERATURE",
        "tokens": "MAX_TOKEN",
        "model_hint": "DeepSeek 官方推荐 deepseek-flash（支持图像理解与联网工具）；其他服务商可点「获取模型列表」或直接输入模型名",
        "info_note": "填写一次 API Key 即可：辅助、视觉、联网与论坛卡片留空 Key 时都会共用这里的配置与 Key（不同服务商请在各卡片单独填写 Key）。",
        "off_note": "",
    },
    "assistant": {
        "icon": "sparkles",
        "pill_on": "已启用",
        "pill_off": "未启用",
        "enable": "ENABLE_ASSISTANT_MODEL",
        "enable_keys": (),
        "base": "ASSISTANT_BASE_URL",
        "key": "ASSISTANT_API_KEY",
        "model": "ASSISTANT_MODEL",
        "temp": "ASSISTANT_TEMPERATURE",
        "tokens": "ASSISTANT_MAX_TOKEN",
        "base_hint": "选择「服务商」预设会自动填好 API 地址；只有用代理 / 中转站 / 自定义网关时才需要手动修改"
        ,
        "model_hint": "辅助任务建议 deepseek-flash；deepseek-v4-pro 仅支持文字",
        "info_note": "API Key 留空时自动共用对话模型的 DeepSeek Key；辅助任务建议使用 deepseek-flash。",
        "off_note": "辅助模型未启用：表情情绪判断、提醒解析与记忆总结等轻量任务会改用对话模型（DeepSeek）；API Key 仍可留空共用。",
    },
    "vision": {
        "icon": "image",
        "pill_on": "已启用",
        "pill_partial": "部分启用",
        "pill_off": "未启用",
        "enable": None,
        "enable_keys": ("ENABLE_IMAGE_RECOGNITION", "ENABLE_EMOJI_RECOGNITION"),
        "base": "MOONSHOT_BASE_URL",
        "key": "MOONSHOT_API_KEY",
        "model": "MOONSHOT_MODEL",
        "temp": "MOONSHOT_TEMPERATURE",
        "tokens": None,
        "base_hint": "选择「服务商」预设会自动填好 API 地址；只有用代理 / 中转站 / 自定义网关时才需要手动修改"
        ,
        "info_note": "图像理解由 deepseek-flash 完成，无需第三方视觉模型；API Key 留空时自动共用对话模型的 DeepSeek Key。",
        "off_note": "图片识别与动画表情识别均已关闭：不会调用 DeepSeek 视觉模型；API Key 仍可留空共用对话模型的 DeepSeek Key。",
    },
    "online": {
        "icon": "globe",
        "pill_on": "已启用",
        "pill_off": "未启用",
        "enable": "ENABLE_ONLINE_API",
        "enable_keys": (),
        "base": "ONLINE_BASE_URL",
        "key": "ONLINE_API_KEY",
        "model": "ONLINE_MODEL",
        "temp": "ONLINE_API_TEMPERATURE",
        "tokens": "ONLINE_API_MAX_TOKEN",
        "base_hint": "选择「服务商」预设会自动填好 API 地址；只有用代理 / 中转站 / 自定义网关时才需要手动修改"
        ,
        "info_note": "联网由 DeepSeek 服务端工具 deepseek_web_search 完成，无需单独的联网模型；也无需单独填写 Key，留空自动共用对话模型的 DeepSeek Key。",
        "off_note": "DeepSeek 联网搜索未启用：不会附带 deepseek_web_search 服务端工具，普通对话不受影响；API Key 仍可留空共用。",
    },
    "forum": {
        "icon": "message-square-text",
        "pill_on": "独立模型",
        "pill_off": "沿用对话模型",
        "enable": "ENABLE_FORUM_CUSTOM_MODEL",
        "enable_keys": (),
        "base": "FORUM_BASE_URL",
        "key": "FORUM_API_KEY",
        "model": "FORUM_MODEL",
        "temp": "FORUM_TEMPERATURE",
        "tokens": "FORUM_MAX_TOKEN",
        "base_hint": "选择「服务商」预设会自动填好 API 地址；只有用代理 / 中转站 / 自定义网关时才需要手动修改"
        ,
        "model_hint": "论坛建议 deepseek-flash；deepseek-v4-pro 仅支持文字",
        "info_note": "独立论坛模型已启用：API Key 留空时仍自动共用对话模型的 DeepSeek Key；论坛任务建议使用 deepseek-flash。",
        "off_note": "未启用独立论坛模型：角色论坛沿用对话模型的 DeepSeek 地址、Key 与模型；这里的 API Key / 模型留空也会沿用对话模型。",
    },
}

MODEL_ORDER: tuple[str, ...] = ("chat", "assistant", "vision", "online", "forum")

# 普通分组卡片的行布局计划：toggle / full / pair / triple。
GROUP_CARD_PLANS: dict[str, dict[str, Any]] = {
    "group": {
        "icon": "messages-square",
        "rows": (
            ("toggle", "ACCEPT_ALL_GROUP_CHAT_MESSAGES"),
            ("toggle", "ENABLE_GROUP_AT_REPLY"),
            ("toggle", "ENABLE_GROUP_KEYWORD_REPLY"),
            ("pair", "GROUP_KEYWORD_LIST", "GROUP_CHAT_RESPONSE_PROBABILITY"),
            ("toggle", "GROUP_KEYWORD_REPLY_IGNORE_PROBABILITY"),
        ),
    },
    "emoji": {
        "icon": "image",
        "rows": (
            ("toggle", "ENABLE_EMOJI_SENDING"),
            ("pair", "EMOJI_SENDING_PROBABILITY", "QUEUE_WAITING_TIME"),
            ("toggle", "ENABLE_HUMAN_DELAY"),
            ("pair", "PRE_SEND_DELAY_MIN", "PRE_SEND_DELAY_MAX"),
            ("triple", "AVERAGE_TYPING_SPEED", "RANDOM_TYPING_SPEED_MIN", "RANDOM_TYPING_SPEED_MAX"),
            ("pair", "MAX_SEGMENT_DELAY", "EMOJI_DIR"),
            ("toggle", "SEPARATE_ROW_SYMBOLS"),
        ),
    },
    "auto": {
        "icon": "timer",
        "rows": (
            ("toggle", "ENABLE_AUTO_MESSAGE"),
            ("full", "AUTO_MESSAGE"),
            ("pair", "MIN_COUNTDOWN_HOURS", "MAX_COUNTDOWN_HOURS"),
            ("pair", "QUIET_TIME_START", "QUIET_TIME_END"),
            ("toggle", "IGNORE_GROUP_CHAT_FOR_AUTO_MESSAGE"),
        ),
    },
    "moments": {
        "icon": "calendar-clock",
        "rows": (
            ("toggle", "ENABLE_AUTO_MOMENTS"),
            ("pair", "MOMENTS_DAILY_TIMES", "MOMENTS_MAX_PER_DAY"),
            ("pair", "MOMENTS_PRIVACY", "MOMENTS_CATCH_UP_MINUTES"),
            ("full", "MOMENTS_PROMPT"),
            ("toggle", "MOMENTS_USE_IMAGE"),
        ),
        "info_note": "提交后 10 分钟内有效；Bot 未运行时启动后 10 分钟内会执行。自动发布只使用已保存的设置；「仅自己可见测试」会临时把可见范围覆盖为私密动态。修改后保存即可，Bot 动态读取；如未生效可重启 Bot。",
    },
    "life": {
        "icon": "heart",
        "rows": (
            ("toggle", "ENABLE_LIFE_SIMULATION"),
            ("full", "LIFE_PERSONA_PROMPT"),
            ("toggle", "ENABLE_GLOBAL_MEMORY"),
        ),
        "info_note": "生活状态与全局记忆由 Bot 在后台定时生成并维护（数据目录下的 life_state.json / global_memory.json）；聊天、主动消息和朋友圈共用同一份状态。修改后保存即可，Bot 动态读取；如未生效可重启 Bot。",
    },
    "voice": {
        "icon": "settings",
        "rows": (
            ("toggle", "ENABLE_VOICE_TTS"),
            ("pair", "VOICE_REPLY_MODE", "VOICE_MAX_SECONDS"),
            ("full", "BREEZE_SERVER_URL"),
            ("toggle", "BREEZE_AUTO_START"),
            ("full", "BREEZE_VOICE_INSTRUCTION"),
            ("full", "BREEZE_CFG_SCALE"),
            ("toggle", "ENABLE_VOICE_ASR"),
            ("toggle", "ENABLE_VOICE_CALL_ANSWER"),
            ("full", "VOICE_CALL_GREETING"),
            ("full", "VOICE_CALL_MAX_SECONDS"),
        ),
        "warning": "发送语音消息会临时把系统默认麦克风切到 VB-Cable 的 CABLE Output，并把 TTS 声音播到 CABLE Input；发送/接听期间请不要操作微信窗口或切换前台窗口。安装包不附带 Breeze TTS、SenseVoice 模型与 VB-Cable，需按 docs/VOICE.md 自行准备。",
        "info_note": "语音电话来电识别为通用探测（找名字含“接听”的按钮），微信改版时可能失效；AI 播报期间对方插话可能被截断。保存后重启 Bot 生效；修改语音相关配置后建议重启 Bot。",
    },
    "friendaccept": {
        "icon": "user-plus",
        "rows": (
            ("toggle", "ENABLE_AUTO_ACCEPT_FRIEND"),
            ("pair", "FRIEND_ACCEPT_MAX_PER_DAY", "FRIEND_ACCEPT_POLL_MINUTES"),
        ),
        "warning": "仅最新微信后端（wxbot/wechatauto）支持自动通过好友申请；操作时会把微信窗口短暂置前并操作鼠标键盘，请勿同时操作。会通过陌生人/营销号，请确认风险后再开启。",
        "info_note": "开启后 Bot 每隔「检查间隔」分钟查看一次「新的朋友」，并在每日上限内自动点击接受；达到上限或处于免打扰时段时不会继续通过。修改后保存即可，Bot 动态读取；如未生效可重启 Bot。",
    },
    "fetch": {
        "icon": "link",
        "rows": (
            ("toggle", "ENABLE_URL_FETCHING"),
        ),
        "info_note": "链接阅读由 DeepSeek 服务端工具 deepseek_read_url 完成，不再在本地抓取网页；需使用 deepseek-flash 模型，API Key 留空时自动共用对话模型的 DeepSeek Key。",
    },
    "memory": {
        "icon": "brain",
        "rows": (
            ("toggle", "ENABLE_MEMORY"),
            ("toggle", "UPLOAD_MEMORY_TO_AI"),
            ("toggle", "SAVE_MEMORY_TO_SEPARATE_FILE"),
            ("toggle", "ENABLE_SENSITIVE_CONTENT_CLEARING"),
            ("pair", "MAX_MESSAGE_LOG_ENTRIES", "MAX_MEMORY_NUMBER"),
        ),
        "action": ("查看记忆", "memory"),
    },
    "reminders": {
        "icon": "bell",
        "rows": (
            ("toggle", "ENABLE_REMINDERS"),
            ("toggle", "ALLOW_REMINDERS_IN_QUIET_TIME"),
            ("toggle", "USE_VOICE_CALL_FOR_REMINDERS"),
        ),
        "action": ("查看提醒", "reminders"),
    },
    "system": {
        "icon": "terminal",
        "rows": (
            ("toggle", "ENABLE_TEXT_COMMANDS"),
            ("toggle", "ENABLE_SCHEDULED_RESTART"),
            ("pair", "RESTART_INTERVAL_HOURS", "RESTART_INACTIVITY_MINUTES"),
        ),
    },
    "update": {
        "icon": "refresh-cw",
        "rows": (
            ("toggle", "ENABLE_AUTO_UPDATE"),
            ("toggle", "UPDATE_CHECK_ON_STARTUP"),
            ("full", "UPDATE_CHECK_INTERVAL_HOURS"),
        ),
        "info_note": "也可在「关于」页手动检查更新；发现新版本只提示，下载与安装由你确认，不会静默安装。检查需要联网访问 api.github.com（公开仓库 YYPDKS1/WeChatBot-Desktop）。",
    },
}

# 模型卡片里不放进「API 区域」、关闭模型时仍可编辑的辅助开关。
BODY_TOGGLE_KEYS: tuple[str, ...] = ("REMOVE_PARENTHESES", "USE_ASSISTANT_FOR_MEMORY_SUMMARY")

_STAT_ITEMS: tuple[tuple[str, str], ...] = (
    ("listen_users", "监听用户"),
    ("prompts", "提示词"),
    ("core_memory_files", "核心记忆"),
    ("temp_logs", "临时记忆"),
    ("emojis", "表情包"),
    ("forum_posts", "论坛动态"),
    ("reminders", "定时提醒"),
    ("backup_count", "备份文件"),
)


# --------------------------------------------------------------------------- small helpers
def _set_invalid(widget: QWidget | None, flag: bool) -> None:
    """给输入框加 / 去掉 invalid 动态属性（QSS 中 QLineEdit[invalid="true"] 会标红）。"""
    if widget is None:
        return
    try:
        widget.setProperty("invalid", bool(flag))
        repolish(widget)
    except Exception:
        pass


def _decimals_for(field: Field, value: Any) -> int:
    """根据 step 与当前值决定 QDoubleSpinBox 的小数位数，避免加载后被四舍五入。"""
    step = field.step if field.step is not None else 0.1
    decimals = 0
    try:
        text = f"{abs(float(step)):.6f}".rstrip("0").rstrip(".")
        if "." in text:
            decimals = len(text.split(".")[1])
    except Exception:
        decimals = 1
    try:
        value_text = f"{abs(float(value)):.6f}".rstrip("0").rstrip(".")
        if "." in value_text:
            decimals = max(decimals, len(value_text.split(".")[1]))
    except Exception:
        pass
    return max(1, min(6, decimals))


def _parse_time(value: Any, fallback: str = "00:00") -> QTime:
    for candidate in (value, fallback):
        match = re.match(r"^\s*([01]?\d|2[0-3]):([0-5]\d)\s*$", str(candidate or ""))
        if match:
            return QTime(int(match.group(1)), int(match.group(2)))
    return QTime(0, 0)


def _split_csv_text(text: str) -> list[str]:
    cleaned = (text or "").replace("，", ",").replace("；", ";").replace(";", ",")
    parts = re.split(r"[,\n]+", cleaned)
    return [part.strip() for part in parts if part.strip()]


def _format_csv_value(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value)
    return ", ".join(_split_csv_text(str(value or "")))


def _format_size(size: Any) -> str:
    try:
        value = float(size)
    except Exception:
        return "—"
    if value < 1024:
        return f"{int(value)} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value / (1024 * 1024):.1f} MB"


def _short_device(device: Any) -> str:
    """把 ComfyUI 的设备名压缩成适合状态行显示的短名称。

    ``cuda:0 NVIDIA GeForce RTX 2070 SUPER : cudaMallocAsync`` -> ``RTX 2070 SUPER``。
    """
    text = str(device or "").strip()
    if not text:
        return ""
    match = re.search(r"(?:RTX|GTX|RX)\s*\d+\s*(?:Ti|SUPER|Super|XT)?", text)
    if match:
        return " ".join(match.group(0).split())
    text = re.sub(r"^cuda:\d+\s*", "", text)
    return text.split(":")[0].strip()


# --------------------------------------------------------------------------- moments JSON helpers
def _parse_epoch(value: Any) -> float | None:
    """把 epoch 数字 / 数字字符串 / 常见时间字符串解析为 epoch 秒；失败返回 None。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except Exception:
            return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except Exception:
        pass
    # ISO 8601（含 Z / 时区偏移），例如 2026-12-18T04:00:00Z
    iso_text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(iso_text)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.timestamp()
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except Exception:
            continue
    return None


def _display_version(value: Any) -> str:
    """把版本号显示成 ``v4.7.0``（已有 v 前缀则保留）。"""
    text = str(value or "").strip()
    if not text:
        return ""
    return text if text.lower().startswith("v") else f"v{text}"


def _version_tuple(value: Any) -> tuple[int, ...]:
    """``v4.7.0`` -> ``(4, 7, 0)``，用于缺少 updater.has_update 时的兜底比较。"""
    parts = re.findall(r"\d+", str(value or ""))
    return tuple(int(part) for part in parts) if parts else (0,)


def _format_moment_time(value: Any) -> str:
    """把 epoch / 时间字符串格式化为 ``YYYY-MM-DD HH:MM:SS``；无法解析时原样返回。"""
    if value is None:
        return ""
    ts = _parse_epoch(value)
    if ts is None:
        return str(value).strip()
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(value).strip()


def _truncate_text(text: Any, limit: int = 80) -> str:
    clean = " ".join(str(text or "").split())
    if limit and len(clean) > limit:
        return clean[: max(1, limit - 1)].rstrip() + "…"
    return clean


def _read_json_dict(path: Path) -> dict[str, Any]:
    """容错读取 JSON 对象：文件缺失 / 损坏 / 非对象都返回 {}。"""
    try:
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """原子写入 JSON（同目录临时文件 + fsync + os.replace）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.stem + "_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


# --------------------------------------------------------------------------- small widgets
class _SecretEdit(QWidget):
    """API Key 输入框：默认隐藏内容，右侧眼睛按钮切换显示。"""

    def __init__(self, value: str = "", placeholder: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.line = QLineEdit()
        self.line.setEchoMode(QLineEdit.EchoMode.Password)
        self.line.setPlaceholderText(placeholder or "sk-...")
        self.line.setText(value or "")
        self.line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.line, 1)
        self.eye = IconButton("eye", "显示 API Key", tone="secondary", size=16, icon_size=16, checkable=True)
        self.eye.setToolTip("显示 API Key")
        self.eye.toggled.connect(self._on_eye)
        layout.addWidget(self.eye, 0, Qt.AlignmentFlag.AlignVCenter)

    def _on_eye(self, checked: bool) -> None:
        self.line.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
        self.eye.set_theme_icon("eye-off" if checked else "eye", "secondary", 16)
        self.eye.setToolTip("隐藏 API Key" if checked else "显示 API Key")

    def text(self) -> str:
        return self.line.text()

    def set_text(self, value: Any) -> None:
        self.line.setText("" if value is None else str(value))


class _MiniStat(QFrame):
    """数据概况里的小统计格。"""

    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sectionCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 8, 11, 8)
        layout.setSpacing(0)
        self.value_label = make_label("—", "cardTitle")
        self.label_label = make_label(label, "hint")
        layout.addWidget(self.value_label)
        layout.addWidget(self.label_label)


@dataclass
class _Binding:
    """一个字段的读写与错误展示方式。"""

    field: Field
    getter: Callable[[], Any]
    setter: Callable[[Any], None]
    focus: QWidget
    category: str
    error_set: Callable[[str], None] | None = None
    error_clear: Callable[[], None] | None = None
    mark_invalid: Callable[[bool], None] | None = None
    scroll_target: QWidget | None = None


# --------------------------------------------------------------------------- page
class SettingsPage(QWidget):
    def __init__(self, window: Any) -> None:
        # MainWindow 传入的是 QWidget 本身；测试 harness 可传入任意轻量对象。
        super().__init__(window if isinstance(window, QWidget) else None)
        self.window_ref = window

        # ---- state
        self._bindings: dict[str, _Binding] = {}
        self._key_category: dict[str, str] = {}
        self._key_advanced: dict[str, str] = {}
        self._loaded_values: dict[str, Any] = {}
        self._loading = False
        self._syncing_ui = False
        self._syncing_enable = False
        self._category = "models"
        self._scrolls: dict[str, QScrollArea] = {}
        self._nav_buttons: dict[str, AppButton] = {}

        self._build_values: dict[str, Any] = {}
        try:
            self._build_values = config_store.load_config()
        except Exception:
            self._build_values = dict(DEFAULTS)

        # model cards
        self._model_cards: dict[str, dict[str, Any]] = {}
        self._provider_combos: dict[str, QComboBox] = {}
        self._base_edits: dict[str, QLineEdit] = {}
        self._model_combos: dict[str, QComboBox] = {}
        self._secret_edits: dict[str, _SecretEdit] = {}
        self._test_buttons: dict[str, AppButton] = {}
        self._test_running: set[str] = set()
        self._test_threads: dict[str, Any] = {}
        self._test_results: dict[str, tuple[str, str]] = {}
        self._test_missing_key: dict[str, bool] = {}
        self._test_dots = 0
        self._test_anim_timer = QTimer(self)
        self._test_anim_timer.setInterval(350)
        self._test_anim_timer.timeout.connect(self._tick_test_running)

        # model list auto-fetch (4.10.0): 每个模型卡片的「获取模型列表」结果与状态
        self._fetched_models: dict[str, tuple[str, list[str]]] = {}
        self._fetch_buttons: dict[str, AppButton] = {}
        self._fetch_labels: dict[str, QLabel] = {}
        self._fetch_running: set[str] = set()
        self._fetch_threads: dict[str, Any] = {}
        self._fetch_results: dict[str, tuple[str, str]] = {}

        # local ComfyUI image generation card
        self._imagegen_test_running = False
        self._imagegen_test_thread: Any = None
        self._imagegen_raw_result: dict[str, Any] | None = None
        self._imagegen_last_ok: bool | None = None
        self._imagegen_last_message = ""
        self._imagegen_override: dict[str, Any] = {}

        # collapsible advanced sections
        self._advanced_toggles: dict[str, AppButton] = {}
        self._advanced_holders: dict[str, QWidget] = {}

        # settings mode (4.10.0): 小白 / 普通 / 专家 —— 按模式显示/隐藏字段、卡片与面板
        self._settings_mode: str = settings_modes.normalize_mode(self._build_values.get("SETTINGS_MODE", "普通"))
        self._mode_buttons: dict[str, AppButton] = {}
        self._field_widgets: dict[str, QWidget] = {}
        self._model_card_widgets: dict[str, QWidget] = {}
        self._group_card_widgets: dict[str, QWidget] = {}
        self._extra_mode_widgets: dict[str, tuple[QWidget, str]] = {}

        # data / system
        self._data_busy = False
        self._data_buttons: list[AppButton] = []
        self._backups: list[dict[str, Any]] = []
        self._backup_rows: list[dict[str, Any]] = []
        self._last_data_result: dict[str, Any] = {}
        self._data_status_text = ""
        self._ui_toggles: dict[str, ToggleRow] = {}
        self._theme_buttons: dict[str, AppButton] = {}
        self._theme_group: QButtonGroup | None = None
        self._about_buttons: dict[str, AppButton] = {}
        self._stat_labels: dict[str, QLabel] = {}

        self._build_ui()

        # initial population
        self._apply_values(self._build_values)
        self._refresh_ui_options()
        self._refresh_bot_note()
        self._refresh_system_info()
        self._refresh_backups()
        self._refresh_moments_status()
        self._refresh_life_status()
        self.refresh_update_status()
        self._set_category("models", scroll_top=True)

    # ================================================================== layout shell
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 26, 0)
        root.setSpacing(12)

        # ---- header: title + dirty indicator + undo / save
        self.header = PageHeader("设置", "模型、消息行为与数据管理 · 所有内容仅保存在本机")
        self.dirty_badge = make_label("● 有未保存的修改", "badgeWarning")
        self.dirty_badge.setToolTip("当前表单有尚未保存的修改；切换分类不会丢失，点击「保存设置」写入 config.py")
        self.dirty_badge.setVisible(False)
        self.header.add_action(self.dirty_badge)

        self.undo_btn = AppButton("撤销修改", "ghost", icon_name="rotate-ccw", icon_tone="secondary", icon_size=15, height=36)
        self.undo_btn.setToolTip("放弃未保存的修改，重新读取上次保存的设置")
        self.undo_btn.clicked.connect(self._on_undo)
        self.undo_btn.setEnabled(False)
        self.header.add_action(self.undo_btn)

        self.save_btn = AppButton("保存设置", "primary", icon_name="check", icon_tone="onAccent", icon_size=16, height=38)
        self.save_btn.setToolTip("校验并保存全部设置（Ctrl+S）")
        self.save_btn.clicked.connect(self._on_save_clicked)
        self.header.add_action(self.save_btn)
        root.addWidget(self.header)

        # ---- 4.10.0 设置模式切换条：小白模式 / 普通模式 / 专家模式
        root.addWidget(self._build_mode_bar())

        # ---- bot running banner
        self.bot_note = QFrame()
        self.bot_note.setObjectName("warningCard")
        note_layout = QHBoxLayout(self.bot_note)
        note_layout.setContentsMargins(14, 9, 12, 9)
        note_layout.setSpacing(9)
        note_layout.addWidget(IconLabel("triangle-alert", "warning", 16), 0, Qt.AlignmentFlag.AlignTop)
        self.bot_note_label = make_label("", "hint", wrap=True)
        note_layout.addWidget(self.bot_note_label, 1)
        self.restart_btn = AppButton("重启 Bot", "secondary", icon_name="refresh-cw", icon_tone="secondary", icon_size=14, height=32)
        self.restart_btn.setToolTip("保存当前修改并重启 Bot，使新配置立即生效")
        self.restart_btn.clicked.connect(self._on_restart_bot)
        note_layout.addWidget(self.restart_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.bot_note.setVisible(False)
        root.addWidget(self.bot_note)

        # ---- validation error banner
        self.error_banner = QFrame()
        self.error_banner.setObjectName("dangerCard")
        error_layout = QHBoxLayout(self.error_banner)
        error_layout.setContentsMargins(14, 9, 8, 9)
        error_layout.setSpacing(9)
        error_layout.addWidget(IconLabel("circle-alert", "danger", 16), 0, Qt.AlignmentFlag.AlignTop)
        self.error_label = make_label("", "errorText", wrap=True, selectable=True)
        error_layout.addWidget(self.error_label, 1)
        self.error_close = IconButton("x", "关闭错误提示", tone="secondary", size=14, icon_size=14)
        self.error_close.clicked.connect(self._clear_errors)
        error_layout.addWidget(self.error_close, 0, Qt.AlignmentFlag.AlignTop)
        self.error_banner.setVisible(False)
        root.addWidget(self.error_banner)

        # ---- body: sub navigation + stacked scroll pages
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(18)
        body.addWidget(self._build_subnav())

        self.stack = QStackedWidget()
        self.stack.setObjectName("settingsStack")
        builders: dict[str, Callable[[QVBoxLayout], None]] = {
            "models": self._build_models_page,
            "message": self._build_message_page,
            "memory": self._build_memory_page,
            "system": self._build_system_page,
            "about": self._build_about_page,
        }
        for cid, _title, _icon, _desc in CATEGORIES:
            scroll, content_layout = self._make_scroll()
            self._scrolls[cid] = scroll
            builders[cid](content_layout)
            content_layout.addStretch(1)
            self.stack.addWidget(scroll)
        body.addWidget(self.stack, 1)
        root.addLayout(body, 1)

        # Ctrl+S saves while the settings page is visible.
        self._save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        self._save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._save_shortcut.activated.connect(self._on_save_clicked)

    # ================================================================== settings mode (4.10.0)
    def _build_mode_bar(self) -> QWidget:
        """设置模式切换条：小白模式 / 普通模式 / 专家模式（绑定配置键 SETTINGS_MODE）。"""
        bar = QFrame()
        bar.setObjectName("sectionCard")
        outer = QVBoxLayout(bar)
        outer.setContentsMargins(14, 10, 14, 10)
        outer.setSpacing(6)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(IconLabel("sliders-horizontal", "secondary", 16), 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(make_label("设置模式", "fieldLabel"), 0, Qt.AlignmentFlag.AlignVCenter)

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        for mode in settings_modes.MODES:
            button = AppButton(mode, "ghost", icon_tone="secondary", height=30, object_name="navButton")
            button.setCheckable(True)
            button.setMinimumWidth(0)
            button.setToolTip(
                f"{settings_modes.MODE_LABELS[mode]}（{settings_modes.MODE_SHORT_HINTS[mode]}）："
                f"{settings_modes.MODE_DESCRIPTIONS[mode]}"
            )
            button.clicked.connect(lambda _=False, m=mode: self._on_mode_clicked(m))
            self._mode_group.addButton(button)
            self._mode_buttons[mode] = button
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.mode_desc_label = make_label("", "hint", wrap=True)
        row.addWidget(self.mode_desc_label, 1)
        outer.addLayout(row)

        self.mode_save_hint = make_label(
            "切换模式只改变显示哪些设置，不会改动已有配置；点击右上角「保存设置」后记住此模式（随时可以切换回来）。",
            "hint",
            wrap=True,
        )
        outer.addWidget(self.mode_save_hint)

        field = FIELD_MAP.get("SETTINGS_MODE")
        if field is not None:
            self._new_binding(
                field,
                lambda: self._settings_mode,
                lambda value: self._apply_settings_mode(value),
                bar,
                "system",
            )
        return bar

    def _on_mode_clicked(self, mode: str) -> None:
        target = settings_modes.normalize_mode(mode)
        if target == self._settings_mode:
            # 重复点击当前模式时只同步按钮状态，不改动任何控件
            for name, button in self._mode_buttons.items():
                button.blockSignals(True)
                button.setChecked(name == target)
                button.blockSignals(False)
            return
        self._apply_settings_mode(target)
        self._on_edited()

    def _register_extra_mode_widget(self, name: str, widget: QWidget, min_mode: str | None = None) -> QWidget:
        """登记一个按设置模式显示/隐藏的面板或卡片（tier 缺省取 settings_modes.EXTRA_WIDGET_MIN_MODE）。"""
        tier = min_mode or settings_modes.EXTRA_WIDGET_MIN_MODE.get(name, "普通")
        self._extra_mode_widgets[name] = (widget, tier)
        return widget

    def _apply_settings_mode(self, mode: Any = None) -> None:
        """按设置模式显示/隐藏字段、模型卡片、分组卡片与面板，并更新切换条与说明。"""
        target = settings_modes.normalize_mode(self._settings_mode if mode is None else mode)
        self._settings_mode = target
        # 1) 字段控件（_wrap_form / _bool_row 构建的 FormField / ToggleRow）
        for key, widget in list(self._field_widgets.items()):
            try:
                widget.setVisible(bool(settings_modes.field_visible(key, target)))
            except Exception:
                pass
        # 2) 模型卡片 / 普通分组卡片
        for group_id, widget in list(self._model_card_widgets.items()):
            try:
                widget.setVisible(bool(settings_modes.model_card_visible(group_id, target)))
            except Exception:
                pass
        for group_id, widget in list(self._group_card_widgets.items()):
            try:
                widget.setVisible(bool(settings_modes.group_card_visible(group_id, target)))
            except Exception:
                pass
        # 3) 其他面板 / 卡片（生图卡片、自定义音色面板、备份恢复、恢复默认设置等）
        for name, (widget, tier) in list(self._extra_mode_widgets.items()):
            try:
                widget.setVisible(bool(settings_modes.mode_at_least(target, tier)))
            except Exception:
                pass
        # 4) 专家模式自动展开所有「高级选项」（目前没有 advanced 字段时无影响）
        if settings_modes.shows_advanced(target):
            for toggle in self._advanced_toggles.values():
                try:
                    if not toggle.isChecked():
                        toggle.setChecked(True)
                except Exception:
                    pass
        # 5) 切换条按钮与说明
        for name, button in self._mode_buttons.items():
            try:
                button.blockSignals(True)
                button.setChecked(name == target)
                button.blockSignals(False)
                repolish(button)
            except Exception:
                pass
        if hasattr(self, "mode_desc_label"):
            self.mode_desc_label.setText(str(settings_modes.MODE_DESCRIPTIONS.get(target, "")))

    def _apply_field_value(self, key: str, value: Any) -> bool:
        """直接通过绑定 setter 写入字段控件（音色预设一键套用等场景）。"""
        binding = self._bindings.get(str(key or ""))
        if binding is None:
            return False
        try:
            binding.setter(value)
            return True
        except Exception:
            return False

    def _build_subnav(self) -> QWidget:
        side = QWidget()
        side.setFixedWidth(194)
        layout = QVBoxLayout(side)
        layout.setContentsMargins(0, 4, 0, 8)
        layout.setSpacing(3)

        title = make_label("设置分类", "sectionLabel")
        title.setContentsMargins(10, 0, 0, 5)
        layout.addWidget(title)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for cid, label, icon_name, _desc in CATEGORIES:
            button = AppButton(label, "ghost", icon_name=icon_name, icon_tone="secondary", icon_size=18, height=40, object_name="navButton")
            button.setCheckable(True)
            button.setMinimumWidth(0)
            button.setToolTip(_desc)
            button.clicked.connect(lambda _=False, c=cid: self._set_category(c))
            button.toggled.connect(
                lambda checked, b=button, ic=icon_name: b.set_theme_icon(ic, "primary" if checked else "secondary", 18)
            )
            self._nav_group.addButton(button)
            self._nav_buttons[cid] = button
            layout.addWidget(button)

        layout.addSpacing(10)
        layout.addWidget(hline())
        layout.addSpacing(4)
        hint = make_label(
            "修改在点击「保存设置」后写入本机 config.py。切换分类不会丢失未保存的内容；Bot 运行时修改的部分设置需重启 Bot 后生效；自动发朋友圈、活人感/全局记忆、好友申请保存后由 Bot 动态读取。",
            "fieldHint",
            wrap=True,
        )
        hint.setContentsMargins(2, 2, 2, 0)
        layout.addWidget(hint)
        layout.addStretch(1)
        return side

    def _make_scroll(self) -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setObjectName("pageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        # 透明背景由 theme.py 里的 objectName 规则控制（pageContentWrap / pageContent），
        # 这里不再给 viewport / 祖先控件设置 widget 级样式表，避免影响卡片内的按钮。
        wrapper = QWidget()
        wrapper.setObjectName("pageContentWrap")
        wrapper_layout = QHBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(0, 0, 0, 0)
        wrapper_layout.setSpacing(0)
        wrapper_layout.addStretch(1)

        content = QWidget()
        content.setObjectName("pageContent")
        content.setMaximumWidth(920)
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(2, 2, 12, 32)
        content_layout.setSpacing(14)
        # 用较大的 stretch 让内容占满右侧可用的宽度（上限 920），超宽时两侧留白居中。
        wrapper_layout.addWidget(content, 1000)
        wrapper_layout.addStretch(1)
        scroll.setWidget(wrapper)
        return scroll, content_layout

    def _intro_strip(self, icon_name: str, text: str) -> QFrame:
        strip = QFrame()
        strip.setObjectName("sectionCard")
        layout = QHBoxLayout(strip)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(9)
        layout.addWidget(IconLabel(icon_name, "secondary", 16), 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(make_label(text, "hint", wrap=True), 1)
        return strip

    # ================================================================== field factories
    def _new_binding(
        self,
        field: Field,
        getter: Callable[[], Any],
        setter: Callable[[Any], None],
        focus: QWidget,
        category: str,
        *,
        error_set: Callable[[str], None] | None = None,
        error_clear: Callable[[], None] | None = None,
        mark_invalid: Callable[[bool], None] | None = None,
        scroll_target: QWidget | None = None,
    ) -> _Binding:
        binding = _Binding(
            field=field,
            getter=getter,
            setter=setter,
            focus=focus,
            category=category,
            error_set=error_set,
            error_clear=error_clear,
            mark_invalid=mark_invalid,
            scroll_target=scroll_target or focus,
        )
        self._bindings[field.key] = binding
        self._key_category[field.key] = category
        if field.advanced:
            self._key_advanced[field.key] = field.group
        return binding

    def _build_control(self, field: Field, value: Any) -> tuple[QWidget, Callable[[], Any], Callable[[Any], None], QWidget, Callable[[Callable[..., None]], None] | None, Callable[[bool], None] | None]:
        """根据字段类型创建输入控件，返回 (widget, getter, setter, focus, connect, mark_invalid)。"""
        kind = field.kind

        if kind == "int":
            spin = QSpinBox()
            spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            spin.setRange(int(field.min) if field.min is not None else -1_000_000_000, int(field.max) if field.max is not None else 1_000_000_000)
            spin.setSingleStep(int(field.step) if field.step else 1)
            spin.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            spin.setGroupSeparatorShown(False)
            spin.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            if field.unit:
                spin.setSuffix(f" {field.unit}")
            try:
                spin.setValue(int(value))
            except Exception:
                try:
                    spin.setValue(int(field.default))
                except Exception:
                    pass
            return spin, (lambda s=spin: int(s.value())), (lambda v, s=spin: s.setValue(int(v))), spin, spin.valueChanged.connect, None

        if kind == "float":
            spin = QDoubleSpinBox()
            spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            spin.setDecimals(_decimals_for(field, value))
            spin.setRange(float(field.min) if field.min is not None else -1e9, float(field.max) if field.max is not None else 1e9)
            spin.setSingleStep(float(field.step) if field.step else 0.1)
            spin.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            spin.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            if field.unit:
                spin.setSuffix(f" {field.unit}")
            try:
                spin.setValue(float(value))
            except Exception:
                try:
                    spin.setValue(float(field.default))
                except Exception:
                    pass
            return spin, (lambda s=spin: float(s.value())), (lambda v, s=spin: s.setValue(float(v))), spin, spin.valueChanged.connect, None

        if kind == "secret":
            secret = _SecretEdit("" if value is None else str(value), field.placeholder or "sk-...")
            return (
                secret,
                (lambda s=secret: s.text().strip()),
                (lambda v, s=secret: s.set_text(v)),
                secret.line,
                secret.line.textChanged.connect,
                (lambda flag, w=secret.line: _set_invalid(w, flag)),
            )

        if kind == "text":
            edit = QTextEdit()
            edit.setAcceptRichText(False)
            edit.setTabChangesFocus(True)
            edit.setPlaceholderText(field.placeholder or "")
            edit.setPlainText("" if value is None else str(value))
            edit.setFixedHeight(92)
            edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            edit.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            return (
                edit,
                (lambda e=edit: e.toPlainText().strip()),
                (lambda v, e=edit: e.setPlainText("" if v is None else str(v))),
                edit,
                edit.textChanged.connect,
                None,
            )

        if kind == "time":
            time_edit = QTimeEdit()
            time_edit.setDisplayFormat("HH:mm")
            time_edit.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            time_edit.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            time_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            time_edit.setTime(_parse_time(value, str(field.default or "00:00")))
            return (
                time_edit,
                (lambda t=time_edit: t.time().toString("HH:mm")),
                (lambda v, t=time_edit: t.setTime(_parse_time(v, "00:00"))),
                time_edit,
                time_edit.timeChanged.connect,
                None,
            )

        if kind == "csv":
            line = QLineEdit()
            line.setText(_format_csv_value(value))
            line.setPlaceholderText(field.placeholder or "用逗号分隔")
            line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            return (
                line,
                (lambda e=line: _split_csv_text(e.text())),
                (lambda v, e=line: e.setText(_format_csv_value(v))),
                line,
                line.textChanged.connect,
                (lambda flag, w=line: _set_invalid(w, flag)),
            )

        if kind == "select":
            combo = QComboBox()
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            options = [str(opt) for opt in (field.options or ())]
            combo.addItems(options)
            current = "" if value is None else str(value)
            if current and combo.findText(current) < 0:
                combo.addItem(current)
            index = combo.findText(current)
            if index >= 0:
                combo.setCurrentIndex(index)
            return (
                combo,
                (lambda c=combo: c.currentText()),
                (lambda v, c=combo: c.setCurrentIndex(max(0, c.findText("" if v is None else str(v))))),
                combo,
                combo.currentIndexChanged.connect,
                None,
            )

        if kind == "bool":
            # 兜底：bool 字段应放进 ("toggle", KEY) 行；若被误放进 pair/full 行，
            # 这里也渲染成开关（getter 返回 bool），避免退化成显示 True/False 的文本框
            # 导致表单永远处于「有未保存的修改」状态。
            switch = ToggleSwitch(bool(value))
            return (
                switch,
                (lambda s=switch: bool(s.isChecked())),
                (lambda v, s=switch: s.setChecked(bool(v))),
                switch,
                switch.toggled.connect,
                None,
            )

        # str and any unknown kind fall back to a line edit.
        line = QLineEdit()
        line.setText("" if value is None else str(value))
        line.setPlaceholderText(field.placeholder or "")
        line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return (
            line,
            (lambda e=line: e.text().strip()),
            (lambda v, e=line: e.setText("" if v is None else str(v))),
            line,
            line.textChanged.connect,
            (lambda flag, w=line: _set_invalid(w, flag)),
        )

    def _wrap_form(
        self,
        field: Field,
        control: QWidget,
        getter: Callable[[], Any],
        setter: Callable[[Any], None],
        focus: QWidget,
        connect: Callable[[Callable[..., None]], None] | None,
        mark_invalid: Callable[[bool], None] | None,
        category: str,
        *,
        hint: str | None = None,
    ) -> FormField:
        hint_text = field.hint if hint is None else hint
        form = FormField(field.label, control, hint_text)
        # 设置模式（4.10.0）：登记字段控件，切换小白/普通/专家时按层级显示或隐藏
        self._field_widgets[field.key] = form

        def clear_err(f: FormField = form, text: str = hint_text) -> None:
            f.hint_label.setText(text)
            f.hint_label.setObjectName("fieldHint")
            f.hint_label.setVisible(bool(text))
            repolish(f.hint_label)

        def set_err(message: str, f: FormField = form) -> None:
            f.set_error(message)

        self._new_binding(
            field,
            getter,
            setter,
            focus,
            category,
            error_set=set_err,
            error_clear=clear_err,
            mark_invalid=mark_invalid,
        )
        if connect is not None:
            connect(self._on_edited)
        return form

    def _field_form(self, field: Field, category: str) -> FormField:
        value = self._build_values.get(field.key, field.default)
        widget, getter, setter, focus, connect, mark_invalid = self._build_control(field, value)
        return self._wrap_form(field, widget, getter, setter, focus, connect, mark_invalid, category)

    def _bool_row(self, field: Field, category: str) -> ToggleRow:
        row = ToggleRow(field.label, field.hint, checked=False)
        row.setChecked(bool(self._build_values.get(field.key, field.default)))
        self._new_binding(field, row.isChecked, lambda v, r=row: r.setChecked(bool(v)), row.switch, category)
        row.changed.connect(self._on_edited)
        self._field_widgets[field.key] = row  # 设置模式（4.10.0）：按层级显示/隐藏
        return row

    def _make_field(self, field: Field, category: str) -> QWidget:
        if field.kind == "bool":
            return self._bool_row(field, category)
        return self._field_form(field, category)

    # ================================================================== model cards
    def _detect_provider(self, base_url: Any) -> str:
        """识别服务商预设（见 app/model_providers.py）：任何 *.deepseek.com 都算 DeepSeek 官方，
        其余按预设的 API 地址匹配，都不匹配则为自定义。"""
        return model_providers.detect_provider(base_url)

    def _fetched_models_for(self, group_id: str) -> list[str]:
        """该卡片最近一次「获取模型列表」的结果（仅当 API 地址未变时有效）。"""
        entry = self._fetched_models.get(group_id)
        if not entry:
            return []
        base_edit = self._base_edits.get(group_id)
        if base_edit is not None and model_providers.normalize_base_url(base_edit.text()) != entry[0]:
            return []
        return list(entry[1])

    def _model_choices_for(self, group_id: str, provider_id: str) -> list[str]:
        """返回某张卡片的模型候选。

        * DeepSeek 官方按 schema 允许的模型给（视觉 / 联网卡片只允许 deepseek-flash）；
        * 其他服务商：先放「获取模型列表」拉到的模型，再放预设候选；都没有时返回空列表
          （下拉框仍可编辑，用户直接手输模型名，或点「获取模型列表」自动读取）。
        """
        group_choices = [str(m) for m in GROUP_MODEL_CHOICES.get(group_id, ())]
        choices: list[str] = []
        if provider_id == "deepseek":
            # DeepSeek 官方：只给该卡片 schema 允许的模型（视觉 / 联网只允许 deepseek-flash）
            for model in group_choices:
                if model not in choices:
                    choices.append(model)
            for model in model_providers.provider_models("deepseek"):
                if model in group_choices and model not in choices:
                    choices.append(model)
        else:
            for model in self._fetched_models_for(group_id):
                if model not in choices:
                    choices.append(model)
            for model in model_providers.provider_models(provider_id):
                if model not in choices:
                    choices.append(model)
        return choices

    def _allowed_group_models(self, group_id: str) -> list[str]:
        return [str(m) for m in GROUP_MODEL_CHOICES.get(group_id, ())]

    def _resolve_model_for_provider(self, group_id: str, provider_id: str, current_model: str) -> str:
        """切换服务商时给出合理的默认模型。

        * 自定义 API：保留当前模型名（由用户输入或从获取到的列表里选）；
        * DeepSeek 官方：当前模型在候选里就保留；否则回退为首个候选（视觉 / 联网即 deepseek-flash）；
        * 其他服务商：当前模型不在新服务商候选里就选新候选的第一项（如切到 OpenAI 选 gpt-4o）。
        """
        current = (current_model or "").strip()
        if provider_id == "custom":
            return current
        choices = self._model_choices_for(group_id, provider_id)
        if current and current in choices:
            return current
        if choices:
            return choices[0]
        if provider_id == "deepseek":
            return current or FLASH_MODEL
        # 本地部署等预设暂无候选模型：清空模型名，提示用户点「获取模型列表」或手动输入
        return ""

    def _populate_model_combo(self, group_id: str, provider_id: str, current_text: str) -> None:
        combo = self._model_combos.get(group_id)
        if combo is None:
            return
        choices = self._model_choices_for(group_id, provider_id)
        current = (current_text or "").strip()
        if current and current not in choices:
            # 保留用户自定义模型名，避免切换服务商或刷新后丢失。
            choices = [current] + choices
        combo.blockSignals(True)
        try:
            combo.clear()
            combo.addItems(choices)
            index = combo.findText(current) if current else -1
            combo.setCurrentIndex(index)
            combo.setEditText(current)
        finally:
            combo.blockSignals(False)

    def _sync_all_models(self) -> None:
        for group_id in MODEL_ORDER:
            base_edit = self._base_edits.get(group_id)
            preset_combo = self._provider_combos.get(group_id)
            model_combo = self._model_combos.get(group_id)
            if base_edit is None or preset_combo is None or model_combo is None:
                continue
            provider_id = self._detect_provider(base_edit.text())
            index = preset_combo.findData(provider_id)
            if index >= 0:
                preset_combo.blockSignals(True)
                try:
                    preset_combo.setCurrentIndex(index)
                finally:
                    preset_combo.blockSignals(False)
            current_model = model_combo.currentText().strip()
            self._populate_model_combo(group_id, provider_id, current_model)
            self._sync_model_enabled(group_id)
            self._refresh_fetch_button(group_id)

    def _sync_model_enabled(self, group_id: str) -> None:
        card = self._model_cards.get(group_id)
        if card is None:
            return
        meta = card["meta"]
        enabled = True
        partial = False

        if group_id == "vision":
            values = []
            for key in meta.get("enable_keys", ()):
                binding = self._bindings.get(key)
                values.append(bool(binding.getter()) if binding is not None else False)
            enabled = any(values)
            partial = any(values) and not all(values)
            switch = card.get("enable_switch")
            if switch is not None and switch.isChecked() != enabled:
                self._syncing_enable = True
                try:
                    switch.setChecked(enabled)
                finally:
                    self._syncing_enable = False
        elif meta.get("enable"):
            binding = self._bindings.get(str(meta["enable"]))
            enabled = bool(binding.getter()) if binding is not None else True

        card["enabled"] = enabled
        api = card.get("api")
        if api is not None:
            api.setEnabled(enabled)

        note_wrap = card.get("note_wrap")
        note_label = card.get("note_label")
        off_note = str(meta.get("off_note") or "")
        info_note = str(meta.get("info_note") or "")
        if note_wrap is not None and note_label is not None:
            # 停用时说明影响与共用 Key；启用/常开时展示 DeepSeek 共用 Key 与工具提示。
            note_text = off_note if not enabled else info_note
            note_label.setText(note_text)
            note_wrap.setVisible(bool(note_text))

        pill = card.get("pill_label")
        if pill is not None:
            if group_id == "chat":
                text, tone = str(meta.get("pill") or "主模型"), "pill"
            elif partial:
                # 视觉卡片只开启图片或表情其中一项时提示「部分启用」。
                text, tone = str(meta.get("pill_partial") or "部分启用"), "badgeWarning"
            elif enabled:
                text, tone = str(meta.get("pill_on") or "已启用"), "badgeSuccess"
            else:
                text, tone = str(meta.get("pill_off") or "未启用"), "badgeMuted"
            pill.setText(text)
            if pill.objectName() != tone:
                pill.setObjectName(tone)
                repolish(pill)

        test_btn = card.get("test_btn")
        if test_btn is not None:
            running = group_id in self._test_running
            test_btn.setEnabled(bool(enabled and not running))
            if not running:
                test_btn.setText("测试连接")
                test_btn.set_theme_icon("zap", "secondary", 14)
                test_btn.setToolTip(
                    "测试前会自动保存当前设置（视觉会发送测试图片；联网在 DeepSeek 官方下会调用 deepseek_web_search）"
                    if enabled
                    else "请先启用该模型，再测试连接"
                )
        self._refresh_fetch_button(group_id)

    def _handle_enable_toggled(self, group_id: str) -> None:
        if self._loading or self._syncing_enable:
            return
        meta = MODEL_CARD_META.get(group_id, {})
        card = self._model_cards.get(group_id)
        enable_keys = tuple(meta.get("enable_keys") or ())
        if enable_keys and not meta.get("enable") and card is not None:
            # 视觉卡片：头部开关是「图片识别 + 动画表情识别」的总开关。
            switch = card.get("enable_switch")
            value = bool(switch.isChecked()) if switch is not None else False
            self._syncing_enable = True
            try:
                for key in enable_keys:
                    binding = self._bindings.get(key)
                    if binding is not None:
                        try:
                            binding.setter(value)
                        except Exception:
                            pass
            finally:
                self._syncing_enable = False
        self._on_edited()
        self._sync_model_enabled(group_id)

    def _on_preset_changed(self, group_id: str) -> None:
        if self._loading:
            return
        combo = self._provider_combos.get(group_id)
        base_edit = self._base_edits.get(group_id)
        model_combo = self._model_combos.get(group_id)
        if combo is None or base_edit is None or model_combo is None:
            return
        provider_id = str(combo.currentData() or "custom")
        preset = model_providers.provider_by_id(provider_id)
        preset_url = str(preset.get("base_url") or "").strip() if preset else ""
        if preset_url and base_edit.text().strip() != preset_url:
            base_edit.blockSignals(True)
            try:
                base_edit.setText(preset_url)
            finally:
                base_edit.blockSignals(False)
        current_model = self._resolve_model_for_provider(group_id, provider_id, model_combo.currentText().strip())
        self._populate_model_combo(group_id, provider_id, current_model)
        # 换了服务商：之前的「获取模型列表」结果作废，提示改为该服务商自己的说明（本地部署等）
        self._fetched_models.pop(group_id, None)
        self._set_fetch_status(group_id, "idle", str((preset or {}).get("note") or ""))
        self._refresh_fetch_button(group_id)
        self._on_edited()

    def _on_base_url_edited(self, group_id: str) -> None:
        if self._loading:
            return
        base_edit = self._base_edits.get(group_id)
        if base_edit is None:
            return
        provider_id = self._detect_provider(base_edit.text())
        combo = self._provider_combos.get(group_id)
        model_combo = self._model_combos.get(group_id)
        if combo is not None and model_combo is not None and str(combo.currentData() or "") != provider_id:
            index = combo.findData(provider_id)
            if index >= 0:
                combo.blockSignals(True)
                try:
                    combo.setCurrentIndex(index)
                finally:
                    combo.blockSignals(False)
                current_model = self._resolve_model_for_provider(group_id, provider_id, model_combo.currentText().strip())
                self._populate_model_combo(group_id, provider_id, current_model)
        # API 地址变了，之前获取到的模型列表不再对应当前地址
        entry = self._fetched_models.get(group_id)
        if entry and entry[0] != model_providers.normalize_base_url(base_edit.text()):
            self._fetched_models.pop(group_id, None)
            self._set_fetch_status(group_id, "idle", "")
        self._refresh_fetch_button(group_id)
        self._on_edited()

    def _build_model_card(self, group_id: str) -> QFrame:
        group = GROUP_MAP[group_id]
        fmap = {f.key: f for f in group.fields}
        meta = MODEL_CARD_META[group_id]
        category = "models"

        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(11)
        self._model_card_widgets[group_id] = card  # 设置模式（4.10.0）：小白模式只显示对话模型卡片

        # ---------------- header
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)
        header.addWidget(IconLabel(str(meta.get("icon") or "cpu"), "secondary", 19), 0, Qt.AlignmentFlag.AlignTop)
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        title_row.addWidget(make_label(group.title, "cardTitle"))
        pill_label = make_label(str(meta.get("pill") or meta.get("pill_off") or ""), "pill")
        title_row.addWidget(pill_label)
        title_row.addStretch(1)
        title_col.addLayout(title_row)
        title_col.addWidget(make_label(group.description, "hint", wrap=True))
        header.addLayout(title_col, 1)

        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        enable_key = meta.get("enable")
        enable_keys = tuple(meta.get("enable_keys") or ())
        enable_switch: ToggleSwitch | None = None
        if enable_key or enable_keys:
            right.addWidget(make_label("启用", "hint"))
            if enable_key:
                initial = bool(self._build_values.get(enable_key, False))
                tip = f"开启或关闭「{group.title}」"
            else:
                initial = any(bool(self._build_values.get(key, False)) for key in enable_keys)
                tip = "一键开关图片识别与动画表情识别"
            enable_switch = ToggleSwitch(initial)
            enable_switch.setToolTip(tip)
            right.addWidget(enable_switch, 0, Qt.AlignmentFlag.AlignVCenter)
            enable_switch.toggled.connect(lambda _checked, g=group_id: self._handle_enable_toggled(g))
        test_btn = AppButton("测试连接", "secondary", icon_name="zap", icon_tone="secondary", icon_size=14, height=34)
        test_btn.setToolTip("测试前会自动保存当前设置")
        test_btn.clicked.connect(lambda _=False, g=group_id: self._on_test_clicked(g))
        right.addWidget(test_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addLayout(right)
        layout.addLayout(header)
        layout.addWidget(hline())

        # ---------------- body
        # 视觉识别开关放在最上面（真正控制是否调用视觉模型）。
        if group_id == "vision":
            for key in enable_keys:
                if key in fmap:
                    row = self._bool_row(fmap[key], category)
                    row.changed.connect(lambda _checked, g=group_id: self._sync_model_enabled(g))
                    layout.addWidget(row)

        api = QWidget()
        api_layout = QVBoxLayout(api)
        api_layout.setContentsMargins(0, 0, 0, 0)
        api_layout.setSpacing(11)

        base_field = fmap[meta["base"]]
        key_field = fmap[meta["key"]]
        model_field = fmap[meta["model"]]
        build_base = "" if self._build_values.get(base_field.key) is None else str(self._build_values.get(base_field.key, ""))
        build_model = "" if self._build_values.get(model_field.key) is None else str(self._build_values.get(model_field.key, ""))
        build_key = "" if self._build_values.get(key_field.key) is None else str(self._build_values.get(key_field.key, ""))
        preset_id = self._detect_provider(build_base)

        # 服务商预设（4.10.0：DeepSeek / OpenAI / Kimi / 智谱 / 通义 / 本地 Ollama … + 自定义 API）
        preset_combo = QComboBox()
        preset_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        preset_combo.setMaxVisibleItems(18)
        for preset in model_providers.PROVIDERS:
            preset_combo.addItem(str(preset.get("label", preset.get("id", ""))), str(preset.get("id", "")))
        preset_index = preset_combo.findData(preset_id)
        if preset_index >= 0:
            preset_combo.setCurrentIndex(preset_index)
        preset_combo.setToolTip(
            "选择服务商预设会自动填好 API 地址并给出候选模型；也支持任何 OpenAI 兼容接口（代理、中转站或本地服务，选「自定义 API（高级）」）。"
            "切换服务商不会覆盖已填写的 Key。"
        )
        preset_form = FormField("服务商", preset_combo, "")
        self._provider_combos[group_id] = preset_combo
        preset_combo.currentIndexChanged.connect(lambda _index, g=group_id: self._on_preset_changed(g))

        # 自动获取模型列表（4.10.0）：请求服务商的 GET /models，把结果填入「模型」下拉框
        fetch_btn = AppButton("获取模型列表", "ghost", icon_name="refresh-cw", icon_tone="secondary", icon_size=14, height=30)
        fetch_btn.setToolTip("用当前填写的 API 地址与 API Key 请求服务商的 /models，自动把可用模型填入「模型」下拉框")
        fetch_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        fetch_btn.clicked.connect(lambda _=False, g=group_id: self._on_fetch_models_clicked(g))
        fetch_row = QWidget()
        fetch_row_layout = QHBoxLayout(fetch_row)
        fetch_row_layout.setContentsMargins(0, 0, 0, 0)
        fetch_row_layout.setSpacing(8)
        fetch_row_layout.addWidget(fetch_btn, 0, Qt.AlignmentFlag.AlignTop)
        fetch_icon = IconLabel("circle-dot", "tertiary", 14)
        fetch_icon.setVisible(False)
        fetch_label = make_label("", "hint", wrap=True, selectable=True)
        fetch_label.setVisible(False)
        fetch_row_layout.addWidget(fetch_icon, 0, Qt.AlignmentFlag.AlignTop)
        fetch_row_layout.addWidget(fetch_label, 1, Qt.AlignmentFlag.AlignTop)
        self._fetch_buttons[group_id] = fetch_btn
        self._fetch_labels[group_id] = fetch_label

        preset_wrap = QWidget()
        preset_wrap_layout = QVBoxLayout(preset_wrap)
        preset_wrap_layout.setContentsMargins(0, 0, 0, 0)
        preset_wrap_layout.setSpacing(6)
        preset_wrap_layout.addWidget(preset_form)
        preset_wrap_layout.addWidget(fetch_row)
        # 「服务商」下拉 + 「获取模型列表」：普通 / 专家模式显示（小白模式只保留对话模型的 Key 与模型）
        self._register_extra_mode_widget(f"model_preset:{group_id}", preset_wrap, "普通")

        # 模型（可编辑下拉框）
        model_combo = QComboBox()
        model_combo.setEditable(True)
        model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        model_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        model_combo.setToolTip(model_field.hint or str(meta.get("model_hint") or "可直接输入模型名称；推荐 deepseek-flash"))
        if model_combo.lineEdit() is not None:
            model_combo.lineEdit().setPlaceholderText(model_field.placeholder or "模型名称")
            model_combo.lineEdit().setClearButtonEnabled(False)
        self._model_combos[group_id] = model_combo
        self._populate_model_combo(group_id, preset_id, build_model)

        # API 地址
        base_edit = QLineEdit(build_base)
        base_edit.setPlaceholderText(base_field.placeholder or "https://...")
        base_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._base_edits[group_id] = base_edit

        # API Key（密码框 + 眼睛）
        secret = _SecretEdit(build_key, key_field.placeholder or "sk-...")
        self._secret_edits[group_id] = secret

        model_form = self._wrap_form(
            model_field,
            model_combo,
            getter=lambda c=model_combo: c.currentText().strip(),
            setter=lambda v, c=model_combo: c.setEditText("" if v is None else str(v)),
            focus=model_combo.lineEdit() or model_combo,
            connect=model_combo.currentTextChanged.connect,
            mark_invalid=lambda flag, c=model_combo: _set_invalid(c.lineEdit(), flag),
            category=category,
            hint=(model_field.hint or str(meta.get("model_hint") or "")),
        )
        base_form = self._wrap_form(
            base_field,
            base_edit,
            getter=lambda e=base_edit: e.text().strip(),
            setter=lambda v, e=base_edit: e.setText("" if v is None else str(v)),
            focus=base_edit,
            connect=base_edit.textChanged.connect,
            mark_invalid=lambda flag, e=base_edit: _set_invalid(e, flag),
            category=category,
            hint=(base_field.hint or str(meta.get("base_hint") or "")),
        )
        base_edit.textChanged.connect(lambda _text, g=group_id: self._on_base_url_edited(g))
        key_form = self._wrap_form(
            key_field,
            secret,
            getter=lambda s=secret: s.text().strip(),
            setter=lambda v, s=secret: s.set_text("" if v is None else str(v)),
            focus=secret.line,
            connect=secret.line.textChanged.connect,
            mark_invalid=lambda flag, s=secret: _set_invalid(s.line, flag),
            category=category,
        )

        top_grid = QGridLayout()
        top_grid.setContentsMargins(0, 0, 0, 0)
        top_grid.setHorizontalSpacing(14)
        top_grid.setVerticalSpacing(10)
        top_grid.addWidget(preset_wrap, 0, 0, Qt.AlignmentFlag.AlignTop)
        top_grid.addWidget(model_form, 0, 1, Qt.AlignmentFlag.AlignTop)
        top_grid.setColumnStretch(0, 1)
        top_grid.setColumnStretch(1, 1)
        api_layout.addLayout(top_grid)
        api_layout.addWidget(base_form)
        api_layout.addWidget(key_form)

        covered: set[str] = {base_field.key, key_field.key, model_field.key}
        covered.update(enable_keys)
        if enable_key:
            covered.add(str(enable_key))

        # 数值项：温度 + 最大 Token（+ 对话模型的上下文轮数）
        num_items: list[Field] = []
        temp_field = fmap.get(str(meta.get("temp") or ""))
        if temp_field is not None:
            num_items.append(temp_field)
            covered.add(temp_field.key)
        tokens_key = meta.get("tokens")
        if tokens_key and tokens_key in fmap:
            num_items.append(fmap[tokens_key])
            covered.add(str(tokens_key))
        if group_id == "chat" and "MAX_GROUPS" in fmap:
            num_items.append(fmap["MAX_GROUPS"])
            covered.add("MAX_GROUPS")
        if num_items:
            num_grid = QGridLayout()
            num_grid.setContentsMargins(0, 0, 0, 0)
            num_grid.setHorizontalSpacing(14)
            num_grid.setVerticalSpacing(10)
            for column, field in enumerate(num_items):
                num_grid.addWidget(self._field_form(field, category), 0, column, Qt.AlignmentFlag.AlignTop)
                num_grid.setColumnStretch(column, 1)
            if len(num_items) == 1:
                filler = QWidget()
                filler.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                num_grid.addWidget(filler, 0, 1)
                num_grid.setColumnStretch(1, 1)
            api_layout.addLayout(num_grid)

        # 联网卡片：工具使用提示、补充提示、快速过滤与关键词，跟随 API 区域一起置灰。
        # 顺序：联网工具使用提示 → 联网补充提示 → 联网快速过滤 → 联网关键词。
        if group_id == "online":
            for key in ("SEARCH_DETECTION_PROMPT", "ONLINE_FIXED_PROMPT"):
                if key in fmap and key not in covered:
                    api_layout.addWidget(self._field_form(fmap[key], category))
                    covered.add(key)
            for key in ("ENABLE_ONLINE_FAST_FILTER", "ONLINE_DETECTION_KEYWORDS"):
                if key in fmap and key not in covered:
                    api_layout.addWidget(self._make_field(fmap[key], category))
                    covered.add(key)

        body_toggle_keys = [key for key in BODY_TOGGLE_KEYS if key in fmap]
        covered.update(body_toggle_keys)

        # 兜底：schema 以后新增的字段自动追加到 API 区域，避免遗漏。
        for field in group.fields:
            if field.key not in covered:
                api_layout.addWidget(self._make_field(field, category))
                covered.add(field.key)

        layout.addWidget(api)

        for key in body_toggle_keys:
            layout.addWidget(self._bool_row(fmap[key], category))

        # 关闭提示
        note_wrap = QWidget()
        note_layout = QHBoxLayout(note_wrap)
        note_layout.setContentsMargins(0, 0, 0, 0)
        note_layout.setSpacing(7)
        note_layout.addWidget(IconLabel("info", "tertiary", 14), 0, Qt.AlignmentFlag.AlignTop)
        note_label = make_label("", "hint", wrap=True)
        note_layout.addWidget(note_label, 1)
        note_wrap.setVisible(False)
        layout.addWidget(note_wrap)

        # 连接测试结果
        test_row = QWidget()
        test_layout = QHBoxLayout(test_row)
        test_layout.setContentsMargins(0, 0, 0, 0)
        test_layout.setSpacing(7)
        test_icon = IconLabel("circle-dot", "tertiary", 14)
        test_label = make_label("", "hint", wrap=True, selectable=True)
        test_layout.addWidget(test_icon, 0, Qt.AlignmentFlag.AlignTop)
        test_layout.addWidget(test_label, 1)
        test_row.setVisible(False)
        layout.addWidget(test_row)

        # 头部启用开关：单键组直接作为字段控件；视觉组用单独逻辑（见 _handle_enable_toggled）。
        if enable_switch is not None and enable_key:
            enable_field = fmap[str(enable_key)]
            self._new_binding(
                enable_field,
                enable_switch.isChecked,
                lambda value, s=enable_switch: s.setChecked(bool(value)),
                enable_switch,
                category,
            )

        self._model_cards[group_id] = {
            "meta": meta,
            "group": group,
            "card": card,
            "api": api,
            "pill_label": pill_label,
            "note_wrap": note_wrap,
            "note_label": note_label,
            "test_row": test_row,
            "test_icon": test_icon,
            "test_label": test_label,
            "test_btn": test_btn,
            "fetch_btn": fetch_btn,
            "fetch_icon": fetch_icon,
            "fetch_label": fetch_label,
            "fetch_row": fetch_row,
            "enable_switch": enable_switch,
            "enabled": True,
        }
        self._test_buttons[group_id] = test_btn
        self._sync_model_enabled(group_id)
        return card

    # ================================================================== image generation (local ComfyUI)
    def _build_imagegen_card(self) -> QFrame:
        """4.4.0 本地图像生成卡片：Z-Image-Turbo 720P → SeedVR2 7B 2K，追加在模型卡片之后。"""
        group = GROUP_MAP["imagegen"]
        fmap = {field.key: field for field in group.fields}
        category = "models"

        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 18)
        layout.setSpacing(11)

        # ---------------- header
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)
        header.addWidget(IconLabel("wand-sparkles", "secondary", 19), 0, Qt.AlignmentFlag.AlignTop)
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        title_row.addWidget(make_label(group.title, "cardTitle"))
        self.imagegen_pill_label = make_label("已启用", "badgeSuccess")
        title_row.addWidget(self.imagegen_pill_label)
        title_row.addStretch(1)
        title_col.addLayout(title_row)
        title_col.addWidget(
            make_label(
                "通过本地 ComfyUI 的 Z-Image-Turbo 生成 720P 画面，再由 SeedVR2 7B 超分到 2K，并作为图片发送给聊天用户；"
                "不上传云端、不调用外部生图 API。",
                "hint",
                wrap=True,
            )
        )
        header.addLayout(title_col, 1)

        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        self.imagegen_test_btn = AppButton(
            "测试 ComfyUI", "secondary", icon_name="plug", icon_tone="secondary", icon_size=14, height=34
        )
        self.imagegen_test_btn.setToolTip("用当前表单里的地址与模型名检查本机 ComfyUI（不会生成图片，也不会保存设置）")
        self.imagegen_test_btn.clicked.connect(self._on_imagegen_test_clicked)
        right.addWidget(self.imagegen_test_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addLayout(right)
        layout.addLayout(header)
        layout.addWidget(hline())

        # 测试结果 / 状态框：放在字段上方，点击右上角按钮后结果立即出现在视野内。
        self.imagegen_status_frame = QFrame()
        self.imagegen_status_frame.setObjectName("sectionCard")
        status_layout = QHBoxLayout(self.imagegen_status_frame)
        status_layout.setContentsMargins(12, 9, 12, 9)
        status_layout.setSpacing(8)
        self.imagegen_status_icon = IconLabel("circle-dot", "tertiary", 15)
        status_layout.addWidget(self.imagegen_status_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.imagegen_status_label = make_label("", "hint", wrap=True, selectable=True)
        status_layout.addWidget(self.imagegen_status_label, 1)
        self.imagegen_status_frame.setVisible(False)
        layout.addWidget(self.imagegen_status_frame)

        # ---------------- fields（全部走现有绑定/保存/撤销/恢复默认体系）
        enable_row = self._bool_row(fmap["ENABLE_IMAGE_GENERATION"], category)
        enable_row.changed.connect(self._on_imagegen_enabled_changed)
        layout.addWidget(enable_row)

        layout.addWidget(self._field_form(fmap["COMFYUI_BASE_URL"], category))

        model_grid = QGridLayout()
        model_grid.setContentsMargins(0, 0, 0, 0)
        model_grid.setHorizontalSpacing(14)
        model_grid.setVerticalSpacing(10)
        model_grid.addWidget(self._field_form(fmap["IMAGE_GEN_MODEL"], category), 0, 0, Qt.AlignmentFlag.AlignTop)
        model_grid.addWidget(self._field_form(fmap["IMAGE_GEN_UPSCALE_MODEL"], category), 0, 1, Qt.AlignmentFlag.AlignTop)
        model_grid.setColumnStretch(0, 1)
        model_grid.setColumnStretch(1, 1)
        layout.addLayout(model_grid)

        # 单阶段超时：标签「单阶段超时」+ 输入框后缀「秒」（schema 里 label 已带（秒），这里展示更清爽）
        timeout_field = replace(fmap["IMAGE_GEN_TIMEOUT"], label="单阶段超时", unit="秒")
        timeout_grid = QGridLayout()
        timeout_grid.setContentsMargins(0, 0, 0, 0)
        timeout_grid.setHorizontalSpacing(14)
        timeout_grid.setVerticalSpacing(10)
        timeout_grid.addWidget(self._field_form(timeout_field, category), 0, 0, Qt.AlignmentFlag.AlignTop)
        timeout_filler = QWidget()
        timeout_filler.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        timeout_grid.addWidget(timeout_filler, 0, 1)
        timeout_grid.setColumnStretch(0, 1)
        timeout_grid.setColumnStretch(1, 1)
        layout.addLayout(timeout_grid)

        layout.addWidget(self._bool_row(fmap["IMAGE_GEN_AUTO"], category))
        layout.addWidget(self._bool_row(fmap["IMAGE_GEN_ENHANCE_PROMPT"], category))

        # ---------------- 说明：画幅 / 命令与自动配图 / 本地与安全
        notes = QWidget()
        notes_layout = QVBoxLayout(notes)
        notes_layout.setContentsMargins(0, 2, 0, 0)
        notes_layout.setSpacing(6)
        note_rows = (
            (
                "image",
                "画幅与超分：默认横版 1280×720 → 2560×1440；消息含「竖版 / 手机壁纸」时竖版 720×1280 → 1440×2560；"
                "含「方图 / 头像」时 1024×1024 → 2048×2048。Z-Image-Turbo 先出 720P，再由 SeedVR2 7B 超分到 2K。",
            ),
            (
                "message-circle",
                "聊天命令：「/画图 任务」生成并发送 2K 图片（也可用 /生图、/绘图、/image、/draw）；"
                "开启「AI 聊天可自动配图」后，AI 可在回复里用 [画图: 画面描述] 标记自动配图（每次最多 2 张）。",
            ),
            (
                "shield-check",
                "图片只在本机生成，不上传云端、不调用外部生图 API；AI 只在本机 ComfyUI 与本机工作区工作，"
                "生成结果保存在当前聊天工作区的 images/ 目录。画面描述润色可选使用 DeepSeek（无 Key 时自动跳过）。",
            ),
        )
        for icon_name, text in note_rows:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(7)
            row.addWidget(IconLabel(icon_name, "tertiary", 14), 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(make_label(text, "hint", wrap=True), 1)
            notes_layout.addLayout(row)
        layout.addWidget(notes)

        self._sync_imagegen_enabled()
        return card

    # ---------------- imagegen helpers / test button
    def _imagegen_url_normalized(self, raw: Any) -> str:
        """规范化 ComfyUI 地址：允许省略 http://（自动补全），去掉末尾斜杠；空/仅协议返回 ""。"""
        text = str(raw or "").strip()
        if not text:
            return ""
        if not re.match(r"^https?://", text, re.I):
            text = "http://" + text
        text = re.sub(r"/+$", "", text)
        if text.lower() in ("http:", "https:"):
            return ""
        return text

    def _normalize_imagegen_values(self, values: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        """保存前的图像生成校验：URL 非空且补全协议、两个模型名非空；timeout 由 QSpinBox/schema 限制 60..1800。"""
        out = dict(values)
        url = self._imagegen_url_normalized(out.get("COMFYUI_BASE_URL"))
        if not url:
            return out, "「ComfyUI 地址」不能为空（例如 http://127.0.0.1:8188）"
        out["COMFYUI_BASE_URL"] = url
        z_model = str(out.get("IMAGE_GEN_MODEL", "") or "").strip()
        if not z_model:
            return out, "「Z-Image Turbo 模型」不能为空（默认 z_image_turbo_bf16.safetensors）"
        out["IMAGE_GEN_MODEL"] = z_model
        s_model = str(out.get("IMAGE_GEN_UPSCALE_MODEL", "") or "").strip()
        if not s_model:
            return out, "「SeedVR2 7B 超分模型」不能为空（默认 seedvr2_7b_int8_convrot.safetensors）"
        out["IMAGE_GEN_UPSCALE_MODEL"] = s_model
        return out, None

    def _imagegen_form_enabled(self) -> bool:
        binding = self._bindings.get("ENABLE_IMAGE_GENERATION")
        try:
            return bool(binding.getter()) if binding is not None else True
        except Exception:
            return True

    def _sync_imagegen_enabled(self) -> None:
        if not hasattr(self, "imagegen_pill_label"):
            return
        enabled = self._imagegen_form_enabled()
        text, tone = ("已启用", "badgeSuccess") if enabled else ("未启用", "badgeMuted")
        pill = self.imagegen_pill_label
        pill.setText(text)
        if pill.objectName() != tone:
            pill.setObjectName(tone)
            repolish(pill)

    def _on_imagegen_enabled_changed(self, *_args: Any) -> None:
        self._sync_imagegen_enabled()
        # 成功的测试状态会根据开关补充/移除「当前已关闭」提示；测试进行中不覆盖 running 状态。
        if (
            not self._loading
            and self._imagegen_last_ok is True
            and self._imagegen_raw_result is not None
            and not self._imagegen_test_running
        ):
            ok, message = self._format_imagegen_result(self._imagegen_raw_result)
            self._set_imagegen_status("ok" if ok else "error", message)

    def _on_imagegen_test_clicked(self, *_args: Any) -> None:
        if self._imagegen_test_running:
            return
        values = self._collect_values()
        url = self._imagegen_url_normalized(values.get("COMFYUI_BASE_URL"))
        if not url:
            self._imagegen_last_ok = None
            self._imagegen_last_message = "请先填写 ComfyUI 地址（例如 http://127.0.0.1:8188），再测试连接。"
            self._set_imagegen_status("error", self._imagegen_last_message)
            return
        z_model = str(values.get("IMAGE_GEN_MODEL", "") or "").strip()
        s_model = str(values.get("IMAGE_GEN_UPSCALE_MODEL", "") or "").strip()
        if not z_model or not s_model:
            self._imagegen_last_ok = None
            self._imagegen_last_message = "请先填写 Z-Image Turbo 模型与 SeedVR2 7B 超分模型文件名，再测试连接。"
            self._set_imagegen_status("error", self._imagegen_last_message)
            return
        override = {
            "COMFYUI_BASE_URL": url,
            "IMAGE_GEN_MODEL": z_model,
            "IMAGE_GEN_UPSCALE_MODEL": s_model,
        }
        self._imagegen_override = dict(override)
        self._imagegen_test_running = True
        self._imagegen_last_ok = None
        self._imagegen_raw_result = None
        self.imagegen_test_btn.setEnabled(False)
        self.imagegen_test_btn.setText("检测中…")
        self.imagegen_test_btn.set_theme_icon("loader-circle", "secondary", 14)
        self.imagegen_test_btn.setToolTip("正在检查本机 ComfyUI 连接与模型…")
        self._set_imagegen_status("running", f"正在检查本机 ComfyUI（{url}）…")

        def done(result: Any) -> None:
            self._finish_imagegen_test(result)

        def failed(message: str) -> None:
            self._imagegen_test_running = False
            self._imagegen_test_thread = None
            self._imagegen_raw_result = None
            self._imagegen_last_ok = False
            self._imagegen_last_message = f"测试 ComfyUI 失败：{message}"
            self._set_imagegen_status("error", self._imagegen_last_message)
            self._reset_imagegen_test_button()

        try:
            self._imagegen_test_thread = run_task(
                self, lambda o=override: imagegen.check_comfy(config_override=o), done, failed
            )
        except Exception as exc:
            self._imagegen_test_running = False
            self._imagegen_test_thread = None
            self._imagegen_last_ok = None
            self._imagegen_last_message = f"无法开始测试：{exc}"
            self._set_imagegen_status("error", self._imagegen_last_message)
            self._reset_imagegen_test_button()

    def _reset_imagegen_test_button(self) -> None:
        if not hasattr(self, "imagegen_test_btn"):
            return
        self.imagegen_test_btn.setEnabled(True)
        self.imagegen_test_btn.setText("测试 ComfyUI")
        self.imagegen_test_btn.set_theme_icon("plug", "secondary", 14)
        self.imagegen_test_btn.setToolTip("用当前表单里的地址与模型名检查本机 ComfyUI（不会生成图片，也不会保存设置）")

    def _finish_imagegen_test(self, result: Any) -> None:
        self._imagegen_test_running = False
        self._imagegen_test_thread = None
        self._imagegen_raw_result = result if isinstance(result, dict) else {}
        ok, message = self._format_imagegen_result(self._imagegen_raw_result)
        self._imagegen_last_ok = ok
        self._imagegen_last_message = message
        self._set_imagegen_status("ok" if ok else "error", message)
        self._reset_imagegen_test_button()

    def _format_imagegen_result(self, result: Any) -> tuple[bool, str]:
        """把 imagegen.check_comfy() 的结果整理成状态行文案（连接 / 版本 / GPU / 模型 / 友好错误）。"""
        data = result if isinstance(result, dict) else {}
        ok = bool(data.get("ok"))
        version = str(data.get("version") or "").strip()
        version_text = (version if version.lower().startswith("v") else f"v{version}") if version else ""
        device = _short_device(data.get("device"))
        missing = [str(item) for item in (data.get("missing") or [])]
        error = str(data.get("error") or "").strip()
        if ok:
            parts = ["ComfyUI 已连接"]
            if version_text:
                parts.append(version_text)
            if device:
                parts.append(device)
            parts.append("Z-Image / SeedVR2 模型齐全")
            message = " · ".join(parts)
            if not self._imagegen_form_enabled():
                message += "（图像生成当前已关闭，开启后 /画图 才会生效）"
            return True, message
        info = " · ".join(part for part in (version_text, device) if part)
        if missing:
            prefix = "ComfyUI 已连接" + (f" · {info}" if info else "")
            return (
                False,
                f"{prefix}，但缺少图像生成模型：{'、'.join(missing)}。"
                "请在 ComfyUI 的 diffusion_models / text_encoders / vae 目录确认模型，并在设置中核对文件名。",
            )
        if error:
            return False, error
        return False, "ComfyUI 连接检查失败，请确认 ComfyUI 已启动、地址正确且所需模型齐全。"

    def _set_imagegen_status(self, state: str, message: str) -> None:
        if not hasattr(self, "imagegen_status_frame"):
            return
        frame = self.imagegen_status_frame
        frame_name = {"ok": "successCard", "error": "dangerCard"}.get(state, "sectionCard")
        if frame.objectName() != frame_name:
            frame.setObjectName(frame_name)
            repolish(frame)
        icon_name, tone = {
            "running": ("loader-circle", "secondary"),
            "ok": ("circle-check", "success"),
            "error": ("circle-alert", "danger"),
        }.get(state, ("circle-dot", "tertiary"))
        self.imagegen_status_icon.set_icon(icon_name, tone)
        label = self.imagegen_status_label
        label.setText(message)
        label.setObjectName("errorText" if state == "error" else ("fieldLabel" if state == "ok" else "hint"))
        repolish(label)
        frame.setVisible(True)

    # ---------------- 自动获取模型列表（4.10.0）
    def _set_fetch_status(self, group_id: str, state: str, message: str) -> None:
        """更新某张模型卡片「获取模型列表」的状态文字（idle / running / ok / error）。"""
        text = str(message or "")
        self._fetch_results[group_id] = (state, text)
        card = self._model_cards.get(group_id)
        icon = card.get("fetch_icon") if card is not None else None
        icon_name, tone = {
            "running": ("loader-circle", "secondary"),
            "ok": ("circle-check", "success"),
            "error": ("circle-alert", "danger"),
        }.get(state, ("circle-dot", "tertiary"))
        if icon is not None:
            icon.set_icon(icon_name, tone)
            icon.setVisible(bool(text))
        label = self._fetch_labels.get(group_id)
        if label is not None:
            label.setText(text)
            label.setObjectName("errorText" if state == "error" else "hint")
            repolish(label)
            label.setVisible(bool(text))

    def _refresh_fetch_button(self, group_id: str) -> None:
        card = self._model_cards.get(group_id)
        if card is None:
            return
        button = card.get("fetch_btn")
        if button is None:
            return
        running = group_id in self._fetch_running
        enabled = bool(card.get("enabled", True))
        button.setText("获取中…" if running else "获取模型列表")
        button.set_theme_icon("loader-circle" if running else "refresh-cw", "secondary", 14)
        button.setEnabled(enabled and not running)
        if running:
            button.setToolTip("正在请求服务商的 /models 接口…")
        else:
            button.setToolTip(
                "用当前填写的 API 地址与 API Key 请求服务商的 /models，自动把可用模型填入「模型」下拉框"
                if enabled
                else "请先启用该模型，再获取模型列表"
            )

    def _on_fetch_models_clicked(self, group_id: str) -> None:
        if group_id in self._fetch_running:
            return
        card = self._model_cards.get(group_id)
        if card is None or not card.get("enabled", True):
            return
        base = self._effective_base(group_id)
        if not base:
            self._set_fetch_status(group_id, "error", "请先填写 API 地址（或选择服务商），再获取模型列表。")
            return
        key = self._effective_key(group_id)
        if not key and not model_providers.is_key_optional_base(base):
            self._set_fetch_status(group_id, "error", "请先填写 API Key，再获取模型列表（本地部署的 Ollama / LM Studio 等可留空）。")
            return
        self._fetch_running.add(group_id)
        self._set_fetch_status(group_id, "running", "正在获取模型列表，请稍候（最长约 20 秒）…")
        button = self._fetch_buttons.get(group_id)
        if button is not None:
            button.setEnabled(False)
            button.setText("获取中…")
            button.set_theme_icon("loader-circle", "secondary", 14)
            button.setToolTip("正在请求服务商的 /models 接口…")

        def done(models: Any, g: str = group_id, b: str = base) -> None:
            self._finish_fetch_models(g, b, models)

        def failed(message: str, g: str = group_id) -> None:
            self._fetch_running.discard(g)
            self._fetch_threads.pop(g, None)
            self._set_fetch_status(g, "error", str(message or "获取模型列表失败，请检查 API 地址与 API Key。"))
            self._refresh_fetch_button(g)

        try:
            thread = run_task(self, lambda b=base, k=key: model_providers.fetch_models(b, k), done, failed)
            self._fetch_threads[group_id] = thread
        except Exception as exc:
            self._fetch_running.discard(group_id)
            self._set_fetch_status(group_id, "error", f"无法开始获取模型列表：{exc}")
            self._refresh_fetch_button(group_id)

    def _finish_fetch_models(self, group_id: str, base: str, models: Any) -> None:
        """获取成功：缓存列表、刷新「模型」下拉框并提示数量。"""
        self._fetch_running.discard(group_id)
        self._fetch_threads.pop(group_id, None)
        self._refresh_fetch_button(group_id)
        ids: list[str] = []
        for model in models or []:
            text = str(model or "").strip()
            if text and text not in ids:
                ids.append(text)
        if not ids:
            self._fetched_models.pop(group_id, None)
            self._set_fetch_status(group_id, "error", "服务商返回了空的模型列表，请手动填写模型名称。")
            return
        norm = model_providers.normalize_base_url(base)
        self._fetched_models[group_id] = (norm, ids)
        provider_id = self._detect_provider(base)
        model_combo = self._model_combos.get(group_id)
        current = model_combo.currentText().strip() if model_combo is not None else ""
        if provider_id == "deepseek":
            # DeepSeek 官方：模型仍以卡片允许的 deepseek 模型为准（视觉 / 联网必须 deepseek-flash）
            target = current or FLASH_MODEL
        else:
            target = current if current in ids else ids[0]
        self._populate_model_combo(group_id, provider_id, target)
        self._set_fetch_status(group_id, "ok", f"已获取 {len(ids)} 个模型，已填入「模型」下拉框，可展开选择或直接输入。")
        self._on_edited()

    # ---------------- connection test
    def _on_test_clicked(self, group_id: str) -> None:
        if group_id in self._test_running:
            return
        card = self._model_cards.get(group_id)
        if card is None or not card.get("enabled", True):
            return
        # 测试读取的是磁盘上的 config.py；有未保存修改时先自动保存。
        if self._is_dirty():
            if not self._save(silent=True):
                self._set_test_result(group_id, "error", "请先修正上面的设置，再测试连接。")
                return
        # 记录测试开始时是否缺少有效 Key：失败时换成明确要求填写 API Key 的中文提示（本地部署服务商允许留空）。
        base = self._effective_base(group_id)
        self._test_missing_key[group_id] = (not bool(self._effective_key(group_id))) and not model_providers.is_key_optional_base(base)
        self._test_running.add(group_id)
        self._test_dots = 0
        self._set_test_result(group_id, "running", "正在测试连接，请稍候（最长约 30 秒）")
        if not self._test_anim_timer.isActive():
            self._test_anim_timer.start()
        button = self._test_buttons.get(group_id)
        if button is not None:
            button.setEnabled(False)
            button.setText("测试中…")
            button.set_theme_icon("loader-circle", "secondary", 14)
            button.setToolTip("正在向模型发送测试消息…")

        def done(result: Any, g: str = group_id) -> None:
            self._finish_test(g, result)

        def failed(message: str, g: str = group_id) -> None:
            self._test_running.discard(g)
            self._test_threads.pop(g, None)
            self._test_missing_key.pop(g, None)
            if not self._test_running:
                self._test_anim_timer.stop()
            self._set_test_result(g, "error", f"测试失败：{message}")
            self._refresh_test_button(g)

        try:
            thread = run_task(self, lambda g=group_id: ai.test_connection(g), done, failed)
            self._test_threads[group_id] = thread
        except Exception as exc:
            self._test_running.discard(group_id)
            self._test_missing_key.pop(group_id, None)
            if not self._test_running:
                self._test_anim_timer.stop()
            self._set_test_result(group_id, "error", f"无法开始测试：{exc}")
            self._refresh_test_button(group_id)

    def _finish_test(self, group_id: str, result: Any) -> None:
        self._test_running.discard(group_id)
        self._test_threads.pop(group_id, None)
        missing_key = bool(self._test_missing_key.pop(group_id, False))
        if not self._test_running:
            self._test_anim_timer.stop()
        ok = False
        message = ""
        if isinstance(result, (tuple, list)) and len(result) >= 2:
            ok = bool(result[0])
            message = str(result[1])
        else:
            message = str(result or "")
        if not ok and missing_key:
            # 覆盖 ai.py 里的通用「还没有配置 API Key」，明确告诉用户去填 DeepSeek Key。
            message = self._missing_key_message(group_id)
        elif not message:
            message = "连接成功" if ok else "连接失败，请检查 API 地址、Key 与模型名称。"
        self._set_test_result(group_id, "ok" if ok else "error", message)
        self._refresh_test_button(group_id)

    # ---------------- shared-key helpers
    def _effective_key(self, group_id: str) -> str:
        """当前表单值下该卡片实际会使用的 Key（与 config_store 的 fallback 规则一致）。"""
        values = self._collect_values()
        meta = MODEL_CARD_META.get(group_id, {})
        shared = str(values.get("DEEPSEEK_API_KEY", "") or "").strip()
        if group_id == "forum" and not values.get("ENABLE_FORUM_CUSTOM_MODEL", False):
            return shared
        own = str(values.get(meta.get("key", ""), "") or "").strip()
        return own or shared

    def _effective_base(self, group_id: str) -> str:
        values = self._collect_values()
        meta = MODEL_CARD_META.get(group_id, {})
        if group_id == "forum" and not values.get("ENABLE_FORUM_CUSTOM_MODEL", False):
            return str(values.get("DEEPSEEK_BASE_URL", "") or "").strip()
        return str(values.get(meta.get("base", ""), "") or "").strip() or str(values.get("DEEPSEEK_BASE_URL", "") or "").strip()

    def _effective_model(self, group_id: str) -> str:
        values = self._collect_values()
        meta = MODEL_CARD_META.get(group_id, {})
        if group_id == "forum" and not values.get("ENABLE_FORUM_CUSTOM_MODEL", False):
            return str(values.get("MODEL", "") or "").strip()
        return str(values.get(meta.get("model", ""), "") or "").strip() or str(values.get("MODEL", "") or "").strip()

    def _missing_key_message(self, group_id: str) -> str:
        base = self._effective_base(group_id)
        model = self._effective_model(group_id)
        if not base or uses_deepseek_features(base, model):
            return "还没有填写 DeepSeek API Key：请先在「对话模型（DeepSeek）」卡片填写 DeepSeek API Key，其他卡片留空会自动共用。"
        provider = model_providers.provider_label_for_base(base)
        return f"还没有填写「{provider}」的 API Key：请在对应卡片填写 API Key（留空时会尝试共用对话模型的 Key，不同服务商请单独填写）。"

    def _tick_test_running(self) -> None:
        """连接测试进行中时给结果文字加一个简单的点号动画（无需额外图片资源）。"""
        if not self._test_running:
            self._test_anim_timer.stop()
            return
        self._test_dots = (self._test_dots + 1) % 4
        suffix = "." * self._test_dots
        for group_id in list(self._test_running):
            card = self._model_cards.get(group_id)
            state = self._test_results.get(group_id, ("", ""))[0]
            if card is not None and state == "running":
                card["test_label"].setText(f"正在测试连接，请稍候{suffix or '…'}（最长约 30 秒）")

    def _refresh_test_button(self, group_id: str) -> None:
        card = self._model_cards.get(group_id)
        if card is None:
            return
        button = card.get("test_btn")
        if button is None:
            return
        running = group_id in self._test_running
        enabled = bool(card.get("enabled", True))
        button.setText("测试中…" if running else "测试连接")
        button.set_theme_icon("loader-circle" if running else "zap", "secondary", 14)
        button.setEnabled(enabled and not running)
        if running:
            button.setToolTip("正在向模型发送测试请求…")
        else:
            button.setToolTip(
                "测试前会自动保存当前设置（视觉会发送测试图片；联网在 DeepSeek 官方下会调用 deepseek_web_search）"
                if enabled
                else "请先启用该模型，再测试连接"
            )

    def _set_test_result(self, group_id: str, state: str, message: str) -> None:
        card = self._model_cards.get(group_id)
        self._test_results[group_id] = (state, message)
        if card is None:
            return
        icon_name, tone = {
            "running": ("loader-circle", "secondary"),
            "ok": ("circle-check", "success"),
            "error": ("circle-alert", "danger"),
        }.get(state, ("circle-dot", "tertiary"))
        card["test_icon"].set_icon(icon_name, tone)
        label = card["test_label"]
        label.setText(message)
        label.setObjectName("errorText" if state == "error" else "hint")
        repolish(label)
        card["test_row"].setVisible(True)

    # ================================================================== category pages
    def _build_models_page(self, layout: QVBoxLayout) -> None:
        layout.addWidget(
            self._intro_strip(
                "sparkles",
                "支持 DeepSeek 官方与所有 OpenAI 兼容服务商：OpenAI、月之暗面 Kimi、智谱 GLM、阿里云通义千问、硅基流动、OpenRouter、火山方舟（豆包）、百度千帆、腾讯混元、MiniMax、StepFun、Groq、Together、Fireworks、xAI、Google Gemini，以及本机部署的 Ollama / LM Studio / vLLM（本地无需 API Key）；其他任何接口选「自定义 API（高级）」即可。\n\n"
                "在「服务商」里选择预设会自动填好 API 地址与候选模型；点「获取模型列表」会用当前填写的地址与 Key 请求服务商的 /models，把可用模型自动填入「模型」下拉框；点「测试连接」会先自动保存当前修改，再向模型发送极短的真实请求（视觉卡片会发送一张测试图片，联网卡片在 DeepSeek 官方下会调用 deepseek_web_search 服务端工具；测试不会发送到微信）。\n\n"
                "只需填写对话模型的 API Key，其他卡片留空即可共用（也可单独填写 Key / 地址 / 模型覆盖；不同服务商请单独填写该服务商的 Key）。"
            )
        )
        for group_id in MODEL_ORDER:
            layout.addWidget(self._build_model_card(group_id))
        # 4.4.0：本地 ComfyUI 图像生成（追加在 DeepSeek 模型卡片之后，不改动上述卡片）
        # 4.10.0：图像生成卡片属「普通」及以上模式（小白模式隐藏，保持默认即可）
        layout.addWidget(self._register_extra_mode_widget("imagegen_card", self._build_imagegen_card()))

    def _build_message_page(self, layout: QVBoxLayout) -> None:
        layout.addWidget(
            self._intro_strip(
                "messages-square",
                "这里的设置决定机器人在群聊与私聊中的回复方式、表情包与主动消息节奏、自动发朋友圈、活人感与全局记忆、"
                "语音（Breeze TTS / 语音消息 / 语音电话）、自动通过好友申请以及链接读取。修改保存在本机 config.py；自动发朋友圈、活人感与全局记忆、"
                "自动通过好友申请由 Bot 动态读取，保存即可（如未生效可重启 Bot）；其余设置保存后需重启 Bot 才会生效。",
            )
        )
        for group_id in ("group", "emoji", "auto", "moments", "life", "voice", "friendaccept", "fetch"):
            layout.addWidget(self._build_group_card(group_id, "message"))

    def _build_memory_page(self, layout: QVBoxLayout) -> None:
        layout.addWidget(
            self._intro_strip(
                "brain",
                "记忆与提醒的核心数据在「记忆」「提醒」页面查看和管理；这里的开关决定 Bot 是否启用这些能力以及保留数量。"
                "保存后需要重启 Bot 才会生效。",
            )
        )
        layout.addWidget(self._build_group_card("memory", "memory"))
        layout.addWidget(self._build_group_card("reminders", "memory"))

    def _build_group_card(self, group_id: str, category: str) -> QFrame:
        group = GROUP_MAP[group_id]
        fmap = {f.key: f for f in group.fields}
        plan = GROUP_CARD_PLANS.get(group_id, {"icon": "settings", "rows": ()})

        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 18)
        layout.setSpacing(11)
        self._group_card_widgets[group_id] = card  # 设置模式（4.10.0）：按模式显示/隐藏分组卡片

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)
        header.addWidget(IconLabel(str(plan.get("icon") or "settings"), "secondary", 19), 0, Qt.AlignmentFlag.AlignTop)
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(3)
        title_col.addWidget(make_label(group.title, "cardTitle"))
        title_col.addWidget(make_label(group.description, "hint", wrap=True))
        header.addLayout(title_col, 1)
        action = plan.get("action")
        if action:
            action_text, page_id = action
            action_btn = AppButton(str(action_text), "ghost", icon_name="arrow-up-right", icon_tone="secondary", icon_size=13, height=30)
            action_btn.clicked.connect(lambda _=False, p=str(page_id): self._navigate(p))
            header.addWidget(action_btn, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)
        layout.addWidget(hline())

        planned: set[str] = set()
        # 「自定义音色」下拉框由下方 _build_voice_panel 接管，不再生成普通输入框
        if group_id == "voice":
            planned.add("BREEZE_VOICE_ID")
            # Breeze TTS 2 运行环境检测 + 一键下载部署（4.9.3）
            layout.addWidget(self._build_breeze_setup_panel())
        elif group_id == "system":
            # 4.10.0：「设置模式」由设置页顶部的切换条接管，不在分组卡片里重复生成下拉框
            planned.add("SETTINGS_MODE")
        for spec in plan.get("rows", ()):
            kind = spec[0]
            if kind == "toggle" and len(spec) >= 2 and spec[1] in fmap:
                layout.addWidget(self._bool_row(fmap[spec[1]], category))
                planned.add(spec[1])
            elif kind == "full" and len(spec) >= 2 and spec[1] in fmap:
                if spec[1] == "BREEZE_VOICE_INSTRUCTION":
                    # 4.10.0 声音模块预设选项：一键填入音色风格描述 + CFG Scale（仍可继续手改）
                    layout.addWidget(self._build_voice_preset_row())
                layout.addWidget(self._field_form(fmap[spec[1]], category))
                planned.add(spec[1])
            elif kind in ("pair", "triple") and len(spec) >= 2:
                keys = [key for key in spec[1:] if key in fmap]
                if not keys:
                    continue
                grid = QGridLayout()
                grid.setContentsMargins(0, 0, 0, 0)
                grid.setHorizontalSpacing(14)
                grid.setVerticalSpacing(10)
                for column, key in enumerate(keys):
                    grid.addWidget(self._field_form(fmap[key], category), 0, column, Qt.AlignmentFlag.AlignTop)
                    grid.setColumnStretch(column, 1)
                    planned.add(key)
                if len(keys) == 1:
                    filler = QWidget()
                    filler.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                    grid.addWidget(filler, 0, 1)
                    grid.setColumnStretch(1, 1)
                layout.addLayout(grid)

        # 高级选项折叠
        advanced = [f for f in group.fields if f.advanced and f.key not in planned]
        if advanced:
            toggle = AppButton("高级选项", "ghost", icon_name="chevron-right", icon_tone="secondary", icon_size=14, height=30)
            toggle.setCheckable(True)
            toggle.setToolTip("展开或收起高级选项")
            holder = QWidget()
            holder_layout = QVBoxLayout(holder)
            holder_layout.setContentsMargins(0, 4, 0, 0)
            holder_layout.setSpacing(10)
            for field in advanced:
                holder_layout.addWidget(self._make_field(field, category))
                planned.add(field.key)
            holder.setVisible(False)

            def on_toggle(checked: bool, button: AppButton = toggle, panel: QWidget = holder) -> None:
                panel.setVisible(bool(checked))
                button.set_theme_icon("chevron-down" if checked else "chevron-right", "secondary", 14)
                button.setText("收起高级选项" if checked else "高级选项")

            toggle.toggled.connect(on_toggle)
            self._advanced_toggles[group_id] = toggle
            self._advanced_holders[group_id] = holder
            layout.addWidget(toggle)
            layout.addWidget(holder)

        # 兜底：未在计划里的字段自动追加。
        for field in group.fields:
            if field.key not in planned:
                layout.addWidget(self._make_field(field, category))
                planned.add(field.key)

        # 风险/注意事项（如自动通过好友申请、涉及鼠标键盘操作的提醒）
        warning_text = str(plan.get("warning") or "")
        if warning_text:
            warn_wrap = QWidget()
            warn_layout = QHBoxLayout(warn_wrap)
            warn_layout.setContentsMargins(0, 2, 0, 0)
            warn_layout.setSpacing(7)
            warn_layout.addWidget(IconLabel("triangle-alert", "warning", 14), 0, Qt.AlignmentFlag.AlignTop)
            warn_layout.addWidget(make_label(warning_text, "hint", wrap=True), 1)
            layout.addWidget(warn_wrap)

        info_note = str(plan.get("info_note") or "")
        if info_note:
            note_wrap = QWidget()
            note_layout = QHBoxLayout(note_wrap)
            note_layout.setContentsMargins(0, 2, 0, 0)
            note_layout.setSpacing(7)
            note_layout.addWidget(IconLabel("info", "tertiary", 14), 0, Qt.AlignmentFlag.AlignTop)
            note_layout.addWidget(make_label(info_note, "hint", wrap=True), 1)
            layout.addWidget(note_wrap)

        # 自动发朋友圈：操作按钮 + 状态区（写/删 moments_trigger.json、读 moments_state.json）
        if group_id == "moments":
            layout.addWidget(self._build_moments_panel())
        # 活人感与全局记忆：只读状态（life_state.json / global_memory.json）
        elif group_id == "life":
            layout.addWidget(self._build_life_panel())
        # 自动通过好友申请：只读状态（friend_accept_state.json）
        elif group_id == "friendaccept":
            layout.addWidget(self._build_friendaccept_panel())
        # 自动检测更新：只读状态（update_state.json；检查/下载按钮在「关于」页）
        elif group_id == "update":
            layout.addWidget(self._build_update_group_panel())
        # 自定义音色：Breeze 音色库选择 / 试听 / 声音克隆 / 删除（普通/专家模式显示；小白模式只用上方预设）
        elif group_id == "voice":
            layout.addWidget(self._register_extra_mode_widget("voice_panel", self._build_voice_panel()))
        return card

    def _navigate(self, page_id: str) -> None:
        show = getattr(self.window_ref, "show_page", None)
        if callable(show):
            try:
                show(page_id)
            except Exception:
                pass

    # ================================================================== auto moments (4.6.0)
    def _build_moments_panel(self) -> QWidget:
        """「自动发朋友圈」卡片内的操作与状态区。

        - 按钮只写/删 ``<data dir>/moments_trigger.json``（由 Bot 调度器在 10 分钟内执行），
          设置页不直接操作微信、也不调用 bot 私有函数。
        - 状态区只读 ``<data dir>/moments_state.json``（缺失/损坏时按空状态容错显示）。
        """
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(9)

        # 安全提示（固定文案）
        warn_row = QHBoxLayout()
        warn_row.setContentsMargins(0, 0, 0, 0)
        warn_row.setSpacing(7)
        warn_row.addWidget(IconLabel("triangle-alert", "warning", 14), 0, Qt.AlignmentFlag.AlignTop)
        warn_row.addWidget(
            make_label(
                "发布时会把微信窗口短暂置前并操作鼠标键盘，请勿同时操作；仅最新微信后端（wxbot/wechatauto）支持。",
                "hint",
                wrap=True,
            ),
            1,
        )
        layout.addLayout(warn_row)

        # 操作按钮
        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(8)
        self.moments_publish_btn = AppButton(
            "立即发布一条", "secondary", icon_name="send", icon_tone="secondary", icon_size=14, height=34
        )
        self.moments_publish_btn.setToolTip("写入待执行请求：使用已保存的「可见范围」立即发布一条朋友圈（10 分钟内有效）")
        self.moments_publish_btn.clicked.connect(lambda _=False: self._on_moments_publish_clicked("auto"))
        self.moments_private_btn = AppButton(
            "仅自己可见测试", "secondary", icon_name="eye", icon_tone="secondary", icon_size=14, height=34
        )
        self.moments_private_btn.setToolTip("写入待执行请求：以「仅自己可见」隐私发布一条测试动态（10 分钟内有效）")
        self.moments_private_btn.clicked.connect(lambda _=False: self._on_moments_publish_clicked("private"))
        self.moments_cancel_btn = AppButton(
            "取消待执行", "ghost", icon_name="x", icon_tone="secondary", icon_size=14, height=34
        )
        self.moments_cancel_btn.setToolTip("删除尚未执行的发布请求（Bot 正在发布时无法取消）")
        self.moments_cancel_btn.clicked.connect(self._on_moments_cancel_clicked)
        self.moments_refresh_btn = AppButton(
            "刷新状态", "ghost", icon_name="refresh-cw", icon_tone="secondary", icon_size=13, height=30
        )
        self.moments_refresh_btn.setToolTip("重新读取 moments_state.json 与待执行请求状态")
        self.moments_refresh_btn.clicked.connect(self._on_moments_refresh_clicked)
        for button in (self.moments_publish_btn, self.moments_private_btn, self.moments_cancel_btn):
            action_row.addWidget(button)
        action_row.addStretch(1)
        action_row.addWidget(self.moments_refresh_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(action_row)

        layout.addWidget(
            make_label(
                "「立即发布一条」用可见范围；「仅自己可见测试」临时覆盖为私密；发布使用已保存的设置，改动参数请先点「保存设置」。",
                "hint",
                wrap=True,
            )
        )

        # 状态区
        self.moments_status_frame = QFrame()
        self.moments_status_frame.setObjectName("sectionCard")
        status_layout = QVBoxLayout(self.moments_status_frame)
        status_layout.setContentsMargins(12, 9, 12, 9)
        status_layout.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)
        self.moments_bot_dot = Dot("text_tertiary", 8)
        top_row.addWidget(self.moments_bot_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.moments_bot_label = make_label("Bot 状态：检测中…", "fieldLabel")
        top_row.addWidget(self.moments_bot_label)
        top_row.addStretch(1)
        status_layout.addLayout(top_row)

        self.moments_pending_label = make_label("待执行：无", "hint", wrap=True)
        status_layout.addWidget(self.moments_pending_label)
        self.moments_today_label = make_label("今日自动发布：— / — 条", "hint", wrap=True)
        status_layout.addWidget(self.moments_today_label)
        self.moments_last_label = make_label("最近发布：暂无记录", "hint", wrap=True, selectable=True)
        status_layout.addWidget(self.moments_last_label)
        self.moments_error_label = make_label("最近错误：无", "hint", wrap=True, selectable=True)
        status_layout.addWidget(self.moments_error_label)
        layout.addWidget(self.moments_status_frame)
        return panel

    # ---------------- moments file helpers
    def _moments_trigger_path(self) -> Path:
        return paths.data_dir() / MOMENTS_TRIGGER_FILE

    def _moments_state_path(self) -> Path:
        return paths.data_dir() / MOMENTS_STATE_FILE

    def _read_moments_state(self) -> dict[str, Any]:
        return _read_json_dict(self._moments_state_path())

    def _read_moments_trigger(self) -> dict[str, Any] | None:
        """读取待执行请求；文件不存在返回 None，损坏/非对象返回 {"_invalid": True}。"""
        path = self._moments_trigger_path()
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            return {"_invalid": True}
        if isinstance(raw, dict):
            return raw
        return {"_invalid": True}

    def _moments_trigger_info(self, trigger: dict[str, Any] | None) -> tuple[bool, str]:
        """返回 (是否新鲜有效, 显示名称)。10 分钟内（允许 5 分钟时钟偏差）有效。"""
        if not trigger:
            return False, ""
        if trigger.get("_invalid"):
            return False, "无法识别的发布请求"
        mode = str(trigger.get("mode") or "").strip().lower()
        label = {"private": "仅自己可见测试", "auto": "立即发布一条"}.get(mode, "发布请求")
        created = _parse_epoch(trigger.get("created_at"))
        if created is None:
            return False, label
        age = time.time() - created
        return (-300 <= age <= MOMENTS_TRIGGER_TTL_SECONDS), label

    def _moments_today_auto_count(self, state: dict[str, Any]) -> int:
        """统计今日自动发布成功条数（recent_posts 中 source=auto 且为今天）；兼容显式计数字段。"""
        if not isinstance(state, dict):
            return 0
        today = datetime.now().date()
        posts = state.get("recent_posts")
        if isinstance(posts, list) and posts:
            count = 0
            for item in posts:
                if not isinstance(item, dict):
                    continue
                source = str(item.get("source") or "").strip().lower()
                if source not in ("auto", "自动"):
                    continue
                ts = _parse_epoch(item.get("time"))
                if ts is None:
                    continue
                try:
                    if datetime.fromtimestamp(ts).date() == today:
                        count += 1
                except Exception:
                    continue
            return count
        for key in ("today_auto_count", "auto_count_today", "today_auto", "auto_today"):
            value = state.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return 0

    def _format_moments_post(self, when: Any, text: Any, privacy: str = "", source: str = "") -> str:
        pieces: list[str] = []
        when_text = _format_moment_time(when)
        if when_text:
            pieces.append(when_text)
        privacy_text = str(privacy or "").strip()
        if privacy_text:
            if privacy_text in ("私密", "仅自己可见", "private"):
                privacy_text = "仅自己可见"
            elif privacy_text in ("公开", "public"):
                privacy_text = "公开"
            pieces.append(privacy_text)
        source_text = str(source or "").strip().lower()
        if source_text in ("auto", "自动"):
            pieces.append("自动")
        elif source_text in ("trigger", "manual", "手动"):
            pieces.append("手动")
        clean_text = _truncate_text(str(text or "").strip(), 70)
        if clean_text:
            pieces.append(clean_text)
        return " · ".join(pieces) if pieces else "暂无记录"

    def _refresh_moments_status(self) -> None:
        """刷新状态区：Bot 状态、待执行请求、今日自动发布数、最近发布与最近错误。"""
        if not hasattr(self, "moments_bot_label"):
            return
        state = self._read_moments_state()
        trigger = self._read_moments_trigger()
        in_progress = bool(state.get("trigger_in_progress"))

        # Bot 状态
        bot_state = self._bot_state()
        if bot_state == "running":
            self.moments_bot_label.setText("Bot 运行中")
            self.moments_bot_dot.set_color("success_dot")
        elif bot_state == "starting":
            self.moments_bot_label.setText("Bot 启动中…")
            self.moments_bot_dot.set_color("warning")
        elif bot_state == "stopping":
            self.moments_bot_label.setText("Bot 停止中…")
            self.moments_bot_dot.set_color("warning")
        else:
            self.moments_bot_label.setText("Bot 未运行（启动后 10 分钟内有效）")
            self.moments_bot_dot.set_color("text_tertiary")

        # 待执行请求
        if in_progress:
            pending_text = "待执行：Bot 正在发布中，请稍候…"
        elif trigger is None:
            pending_text = "待执行：无"
        else:
            fresh, label = self._moments_trigger_info(trigger)
            if fresh:
                created = _parse_epoch(trigger.get("created_at"))
                when = datetime.fromtimestamp(created).strftime("%H:%M:%S") if created is not None else "—"
                pending_text = f"待执行：{label}（提交于 {when}，10 分钟内有效）"
            else:
                pending_text = f"待执行：{label or '发布请求'}已过期或无法识别（Bot 运行时会忽略并清理）"
        self.moments_pending_label.setText(pending_text)

        # 今日自动发布数 / 上限（已保存配置）
        try:
            cfg = config_store.load_config()
        except Exception:
            cfg = {}
        try:
            max_per_day = int(cfg.get("MOMENTS_MAX_PER_DAY", DEFAULTS.get("MOMENTS_MAX_PER_DAY", 2)))
        except Exception:
            max_per_day = 2
        count_today = self._moments_today_auto_count(state)
        self.moments_today_label.setText(f"今日自动发布：{count_today} / {max_per_day} 条（上限来自已保存设置）")

        # 最近发布：优先 last_post_at/text，缺失时回退到 recent_posts 最新一条
        last_at = state.get("last_post_at")
        last_text = state.get("last_post_text")
        privacy = ""
        source = ""
        posts = state.get("recent_posts")
        if isinstance(posts, list) and posts:
            newest = None
            newest_ts = None
            for item in posts:
                if not isinstance(item, dict):
                    continue
                ts = _parse_epoch(item.get("time"))
                if ts is not None and (newest_ts is None or ts > newest_ts):
                    newest, newest_ts = item, ts
            if newest is not None:
                if last_at is None and last_text is None:
                    last_at = newest.get("time")
                    last_text = newest.get("text")
                if str(newest.get("text") or "").strip() == str(last_text or "").strip():
                    privacy = str(newest.get("privacy") or "")
                    source = str(newest.get("source") or "")
        self.moments_last_label.setText("最近发布：" + self._format_moments_post(last_at, last_text, privacy, source))

        # 最近错误
        error = str(state.get("last_error") or "").strip()
        if error:
            error_at = _format_moment_time(state.get("last_error_at"))
            prefix = f"{error_at} · " if error_at else ""
            self.moments_error_label.setText("最近错误：" + prefix + _truncate_text(error, 140))
            self.moments_error_label.setObjectName("errorText")
        else:
            self.moments_error_label.setText("最近错误：无")
            self.moments_error_label.setObjectName("hint")
        repolish(self.moments_error_label)

    # ---------------- moments actions
    def _on_moments_publish_clicked(self, mode: str = "auto") -> None:
        """写入 moments_trigger.json（mode=auto 用已保存的可见范围；private 强制仅自己可见）。"""
        mode = "private" if str(mode or "").strip().lower() == "private" else "auto"
        now = time.time()
        state = self._read_moments_state()
        if bool(state.get("trigger_in_progress")):
            self._toast("Bot 正在执行朋友圈发布，请稍候；完成后再提交或取消", "warning")
            self._refresh_moments_status()
            return
        existing = self._read_moments_trigger()
        fresh, _label = self._moments_trigger_info(existing)
        if existing is not None and fresh:
            self._toast("已有待执行的发布（10 分钟内有效）；请等待 Bot 执行，或先点「取消待执行」", "warning")
            self._refresh_moments_status()
            return
        payload = {"id": uuid.uuid4().hex, "mode": mode, "created_at": now}
        try:
            _write_json_atomic(self._moments_trigger_path(), payload)
        except Exception as exc:
            self._toast(f"提交发布请求失败：{exc}", "error")
            self._refresh_moments_status()
            return
        label = "仅自己可见测试" if mode == "private" else "立即发布一条"
        dirty_note = "；当前有未保存的修改，发布将使用已保存的设置" if self._is_dirty() else ""
        bot_state = self._bot_state()
        if bot_state == "running":
            message = f"已提交：Bot 将执行「{label}」（10 分钟内有效）{dirty_note}"
            kind = "success"
        elif bot_state in ("starting", "stopping"):
            message = f"已提交：Bot 启动完成后将执行「{label}」（10 分钟内有效）{dirty_note}"
            kind = "info"
        else:
            message = f"已提交：Bot 未运行，启动后 10 分钟内有效（将执行「{label}」）{dirty_note}"
            kind = "warning"
        self._toast(message, kind)
        self._refresh_moments_status()

    def _on_moments_cancel_clicked(self, *_args: Any) -> None:
        """删除待执行请求；Bot 正在发布时不允许取消（避免误以为已撤销）。"""
        state = self._read_moments_state()
        if bool(state.get("trigger_in_progress")):
            self._toast("Bot 正在执行发布，暂时无法取消；请等待本次发布完成", "warning")
            self._refresh_moments_status()
            return
        path = self._moments_trigger_path()
        if not path.exists():
            self._toast("没有待执行的朋友圈发布", "info")
            self._refresh_moments_status()
            return
        try:
            path.unlink()
        except OSError as exc:
            self._toast(f"取消待执行失败：{exc}", "error")
            self._refresh_moments_status()
            return
        self._toast("已取消待执行的朋友圈发布", "success")
        self._refresh_moments_status()

    def _on_moments_refresh_clicked(self, *_args: Any) -> None:
        self._refresh_moments_status()

    # ================================================================== life / global memory / friend accept (4.6.0)
    # ================================================================== Breeze TTS 2 运行环境（4.9.3）
    def _build_breeze_setup_panel(self) -> QWidget:
        """「Breeze TTS 2 运行环境」面板：检测本地运行程序 / 模型，缺失时一键下载并部署（实时进度）。"""
        frame = QFrame()
        frame.setObjectName("sectionCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)

        self._breeze_install_thread: Any = None
        self._breeze_cancel_event = threading.Event()
        self._breeze_progress_state: dict[str, Any] = {}
        self._breeze_status: dict[str, Any] = {}
        self._breeze_poll_timer = QTimer(self)
        self._breeze_poll_timer.setInterval(150)
        self._breeze_poll_timer.timeout.connect(self._apply_breeze_progress)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(7)
        head.addWidget(IconLabel("hard-drive", "secondary", 14), 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(make_label("Breeze TTS 2 运行环境（本地语音合成）", "cardTitle"), 1)
        self.breeze_badge_label = make_label("检测中…", "hint")
        head.addWidget(self.breeze_badge_label, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(head)

        self.breeze_detail_label = make_label("正在检测本地 Breeze TTS 2 运行环境…", "hint", wrap=True, selectable=True)
        layout.addWidget(self.breeze_detail_label)

        # 实时进度条（运行程序 + 模型整体进度，0~1000）
        self.breeze_progress = QProgressBar()
        self.breeze_progress.setRange(0, 1000)
        self.breeze_progress.setValue(0)
        self.breeze_progress.setTextVisible(False)
        self.breeze_progress.setFixedHeight(6)
        self.breeze_progress.setVisible(False)
        layout.addWidget(self.breeze_progress)

        self.breeze_status_label = make_label("", "hint", wrap=True, selectable=True)
        self.breeze_status_label.setVisible(False)
        layout.addWidget(self.breeze_status_label)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.breeze_install_btn = AppButton("一键下载并部署", "primary", icon_name="download", icon_tone="onAccent", icon_size=15, height=34)
        self.breeze_install_btn.setToolTip(
            "自动下载 Breeze TTS 2 运行程序（GitHub 发布包镜像）与模型 breeze-tts-2-q8_0.gguf（约 3.3 GB，魔搭镜像优先），"
            "校验 SHA-256 后部署到数据目录 breeze\\；支持断点续传"
        )
        self.breeze_install_btn.clicked.connect(lambda _=False: self._start_breeze_install())
        self.breeze_cancel_btn = AppButton("取消下载", "ghost", icon_name="x", icon_tone="secondary", icon_size=14, height=34)
        self.breeze_cancel_btn.setVisible(False)
        self.breeze_cancel_btn.clicked.connect(lambda _=False: self._cancel_breeze_install())
        self.breeze_recheck_btn = AppButton("重新检测", "ghost", icon_name="refresh-cw", icon_tone="secondary", icon_size=14, height=34)
        self.breeze_recheck_btn.setToolTip("重新检测本机是否已有 Breeze TTS 2 运行程序与模型")
        self.breeze_recheck_btn.clicked.connect(lambda _=False: self._refresh_breeze_status())
        row.addWidget(self.breeze_install_btn)
        row.addWidget(self.breeze_cancel_btn)
        row.addWidget(self.breeze_recheck_btn)
        row.addStretch(1)
        layout.addLayout(row)

        QTimer.singleShot(0, self._refresh_breeze_status)
        return frame

    def _breeze_installed(self) -> bool:
        """当前是否已具备 Breeze TTS 2 运行环境（实时探测，不依赖缓存状态）。"""
        try:
            from app import breeze_setup

            status = breeze_setup.breeze_install_status()
            self._breeze_status = status
            return bool(status.get("installed"))
        except Exception:
            return True

    def _set_breeze_badge(self, text: str, tone: str = "hint") -> None:
        label = getattr(self, "breeze_badge_label", None)
        if label is None:
            return
        label.setText(str(text or ""))
        colors = {"success": theme.c("success"), "warning": theme.c("warning"), "danger": theme.c("danger")}
        color = colors.get(tone)
        if color:
            label.setStyleSheet(f"color: {color}; font-weight: 600;")
        else:
            label.setStyleSheet("")

    def _set_breeze_status_text(self, text: str, *, error: bool = False) -> None:
        label = getattr(self, "breeze_status_label", None)
        if label is None:
            return
        text = str(text or "")
        label.setText(text)
        label.setObjectName("errorText" if error else "hint")
        label.setVisible(bool(text))
        repolish(label)

    def _breeze_install_running(self) -> bool:
        """后台部署线程是否仍在运行（线程结束后 Qt 会销毁 C++ 对象，这里统一兜底）。"""
        thread = getattr(self, "_breeze_install_thread", None)
        if thread is None:
            return False
        try:
            return bool(thread.isRunning())
        except RuntimeError:
            self._breeze_install_thread = None
            return False

    def _refresh_breeze_status(self) -> None:
        """检测本地 Breeze TTS 2 运行环境并刷新面板（下载进行中不打断）。"""
        if self._breeze_install_running():
            return
        if not hasattr(self, "breeze_badge_label"):
            return
        try:
            from app import breeze_setup

            status = breeze_setup.breeze_install_status()
        except Exception as exc:
            self._set_breeze_badge("检测失败", "danger")
            self.breeze_detail_label.setText(f"检测 Breeze TTS 2 运行环境失败：{exc}")
            return
        self._breeze_status = status
        self._render_breeze_status(status)

    def _render_breeze_status(self, status: dict[str, Any]) -> None:
        from app import breeze_setup

        installed = bool(status.get("installed"))
        install_btn = getattr(self, "breeze_install_btn", None)
        cancel_btn = getattr(self, "breeze_cancel_btn", None)
        recheck_btn = getattr(self, "breeze_recheck_btn", None)
        if installed:
            self._set_breeze_badge("已就绪", "success")
            model_name = str(status.get("model_name") or breeze_setup.MODEL_NAME)
            model_size = ""
            try:
                model_path = Path(str(status.get("model") or ""))
                if model_path.is_file():
                    model_size = breeze_setup.format_size(model_path.stat().st_size)
            except OSError:
                pass
            detail = f"已检测到本地 Breeze TTS 2：breeze-server.exe、libbreeze.dll 与模型 {model_name}"
            if model_size:
                detail += f"（{model_size}）"
            detail += "。\n位置：" + str(status.get("dir") or "")
            self.breeze_detail_label.setText(detail)
            if install_btn is not None:
                install_btn.setVisible(False)
                install_btn.setEnabled(True)
            if cancel_btn is not None:
                cancel_btn.setVisible(False)
            if recheck_btn is not None:
                recheck_btn.setVisible(True)
                recheck_btn.setEnabled(True)
            progress = getattr(self, "breeze_progress", None)
            if progress is not None:
                progress.setVisible(False)
            # 清掉旧的进度/错误文案（部署完成提示稍后由 done() 写入，不受影响）
            status_label = getattr(self, "breeze_status_label", None)
            if status_label is not None and status_label.text() and not status_label.text().startswith("部署完成"):
                self._set_breeze_status_text("", error=False)
            return

        self._set_breeze_badge("未安装", "warning")
        labels = "、".join(str(x) for x in (status.get("missing_labels") or [])) or "运行程序 / 模型"
        rt_size = breeze_setup.format_size(status.get("runtime_size") or breeze_setup.RUNTIME_SIZE)
        model_size = breeze_setup.format_size(status.get("model_size") or breeze_setup.MODEL_SIZE)
        detail = (
            f"未检测到 Breeze TTS 2 运行环境，缺少：{labels}。\n"
            f"点「一键下载并部署」会自动下载运行程序（{breeze_setup.RUNTIME_VERSION} Windows x64 Vulkan，约 {rt_size}）"
            f"和模型 {breeze_setup.MODEL_NAME}（约 {model_size}），校验 SHA-256 后部署到数据目录 breeze\\（运行程序走 GitHub 发布包镜像，"
            "模型优先走魔搭镜像（国内高速））。下载过程实时显示进度，支持断点续传（取消或断网后下次接着下）。\n"
            f"位置：{status.get('dir') or ''}"
        )
        self.breeze_detail_label.setText(detail)
        if install_btn is not None:
            install_btn.setVisible(True)
            install_btn.setEnabled(True)
            install_btn.setText("继续下载并部署" if status.get("has_partial") else "一键下载并部署")
        if cancel_btn is not None:
            cancel_btn.setVisible(False)
        if recheck_btn is not None:
            recheck_btn.setVisible(True)
            recheck_btn.setEnabled(True)
        if not status.get("enough_space", True):
            self._set_breeze_status_text(
                f"磁盘剩余空间不足：还需要约 {breeze_setup.format_size(status.get('need_bytes'))}，"
                f"当前磁盘只剩 {breeze_setup.format_size(status.get('free_bytes'))}。请清理磁盘后点「重新检测」再试。",
                error=True,
            )
        elif not self._breeze_install_running():
            progress = getattr(self, "breeze_progress", None)
            if progress is not None:
                progress.setVisible(False)
            # 检测到未安装时清掉旧的错误文案（保留正在下载时的进度文案）
            if self.breeze_status_label.text().startswith("磁盘剩余空间不足"):
                self._set_breeze_status_text("", error=False)

    def _set_breeze_busy(self, busy: bool) -> None:
        install_btn = getattr(self, "breeze_install_btn", None)
        cancel_btn = getattr(self, "breeze_cancel_btn", None)
        recheck_btn = getattr(self, "breeze_recheck_btn", None)
        if busy:
            if install_btn is not None:
                install_btn.setVisible(False)
                install_btn.setEnabled(False)
            if cancel_btn is not None:
                cancel_btn.setVisible(True)
                cancel_btn.setEnabled(True)
            if recheck_btn is not None:
                recheck_btn.setEnabled(False)
        else:
            if cancel_btn is not None:
                cancel_btn.setVisible(False)
            if recheck_btn is not None:
                recheck_btn.setEnabled(True)

    def _start_breeze_install(self) -> None:
        """一键下载并部署 Breeze TTS 2（后台线程 + 150ms 轮询实时刷新进度）。"""
        if self._breeze_install_running():
            return
        try:
            from app import breeze_setup
        except Exception as exc:  # pragma: no cover
            self._set_breeze_status_text(f"部署失败：无法加载下载模块（{exc}）", error=True)
            return

        status = getattr(self, "_breeze_status", {}) or {}
        if status and not status.get("installed") and not status.get("enough_space", True):
            self._set_breeze_status_text(
                f"磁盘剩余空间不足：还需要约 {breeze_setup.format_size(status.get('need_bytes'))}，"
                f"当前磁盘只剩 {breeze_setup.format_size(status.get('free_bytes'))}。请清理磁盘后点「重新检测」再试。",
                error=True,
            )
            return

        self._breeze_cancel_event = threading.Event()
        self._breeze_progress_state = {
            "phase": "",
            "status": "starting",
            "done": 0,
            "total": 0,
            "overall_done": 0,
            "overall_total": 0,
        }
        self._set_breeze_busy(True)
        self.breeze_progress.setValue(0)
        self.breeze_progress.setVisible(True)
        self._set_breeze_badge("准备中…", "secondary")
        self._set_breeze_status_text("正在检查本地环境并准备下载 Breeze TTS 2 …", error=False)

        cancel_event = self._breeze_cancel_event

        def on_progress(info: dict[str, Any]) -> None:
            # 后台线程写、UI 线程 150ms 轮询读取
            self._breeze_progress_state.update(info)

        def job() -> dict[str, Any]:
            return breeze_setup.install_breeze_tts(progress=on_progress, cancel=cancel_event)

        def done(result: Any) -> None:
            self._breeze_poll_timer.stop()
            self._breeze_progress_state = {}
            self._set_breeze_busy(False)
            data = result if isinstance(result, dict) else {}
            self._breeze_status = data
            self.breeze_progress.setVisible(False)
            if data.get("cancelled"):
                self._render_breeze_status(data)
                self._set_breeze_status_text(
                    "已取消下载：已下载的部分已经保留，下次点击「继续下载并部署」会从断点继续。",
                    error=False,
                )
                return
            self._render_breeze_status(data)
            if data.get("installed"):
                self._set_breeze_badge("已就绪", "success")
                self._set_breeze_status_text(
                    "部署完成：Breeze TTS 2 已就绪！点「试听所选音色」或「刷新音色库」时，如果 Breeze 服务未运行会自动拉起（首次加载模型约 1~2 分钟）。",
                    error=False,
                )
                self._on_breeze_deployed()
            else:
                self._set_breeze_badge("未安装", "warning")
                self._set_breeze_status_text("部署未完成：请检查上方缺失项后重试。", error=True)

        def failed(message: str) -> None:
            self._breeze_poll_timer.stop()
            self._breeze_progress_state = {}
            self._set_breeze_busy(False)
            self.breeze_progress.setVisible(False)
            try:
                from app import breeze_setup as bs

                st = bs.breeze_install_status()
                self._breeze_status = st
                self._render_breeze_status(st)
            except Exception:
                pass
            self._set_breeze_status_text(f"部署失败：{message}", error=True)

        self._breeze_install_thread = run_task(self, job, done, failed)
        self._breeze_poll_timer.start()

    def _cancel_breeze_install(self) -> None:
        if not self._breeze_install_running():
            return
        self._breeze_cancel_event.set()
        btn = getattr(self, "breeze_cancel_btn", None)
        if btn is not None:
            btn.setEnabled(False)
        self._set_breeze_status_text("正在取消下载，请稍候…（已下载的部分会保留，下次从断点继续）", error=False)

    def _apply_breeze_progress(self) -> None:
        """把后台下载线程的最新进度实时渲染到进度条和文案（150ms 一次）。"""
        state = getattr(self, "_breeze_progress_state", None) or {}
        if not state:
            return
        try:
            from app import breeze_setup
        except Exception:
            return
        status = str(state.get("status") or "")
        phase = str(state.get("phase") or "")
        done = int(state.get("done") or 0)
        total = int(state.get("total") or 0)
        overall_done = int(state.get("overall_done") or 0)
        overall_total = int(state.get("overall_total") or 0)
        speed = float(state.get("speed") or 0.0)
        source = str(state.get("source") or "")
        note = str(state.get("note") or "")

        if overall_total > 0:
            frac = max(0.0, min(1.0, overall_done / float(overall_total)))
            self.breeze_progress.setValue(int(round(frac * 1000)))
        elif total > 0:
            frac = max(0.0, min(1.0, done / float(total)))
            self.breeze_progress.setValue(int(round(frac * 1000)))

        phase_label = {"runtime": "运行程序", "model": "模型"}.get(phase, "文件")
        if status == "starting":
            if phase == "runtime":
                text = f"准备下载 Breeze TTS 2 运行程序（{breeze_setup.RUNTIME_VERSION}，约 {breeze_setup.format_size(total or breeze_setup.RUNTIME_SIZE)}）…"
            elif phase == "model":
                text = f"运行程序已就绪，准备下载模型 {breeze_setup.MODEL_NAME}（{breeze_setup.format_size(total or breeze_setup.MODEL_SIZE)}，支持断点续传）…"
            else:
                text = "正在准备下载 Breeze TTS 2 运行环境…"
        elif status == "downloading" and total > 0:
            pct = int(done * 100 / total)
            if phase == "runtime":
                head = f"正在下载运行程序（{breeze_setup.RUNTIME_VERSION}，{breeze_setup.format_size(total)}）"
            else:
                head = f"正在下载模型 {breeze_setup.MODEL_NAME}（{breeze_setup.format_size(total)}，支持断点续传）"
            parts = [f"{head}：{pct}%", f"{breeze_setup.format_size(done)} / {breeze_setup.format_size(total)}"]
            if speed > 0:
                parts.append(f"{breeze_setup.format_size(speed)}/s")
                if speed > 32 * 1024 and total > done:
                    parts.append(f"剩余约 {breeze_setup.format_duration((total - done) / speed)}")
            if source:
                parts.append(f"源：{source}")
            text = " · ".join(parts)
            if note:
                text += "\n" + note
        elif status == "retrying":
            text = note or "下载中断，正在重试…"
            if total > 0:
                text += f"（{breeze_setup.format_size(done)} / {breeze_setup.format_size(total)}，{int(done * 100 / total)}%）"
        elif status == "verifying":
            if total > 0:
                pct = int(done * 100 / total)
                text = (
                    f"正在校验{phase_label} SHA-256… {pct}%"
                    f"（{breeze_setup.format_size(done)} / {breeze_setup.format_size(total)}，校验期间请稍候）"
                )
            else:
                text = f"正在校验{phase_label} SHA-256…"
        elif status == "extracting":
            text = "正在解压运行程序并部署到数据目录 breeze\\ …"
            self.breeze_progress.setValue(1000 if overall_total <= 0 else self.breeze_progress.value())
        elif status == "cancelled":
            text = "已取消下载"
        else:
            return
        self._set_breeze_status_text(text, error=False)

    def _on_breeze_deployed(self) -> None:
        """部署完成后的联动：提示音色面板，并刷新音色库状态。"""
        try:
            if hasattr(self, "voice_status_label"):
                self._set_voice_status(
                    "Breeze TTS 2 已部署完成。点「刷新音色库」或「试听所选音色」会自动拉起 Breeze 服务（首次加载模型约 1~2 分钟）。"
                )
        except Exception:
            pass
        try:
            QTimer.singleShot(0, lambda: self._refresh_voice_list(quiet=True))
        except Exception:
            pass

    # ================================================================== custom voice panel (4.9.1)
    def _build_voice_preset_row(self) -> QWidget:
        """4.10.0 声音模块预设选项：点一下把「音色 / 语气描述」与 CFG Scale 填成预设值（仍可手动微调）。"""
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(7)
        head.addWidget(IconLabel("sparkles", "secondary", 14), 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(make_label("音色风格预设（点一下即可套用）", "fieldLabel"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.voice_preset_status_label = make_label("", "hint")
        head.addWidget(self.voice_preset_status_label, 1)
        layout.addLayout(head)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        self.voice_preset_buttons: dict[str, AppButton] = {}
        for index, preset in enumerate(VOICE_PRESETS):
            label = str(preset.get("label") or preset.get("id") or "")
            desc = str(preset.get("desc") or "")
            button = AppButton(label, "ghost", height=30)
            button.setToolTip(
                f"{label}：{desc}\n点击套用（会填入下方「音色 / 语气描述」与 CFG Scale，可继续手动修改）"
            )
            button.clicked.connect(lambda _=False, p=dict(preset): self._apply_voice_preset(p))
            grid.addWidget(button, index // 4, index % 4, Qt.AlignmentFlag.AlignLeft)
            self.voice_preset_buttons[str(preset.get("id") or label)] = button
        for column in range(4):
            grid.setColumnStretch(column, 1)
        layout.addLayout(grid)
        return box

    def _apply_voice_preset(self, preset: Any) -> None:
        """套用一个音色风格预设：写入 BREEZE_VOICE_INSTRUCTION 与 BREEZE_CFG_SCALE 控件。"""
        if not isinstance(preset, dict):
            return
        instruction = str(preset.get("instruction") or "").strip()
        if not instruction:
            return
        ok = self._apply_field_value("BREEZE_VOICE_INSTRUCTION", instruction)
        cfg_scale = preset.get("cfg_scale")
        if cfg_scale is not None:
            self._apply_field_value("BREEZE_CFG_SCALE", cfg_scale)
        label = str(preset.get("label") or preset.get("id") or "预设")
        if hasattr(self, "voice_preset_status_label"):
            self.voice_preset_status_label.setText(f"已套用「{label}」预设（点击「保存设置」生效，可继续手动修改）")
            repolish(self.voice_preset_status_label)
        if ok:
            self._on_edited()

    def _build_voice_panel(self) -> QWidget:
        """「自定义音色」面板：选择 / 试听 / 新建（声音克隆）/ 删除 Breeze 音色库里的音色。"""
        frame = QFrame()
        frame.setObjectName("sectionCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)

        self._voice_list: list[dict[str, Any]] = []
        self._voice_list_ok = False
        self._voice_pending_value = str(self._build_values.get("BREEZE_VOICE_ID", "") or "").strip()
        self._voice_threads: dict[str, Any] = {}
        self._voice_busy: set[str] = set()

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(7)
        head.addWidget(IconLabel("sparkles", "secondary", 14), 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(make_label("自定义音色（Breeze 音色库 · 声音克隆）", "cardTitle"), 1)
        self.voice_count_label = make_label("音色库：读取中…", "hint")
        head.addWidget(self.voice_count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(head)

        # 当前音色下拉框（绑定配置键 BREEZE_VOICE_ID）
        field = next((f for f in GROUP_MAP["voice"].fields if f.key == "BREEZE_VOICE_ID"), None)
        combo = QComboBox()
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        combo.setMinimumHeight(34)
        self._voice_combo = combo
        if field is not None:
            layout.addWidget(
                self._wrap_form(
                    field,
                    combo,
                    lambda c=combo: str(c.currentData() or ""),
                    self._set_voice_combo_value,
                    combo,
                    combo.currentIndexChanged.connect,
                    None,
                    "message",
                )
            )
        else:  # pragma: no cover - schema 缺字段时的兜底
            layout.addWidget(combo)
        self._populate_voice_combo(select=self._voice_pending_value)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(8)
        self.voice_refresh_btn = AppButton("刷新音色库", "ghost", icon_name="refresh-cw", icon_tone="secondary", icon_size=14, height=32)
        self.voice_refresh_btn.setToolTip("重新读取 Breeze 服务的音色库（GET /v1/voices）")
        self.voice_refresh_btn.clicked.connect(lambda _=False: self._refresh_voice_list())
        self.voice_audition_btn = AppButton("试听所选音色", "secondary", icon_name="play", icon_tone="secondary", icon_size=14, height=32)
        self.voice_audition_btn.setToolTip("用当前选中的音色（或「音色 / 语气描述」）合成一句话并本机播放")
        self.voice_audition_btn.clicked.connect(self._audition_voice)
        self.voice_delete_btn = AppButton("删除所选音色", "danger", icon_name="trash-2", icon_tone="danger", icon_size=14, height=32)
        self.voice_delete_btn.setToolTip("删除当前选中的自定义音色（同时卸载服务里的音色并删除 .breeze 文件）")
        self.voice_delete_btn.clicked.connect(self._delete_voice_clicked)
        btn_row.addWidget(self.voice_refresh_btn)
        btn_row.addWidget(self.voice_audition_btn)
        btn_row.addWidget(self.voice_delete_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self.voice_status_label = make_label("", "hint", wrap=True, selectable=True)
        layout.addWidget(self.voice_status_label)
        layout.addWidget(hline())

        # 新建自定义音色（声音克隆：参考音频 + 逐字稿）
        layout.addWidget(make_label("新建自定义音色（声音克隆：参考音频 + 逐字稿）", "fieldLabel"))
        ref_row = QWidget()
        ref_layout = QHBoxLayout(ref_row)
        ref_layout.setContentsMargins(0, 0, 0, 0)
        ref_layout.setSpacing(8)
        self.voice_ref_path_edit = QLineEdit()
        self.voice_ref_path_edit.setPlaceholderText("选择或粘贴参考音频 .wav 的路径")
        self.voice_ref_path_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        ref_pick_btn = AppButton("选择 WAV…", "secondary", icon_name="folder-open", icon_tone="secondary", icon_size=14, height=32)
        ref_pick_btn.clicked.connect(self._pick_voice_ref_audio)
        ref_layout.addWidget(self.voice_ref_path_edit, 1)
        ref_layout.addWidget(ref_pick_btn, 0)
        layout.addWidget(FormField("参考音频（WAV）", ref_row, "5~15 秒清晰人声效果最好；单声道 / 立体声均可，建议不超过 30 秒"))

        self.voice_ref_text_edit = QLineEdit()
        self.voice_ref_text_edit.setPlaceholderText("参考音频里说的原话（逐字稿），例如：你好呀，今天也要开心。")
        self.voice_ref_text_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(FormField("参考音频逐字稿", self.voice_ref_text_edit, "逐字稿要和参考音频里说的话一致，越准确克隆越像"))

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        self.voice_name_edit = QLineEdit()
        self.voice_name_edit.setPlaceholderText("英文 / 数字 / - / _，例如 zhixia")
        self.voice_name_edit.setMaxLength(64)
        self.voice_name_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.voice_desc_edit = QLineEdit()
        self.voice_desc_edit.setPlaceholderText("可选，例如：温柔女声")
        self.voice_desc_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        grid.addWidget(FormField("音色名（只能用字母、数字、-、_）", self.voice_name_edit, "音色名同时是音色 id，不能包含中文或空格"), 0, 0)
        grid.addWidget(FormField("音色说明（可选）", self.voice_desc_edit, "仅用于在选择列表里区分音色"), 0, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        save_row = QHBoxLayout()
        save_row.setContentsMargins(0, 0, 0, 0)
        save_row.setSpacing(8)
        self.voice_save_btn = AppButton("保存到 Breeze 音色库", "secondary", icon_name="upload", icon_tone="secondary", icon_size=14, height=32)
        self.voice_save_btn.setToolTip("上传参考音频 + 逐字稿，在 Breeze 音色库保存一个自定义音色并可立即选用")
        self.voice_save_btn.clicked.connect(self._save_new_voice_clicked)
        save_row.addWidget(self.voice_save_btn)
        save_row.addStretch(1)
        layout.addLayout(save_row)
        self.voice_save_status_label = make_label("", "hint", wrap=True, selectable=True)
        layout.addWidget(self.voice_save_status_label)

        QTimer.singleShot(0, lambda: self._refresh_voice_list(quiet=True))
        return frame

    def _set_voice_status(self, text: str, *, error: bool = False, target: str = "voice") -> None:
        attr = "voice_status_label" if target == "voice" else "voice_save_status_label"
        label = getattr(self, attr, None)
        if label is None:
            return
        label.setText(str(text or ""))
        label.setObjectName("errorText" if error else "hint")
        repolish(label)

    def _set_voice_combo_value(self, value: Any) -> None:
        self._voice_pending_value = str(value or "").strip()
        self._populate_voice_combo(select=self._voice_pending_value)

    def _populate_voice_combo(self, select: str | None = None) -> None:
        combo = getattr(self, "_voice_combo", None)
        if combo is None:
            return
        if select is None:
            if combo.count() > 0:
                current = str(combo.currentData() or "").strip()
            else:
                current = str(getattr(self, "_voice_pending_value", "") or "").strip()
        else:
            current = str(select or "").strip()
        self._voice_pending_value = current
        combo.blockSignals(True)
        try:
            combo.clear()
            combo.addItem("不使用音色库 · 按上方「音色 / 语气描述」设计音色", "")
            seen: set[str] = set()
            for item in getattr(self, "_voice_list", []) or []:
                vid = str(item.get("id") or "").strip()
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                label = vid
                try:
                    secs = float(item.get("seconds") or 0)
                except Exception:
                    secs = 0.0
                if secs > 0:
                    label += f" · {secs:.1f} 秒"
                desc = str(item.get("description") or "").strip()
                if desc:
                    label += f" · {desc[:24]}"
                combo.addItem(label, vid)
            if current and current not in seen:
                if getattr(self, "_voice_list_ok", False):
                    label = f"{current}（音色库列表里没找到，保留当前值）"
                else:
                    label = f"{current}（音色库未连接，保留当前值）"
                combo.addItem(label, current)
            index = combo.findData(current)
            combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            combo.blockSignals(False)

    def _refresh_voice_list(self, select: str | None = None, *, quiet: bool = False) -> None:
        """后台读取 Breeze 音色库（GET /v1/voices）并刷新下拉框。"""
        combo = getattr(self, "_voice_combo", None)
        if combo is None or "list" in getattr(self, "_voice_busy", set()):
            return
        self._voice_busy.add("list")
        btn = getattr(self, "voice_refresh_btn", None)
        if btn is not None:
            btn.setEnabled(False)
        count_label = getattr(self, "voice_count_label", None)
        if count_label is not None:
            count_label.setText("音色库：读取中…")
        if not quiet:
            self._set_voice_status("正在读取 Breeze 音色库…")

        def job() -> dict[str, Any]:
            from app import voice as voice_mod

            try:
                cfg = config_store.load_config()
            except Exception:
                cfg = {}
            url = str(cfg.get("BREEZE_SERVER_URL") or "http://127.0.0.1:8797").strip()
            server = voice_mod.BreezeServer(url)
            if not server.health(timeout=1.5):
                return {"running": False, "voices": []}
            return {"running": True, "voices": voice_mod.list_breeze_voices(url, timeout=8.0)}

        def done(result: Any) -> None:
            self._voice_busy.discard("list")
            if btn is not None:
                btn.setEnabled(True)
            data = result if isinstance(result, dict) else {}
            running = bool(data.get("running"))
            voices = [v for v in (data.get("voices") or []) if isinstance(v, dict) and str(v.get("id") or "").strip()]
            was_ok = bool(getattr(self, "_voice_list_ok", False))
            self._voice_list = voices
            self._voice_list_ok = running
            if select is not None:
                self._populate_voice_combo(select=select)
            else:
                self._populate_voice_combo()
            if count_label is not None:
                count_label.setText(f"音色库：{len(voices)} 个" if running else "音色库：服务未运行")
            if not running:
                if not quiet or not was_ok:
                    if not self._breeze_installed():
                        self._set_voice_status(
                            "未检测到 Breeze TTS 2 运行环境。请先在卡片顶部「Breeze TTS 2 运行环境」里点「一键下载并部署」，部署完成后再点「刷新音色库」。",
                            error=not quiet,
                        )
                    else:
                        self._set_voice_status(
                            "Breeze TTS 服务未运行，暂时读不到音色库。先启动 Bot（或点「试听 / 保存」时会按「自动启动 Breeze 服务」设置自动拉起），启动后点「刷新音色库」。",
                            error=not quiet,
                        )
                return
            if quiet and voices:
                return
            if voices:
                self._set_voice_status(f"已读取音色库：{len(voices)} 个自定义音色。选好后点「试听所选音色」听听看，满意后点右上角「保存设置」生效。")
            else:
                self._set_voice_status("音色库是空的。可以在下方用参考音频（WAV）+ 逐字稿新建一个自定义音色；不选音色则按「音色 / 语气描述」设计音色。")

        def failed(message: str) -> None:
            self._voice_busy.discard("list")
            if btn is not None:
                btn.setEnabled(True)
            self._voice_list_ok = False
            self._populate_voice_combo()
            if count_label is not None:
                count_label.setText("音色库：读取失败")
            self._set_voice_status(f"读取音色库失败：{message}", error=True)

        self._voice_threads["list"] = run_task(self, job, done, failed)

    def _pick_voice_ref_audio(self) -> None:
        edit = getattr(self, "voice_ref_path_edit", None)
        start_dir = str(Path.home())
        if edit is not None:
            current = edit.text().strip()
            if current and Path(current).parent.is_dir():
                start_dir = str(Path(current).parent)
        file_path, _selected = QFileDialog.getOpenFileName(self, "选择参考音频（WAV）", start_dir, "WAV 音频 (*.wav);;所有文件 (*)")
        if file_path and edit is not None:
            edit.setText(file_path)

    def _audition_voice(self) -> None:
        if "audition" in getattr(self, "_voice_busy", set()):
            return
        combo = getattr(self, "_voice_combo", None)
        vid = str(combo.currentData() or "").strip() if combo is not None else ""
        try:
            values = self._collect_values()
        except Exception:
            values = {}
        instruction = values.get("BREEZE_VOICE_INSTRUCTION")
        cfg_scale = values.get("BREEZE_CFG_SCALE")
        base_url = values.get("BREEZE_SERVER_URL")
        auto_start = bool(values.get("BREEZE_AUTO_START", True))
        sample = "你好呀，我是知夏。这是我的新声音，听起来怎么样？" if vid else "你好呀，我是知夏，这是我现在的声音～"
        self._voice_busy.add("audition")
        btn = getattr(self, "voice_audition_btn", None)
        if btn is not None:
            btn.setEnabled(False)
        if vid:
            self._set_voice_status(f"正在用音色「{vid}」合成试听音频…（首次合成要加载模型，可能需要 1~2 分钟）")
        else:
            self._set_voice_status("正在按「音色 / 语气描述」合成试听音频…（首次合成要加载模型，可能需要 1~2 分钟）")

        def job() -> dict[str, Any]:
            from app import voice as voice_mod

            pcm, sr = voice_mod.synthesize(
                sample,
                instruction=instruction,
                cfg_scale=cfg_scale,
                voice_id=vid,
                base_url=base_url,
                auto_start=auto_start,
                server_timeout=200.0,
                timeout=240.0,
            )
            seconds = float(voice_mod.pcm_duration(pcm, sr))
            voice_mod.play_pcm(pcm, sr)
            return {"seconds": seconds, "voice": vid}

        def done(result: Any) -> None:
            self._voice_busy.discard("audition")
            if btn is not None:
                btn.setEnabled(True)
            data = result if isinstance(result, dict) else {}
            secs = float(data.get("seconds") or 0)
            name = str(data.get("voice") or "")
            who = f"音色「{name}」" if name else "「音色 / 语气描述」设计音色"
            self._set_voice_status(f"试听完成：{who}，{secs:.1f} 秒。满意后点右上角「保存设置」，之后语音消息 / 语音电话都用这个音色。")

        def failed(message: str) -> None:
            self._voice_busy.discard("audition")
            if btn is not None:
                btn.setEnabled(True)
            if self._breeze_installed():
                self._set_voice_status(f"试听失败：{message}", error=True)
            else:
                self._set_voice_status(
                    f"试听失败：{message}。未检测到 Breeze TTS 2 运行环境，请在卡片顶部「Breeze TTS 2 运行环境」点「一键下载并部署」。",
                    error=True,
                )

        self._voice_threads["audition"] = run_task(self, job, done, failed)

    def _save_new_voice_clicked(self) -> None:
        if "save" in getattr(self, "_voice_busy", set()):
            return
        name = self.voice_name_edit.text().strip()
        ref_path = self.voice_ref_path_edit.text().strip()
        ref_text = self.voice_ref_text_edit.text().strip()
        desc = self.voice_desc_edit.text().strip()
        from app import voice as voice_mod

        if not voice_mod.VOICE_ID_PATTERN.match(name):
            self._set_voice_status("音色名只能包含字母、数字、- 和 _，长度 1~64（不能使用中文或空格）。", error=True, target="save")
            self.voice_name_edit.setFocus()
            return
        if not ref_path or not Path(ref_path).is_file():
            self._set_voice_status("请先选择参考音频（WAV 文件）。", error=True, target="save")
            return
        if Path(ref_path).suffix.lower() != ".wav":
            self._set_voice_status("参考音频需要是 WAV 格式（.wav）。", error=True, target="save")
            return
        if not ref_text:
            self._set_voice_status("请填写参考音频对应的逐字稿（参考音频里说的原话）。", error=True, target="save")
            self.voice_ref_text_edit.setFocus()
            return
        self._voice_busy.add("save")
        self.voice_save_btn.setEnabled(False)
        self._set_voice_status("正在上传参考音频并保存音色…（Breeze 需要分析参考音频，通常几秒到几十秒）", target="save")

        def job() -> dict[str, Any]:
            try:
                cfg = config_store.load_config()
            except Exception:
                cfg = {}
            res = voice_mod.save_breeze_voice(
                name,
                ref_path,
                ref_text,
                desc,
                base_url=cfg.get("BREEZE_SERVER_URL"),
                auto_start=bool(cfg.get("BREEZE_AUTO_START", True)),
                timeout=300.0,
            )
            return res if isinstance(res, dict) else {"id": name}

        def done(result: Any) -> None:
            self._voice_busy.discard("save")
            self.voice_save_btn.setEnabled(True)
            data = result if isinstance(result, dict) else {}
            vid = str(data.get("id") or name)
            voices = [v for v in getattr(self, "_voice_list", []) or [] if str(v.get("id") or "") != vid]
            item: dict[str, Any] = {"id": vid, "description": desc, "saved": True}
            try:
                secs = float(data.get("seconds") or 0)
                if secs > 0:
                    item["seconds"] = secs
            except Exception:
                pass
            voices.append(item)
            self._voice_list = voices
            self._voice_list_ok = True
            self._populate_voice_combo(select=vid)
            try:
                self._on_edited()
            except Exception:
                pass
            count_label = getattr(self, "voice_count_label", None)
            if count_label is not None:
                count_label.setText(f"音色库：{len(voices)} 个")
            self._set_voice_status(f"已保存音色「{vid}」并自动选中。可以先点「试听所选音色」听听；满意后点右上角「保存设置」正式生效（Bot 动态读取配置，无需重启）。")
            self._set_voice_status(f"音色「{vid}」已保存到 Breeze 音色库（{voice_mod.breeze_voices_dir()}）。", target="save")

        def failed(message: str) -> None:
            self._voice_busy.discard("save")
            self.voice_save_btn.setEnabled(True)
            if self._breeze_installed():
                self._set_voice_status(f"保存音色失败：{message}", error=True, target="save")
            else:
                self._set_voice_status(
                    f"保存音色失败：{message}。未检测到 Breeze TTS 2 运行环境，请在卡片顶部「Breeze TTS 2 运行环境」点「一键下载并部署」。",
                    error=True,
                    target="save",
                )

        self._voice_threads["save"] = run_task(self, job, done, failed)

    def _delete_voice_clicked(self) -> None:
        combo = getattr(self, "_voice_combo", None)
        vid = str(combo.currentData() or "").strip() if combo is not None else ""
        if not vid:
            self._set_voice_status("当前选中的是「不使用音色库」，没有可删除的音色。")
            return
        if "delete" in getattr(self, "_voice_busy", set()):
            return
        if not confirm(
            self,
            "删除自定义音色",
            f"确定从 Breeze 音色库删除音色「{vid}」吗？\n\n会同时删除 voices 目录下的 {vid}.breeze 文件，删除后无法恢复。",
            confirm_text="删除音色",
            danger=True,
        ):
            return
        self._voice_busy.add("delete")
        self._set_voice_status(f"正在删除音色「{vid}」…")

        def job() -> dict[str, Any]:
            from app import voice as voice_mod

            try:
                cfg = config_store.load_config()
            except Exception:
                cfg = {}
            return voice_mod.remove_breeze_voice(vid, base_url=cfg.get("BREEZE_SERVER_URL"))

        def done(result: Any) -> None:
            self._voice_busy.discard("delete")
            data = result if isinstance(result, dict) else {}
            if bool(data.get("removed_from_server")) or bool(data.get("file_deleted")):
                self._voice_list = [v for v in getattr(self, "_voice_list", []) or [] if str(v.get("id") or "") != vid]
                self._populate_voice_combo(select="")
                try:
                    self._on_edited()
                except Exception:
                    pass
                count_label = getattr(self, "voice_count_label", None)
                if count_label is not None:
                    count_label.setText(f"音色库：{len(self._voice_list)} 个")
                self._set_voice_status(f"已删除音色「{vid}」，并取消选择。点右上角「保存设置」生效。")
            else:
                self._set_voice_status(f"没找到音色「{vid}」：服务端没有这个音色，voices 目录下也没有同名 .breeze 文件。", error=True)

        def failed(message: str) -> None:
            self._voice_busy.discard("delete")
            self._set_voice_status(f"删除音色失败：{message}", error=True)

        self._voice_threads["delete"] = run_task(self, job, done, failed)

    def _build_life_panel(self) -> QWidget:
        """「活人感与全局记忆」只读状态（life_state.json / global_memory.json），缺失/损坏均容错。"""
        frame = QFrame()
        frame.setObjectName("sectionCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(5)
        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(7)
        row1.addWidget(IconLabel("sun", "secondary", 14), 0, Qt.AlignmentFlag.AlignTop)
        self.life_current_label = make_label("当前生活状态：暂无（Bot 运行后生成）", "hint", wrap=True, selectable=True)
        row1.addWidget(self.life_current_label, 1)
        layout.addLayout(row1)
        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(7)
        row2.addWidget(IconLabel("globe", "secondary", 14), 0, Qt.AlignmentFlag.AlignTop)
        self.global_memory_status_label = make_label("全局记忆：暂无（Bot 运行后自动汇总）", "hint", wrap=True, selectable=True)
        row2.addWidget(self.global_memory_status_label, 1)
        layout.addLayout(row2)
        return frame

    def _build_friendaccept_panel(self) -> QWidget:
        """「自动通过好友申请」只读状态（friend_accept_state.json），缺失/损坏均容错。"""
        frame = QFrame()
        frame.setObjectName("sectionCard")
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(7)
        layout.addWidget(IconLabel("users", "secondary", 14), 0, Qt.AlignmentFlag.AlignTop)
        self.friend_accept_status_label = make_label("今日已通过：0 / 5 人 · 当前未开启", "hint", wrap=True, selectable=True)
        layout.addWidget(self.friend_accept_status_label, 1)
        return frame

    def _life_state_path(self) -> Path:
        return paths.data_dir() / LIFE_STATE_FILE

    def _global_memory_path(self) -> Path:
        return paths.data_dir() / GLOBAL_MEMORY_FILE

    def _friend_accept_state_path(self) -> Path:
        return paths.data_dir() / FRIEND_ACCEPT_STATE_FILE

    def _format_life_block(self, block: dict[str, Any], *, include_event: bool = False) -> str:
        start = str(block.get("start") or "").strip()
        end = str(block.get("end") or "").strip()
        span = f"{start}-{end}" if start and end else (start or end)
        location = str(block.get("location") or "").strip()
        activity = str(block.get("activity") or "").strip()
        mood = str(block.get("mood") or "").strip()
        bits = [part for part in (span, location, activity) if part]
        text = " · ".join(bits)
        if mood:
            text = f"{text}（{mood}）" if text else mood
        if include_event:
            event = str(block.get("event") or "").strip()
            if event:
                text = f"{text} · 最近：{event}" if text else f"最近：{event}"
        return text

    def _format_life_state(self, state: dict[str, Any]) -> str:
        """把 life_state.json 整理成一行「当前生活状态」（兼容 current / plan / 扁平字段）。"""
        if not isinstance(state, dict) or not state:
            return "暂无（Bot 运行后生成）"
        date_text = str(state.get("date") or "").strip()
        current_text = ""
        current = state.get("current")
        if isinstance(current, dict):
            current_text = self._format_life_block(current, include_event=True)
        if not current_text:
            plan = state.get("plan")
            if isinstance(plan, list) and plan:
                now_hm = datetime.now().strftime("%H:%M")
                chosen: dict[str, Any] | None = None
                for block in plan:
                    if not isinstance(block, dict):
                        continue
                    start = str(block.get("start") or "").strip()
                    end = str(block.get("end") or "").strip()
                    if start and end and start <= now_hm < end:
                        chosen = block
                        break
                if chosen is not None:
                    current_text = self._format_life_block(chosen, include_event=False)
                else:
                    count = len([block for block in plan if isinstance(block, dict)])
                    current_text = f"今日生活安排已生成（{count} 段），当前时段待 Bot 更新"
        if not current_text:
            flat = {key: state.get(key) for key in ("start", "end", "location", "activity", "mood") if state.get(key)}
            current_text = self._format_life_block(flat, include_event=True) if flat else ""
        if not current_text:
            return "今日生活安排已生成（Bot 运行后会更新当前状态）"
        pieces = [part for part in (date_text, current_text) if part]
        return _truncate_text(" · ".join(pieces), 140)

    def _format_global_memory_status(self, memory: dict[str, Any]) -> str:
        """把 global_memory.json 整理成「已汇总 N 条 · 最近更新 …」。"""
        if not isinstance(memory, dict) or not memory:
            return "暂无（Bot 运行后自动汇总）"
        facts = memory.get("facts")
        count: int | None = None
        if isinstance(facts, list):
            count = len([item for item in facts if isinstance(item, (dict, str))])
        if count is None:
            for key in ("count", "total", "total_facts"):
                value = memory.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    count = value
                    break
        if count is None:
            return "已生成（格式无法识别）"
        if count <= 0:
            return "暂无已汇总的事实（Bot 运行后自动汇总）"
        updated = _format_moment_time(memory.get("updated_at"))
        return f"已汇总 {count} 条" + (f" · 最近更新 {updated}" if updated else "")

    def _format_friend_accept_status(self, state: dict[str, Any], cfg: dict[str, Any]) -> str:
        """今日已通过 N / 上限 人 + 检查间隔/开关状态（读取已保存配置与 friend_accept_state.json）。"""
        try:
            max_per_day = int(cfg.get("FRIEND_ACCEPT_MAX_PER_DAY", 5))
        except Exception:
            max_per_day = 5
        try:
            poll = int(cfg.get("FRIEND_ACCEPT_POLL_MINUTES", 2))
        except Exception:
            poll = 2
        enabled = bool(cfg.get("ENABLE_AUTO_ACCEPT_FRIEND", False))
        today = datetime.now().strftime("%Y-%m-%d")
        accepted = 0
        record_date = ""
        if isinstance(state, dict) and state:
            record_date = str(state.get("date") or "").strip()
            raw = state.get("accepted")
            if isinstance(raw, int) and not isinstance(raw, bool):
                accepted = max(0, raw)
            elif isinstance(raw, list):
                accepted = len(raw)
            if record_date and record_date != today:
                accepted = 0
        parts = [f"今日已通过：{accepted} / {max_per_day} 人"]
        parts.append(f"每 {poll} 分钟检查一次" if enabled else "当前未开启")
        if record_date and record_date != today:
            parts.append(f"最近记录 {record_date}")
        return " · ".join(parts)

    def _refresh_life_status(self) -> None:
        """刷新 life/global memory 状态行与好友申请状态行（只读、容错）。"""
        if not hasattr(self, "life_current_label"):
            return
        life_state = _read_json_dict(self._life_state_path())
        self.life_current_label.setText("当前生活状态：" + self._format_life_state(life_state))
        memory = _read_json_dict(self._global_memory_path())
        self.global_memory_status_label.setText("全局记忆：" + self._format_global_memory_status(memory))
        if hasattr(self, "friend_accept_status_label"):
            try:
                cfg = config_store.load_config()
            except Exception:
                cfg = {}
            accept_state = _read_json_dict(self._friend_accept_state_path())
            self.friend_accept_status_label.setText(self._format_friend_accept_status(accept_state, cfg))

    # ================================================================== system page
    def _kv_row(self, label: str, value: QWidget, *, align_top: bool = False, label_width: int = 76) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        lab = make_label(label, "hint")
        lab.setFixedWidth(label_width)
        row.addWidget(lab, 0, Qt.AlignmentFlag.AlignTop if align_top else Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(value, 1)
        return row

    def _new_card(
        self,
        icon_name: str,
        title: str,
        description: str = "",
        *,
        action: QWidget | None = None,
    ) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 18)
        layout.setSpacing(12)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)
        header.addWidget(IconLabel(icon_name, "secondary", 19), 0, Qt.AlignmentFlag.AlignTop)
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(3)
        title_col.addWidget(make_label(title, "cardTitle"))
        if description:
            title_col.addWidget(make_label(description, "hint", wrap=True))
        header.addLayout(title_col, 1)
        if action is not None:
            header.addWidget(action, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)
        layout.addWidget(hline())
        return card, layout

    def _data_dir_row_widget(self) -> QWidget:
        holder = QWidget()
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.data_dir_label = make_label("—", "cardSubtitle", wrap=True, selectable=True)
        self.data_dir_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.data_dir_label, 1)
        self.copy_data_dir_btn = IconButton("copy", "复制数据目录路径", tone="secondary", size=15, icon_size=15)
        self.copy_data_dir_btn.clicked.connect(self._copy_data_dir)
        layout.addWidget(self.copy_data_dir_btn, 0, Qt.AlignmentFlag.AlignTop)
        return holder

    def _build_system_page(self, layout: QVBoxLayout) -> None:
        # ---- 0. 聊天指令与自动重启（schema 的 system 分组）
        layout.addWidget(self._build_group_card("system", "system"))

        # ---- 0b. 自动检测更新（4.7.0，schema 的 update 分组；检查/下载按钮在「关于」页）
        layout.addWidget(self._build_group_card("update", "system"))

        # ---- 1. 本机数据
        card, body = self._new_card("hard-drive", "本机数据", "配置、提示词、记忆与聊天记录都保存在下面的数据目录中，不会上传到云端。")
        body.addLayout(self._kv_row("数据目录", self._data_dir_row_widget(), align_top=True))
        self.version_label = make_label("—", "cardSubtitle")
        self.mode_label = make_label("—", "cardSubtitle")
        body.addLayout(self._kv_row("应用版本", self.version_label))
        body.addLayout(self._kv_row("运行模式", self.mode_label))

        wechat_value = QWidget()
        wechat_layout = QVBoxLayout(wechat_value)
        wechat_layout.setContentsMargins(0, 0, 0, 0)
        wechat_layout.setSpacing(2)
        wechat_top = QHBoxLayout()
        wechat_top.setContentsMargins(0, 0, 0, 0)
        wechat_top.setSpacing(4)
        self.wechat_dot = Dot("text_tertiary", 8)
        wechat_top.addWidget(self.wechat_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.wechat_status_label = make_label("检测中…", "cardSubtitle")
        wechat_top.addWidget(self.wechat_status_label)
        wechat_top.addStretch(1)
        wechat_layout.addLayout(wechat_top)
        self.wechat_msg_label = make_label("", "hint", wrap=True)
        wechat_layout.addWidget(self.wechat_msg_label)
        body.addLayout(self._kv_row("微信环境", wechat_value, align_top=True))

        stat_title = make_label("数据概况", "sectionLabel")
        stat_title.setContentsMargins(0, 4, 0, 0)
        body.addWidget(stat_title)
        stats_grid = QGridLayout()
        stats_grid.setContentsMargins(0, 0, 0, 0)
        stats_grid.setHorizontalSpacing(8)
        stats_grid.setVerticalSpacing(8)
        for index, (key, label) in enumerate(_STAT_ITEMS):
            cell = _MiniStat(label)
            self._stat_labels[key] = cell.value_label
            stats_grid.addWidget(cell, index // 4, index % 4)
        for column in range(4):
            stats_grid.setColumnStretch(column, 1)
        body.addLayout(stats_grid)

        info_actions = QHBoxLayout()
        info_actions.setContentsMargins(0, 2, 0, 0)
        info_actions.setSpacing(8)
        self.open_data_btn = AppButton("打开数据目录", "secondary", icon_name="folder-open", icon_tone="secondary", icon_size=15, height=36)
        self.open_data_btn.clicked.connect(self._open_data_dir)
        info_actions.addWidget(self.open_data_btn)
        info_actions.addStretch(1)
        body.addLayout(info_actions)
        layout.addWidget(card)

        # ---- 2. 聊天工作区（AI 文件任务的独立目录；固定位置，不占用 config 字段）
        # 4.10.0：普通/专家模式显示（小白模式隐藏）
        layout.addWidget(self._register_extra_mode_widget("workspace_card", self._build_workspace_card()))

        # ---- 3. 备份与恢复
        card, body = self._new_card(
            "database-backup",
            "备份与恢复",
            "备份会把 config.py、提示词、表情包、记忆、论坛数据与聊天上下文打包成 ZIP。恢复、导入和恢复默认设置前请先停止 Bot，系统会自动创建安全备份。",
        )
        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(8)
        self.backup_btn = AppButton("立即备份", "secondary", icon_name="archive", icon_tone="secondary", icon_size=15, height=36)
        self.backup_btn.setToolTip("把当前数据打包保存到 backups 目录")
        self.backup_btn.clicked.connect(self._on_backup_clicked)
        self.restore_btn = AppButton("从备份恢复", "secondary", icon_name="rotate-ccw", icon_tone="secondary", icon_size=15, height=36)
        self.restore_btn.setToolTip("从 ZIP 备份恢复数据（需先停止 Bot）")
        self.restore_btn.clicked.connect(self._on_restore_clicked)
        self.import_btn = AppButton("从旧版目录导入", "secondary", icon_name="folder-open", icon_tone="secondary", icon_size=15, height=36)
        self.import_btn.setToolTip("从旧版 WeChatBot 项目目录导入配置与数据（需先停止 Bot）")
        self.import_btn.clicked.connect(self._on_import_clicked)
        for button in (self.backup_btn, self.restore_btn, self.import_btn):
            action_row.addWidget(button)
        action_row.addStretch(1)
        body.addLayout(action_row)

        self.data_status_label = make_label("", "hint", wrap=True, selectable=True)
        self.data_status_label.setVisible(False)
        body.addWidget(self.data_status_label)

        body.addWidget(hline())
        backups_head = QHBoxLayout()
        backups_head.setContentsMargins(0, 0, 0, 0)
        backups_head.setSpacing(8)
        backups_head.addWidget(make_label("最近备份", "fieldLabel"))
        self.backup_count_label = make_label("", "hint")
        backups_head.addWidget(self.backup_count_label)
        backups_head.addStretch(1)
        self.open_backups_btn = AppButton("打开备份目录", "ghost", icon_name="folder-open", icon_tone="secondary", icon_size=13, height=30)
        self.open_backups_btn.clicked.connect(self._open_backups_dir)
        backups_head.addWidget(self.open_backups_btn)
        body.addLayout(backups_head)

        self.backup_rows_host = QWidget()
        self.backup_rows_layout = QVBoxLayout(self.backup_rows_host)
        self.backup_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.backup_rows_layout.setSpacing(6)
        body.addWidget(self.backup_rows_host)
        # 4.10.0：备份与恢复卡片属「普通」及以上模式（小白模式隐藏）
        layout.addWidget(self._register_extra_mode_widget("backup_card", card))

        # ---- 4. 启动、托盘与外观
        card, body = self._new_card(
            "power",
            "启动、托盘与外观",
            "这些偏好立即生效并保存在 desktop_settings.json 与当前用户的注册表中，不需要点击「保存设置」。",
        )
        self.close_to_tray_row = ToggleRow(
            "关闭窗口时最小化到系统托盘",
            "关闭主窗口时隐藏到托盘，Bot 可在后台继续运行；若系统托盘不可用，关闭窗口仍会退出应用。",
            checked=False,
        )
        self.close_to_tray_row.changed.connect(self._on_close_to_tray_toggled)
        self._ui_toggles["close_to_tray"] = self.close_to_tray_row
        body.addWidget(self.close_to_tray_row)

        self.auto_start_row = ToggleRow(
            "启动应用时自动启动 Bot",
            "打开 WeChatBot 后自动启动微信自动回复；需要已填写 API Key 并有监听对象。",
            checked=False,
        )
        self.auto_start_row.changed.connect(self._on_auto_start_toggled)
        self._ui_toggles["auto_start_bot"] = self.auto_start_row
        body.addWidget(self.auto_start_row)

        self.auto_launch_row = ToggleRow(
            "开机自动启动 WeChatBot",
            "登录 Windows 后自动打开 WeChatBot（不会自动启动 Bot，除非同时开启上一项）。",
            checked=False,
        )
        self.auto_launch_row.changed.connect(self._on_auto_launch_toggled)
        self._ui_toggles["auto_launch_at_login"] = self.auto_launch_row
        body.addWidget(self.auto_launch_row)

        self.auto_launch_hint_label = make_label("", "fieldHint", wrap=True)
        body.addWidget(self.auto_launch_hint_label)
        self.auto_launch_cmd_label = make_label("", "fieldHint", wrap=True, selectable=True)
        body.addWidget(self.auto_launch_cmd_label)

        body.addWidget(hline())
        theme_row = QHBoxLayout()
        theme_row.setContentsMargins(0, 0, 0, 0)
        theme_row.setSpacing(8)
        theme_col = QVBoxLayout()
        theme_col.setContentsMargins(0, 0, 0, 0)
        theme_col.setSpacing(2)
        theme_col.addWidget(make_label("界面主题", "fieldLabel"))
        theme_col.addWidget(make_label("也可以随时用左下角的主题按钮切换浅色 / 深色。", "fieldHint", wrap=True))
        theme_row.addLayout(theme_col, 1)
        self._theme_group = QButtonGroup(self)
        self._theme_group.setExclusive(True)
        for name, label, icon_name in (("light", "浅色", "sun"), ("dark", "深色", "moon")):
            button = AppButton(label, "ghost", icon_name=icon_name, icon_tone="secondary", icon_size=15, height=34, object_name="navButton")
            button.setCheckable(True)
            button.setFixedWidth(92)
            button.setMinimumWidth(0)
            button.clicked.connect(lambda _=False, n=name: self._on_theme_clicked(n))
            button.toggled.connect(
                lambda checked, b=button, ic=icon_name: b.set_theme_icon(ic, "primary" if checked else "secondary", 15)
            )
            self._theme_group.addButton(button)
            self._theme_buttons[name] = button
            theme_row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(theme_row)
        layout.addWidget(card)

        # ---- 5. 恢复默认设置
        card, body = self._new_card(
            "rotate-ccw",
            "恢复默认设置",
            "把模型、消息、记忆、提醒与系统等配置恢复为初始默认值。不会删除监听列表、提示词、记忆文件、表情包、聊天记录与数据目录；恢复前请先停止 Bot。",
        )
        reset_row = QHBoxLayout()
        reset_row.setContentsMargins(0, 0, 0, 0)
        reset_row.setSpacing(8)
        self.reset_btn = AppButton("恢复默认设置", "danger", icon_name="rotate-ccw", icon_tone="danger", icon_size=15, height=36)
        self.reset_btn.setToolTip("把配置恢复为默认值（保留监听列表与数据文件）")
        self.reset_btn.clicked.connect(self._on_reset_defaults)
        reset_row.addWidget(self.reset_btn)
        reset_row.addStretch(1)
        body.addLayout(reset_row)
        # 4.10.0：恢复默认设置会重置 API Key 等配置，仅在专家模式显示
        layout.addWidget(self._register_extra_mode_widget("reset_card", card))
        self._data_buttons = [self.backup_btn, self.restore_btn, self.import_btn, self.reset_btn]

        # ---- footer
        footer = QHBoxLayout()
        footer.setContentsMargins(4, 4, 4, 0)
        footer.setSpacing(8)
        footer.addWidget(
            make_label(
                f"WeChatBot Desktop {paths.APP_VERSION} · AI 由 DeepSeek 官方 API 提供 · 基于 KouriChat / WeChatBot_WXAUTO_SE · GPL-3.0 · 数据仅保存在本机",
                "hint",
                wrap=True,
            ),
            1,
        )
        about_btn = AppButton("关于本应用", "link", icon_name="arrow-up-right", icon_tone="secondary", icon_size=13, height=28)
        about_btn.clicked.connect(lambda: self._set_category("about"))
        footer.addWidget(about_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(footer)

    def _build_workspace_card(self) -> QFrame:
        """「聊天工作区」紧凑卡片：显示根目录、打开按钮与聊天命令提示。

        工作区固定位于用户目录（``%USERPROFILE%\\WeChatBot\\Workspaces``，可用
        ``WECHATBOT_WORKSPACE_ROOT`` 覆盖），不占用 ``config.py`` 字段。
        """
        card, body = self._new_card(
            "folder-open",
            "聊天工作区",
            "每个微信会话/测试对话都有独立子文件夹；AI 只能读写当前聊天工作区内的文件，不能执行系统命令。"
            "默认位于用户目录的 WeChatBot\\Workspaces 下。",
        )
        self.workspace_root_label = make_label("—", "cardSubtitle", wrap=True, selectable=True)
        self.workspace_root_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.copy_workspace_btn = IconButton("copy", "复制工作区根目录路径", tone="secondary", size=15, icon_size=15)
        self.copy_workspace_btn.clicked.connect(self._copy_workspace_root)
        path_holder = QWidget()
        path_layout = QHBoxLayout(path_holder)
        path_layout.setContentsMargins(0, 0, 0, 0)
        path_layout.setSpacing(6)
        path_layout.addWidget(self.workspace_root_label, 1)
        path_layout.addWidget(self.copy_workspace_btn, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(self._kv_row("工作区根目录", path_holder, align_top=True))

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 2, 0, 0)
        action_row.setSpacing(8)
        self.open_workspace_btn = AppButton(
            "打开工作区根目录", "secondary", icon_name="folder-open", icon_tone="secondary", icon_size=15, height=36
        )
        self.open_workspace_btn.setToolTip("先为已知聊天创建各自的工作区子文件夹，再打开工作区根目录")
        self.open_workspace_btn.clicked.connect(self._open_workspace_root)
        action_row.addWidget(self.open_workspace_btn)
        action_row.addStretch(1)
        body.addLayout(action_row)

        self.workspace_hint_label = make_label(
            "聊天命令：「/工作 任务」让 AI 干活并回传文件；「/发文件 名称」手动发送工作区文件；「/工作区」查看文件。",
            "hint",
            wrap=True,
        )
        body.addWidget(self.workspace_hint_label)
        return card

    # ================================================================== about page
    def _build_about_page(self, layout: QVBoxLayout) -> None:
        # ---- brand card
        brand = QFrame()
        brand.setObjectName("card")
        brand_layout = QVBoxLayout(brand)
        brand_layout.setContentsMargins(22, 20, 22, 20)
        brand_layout.setSpacing(12)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(14)
        top.addWidget(LogoMark(48), 0, Qt.AlignmentFlag.AlignTop)
        brand_col = QVBoxLayout()
        brand_col.setContentsMargins(0, 2, 0, 0)
        brand_col.setSpacing(3)
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(8)
        name_row.addWidget(make_label("WeChatBot Desktop", "sectionTitle"))
        name_row.addWidget(make_label(f"v{paths.APP_VERSION}", "pill"))
        name_row.addStretch(1)
        brand_col.addLayout(name_row)
        brand_col.addWidget(make_label("微信聊天机器人 · 原生桌面版", "hint"))
        top.addLayout(brand_col, 1)
        brand_layout.addLayout(top)
        brand_layout.addWidget(
            make_label(
                "把 DeepSeek 大模型接入电脑微信，自动回复私聊与群聊消息。本应用是 WeChatBot_WXAUTO_SE 的原生桌面重构版本："
                "对话、辅助任务、图片与表情识别、联网搜索与论坛全部由 DeepSeek 官方 API 实现；"
                "支持最新版微信 4.2.x（wechatauto 数据库监听 + UIA/OCR 发送），同时兼容旧版 4.1.2.x；"
                "无需打开浏览器，配置、提示词、记忆、论坛与运行日志都在本机完成。",
                "cardSubtitle",
                wrap=True,
            )
        )
        pills = QHBoxLayout()
        pills.setContentsMargins(0, 0, 0, 0)
        pills.setSpacing(6)
        for text in ("原生 PySide6", "DeepSeek 官方 API", "支持最新微信 4.2.x", "无需浏览器", "本地数据", "GPL-3.0"):
            pills.addWidget(make_label(text, "pill"))
        pills.addStretch(1)
        brand_layout.addLayout(pills)
        layout.addWidget(brand)

        # ---- 自动检测更新（4.7.0：品牌卡之后、开源许可卡之前）
        layout.addWidget(self._build_update_card())

        # ---- open source & legal
        card, body = self._new_card("book-open", "开源与许可", "本应用基于开源项目修改而来，遵循 GNU GPL-3.0 或更高版本许可证。")
        rows = (
            ("AI 接口", "DeepSeek 官方 API（deepseek-flash / deepseek-v4-pro）· 所有 AI 功能"),
            ("原项目", "KouriChat（原 My-Dream-Moments）· Copyright (C) 2025, umaru"),
            ("修改来源", "WeChatBot_WXAUTO_SE · iwyxdxl"),
            ("微信兼容", "微信 4.2.x / 4.1.12+ 使用 wechatauto-replica（数据库监听 + UIA/OCR 发送）；旧版 4.1.2.x 使用 wxautox4"),
            ("兼容层", "wxbot.py 改编自 fanyuantaier/wechatbot-new（GPL-3.0）；wechatauto-replica（Apache-2.0）"),
            ("许可证", "GNU General Public License v3.0 或更高版本（GPL-3.0）"),
            ("图标", "Lucide Icons（ISC License）"),
        )
        for label, value in rows:
            body.addLayout(self._kv_row(label, make_label(value, "cardSubtitle", wrap=True), align_top=True, label_width=72))
        body.addWidget(
            make_label(
                "本软件是自由软件，您可以根据 GNU 通用公共许可证第 3 版（或更高版本）的条款重新发布和修改本软件。"
                "修改版本版权归 iwyxdxl 所有；原项目版权归属 umaru (2025)。源代码与完整许可证见项目仓库与数据目录中的 LICENSE 文件。",
                "hint",
                wrap=True,
            )
        )
        links_grid = QGridLayout()
        links_grid.setContentsMargins(0, 2, 0, 0)
        links_grid.setHorizontalSpacing(8)
        links_grid.setVerticalSpacing(8)
        link_specs = (
            ("project", "项目主页", "external-link", lambda: self._open_url(PROJECT_URL)),
            ("docs", "使用文档", "file-text", lambda: self._open_doc("readme.md", PROJECT_URL)),
            ("license", "开源许可", "shield-check", lambda: self._open_doc("LICENSE", LICENSE_URL)),
            ("kouri", "KouriChat 原项目", "link", lambda: self._open_url(KOURI_URL)),
        )
        for index, (key, text, icon_name, handler) in enumerate(link_specs):
            button = AppButton(text, "secondary", icon_name=icon_name, icon_tone="secondary", icon_size=14, height=34)
            button.clicked.connect(lambda _=False, fn=handler: fn())
            self._about_buttons[key] = button
            links_grid.addWidget(button, index // 2, index % 2)
        links_grid.setColumnStretch(0, 1)
        links_grid.setColumnStretch(1, 1)
        body.addLayout(links_grid)
        layout.addWidget(card)

        # ---- support & contact (WeChat QR, 4.6.2)
        card, body = self._new_card(
            "heart",
            "支持开发者 / 联系开发者",
            "如果这个项目对你有帮助，可以自愿通过微信支持开发者；需要反馈、交流或合作，也可以扫码添加开发者微信（请简单说明来意）。",
        )
        qr_row = QHBoxLayout()
        qr_row.setContentsMargins(0, 2, 0, 0)
        qr_row.setSpacing(28)
        qr_specs = (
            ("wechat-support-qr.jpg", "微信支持开发者（自愿）",
             "扫码后按需支持，完全自愿；不影响任何功能，也不代表购买服务。", "支持与联系"),
            ("wechat-contact-qr.jpg", "联系开发者（微信）",
             "扫码添加开发者微信；请简单说明来意（反馈 / 交流 / 合作）。", "支持与联系"),
        )
        self._qr_paths: dict[str, str] = {}
        for image_name, title, desc, key in qr_specs:
            qr_path = paths.resource_dir() / "assets" / image_name
            self._qr_paths[key + image_name] = str(qr_path)
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(5)
            qr_label = QLabel()
            qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            qr_label.setFixedSize(190, 250)
            qr_pix = QPixmap(str(qr_path))
            if not qr_pix.isNull():
                qr_label.setPixmap(qr_pix.scaled(190, 250, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            else:
                qr_label.setText("二维码图片未找到")
            col.addWidget(qr_label, 0, Qt.AlignmentFlag.AlignHCenter)
            col.addWidget(make_label(title, "cardTitle"), 0, Qt.AlignmentFlag.AlignHCenter)
            desc_label = make_label(desc, "hint", wrap=True)
            desc_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            desc_label.setFixedWidth(230)
            col.addWidget(desc_label, 0, Qt.AlignmentFlag.AlignHCenter)
            open_btn = AppButton("打开二维码大图", "ghost", icon_name="external-link", icon_tone="secondary", icon_size=13, height=30)
            open_btn.clicked.connect(lambda _=False, p=str(qr_path): self._open_local_asset(p))
            col.addWidget(open_btn, 0, Qt.AlignmentFlag.AlignHCenter)
            qr_row.addLayout(col)
        qr_row.addStretch(1)
        body.addLayout(qr_row)
        body.addWidget(make_label(
            "支持与联系均通过微信进行；开发者不会通过此渠道索要账号密码、验证码或 API Key。联系请简单说明来意。",
            "hint", wrap=True,
        ))
        layout.addWidget(card)

        # ---- privacy
        card, body = self._new_card("shield-check", "隐私与数据", "DeepSeek API Key、提示词与聊天数据只保存在本机，不会上传到本应用以外的服务器。")
        privacy_points = (
            "DeepSeek API Key、模型地址与角色提示词只保存在本机数据目录的 config.py 与 prompts/ 中；界面只会把请求发送到你在设置中配置的 DeepSeek 接口（或自定义网关）。",
            "聊天上下文、核心记忆、临时记忆、论坛内容与运行日志同样只保存在本机；只有调用 DeepSeek 对话、视觉理解或联网工具时，才会访问你配置的 DeepSeek 接口。",
            "换电脑或重装前，可以在「程序与数据」中一键备份或直接复制整个数据目录；卸载应用不会自动删除这些本地数据。",
        )
        for point in privacy_points:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            row.addWidget(IconLabel("circle-dot", "tertiary", 14), 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(make_label(point, "hint", wrap=True), 1)
            body.addLayout(row)
        privacy_actions = QHBoxLayout()
        privacy_actions.setContentsMargins(0, 2, 0, 0)
        privacy_actions.setSpacing(8)
        open_dir_btn = AppButton("打开数据目录", "secondary", icon_name="folder-open", icon_tone="secondary", icon_size=14, height=34)
        open_dir_btn.clicked.connect(self._open_data_dir)
        privacy_actions.addWidget(open_dir_btn)
        goto_system_btn = AppButton("前往程序与数据", "ghost", icon_name="arrow-up-right", icon_tone="secondary", icon_size=13, height=34)
        goto_system_btn.clicked.connect(lambda: self._set_category("system"))
        privacy_actions.addWidget(goto_system_btn)
        privacy_actions.addStretch(1)
        body.addLayout(privacy_actions)
        layout.addWidget(card)

        # ---- footer
        footer = make_label(
            f"{APP_TITLE} {paths.APP_VERSION} · AI 由 DeepSeek 官方 API 提供 · 基于 KouriChat / WeChatBot_WXAUTO_SE · GPL-3.0 · 仅供学习与个人使用，请遵守微信使用规范与当地法律法规。",
            "hint",
            wrap=True,
            alignment=Qt.AlignmentFlag.AlignHCenter,
        )
        footer.setContentsMargins(4, 4, 4, 0)
        layout.addWidget(footer)

    # ================================================================== auto update (4.7.0)
    def _build_update_card(self) -> QFrame:
        """About 页「自动检测更新」卡片：状态行 + 检查/下载/发布页/忽略按钮。"""
        card, body = self._new_card(
            "refresh-cw",
            "自动检测更新",
            "从公开 GitHub 仓库 YYPDKS1/WeChatBot-Desktop 的 Releases 检查新版本；发现后只提示，下载与安装由你确认。需要联网访问 api.github.com。",
        )
        self.update_current_label = make_label(f"v{paths.APP_VERSION}", "cardSubtitle", selectable=True)
        self.update_latest_label = make_label("—", "cardSubtitle", selectable=True)
        self.update_checked_label = make_label("尚未检查", "cardSubtitle", selectable=True)
        self.update_status_label = make_label("尚未检查", "fieldLabel", wrap=True, selectable=True)
        body.addLayout(self._kv_row("当前版本", self.update_current_label))
        body.addLayout(self._kv_row("最新版本", self.update_latest_label))
        body.addLayout(self._kv_row("上次检查", self.update_checked_label))
        body.addLayout(self._kv_row("状态", self.update_status_label, align_top=True))

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(8)
        self.update_check_btn = AppButton(
            "检查更新", "secondary", icon_name="refresh-cw", icon_tone="secondary", icon_size=14, height=34
        )
        self.update_check_btn.setToolTip("手动检查 GitHub Releases 上的新版本（不受自动检查间隔限制）")
        self.update_check_btn.clicked.connect(self._on_update_check_clicked)
        self.update_download_btn = AppButton(
            "下载更新", "primary", icon_name="download", icon_tone="onAccent", icon_size=14, height=34
        )
        self.update_download_btn.setToolTip("在浏览器中打开安装包下载链接")
        self.update_download_btn.clicked.connect(self._on_update_download_clicked)
        self.update_release_btn = AppButton(
            "查看发布页", "secondary", icon_name="external-link", icon_tone="secondary", icon_size=14, height=34
        )
        self.update_release_btn.setToolTip("在浏览器中打开发布说明页")
        self.update_release_btn.clicked.connect(self._on_update_release_clicked)
        self.update_ignore_btn = AppButton(
            "忽略此版本", "ghost", icon_name="x", icon_tone="secondary", icon_size=14, height=34
        )
        self.update_ignore_btn.setToolTip("忽略当前新版本提示（仍可手动检查或下载）")
        self.update_ignore_btn.clicked.connect(self._on_update_ignore_clicked)
        for button in (self.update_check_btn, self.update_download_btn, self.update_release_btn, self.update_ignore_btn):
            button.setVisible(False)
            actions.addWidget(button)
        self.update_check_btn.setVisible(True)
        actions.addStretch(1)
        body.addLayout(actions)
        body.addWidget(
            make_label(
                "自动检查会在启动时（可关闭）及每隔设定间隔后台进行；发现新版本只提示，不会静默下载或安装。"
                "手动「检查更新」不受间隔限制；检查过程只读取公开 Releases 信息，不会上传本机数据。",
                "hint",
                wrap=True,
            )
        )
        return card

    def _build_update_group_panel(self) -> QWidget:
        """「程序与数据」页 update 分组卡片内的只读状态行（检查/下载按钮在「关于」页）。"""
        frame = QFrame()
        frame.setObjectName("sectionCard")
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(7)
        layout.addWidget(IconLabel("refresh-cw", "secondary", 14), 0, Qt.AlignmentFlag.AlignTop)
        self.system_update_status_label = make_label("当前版本 — · 状态：尚未检查", "hint", wrap=True, selectable=True)
        layout.addWidget(self.system_update_status_label, 1)
        return frame

    # ---------------- update helpers
    def _update_state_path(self) -> Path:
        return paths.data_dir() / UPDATE_STATE_FILE

    def _update_api(self):
        """返回 app.updater（可用时）；缺失时返回 None，调用方回退读取 update_state.json。"""
        global update_api
        if update_api is not None:
            return update_api
        try:
            from app import updater as module
        except Exception:
            return None
        update_api = module
        return module

    def _update_state(self) -> dict[str, Any]:
        """容错读取更新状态：优先 app.updater.load_update_state()，缺失/异常时直接读 update_state.json。"""
        api = self._update_api()
        if api is not None and hasattr(api, "load_update_state"):
            try:
                state = api.load_update_state()
                if isinstance(state, dict):
                    return state
            except Exception:
                pass
        return _read_json_dict(self._update_state_path())

    @staticmethod
    def _update_current(state: dict[str, Any]) -> str:
        return str(state.get("current_version") or paths.APP_VERSION or "").strip()

    @staticmethod
    def _update_latest(state: dict[str, Any]) -> str:
        return str(state.get("latest_version") or "").strip()

    @staticmethod
    def _update_ignored_current(state: dict[str, Any]) -> bool:
        latest = str(state.get("latest_version") or "").strip()
        ignored = str(state.get("ignored_version") or "").strip()
        return bool(latest and ignored and ignored.lstrip("vV").lower() == latest.lstrip("vV").lower())

    @staticmethod
    def _format_update_last_check(value: Any) -> str:
        """上次检查时间：0/空/无法解析 → 尚未检查；epoch 或 ISO 时间格式化为本地时间。"""
        ts = _parse_epoch(value)
        if ts is None or ts <= 0:
            return "尚未检查"
        try:
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return "尚未检查"

    def _update_has_update(self, state: dict[str, Any]) -> bool:
        """是否有比当前运行版本新的版本。

        优先 ``updater.has_update(state)``（4.7.0 起按运行的 APP_VERSION 比较，避免旧缓存误报）；
        缺少 updater 时按同一口径用 APP_VERSION 做版本号兜底比较。
        """
        api = self._update_api()
        if api is not None and hasattr(api, "has_update"):
            try:
                return bool(api.has_update(state))
            except Exception:
                pass
        latest = self._update_latest(state)
        if not latest:
            return False
        current = str(paths.APP_VERSION or self._update_current(state) or "")
        try:
            return _version_tuple(latest) > _version_tuple(current)
        except Exception:
            return latest.lstrip("vV").lower() != current.lstrip("vV").lower()

    def _update_auto_enabled(self) -> bool:
        try:
            cfg = config_store.load_config()
        except Exception:
            cfg = {}
        return bool(cfg.get("ENABLE_AUTO_UPDATE", True))

    def _format_update_status(self, state: dict[str, Any]) -> str:
        """状态文案：发现新版本（已忽略）/ 已是最新版本 / 检查失败：… / 尚未检查；自动检查关闭时附加提示。"""
        last = str(state.get("last_status") or "").strip().lower()
        latest = self._update_latest(state)
        latest_disp = _display_version(latest)
        ignored = self._update_ignored_current(state)
        if last == "update_available" and latest:
            text = f"发现新版本 {latest_disp}" + ("（已忽略）" if ignored else "")
        elif last == "up_to_date":
            text = "已是最新版本"
        elif last == "error":
            err = _truncate_text(str(state.get("error") or "").strip() or "未知错误", 140)
            text = f"检查失败：{err}"
        else:
            text = "尚未检查"
        if not self._update_auto_enabled():
            text += "（自动检查已关闭）"
        return text

    def refresh_update_status(self) -> None:
        """public：刷新「自动检测更新」状态（About 卡 + 程序与数据只读状态行）。

        Lead 在检查完成 / 忽略版本后可调用；on_shown、保存/撤销/恢复默认、切到关于或程序与数据时也会自动刷新。
        状态读取完全容错：updater 或 update_state.json 缺失/损坏时显示「尚未检查」。
        """
        if not hasattr(self, "update_status_label"):
            return
        state = self._update_state()
        has_update = self._update_has_update(state)
        latest = self._update_latest(state)
        current = self._update_current(state) or str(paths.APP_VERSION or "")
        last = str(state.get("last_status") or "").strip().lower()
        ignored_current = self._update_ignored_current(state)
        available = bool(has_update or (last == "update_available" and latest))
        status_text = self._format_update_status(state)
        last_check = self._format_update_last_check(state.get("last_check_at"))

        self.update_current_label.setText(_display_version(current) or f"v{paths.APP_VERSION}")
        self.update_latest_label.setText(_display_version(latest) or "—")
        self.update_checked_label.setText(last_check)
        self.update_status_label.setText(status_text)
        target_name = "errorText" if last == "error" else "fieldLabel"
        if self.update_status_label.objectName() != target_name:
            self.update_status_label.setObjectName(target_name)
            repolish(self.update_status_label)

        asset_url = str(state.get("asset_url") or "").strip()
        release_url = str(state.get("release_url") or "").strip()
        asset_name = str(state.get("asset_name") or "").strip()
        show_download = bool(available and asset_url)
        show_release = bool(release_url)
        show_ignore = bool(available or ignored_current)
        self._set_update_button_visible(self.update_check_btn, True)
        self._set_update_button_visible(self.update_download_btn, show_download)
        self._set_update_button_visible(self.update_release_btn, show_release)
        self._set_update_button_visible(self.update_ignore_btn, show_ignore)
        if show_download:
            self.update_download_btn.setToolTip(
                "在浏览器中打开安装包下载链接" + (f"：{asset_name}" if asset_name else "")
            )
        if ignored_current:
            self.update_ignore_btn.setText("取消忽略")
            self.update_ignore_btn.set_theme_icon("rotate-ccw", "secondary", 14)
            self.update_ignore_btn.setToolTip("取消忽略，恢复新版本提示")
        else:
            self.update_ignore_btn.setText("忽略此版本")
            self.update_ignore_btn.set_theme_icon("x", "secondary", 14)
            self.update_ignore_btn.setToolTip("忽略当前新版本提示（仍可手动检查或下载）")

        if hasattr(self, "system_update_status_label"):
            latest_part = _display_version(latest) or "—"
            self.system_update_status_label.setText(
                f"当前版本 {_display_version(current) or current} · 最新版本 {latest_part} · {status_text} · 上次检查：{last_check}"
            )

    @staticmethod
    def _set_update_button_visible(button: AppButton, visible: bool) -> None:
        try:
            button.setVisible(bool(visible))
        except Exception:
            pass

    # ---------------- update actions（实际检查/打开链接/忽略由 MainWindow 实现）
    def _on_update_check_clicked(self, *_args: Any) -> None:
        method = getattr(self.window_ref, "check_updates", None)
        if callable(method):
            try:
                method(manual=True)
            except TypeError:
                try:
                    method(True)
                except Exception as exc:
                    self._toast(f"检查更新失败：{exc}", "error")
                    return
            except Exception as exc:
                self._toast(f"检查更新失败：{exc}", "error")
                return
            # 若 Lead 的检查是同步的（或测试 FakeWindow 立即写入 state），立即刷新；异步完成时 Lead 会再调用 refresh_update_status()
            self.refresh_update_status()
            return
        self._toast("当前窗口暂不支持检查更新，请重启应用后重试", "warning")

    def _on_update_download_clicked(self, *_args: Any) -> None:
        state = self._update_state()
        url = str(state.get("asset_url") or "").strip()
        if not url:
            self._toast("当前没有可用的安装包下载地址，请点击「查看发布页」", "info")
            return
        method = getattr(self.window_ref, "open_update_url", None)
        if callable(method):
            try:
                method(url)
            except Exception as exc:
                self._toast(f"打开下载链接失败：{exc}", "error")
            return
        self._toast("当前窗口暂不支持打开更新链接，请重启应用后重试", "warning")

    def _on_update_release_clicked(self, *_args: Any) -> None:
        state = self._update_state()
        url = str(state.get("release_url") or "").strip() or UPDATE_RELEASES_URL
        method = getattr(self.window_ref, "open_update_url", None)
        if callable(method):
            try:
                method(url)
            except Exception as exc:
                self._toast(f"打开发布页失败：{exc}", "error")
            return
        self._toast("当前窗口暂不支持打开更新链接，请重启应用后重试", "warning")

    def _on_update_ignore_clicked(self, *_args: Any) -> None:
        state = self._update_state()
        latest = self._update_latest(state)
        if self._update_ignored_current(state):
            version = ""  # 空串 = 清除忽略
        elif latest:
            version = latest
        else:
            self._toast("当前没有可忽略的新版本", "info")
            return
        method = getattr(self.window_ref, "ignore_update_version", None)
        if callable(method):
            try:
                method(version)
            except Exception as exc:
                self._toast(f"操作失败：{exc}", "error")
                return
            self.refresh_update_status()
            return
        self._toast("当前窗口暂不支持忽略版本，请重启应用后重试", "warning")

    # ================================================================== local links / data dir
    def _toast(self, message: str, kind: str = "success") -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            try:
                show(message, kind)
            except Exception:
                pass

    def _open_url(self, url: str) -> bool:
        try:
            opened = bool(QDesktopServices.openUrl(QUrl(url)))
        except Exception:
            opened = False
        if not opened:
            try:
                QApplication.clipboard().setText(url)
            except Exception:
                pass
            self._toast(f"无法直接打开链接，已复制到剪贴板：{url}", "warning")
        return opened

    def _open_doc(self, filename: str, fallback_url: str) -> None:
        try:
            local = paths.resource_dir() / filename
            if local.exists() and bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(local)))):
                return
        except Exception:
            pass
        self._open_url(fallback_url)

    def _open_local_asset(self, path: str) -> None:
        """Open a bundled image (e.g. support/contact QR) with the system viewer."""
        try:
            if Path(path).is_file() and bool(QDesktopServices.openUrl(QUrl.fromLocalFile(path))):
                return
        except Exception:
            pass
        self._toast("无法打开二维码图片，请查看安装目录的 assets 文件夹", "warning")

    def _open_data_dir(self) -> None:
        try:
            data_ops.open_in_explorer(paths.data_dir())
        except Exception as exc:
            self._toast(f"无法打开数据目录：{exc}", "warning")

    def _open_workspace_root(self) -> None:
        """先为已知聊天创建各工作区子文件夹，再打开工作区根目录（不执行任何命令）。"""
        try:
            workspaces.ensure_known_workspaces()
        except Exception:
            pass
        try:
            root = workspaces.workspace_root()
        except Exception as exc:
            self._toast(f"无法获取工作区路径：{exc}", "warning")
            return
        try:
            opened = bool(workspaces.open_in_explorer(root))
        except Exception as exc:
            self._toast(f"无法打开工作区目录：{exc}", "warning")
            return
        if not opened:
            self._toast("无法打开工作区目录，请检查路径是否可访问", "warning")

    def _copy_workspace_root(self) -> None:
        try:
            QApplication.clipboard().setText(str(workspaces.workspace_root()))
            self._toast("工作区根目录路径已复制", "success")
        except Exception as exc:
            self._toast(f"复制失败：{exc}", "error")

    def _open_backups_dir(self) -> None:
        try:
            folder = paths.backups_dir()
            folder.mkdir(parents=True, exist_ok=True)
            data_ops.open_in_explorer(folder)
        except Exception as exc:
            self._toast(f"无法打开备份目录：{exc}", "warning")

    def _copy_data_dir(self) -> None:
        try:
            text = str(paths.data_dir())
            QApplication.clipboard().setText(text)
            self._toast("数据目录路径已复制", "success")
        except Exception as exc:
            self._toast(f"复制失败：{exc}", "error")

    # ================================================================== state / dirty / reload
    def _collect_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for field in FIELDS:
            binding = self._bindings.get(field.key)
            if binding is None:
                values[field.key] = self._loaded_values.get(field.key, field.default)
                continue
            values[field.key] = binding.getter()
        return values

    def _is_dirty(self) -> bool:
        if not self._bindings or not self._loaded_values:
            return False
        try:
            return self._collect_values() != self._loaded_values
        except Exception:
            return False

    def _update_dirty(self) -> bool:
        dirty = self._is_dirty()
        if hasattr(self, "dirty_badge"):
            self.dirty_badge.setVisible(dirty)
            self.undo_btn.setEnabled(dirty)
        self._dirty = dirty
        return dirty

    def _on_edited(self, *_args: Any) -> None:
        if self._loading:
            return
        self._update_dirty()

    def _apply_values(self, cfg: dict[str, Any]) -> None:
        self._loading = True
        try:
            for field in FIELDS:
                binding = self._bindings.get(field.key)
                if binding is None:
                    continue
                value = cfg.get(field.key, field.default)
                try:
                    binding.setter(value)
                except Exception:
                    pass
        finally:
            self._loading = False
        self._loaded_values = {field.key: cfg.get(field.key, field.default) for field in FIELDS}
        self._sync_all_models()
        self._sync_imagegen_enabled()
        self._refresh_moments_status()
        self._refresh_life_status()
        self.refresh_update_status()
        # 长文本加载后把光标放回开头（例如 28 个联网关键词的 CSV），否则 QLineEdit 会显示末尾。
        for binding in self._bindings.values():
            focus = binding.focus
            if isinstance(focus, QLineEdit):
                try:
                    focus.deselect()
                    focus.setCursorPosition(0)
                except Exception:
                    pass
        # 4.10.0：按设置模式（小白/普通/专家）显示或隐藏字段、卡片与面板
        self._apply_settings_mode(self._settings_mode)
        self._update_dirty()

    def _reload_form(self) -> None:
        self._clear_errors()
        try:
            cfg = config_store.load_config()
        except Exception as exc:
            cfg = dict(DEFAULTS)
            self._show_error(f"读取配置失败，已临时显示默认值：{exc}")
        self._apply_values(cfg)

    def refresh(self, *, force: bool = False) -> None:
        """重新读取配置；有未保存修改时只刷新信息面板，避免丢失输入。"""
        if not force and self._is_dirty():
            self._refresh_info_panels()
            return
        self._reload_form()
        self._refresh_info_panels()

    def on_shown(self) -> None:
        self._refresh_bot_note()
        if self._is_dirty():
            self._refresh_info_panels()
        else:
            self.refresh()
        if self._category == "system":
            self._refresh_backups()

    def _refresh_info_panels(self) -> None:
        self._refresh_ui_options()
        self._refresh_bot_note()
        self._refresh_system_info()
        self._refresh_moments_status()
        self._refresh_life_status()
        self.refresh_update_status()
        if hasattr(self, "_voice_combo"):
            self._refresh_voice_list(quiet=True)
        if hasattr(self, "breeze_badge_label"):
            self._refresh_breeze_status()

    # ================================================================== errors
    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_banner.setVisible(True)

    def _clear_errors(self) -> None:
        if hasattr(self, "error_banner"):
            self.error_banner.setVisible(False)
            self.error_label.setText("")
        for binding in self._bindings.values():
            try:
                if binding.error_clear is not None:
                    binding.error_clear()
                if binding.mark_invalid is not None:
                    binding.mark_invalid(False)
            except Exception:
                pass

    def _guess_error_key(self, message: str) -> str | None:
        patterns = (
            ("主动消息间隔", "MIN_COUNTDOWN_HOURS"),
            ("随机打字延迟", "RANDOM_TYPING_SPEED_MIN"),
            ("发送前等待", "PRE_SEND_DELAY_MIN"),
            ("触发关键词列表为空", "GROUP_KEYWORD_LIST"),
            ("端口必须在", "PORT"),
        )
        for token, key in patterns:
            if token in message and key in self._bindings:
                return key
        # 标签唯一时直接定位；标签重复时优先当前分类中的字段。
        label = ""
        match = re.search(r"「([^」]+)」", message)
        if match:
            label = match.group(1)
        if label:
            matches = [field.key for field in FIELDS if field.label == label and field.key in self._bindings]
            if len(matches) == 1:
                return matches[0]
            current = [key for key in matches if self._key_category.get(key) == self._category]
            if current:
                return current[0]
            if matches:
                return matches[0]
        return None

    def _expand_advanced(self, group_id: str) -> None:
        toggle = self._advanced_toggles.get(group_id)
        if toggle is not None and not toggle.isChecked():
            toggle.setChecked(True)

    def _focus_field(self, key: str, message: str | None = None) -> None:
        binding = self._bindings.get(key)
        if binding is None:
            return
        category = binding.category
        if category != self._category:
            self._set_category(category)
        advanced_group = self._key_advanced.get(key)
        if advanced_group:
            self._expand_advanced(advanced_group)
        if message and binding.error_set is not None:
            try:
                binding.error_set(message)
            except Exception:
                pass
        if binding.mark_invalid is not None:
            try:
                binding.mark_invalid(True)
            except Exception:
                pass

        def do_focus() -> None:
            scroll = self._scrolls.get(category)
            target = binding.scroll_target or binding.focus
            if scroll is not None:
                try:
                    scroll.ensureWidgetVisible(target, 40, 140)
                except Exception:
                    pass
            try:
                binding.focus.setFocus(Qt.FocusReason.OtherFocusReason)
                if isinstance(binding.focus, (QLineEdit, QAbstractSpinBox)):
                    binding.focus.selectAll()
            except Exception:
                pass

        QTimer.singleShot(10, do_focus)

    def _handle_validation_error(self, message: str, values: dict[str, Any]) -> None:
        self._clear_errors()
        self._show_error(message)
        # 逐个字段校验，精确定位是哪个输入框不合法（标签可能重复）。
        offenders: list[tuple[str, str]] = []
        for field in FIELDS:
            try:
                config_store.coerce_value(field, values.get(field.key))
            except ConfigError as exc:
                offenders.append((field.key, str(exc)))
            except Exception:
                pass
        key: str | None = None
        field_message = message
        if offenders:
            visible = [item for item in offenders if self._key_category.get(item[0]) == self._category]
            key, field_message = (visible or offenders)[0]
        else:
            key = self._guess_error_key(message)
        if key:
            self._focus_field(key, field_message)
        self._toast(f"保存失败：{message}", "error")

    # ================================================================== save / undo
    def _on_save_clicked(self, *_args: Any) -> None:
        self._save()

    def _save(self, *, silent: bool = False, force: bool = False) -> bool:
        """校验并保存全部字段。返回是否成功；silent 用于测试连接前的自动保存。"""
        if not force and not self._is_dirty():
            # 即使没有改动也清掉上一次保存失败留下的错误提示（例如用户把非法值改回原值）。
            self._clear_errors()
            if not silent:
                self._toast("当前没有未保存的修改", "info")
            return True
        values = self._collect_values()
        # 图像生成：URL 非空（允许省略 http://，保存前补全）、模型名非空；其余交给 config_store 校验。
        values, imagegen_error = self._normalize_imagegen_values(values)
        if imagegen_error:
            self._handle_validation_error(imagegen_error, values)
            return False
        try:
            config_store.save_config(values)
        except ConfigError as exc:
            self._handle_validation_error(str(exc), values)
            return False
        except Exception as exc:
            self._clear_errors()
            self._show_error(f"保存设置失败：{exc}")
            self._toast(f"保存失败：{exc}", "error")
            return False

        self._clear_errors()
        # 重新读取磁盘内容，应用规范化后的值（如 8:00 → 08:00、关键词列表）。
        try:
            cfg = config_store.load_config()
        except Exception:
            cfg = dict(DEFAULTS)
        self._apply_values(cfg)
        self._refresh_bot_note()
        if not silent:
            self._toast("设置已保存", "success")
        notify = getattr(self.window_ref, "on_data_changed", None)
        if callable(notify):
            try:
                notify()
            except Exception:
                pass
        return True

    def _on_undo(self) -> None:
        if not self._is_dirty():
            return
        if not confirm(
            self,
            "撤销修改",
            "放弃当前未保存的修改，并还原为上次保存的设置？",
            confirm_text="撤销修改",
            cancel_text="继续编辑",
        ):
            return
        self._clear_errors()
        self.refresh(force=True)
        self._toast("已还原为上次保存的设置", "info")

    def _on_restart_bot(self) -> None:
        if not confirm(
            self,
            "重启 Bot",
            "保存后的设置需要重启 Bot 才会生效。确定现在重启吗？",
            confirm_text="立即重启",
            cancel_text="稍后",
        ):
            return
        if self._is_dirty():
            if not self._save():
                return
        restart = getattr(self.window_ref, "restart_bot", None)
        if callable(restart):
            try:
                restart()
            except Exception as exc:
                self._toast(f"重启 Bot 失败：{exc}", "error")

    # ================================================================== bot state helpers
    def _bot_state(self) -> str:
        try:
            state = self.window_ref.bot_state()
            if isinstance(state, dict):
                return str(state.get("state", "stopped") or "stopped")
            return str(state or "stopped")
        except Exception:
            return "stopped"

    def _bot_active(self) -> bool:
        return self._bot_state() in ("running", "starting", "stopping")

    def _refresh_bot_note(self) -> None:
        if not hasattr(self, "bot_note"):
            return
        state = self._bot_state()
        active = state in ("running", "starting", "stopping")
        self.bot_note.setVisible(active)
        if not active:
            return
        if state == "running":
            text = "Bot 正在运行中 · 部分设置需重启 Bot 后生效。保存后点击右侧「重启 Bot」即可应用新配置；重启会短暂中断自动回复。"
        elif state == "starting":
            text = "Bot 正在启动中 · 部分设置需重启 Bot 后生效。建议等启动完成后再保存并重启 Bot。"
        else:
            text = "Bot 正在停止中 · 部分设置需重启 Bot 后生效。请等待停止完成后再操作。"
        self.bot_note_label.setText(text)
        restart = getattr(self.window_ref, "restart_bot", None)
        self.restart_btn.setEnabled(callable(restart) and state in ("running", "starting"))
        self.restart_btn.setToolTip("保存当前修改并重启 Bot，使新配置立即生效")

    def _require_bot_stopped(self, action: str) -> bool:
        if not self._bot_active():
            return True
        alert(
            self,
            "请先停止 Bot",
            f"{action}需要先停止 Bot，否则可能覆盖正在写入的配置与聊天数据。\n\n请到「工作台」停止 Bot 后再试。",
            kind="warning",
        )
        return False

    # ================================================================== system info / stats
    def _refresh_system_info(self) -> None:
        if not hasattr(self, "data_dir_label"):
            return
        try:
            data_dir = str(paths.data_dir())
            self.data_dir_label.setText(data_dir)
            self.data_dir_label.setToolTip(data_dir)
        except Exception:
            pass
        try:
            workspace_root = str(workspaces.workspace_root())
            self.workspace_root_label.setText(workspace_root)
            self.workspace_root_label.setToolTip(workspace_root)
        except Exception as exc:
            try:
                self.workspace_root_label.setText(f"无法获取工作区路径：{exc}")
            except Exception:
                pass
        try:
            self.version_label.setText(f"{APP_TITLE} {paths.APP_VERSION}")
            if paths.is_frozen():
                self.mode_label.setText("打包版（数据位于用户目录或便携目录）")
            else:
                self.mode_label.setText("源码运行（开发模式）")
        except Exception:
            pass
        try:
            env = detect_wechat()
        except Exception as exc:
            env = {"level": "error", "message": f"检测微信环境失败：{exc}", "version": "", "running": False}
        level = str(env.get("level", "error"))
        try:
            if level == "ok":
                self.wechat_dot.set_color("success_dot")
            elif level == "warning":
                self.wechat_dot.set_color("warning")
            else:
                self.wechat_dot.set_color("danger")
        except Exception:
            pass
        version = str(env.get("version") or "")
        running = bool(env.get("running"))
        if version or running:
            status = f"微信 {version or '（版本未知）'} · {'运行中' if running else '未运行'}"
        else:
            status = "未检测到微信"
        self.wechat_status_label.setText(status)
        self.wechat_msg_label.setText(str(env.get("message", "")))
        self._refresh_stats()

    def _refresh_stats(self) -> None:
        try:
            stats = data_ops.data_stats()
        except Exception:
            stats = {}
        for key, label in self._stat_labels.items():
            try:
                label.setText(str(stats.get(key, 0)))
            except Exception:
                pass

    def _refresh_ui_options(self) -> None:
        if not hasattr(self, "close_to_tray_row"):
            return
        try:
            settings = store.load_ui_settings()
        except Exception:
            settings = {}
        self._syncing_ui = True
        try:
            self.close_to_tray_row.setChecked(bool(settings.get("close_to_tray", True)))
            self.auto_start_row.setChecked(bool(settings.get("auto_start_bot", False)))

            supported = False
            registered = False
            try:
                supported = startup.is_auto_launch_supported()
                registered = startup.get_auto_launch() if supported else False
            except Exception:
                supported = False
                registered = False
            self.auto_launch_row.switch.setEnabled(supported)
            self.auto_launch_row.setChecked(bool(registered))
            try:
                hint = startup.auto_launch_hint()
            except Exception:
                hint = ""
            self.auto_launch_hint_label.setText(hint)

            try:
                expected = startup.launch_command()
                current = startup.get_auto_launch_command() if supported else ""
            except Exception:
                expected = ""
                current = ""
            if not supported:
                self.auto_launch_cmd_label.setText("")
            elif registered and current:
                if current.strip().lower() == expected.strip().lower():
                    self.auto_launch_cmd_label.setText(f"当前状态：已开启\n注册命令：{current}")
                else:
                    self.auto_launch_cmd_label.setText(
                        f"当前状态：已开启，但注册命令指向旧位置\n{current}\n建议关闭后重新开启一次。"
                    )
            else:
                self.auto_launch_cmd_label.setText(f"当前状态：未开启\n开启后将注册：{expected}")

            current_theme = theme.name
            for name, button in self._theme_buttons.items():
                checked = name == current_theme
                button.setChecked(checked)
                button.set_theme_icon("sun" if name == "light" else "moon", "primary" if checked else "secondary", 15)
        finally:
            self._syncing_ui = False

    # ================================================================== UI preference handlers
    def _revert_row(self, row: ToggleRow, value: bool) -> None:
        self._syncing_ui = True
        try:
            row.setChecked(bool(value))
        except Exception:
            pass
        finally:
            self._syncing_ui = False

    def _on_close_to_tray_toggled(self, checked: bool) -> None:
        if self._syncing_ui or self._loading:
            return
        try:
            store.save_ui_settings({"close_to_tray": bool(checked)})
        except Exception as exc:
            self._revert_row(self.close_to_tray_row, not bool(checked))
            self._toast(f"保存偏好失败：{exc}", "error")
            return
        self._toast(
            "已开启：关闭窗口时最小化到系统托盘" if checked else "已关闭：关闭窗口时最小化到系统托盘",
            "success",
        )

    def _on_auto_start_toggled(self, checked: bool) -> None:
        if self._syncing_ui or self._loading:
            return
        try:
            store.save_ui_settings({"auto_start_bot": bool(checked)})
        except Exception as exc:
            self._revert_row(self.auto_start_row, not bool(checked))
            self._toast(f"保存偏好失败：{exc}", "error")
            return
        self._toast(
            "已开启：启动应用时自动启动 Bot" if checked else "已关闭：启动应用时自动启动 Bot",
            "success",
        )

    def _on_auto_launch_toggled(self, checked: bool) -> None:
        if self._syncing_ui or self._loading:
            return
        if not startup.is_auto_launch_supported():
            self._revert_row(self.auto_launch_row, not bool(checked))
            alert(self, "开机自动启动", "当前系统不支持开机自动启动，该功能仅适用于 Windows。", kind="warning")
            return
        try:
            ok, message = startup.set_auto_launch(bool(checked))
        except Exception as exc:  # set_auto_launch 本身不抛异常，这里再兜一层
            ok, message = False, f"设置开机自动启动时出错：{exc}"
        if not ok:
            self._revert_row(self.auto_launch_row, not bool(checked))
            self._refresh_ui_options()
            self._toast(message or "设置开机自动启动失败", "error")
            alert(self, "开机自动启动设置失败", message or "写入注册表失败，请稍后重试。", kind="error")
            return
        try:
            store.save_ui_settings({"auto_launch_at_login": bool(checked)})
        except Exception:
            pass
        self._refresh_ui_options()
        self._toast(message or ("已开启开机自动启动" if checked else "已关闭开机自动启动"), "success")

    def _on_theme_clicked(self, name: str) -> None:
        if name not in ("light", "dark"):
            return
        if theme.name == name:
            self._refresh_ui_options()
            return
        try:
            theme.set(name)
            store.save_ui_settings({"theme": name})
        except Exception as exc:
            self._toast(f"切换主题失败：{exc}", "error")
            self._refresh_ui_options()
            return
        # 应用级样式表由 MainWindow 统一管理：这里只通知它重新应用主题，
        # 页面自身不调用 app.setStyleSheet，避免与主窗口的主题切换顺序冲突。
        apply_fn = getattr(self.window_ref, "_apply_theme", None)
        try:
            if callable(apply_fn):
                apply_fn()
        except Exception:
            pass
        self._refresh_ui_options()

    # ================================================================== backups / data ops
    def _refresh_backups(self) -> None:
        if not hasattr(self, "backup_rows_layout"):
            return
        clear_layout(self.backup_rows_layout)
        self._backup_rows = []
        try:
            rows = data_ops.list_backups()
        except Exception:
            rows = []
        self._backups = rows
        try:
            self.backup_count_label.setText(f"共 {len(rows)} 个" if rows else "")
        except Exception:
            pass
        if "backup_count" in self._stat_labels:
            try:
                self._stat_labels["backup_count"].setText(str(len(rows)))
            except Exception:
                pass
        if not rows:
            self.backup_rows_layout.addWidget(
                make_label("还没有备份。点击「立即备份」把当前配置、提示词、记忆与聊天上下文保存为 ZIP。", "hint", wrap=True)
            )
            return
        for row in rows[:5]:
            frame = QFrame()
            frame.setObjectName("sectionCard")
            row_layout = QHBoxLayout(frame)
            row_layout.setContentsMargins(11, 7, 8, 7)
            row_layout.setSpacing(8)
            row_layout.addWidget(IconLabel("archive", "secondary", 15))
            name = str(row.get("name", ""))
            name_label = make_label(name, "cardSubtitle")
            name_label.setToolTip(str(row.get("path", "")))
            row_layout.addWidget(name_label, 1)
            meta_text = f"{_format_size(row.get('size'))} · {row.get('modified', '')}"
            row_layout.addWidget(make_label(meta_text, "hint"))
            restore_button = IconButton("rotate-ccw", "恢复此备份", tone="secondary", size=14, icon_size=14)
            restore_button.clicked.connect(lambda _=False, p=str(row.get("path", "")): self._restore_from_path(p))
            delete_button = IconButton("trash-2", "删除此备份", tone="danger", size=14, icon_size=14)
            delete_button.clicked.connect(
                lambda _=False, p=str(row.get("path", "")), n=str(row.get("name", "")): self._on_delete_backup(p, n)
            )
            row_layout.addWidget(restore_button)
            row_layout.addWidget(delete_button)
            self.backup_rows_layout.addWidget(frame)
            self._backup_rows.append(
                {"path": str(row.get("path", "")), "name": name, "frame": frame, "restore": restore_button, "delete": delete_button}
            )

    def _set_data_busy(self, busy: bool, text: str = "") -> None:
        self._data_busy = bool(busy)
        for button in self._data_buttons:
            try:
                button.setEnabled(not busy)
            except Exception:
                pass
        for row in self._backup_rows:
            for key in ("restore", "delete"):
                try:
                    row[key].setEnabled(not busy)
                except Exception:
                    pass
        if busy:
            self._show_data_status(text)

    def _show_data_status(self, text: str, ok: bool | None = None) -> None:
        self._data_status_text = text or ""
        if not hasattr(self, "data_status_label"):
            return
        self.data_status_label.setText(self._data_status_text)
        tone = "errorText" if ok is False else "hint"
        self.data_status_label.setObjectName(tone)
        self.data_status_label.setVisible(bool(self._data_status_text))
        repolish(self.data_status_label)

    def _run_data_task(self, op: str, busy_text: str, fn: Callable[[], Any], on_done: Callable[[Any], None]) -> None:
        if self._data_busy:
            return
        self._set_data_busy(True, busy_text)

        def done(result: Any, operation: str = op) -> None:
            self._set_data_busy(False)
            try:
                on_done(result)
            except Exception as exc:
                self._last_data_result = {"op": operation, "ok": False, "error": str(exc)}
                self._show_data_status(f"操作完成，但刷新界面时出错：{exc}", ok=False)
                self._toast(f"操作完成，但刷新界面时出错：{exc}", "error")

        def failed(message: str, operation: str = op) -> None:
            self._set_data_busy(False)
            self._last_data_result = {"op": operation, "ok": False, "error": message}
            self._show_data_status(f"操作失败：{message}", ok=False)
            self._toast(f"操作失败：{message}", "error")
            error(self, "操作失败", message)

        try:
            run_task(self, fn, done, failed)
        except Exception as exc:
            self._set_data_busy(False)
            self._last_data_result = {"op": op, "ok": False, "error": str(exc)}
            self._show_data_status(f"操作失败：{exc}", ok=False)
            self._toast(f"操作失败：{exc}", "error")
            error(self, "操作失败", str(exc))

    def _notify_reloaded(self) -> None:
        reload_cb = getattr(self.window_ref, "on_data_reloaded", None)
        if callable(reload_cb):
            try:
                reload_cb()
                return
            except Exception:
                pass
        changed_cb = getattr(self.window_ref, "on_data_changed", None)
        if callable(changed_cb):
            try:
                changed_cb()
            except Exception:
                pass

    def _after_data_reload(self) -> None:
        """恢复 / 导入 / 重置后：重新读取表单、系统信息、备份列表并通知主窗口。"""
        self._clear_errors()
        try:
            self.refresh(force=True)
        except Exception:
            pass
        self._refresh_backups()
        self._refresh_system_info()
        self._notify_reloaded()

    # ---------------- backup
    def _on_backup_clicked(self) -> None:
        self._run_data_task("backup", "正在创建备份，请稍候…", data_ops.create_backup, self._on_backup_done)

    def _on_backup_done(self, result: Any) -> None:
        path = str(result or "")
        self._last_data_result = {"op": "backup", "ok": True, "path": path}
        self._show_data_status(f"备份已保存：{path}", ok=True)
        self._refresh_backups()
        self._refresh_stats()
        self._toast("备份已创建", "success")

    # ---------------- restore
    def _on_restore_clicked(self) -> None:
        start_dir = paths.backups_dir() if paths.backups_dir().exists() else paths.data_dir()
        file_path, _selected = QFileDialog.getOpenFileName(
            self,
            "选择备份文件",
            str(start_dir),
            "WeChatBot 备份 (*.zip);;所有文件 (*)",
        )
        if file_path:
            self._restore_from_path(file_path)

    def _restore_from_path(self, path: str) -> None:
        if not path:
            return
        if not self._require_bot_stopped("从备份恢复"):
            return
        name = Path(path).name
        message = (
            f"将用备份「{name}」覆盖当前的配置、提示词、表情包、记忆、论坛与聊天上下文。\n\n"
            "恢复前会自动创建一份安全备份；恢复完成后界面与配置会重新加载。\n\n确定要恢复吗？"
        )
        if not confirm(self, "从备份恢复", message, confirm_text="恢复备份", danger=True):
            return
        self._run_data_task("restore", "正在恢复备份，请稍候…", lambda p=str(path): data_ops.restore_backup(p), self._on_restore_done)

    def _on_restore_done(self, result: Any) -> None:
        data = result if isinstance(result, dict) else {}
        restored = [str(item) for item in (data.get("restored") or [])]
        safety = str(data.get("safety_backup") or "")
        self._last_data_result = {"op": "restore", "ok": True, "restored": restored, "safety_backup": safety}
        status = f"已从备份恢复 {len(restored)} 项数据"
        if safety:
            status += f"；恢复前的数据已安全备份到：{safety}"
        self._show_data_status(status, ok=True)
        self._after_data_reload()
        self._toast("备份恢复完成", "success")
        lines = (
            f"已恢复的数据项：{'、'.join(restored) if restored else '无'}\n\n"
            f"恢复前的数据已自动备份到：\n{safety or '（未创建安全备份）'}\n\n"
            "界面与配置已重新加载，Bot 不会自动启动。"
        )
        info(self, "恢复完成", lines)

    # ---------------- import legacy
    def _on_import_clicked(self) -> None:
        start_dir = str(Path.home())
        directory = QFileDialog.getExistingDirectory(self, "选择旧版 WeChatBot 项目目录", start_dir)
        if directory:
            self._import_from_dir(directory)

    def _import_from_dir(self, source: str) -> None:
        if not source:
            return
        if not self._require_bot_stopped("从旧版目录导入"):
            return
        src = Path(source)
        message = (
            "将把旧版目录中的 config.py、提示词、表情包、记忆、论坛与聊天上下文导入到当前数据目录（覆盖同名文件）。\n\n"
            f"来源：{src}\n\n"
            "导入前会自动创建一份安全备份；导入完成后界面与配置会重新加载。\n\n确定要导入吗？"
        )
        if not confirm(self, "从旧版目录导入", message, confirm_text="开始导入", danger=True):
            return
        self._run_data_task("import", "正在导入旧版数据，请稍候…", lambda p=str(src): data_ops.import_legacy_data(p), self._on_import_done)

    def _on_import_done(self, result: Any) -> None:
        data = result if isinstance(result, dict) else {}
        restored = [str(item) for item in (data.get("restored") or [])]
        safety = str(data.get("safety_backup") or "")
        self._last_data_result = {"op": "import", "ok": True, "restored": restored, "safety_backup": safety}
        status = f"已从旧版目录导入 {len(restored)} 项数据"
        if safety:
            status += f"；导入前的数据已安全备份到：{safety}"
        self._show_data_status(status, ok=True)
        self._after_data_reload()
        self._toast("旧版数据导入完成", "success")
        lines = (
            f"已导入的数据项：{'、'.join(restored) if restored else '无'}\n\n"
            f"导入前的数据已自动备份到：\n{safety or '（未创建安全备份）'}\n\n"
            "界面与配置已重新加载，Bot 不会自动启动。"
        )
        info(self, "导入完成", lines)

    # ---------------- delete backup
    def _on_delete_backup(self, path: str, name: str = "") -> None:
        if self._data_busy:
            return
        label = name or Path(path).name
        if not confirm(
            self,
            "删除备份",
            f"确定删除备份「{label}」吗？\n\n删除后无法恢复，但不会影响当前正在使用的数据。",
            confirm_text="删除",
            danger=True,
        ):
            return
        try:
            data_ops.delete_backup(path)
        except Exception as exc:
            error(self, "删除备份失败", str(exc))
            return
        self._refresh_backups()
        self._refresh_stats()
        self._toast("备份已删除", "success")

    # ---------------- reset defaults
    def _on_reset_defaults(self) -> None:
        if self._data_busy:
            return
        if not self._require_bot_stopped("恢复默认设置"):
            return
        if not confirm(
            self,
            "恢复默认设置",
            "将把模型、消息、记忆、提醒与系统等设置恢复为初始默认值。\n\n"
            "不会删除监听列表、提示词、记忆文件、表情包、聊天记录与数据目录；恢复后界面会重新加载。\n\n确定要恢复默认设置吗？",
            confirm_text="恢复默认",
            danger=True,
        ):
            return
        try:
            data_ops.reset_settings()
        except Exception as exc:
            error(self, "恢复默认设置失败", str(exc))
            return
        self._last_data_result = {"op": "reset", "ok": True}
        self._clear_errors()
        try:
            self.refresh(force=True)
        except Exception:
            pass
        self._refresh_info_panels()
        self._refresh_backups()
        self._notify_reloaded()
        self._toast("已恢复默认设置", "success")

    # ================================================================== sections
    def current_category(self) -> str:
        return self._category

    def show_section(self, section: str | None = None) -> str:
        """切换到指定分类。'chat'/'models' 等映射到「模型」，未知值回退到「模型」。"""
        key = str(section or "").strip().lower()
        category = SECTION_ALIASES.get(key, "models") if key else "models"
        self._set_category(category, scroll_top=True)
        return category

    def _set_category(self, category: str, *, scroll_top: bool = False) -> None:
        valid = [item[0] for item in CATEGORIES]
        if category not in valid:
            category = "models"
        self._category = category
        self.stack.setCurrentIndex(valid.index(category))
        for key, button in self._nav_buttons.items():
            button.setChecked(key == category)
        title = next((item[1] for item in CATEGORIES if item[0] == category), "")
        desc = next((item[3] for item in CATEGORIES if item[0] == category), "")
        try:
            self.header.set_subtitle(f"{title} · {desc} · 所有内容仅保存在本机")
        except Exception:
            pass
        if category == "system":
            self._refresh_system_info()
            self._refresh_backups()
            self.refresh_update_status()
        if category == "about":
            self.refresh_update_status()
        if category == "message":
            self._refresh_moments_status()
            self._refresh_life_status()
        if scroll_top:
            scroll = self._scrolls.get(category)
            if scroll is not None:
                QTimer.singleShot(0, lambda s=scroll: s.verticalScrollBar().setValue(0))
