# -*- coding: utf-8 -*-
"""设置模式的纯逻辑（4.10.0）：小白模式 / 普通模式 / 专家模式。

设置页顶部可以切换三种模式，按模式决定「哪些设置卡片 / 字段 / 面板」可见：

* 小白模式：只显示最常用的核心设置（DeepSeek API Key、模型、回复节奏、群聊、主动消息、
  自动发朋友圈、活人感与全局记忆、语音、好友申请、链接阅读、记忆提醒、自动更新），
  技术参数一律隐藏，全部沿用默认值或上次保存的值；适合第一次使用、不想折腾的用户。
* 普通模式（默认）：显示全部常规设置（与旧版布局一致），只隐藏服务地址、模型文件名、
  超时、温度等技术参数；适合大多数用户。
* 专家模式：显示全部字段（含技术参数），并自动展开所有「高级选项」；适合熟悉本机部署的用户。

本模块只包含纯数据与判断函数，不依赖 Qt，方便单元测试。
"""
from __future__ import annotations

from typing import Any, Mapping

MODES: tuple[str, ...] = ("小白", "普通", "专家")
DEFAULT_MODE = "普通"
MODE_RANK: dict[str, int] = {"小白": 0, "普通": 1, "专家": 2}

MODE_LABELS: dict[str, str] = {
    "小白": "小白模式",
    "普通": "普通模式",
    "专家": "专家模式",
}

MODE_SHORT_HINTS: dict[str, str] = {
    "小白": "只显示常用开关",
    "普通": "全部常规设置",
    "专家": "全部参数 + 高级选项",
}

MODE_DESCRIPTIONS: dict[str, str] = {
    "小白": "只显示最常用的核心设置（API Key、模型、语音、朋友圈等），技术参数隐藏并保持默认即可；适合第一次使用。",
    "普通": "显示全部常规设置（沿用旧版布局），只隐藏服务地址、模型文件名、超时、温度等技术参数；适合大多数用户。",
    "专家": "显示全部设置（含服务地址、模型文件、超时、温度等技术参数），并自动展开所有高级选项；适合熟悉本机部署的用户。",
}

_MODE_ALIASES: dict[str, str] = {
    "basic": "小白", "simple": "小白", "beginner": "小白", "easy": "小白", "novice": "小白", "lite": "小白",
    "normal": "普通", "standard": "普通", "default": "普通", "common": "普通",
    "expert": "专家", "pro": "专家", "advanced": "专家",
}


def normalize_mode(value: Any) -> str:
    """把任意输入规范化为 MODES 之一；未知值回退到 DEFAULT_MODE（普通）。"""
    text = str(value or "").strip()
    if text in MODE_RANK:
        return text
    lowered = text.lower()
    if lowered in _MODE_ALIASES:
        return _MODE_ALIASES[lowered]
    return DEFAULT_MODE


def mode_rank(mode: Any) -> int:
    return MODE_RANK[normalize_mode(mode)]


def mode_at_least(mode: Any, min_mode: Any) -> bool:
    """``mode`` 是否达到 ``min_mode``（小白 < 普通 < 专家）。"""
    return mode_rank(mode) >= mode_rank(min_mode)


# --------------------------------------------------------------------------- 字段层级
# 未列出的字段 = 「普通」：普通模式与专家模式可见，小白模式隐藏。
# 列在小白集合 = 「小白」：三种模式都可见。
# 列在专家集合 = 「专家」：只有专家模式可见（技术参数）。
_BASIC_FIELDS: tuple[str, ...] = (
    # 对话模型（只留 Key 与模型）
    "DEEPSEEK_API_KEY",
    "MODEL",
    # 链接阅读
    "ENABLE_URL_FETCHING",
    # 表情包与回复节奏
    "ENABLE_EMOJI_SENDING",
    "QUEUE_WAITING_TIME",
    # 群聊
    "ENABLE_GROUP_AT_REPLY",
    # 主动消息
    "ENABLE_AUTO_MESSAGE",
    "QUIET_TIME_START",
    "QUIET_TIME_END",
    # 自动发朋友圈
    "ENABLE_AUTO_MOMENTS",
    "MOMENTS_DAILY_TIMES",
    "MOMENTS_PRIVACY",
    # 活人感与全局记忆
    "ENABLE_LIFE_SIMULATION",
    "ENABLE_GLOBAL_MEMORY",
    # 自动通过好友申请
    "ENABLE_AUTO_ACCEPT_FRIEND",
    # 记忆
    "ENABLE_MEMORY",
    "UPLOAD_MEMORY_TO_AI",
    # 提醒
    "ENABLE_REMINDERS",
    # 语音
    "ENABLE_VOICE_TTS",
    "VOICE_REPLY_MODE",
    "BREEZE_VOICE_INSTRUCTION",
    "ENABLE_VOICE_CALL_ANSWER",
    "VOICE_CALL_GREETING",
    # 更新
    "ENABLE_AUTO_UPDATE",
)

_EXPERT_FIELDS: tuple[str, ...] = (
    # 对话模型技术参数
    "DEEPSEEK_BASE_URL",
    "TEMPERATURE",
    # 辅助模型
    "ASSISTANT_BASE_URL",
    "ASSISTANT_TEMPERATURE",
    "ASSISTANT_MAX_TOKEN",
    "USE_ASSISTANT_FOR_MEMORY_SUMMARY",
    # 视觉
    "MOONSHOT_BASE_URL",
    "MOONSHOT_MODEL",
    "MOONSHOT_TEMPERATURE",
    # 联网
    "ONLINE_BASE_URL",
    "ONLINE_MODEL",
    "ONLINE_API_TEMPERATURE",
    "ONLINE_API_MAX_TOKEN",
    "SEARCH_DETECTION_PROMPT",
    "ONLINE_FIXED_PROMPT",
    "ENABLE_ONLINE_FAST_FILTER",
    "ONLINE_DETECTION_KEYWORDS",
    # 图像生成（本地 ComfyUI）
    "COMFYUI_BASE_URL",
    "IMAGE_GEN_MODEL",
    "IMAGE_GEN_UPSCALE_MODEL",
    "IMAGE_GEN_ENHANCE_PROMPT",
    "IMAGE_GEN_TIMEOUT",
    # 表情包与回复节奏技术参数
    "EMOJI_DIR",
    "PRE_SEND_DELAY_MIN",
    "PRE_SEND_DELAY_MAX",
    "AVERAGE_TYPING_SPEED",
    "RANDOM_TYPING_SPEED_MIN",
    "RANDOM_TYPING_SPEED_MAX",
    "MAX_SEGMENT_DELAY",
    # 群聊
    "GROUP_CHAT_RESPONSE_PROBABILITY",
    "GROUP_KEYWORD_REPLY_IGNORE_PROBABILITY",
    # 主动消息
    "IGNORE_GROUP_CHAT_FOR_AUTO_MESSAGE",
    # 朋友圈
    "MOMENTS_CATCH_UP_MINUTES",
    # 好友申请
    "FRIEND_ACCEPT_POLL_MINUTES",
    # 记忆
    "SAVE_MEMORY_TO_SEPARATE_FILE",
    "ENABLE_SENSITIVE_CONTENT_CLEARING",
    "MAX_MESSAGE_LOG_ENTRIES",
    "MAX_MEMORY_NUMBER",
    # 语音
    "BREEZE_SERVER_URL",
    # 指令与自动重启
    "RESTART_INTERVAL_HOURS",
    "RESTART_INACTIVITY_MINUTES",
    # 更新
    "UPDATE_CHECK_INTERVAL_HOURS",
    # 论坛独立模型
    "FORUM_BASE_URL",
    "FORUM_TEMPERATURE",
    "FORUM_MAX_TOKEN",
)

FIELD_MIN_MODE: dict[str, str] = {
    **{key: "小白" for key in _BASIC_FIELDS},
    **{key: "专家" for key in _EXPERT_FIELDS},
}

# 模型卡片（_build_model_card 的 group_id）：小白只看「对话模型」卡片
MODEL_CARD_MIN_MODE: dict[str, str] = {
    "chat": "小白",
    "assistant": "普通",
    "vision": "普通",
    "online": "普通",
    "forum": "普通",
}

# 普通分组卡片（GROUP_CARD_PLANS / schema group id）
GROUP_CARD_MIN_MODE: dict[str, str] = {
    "group": "小白",
    "emoji": "小白",
    "auto": "小白",
    "moments": "小白",
    "life": "小白",
    "voice": "小白",
    "friendaccept": "小白",
    "fetch": "小白",
    "memory": "小白",
    "reminders": "小白",
    "update": "小白",
    "system": "普通",
}

# 设置页里的其他卡片 / 面板（由 settings_page 在构建时登记）
EXTRA_WIDGET_MIN_MODE: dict[str, str] = {
    "imagegen_card": "普通",      # 本地 ComfyUI 图像生成卡片
    "voice_panel": "普通",        # 自定义音色（Breeze 音色库 / 声音克隆）面板
    "model_preset": "普通",      # 模型卡片里的「服务商」下拉 + 「获取模型列表」（4.10.0：普通模式即可对接各家 API；自定义地址仍属专家参数）
    "workspace_card": "普通",     # 聊天工作区卡片
    "backup_card": "普通",        # 备份与恢复卡片
    "reset_card": "专家",         # 恢复默认设置卡片（会重置 API Key 等，仅专家模式显示）
    "advanced": "专家",           # 「高级选项」折叠区
}


def field_min_mode(key: Any) -> str:
    if hasattr(key, "key"):
        key = getattr(key, "key")
    return FIELD_MIN_MODE.get(str(key or ""), "普通")


def field_visible(field_or_key: Any, mode: Any) -> bool:
    """字段在该模式下是否可见。``field_or_key`` 可以是 Field、字段 key 或任意可转字符串的 key。"""
    return mode_at_least(mode, field_min_mode(field_or_key))


def model_card_visible(group_id: str, mode: Any) -> bool:
    return mode_at_least(mode, MODEL_CARD_MIN_MODE.get(str(group_id or ""), "普通"))


def group_card_visible(group_id: str, mode: Any) -> bool:
    return mode_at_least(mode, GROUP_CARD_MIN_MODE.get(str(group_id or ""), "普通"))


def extra_visible(name: str, mode: Any) -> bool:
    return mode_at_least(mode, EXTRA_WIDGET_MIN_MODE.get(str(name or ""), "普通"))


def shows_advanced(mode: Any) -> bool:
    """专家模式：自动展开所有「高级选项」折叠区。"""
    return normalize_mode(mode) == "专家"


def visible_field_keys(mode: Any, all_keys: tuple[str, ...] | list[str] | None = None) -> list[str]:
    """给定模式下可见的字段 key 列表（不传 all_keys 时按 FIELD_MIN_MODE + 普通默认推断）。"""
    if all_keys is None:
        return [key for key in FIELD_MIN_MODE if field_visible(key, mode)]
    return [key for key in all_keys if field_visible(key, mode)]


def mode_summary() -> dict[str, dict[str, Any]]:
    """便于文档 / 测试 / 界面展示的模式概览。"""
    return {
        mode: {
            "label": MODE_LABELS[mode],
            "description": MODE_DESCRIPTIONS[mode],
            "short": MODE_SHORT_HINTS[mode],
        }
        for mode in MODES
    }


def check_consistency(fields: Mapping[str, Any] | Any = None) -> list[str]:
    """返回配置一致性问题列表（测试用）：未知字段 key、重复定义、层级非法等。"""
    problems: list[str] = []
    known = set(fields.keys()) if isinstance(fields, Mapping) else None
    for label, keys in (("小白", _BASIC_FIELDS), ("专家", _EXPERT_FIELDS)):
        if len(set(keys)) != len(keys):
            problems.append(f"{label} 字段列表存在重复 key")
        for key in keys:
            if known is not None and key not in known:
                problems.append(f"{label} 字段 {key} 不在 schema FIELDS 中")
    overlap = set(_BASIC_FIELDS) & set(_EXPERT_FIELDS)
    if overlap:
        problems.append(f"字段同时声明为小白与专家：{sorted(overlap)}")
    for name, tier in EXTRA_WIDGET_MIN_MODE.items():
        if tier not in MODE_RANK:
            problems.append(f"面板 {name} 的层级非法：{tier}")
    for tier in FIELD_MIN_MODE.values():
        if tier not in MODE_RANK:
            problems.append(f"FIELD_MIN_MODE 含非法层级：{tier}")
    return problems