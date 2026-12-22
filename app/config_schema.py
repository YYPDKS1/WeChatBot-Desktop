# -*- coding: utf-8 -*-
"""Configuration schema shared by the desktop UI and the persistence layer."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from app.deepseek import FLASH_MODEL, OFFICIAL_BASE_URL, PRO_MODEL
from app.model_providers import PROVIDERS


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "str"  # bool | int | float | str | secret | text | time | csv | select
    default: Any = ""
    hint: str = ""
    group: str = ""
    min: float | None = None
    max: float | None = None
    step: float | None = None
    options: tuple[str, ...] | None = None
    placeholder: str = ""
    unit: str = ""
    advanced: bool = False


@dataclass(frozen=True)
class FieldGroup:
    id: str
    title: str
    description: str
    fields: tuple[Field, ...]


# --- Model presets ---------------------------------------------------------
# 服务商预设（DeepSeek / OpenAI / Kimi / 智谱 / 通义 / 本地 Ollama … + 自定义 API）
# 定义在 app/model_providers.py；这里 re-export 供设置页面与测试使用。
# The desktop settings page turns the base-url field into a provider picker
# while the model field stays editable so users can type any model id.

GROUP_MODEL_CHOICES: dict[str, tuple[str, ...]] = {
    "chat": (FLASH_MODEL, PRO_MODEL),
    "assistant": (FLASH_MODEL, PRO_MODEL),
    "vision": (FLASH_MODEL,),
    "online": (FLASH_MODEL,),
    "forum": (FLASH_MODEL, PRO_MODEL),
}


# --- Defaults for every key in config.py ----------------------------------
DEFAULTS: dict[str, Any] = {
    "LISTEN_LIST": [["微信名1", "角色1"]],
    "DEEPSEEK_API_KEY": "",
    "DEEPSEEK_BASE_URL": OFFICIAL_BASE_URL,
    "MODEL": FLASH_MODEL,
    "MAX_GROUPS": 5,
    "MAX_TOKEN": 2000,
    "TEMPERATURE": 1.1,
    "REASONING_EFFORT": "自动",
    "MOONSHOT_API_KEY": "",
    "MOONSHOT_BASE_URL": OFFICIAL_BASE_URL,
    "MOONSHOT_MODEL": FLASH_MODEL,
    "MOONSHOT_TEMPERATURE": 0.8,
    "ENABLE_IMAGE_RECOGNITION": True,
    "ENABLE_EMOJI_RECOGNITION": True,
    "QUEUE_WAITING_TIME": 2,
    "EMOJI_DIR": "emojis",
    "ENABLE_EMOJI_SENDING": True,
    "EMOJI_SENDING_PROBABILITY": 25,
    "AUTO_MESSAGE": "请你模拟系统设置的角色，在微信上找对方继续刚刚的话题或者询问对方在做什么",
    "ENABLE_AUTO_MESSAGE": True,
    "MIN_COUNTDOWN_HOURS": 1.0,
    "MAX_COUNTDOWN_HOURS": 2.0,
    "QUIET_TIME_START": "22:00",
    "QUIET_TIME_END": "8:00",
    "AVERAGE_TYPING_SPEED": 0.08,
    "RANDOM_TYPING_SPEED_MIN": 0.02,
    "RANDOM_TYPING_SPEED_MAX": 0.05,
    "SEPARATE_ROW_SYMBOLS": True,
    "ENABLE_HUMAN_DELAY": False,
    "PRE_SEND_DELAY_MIN": 0.2,
    "PRE_SEND_DELAY_MAX": 0.6,
    "MAX_SEGMENT_DELAY": 1.5,
    "ENABLE_MEMORY": True,
    "MEMORY_TEMP_DIR": "Memory_Temp",
    "MAX_MESSAGE_LOG_ENTRIES": 30,
    "MAX_MEMORY_NUMBER": 50,
    "UPLOAD_MEMORY_TO_AI": True,
    "ACCEPT_ALL_GROUP_CHAT_MESSAGES": False,
    "ENABLE_GROUP_AT_REPLY": True,
    "ENABLE_GROUP_KEYWORD_REPLY": False,
    "GROUP_KEYWORD_LIST": ["你好", "机器人", "在吗"],
    "GROUP_CHAT_RESPONSE_PROBABILITY": 100,
    "GROUP_KEYWORD_REPLY_IGNORE_PROBABILITY": True,
    "ENABLE_LOGIN_PASSWORD": False,
    "LOGIN_PASSWORD": "123456",
    "PORT": 5000,
    "ENABLE_REMINDERS": True,
    "ALLOW_REMINDERS_IN_QUIET_TIME": True,
    "USE_VOICE_CALL_FOR_REMINDERS": False,
    "ENABLE_ONLINE_API": False,
    "ONLINE_BASE_URL": OFFICIAL_BASE_URL,
    "ONLINE_MODEL": FLASH_MODEL,
    "ONLINE_API_KEY": "",
    "ONLINE_API_TEMPERATURE": 0.7,
    "ONLINE_API_MAX_TOKEN": 600,
    "SEARCH_DETECTION_PROMPT": "是否需要查询今天的天气、最新的新闻事件、特定网站的内容、股票价格、特定人物的最新动态等",
    "ONLINE_FIXED_PROMPT": "",
    "ENABLE_ONLINE_FAST_FILTER": True,
    "ONLINE_DETECTION_KEYWORDS": [
        "天气", "新闻", "最新", "实时", "热搜", "股价", "股票", "基金", "汇率", "比分",
        "赛程", "票房", "航班", "机票", "路况", "限行", "温度", "价格", "上映", "查询",
        "搜索", "搜一下", "帮我查", "查一下", "网址", "http://", "https://", "www.",
    ],
    "ENABLE_URL_FETCHING": True,
    "REQUESTS_TIMEOUT": 10,
    "REQUESTS_USER_AGENT": "Mozilla/5.0 (Linux; Android 10; SM-G975F) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Mobile Safari/537.36",
    "MAX_WEB_CONTENT_LENGTH": 2000,
    "ENABLE_SCHEDULED_RESTART": True,
    "RESTART_INTERVAL_HOURS": 2.0,
    "RESTART_INACTIVITY_MINUTES": 15,
    # 自动检测更新（4.7.0）：只提示新版本，不静默下载/安装
    "ENABLE_AUTO_UPDATE": True,
    "UPDATE_CHECK_ON_STARTUP": True,
    "UPDATE_CHECK_INTERVAL_HOURS": 24,
    "REMOVE_PARENTHESES": False,
    "ENABLE_ASSISTANT_MODEL": False,
    "ASSISTANT_BASE_URL": OFFICIAL_BASE_URL,
    "ASSISTANT_MODEL": FLASH_MODEL,
    "ASSISTANT_API_KEY": "",
    "ASSISTANT_TEMPERATURE": 0.3,
    "ASSISTANT_MAX_TOKEN": 1000,
    "USE_ASSISTANT_FOR_MEMORY_SUMMARY": False,
    "IGNORE_GROUP_CHAT_FOR_AUTO_MESSAGE": False,
    # 自动发朋友圈（4.6.0，默认关闭；仅最新微信后端 wxbot/wechatauto 支持）
    "ENABLE_AUTO_MOMENTS": False,
    "MOMENTS_DAILY_TIMES": "09:00, 20:00",
    "MOMENTS_MAX_PER_DAY": 2,
    "MOMENTS_PRIVACY": "公开",
    "MOMENTS_PROMPT": "以账号主人的第一人称，写一条自然、真实、有生活气息的朋友圈，60~150字；内容可围绕日常随想、天气、美食、阅读、音乐、散步等；不要营销、不要标题、不要话题标签、不要重复以前发过的内容。",
    "MOMENTS_USE_IMAGE": False,
    "MOMENTS_CATCH_UP_MINUTES": 30,
    # 活人感与全局记忆（4.6.0）
    "ENABLE_LIFE_SIMULATION": True,
    "LIFE_PERSONA_PROMPT": "",
    "ENABLE_GLOBAL_MEMORY": True,
    # 自动通过好友申请（4.6.0，默认关闭；仅最新微信后端 wxbot/wechatauto 支持）
    "ENABLE_AUTO_ACCEPT_FRIEND": False,
    "FRIEND_ACCEPT_MAX_PER_DAY": 5,
    "FRIEND_ACCEPT_POLL_MINUTES": 2,
    "ENABLE_SENSITIVE_CONTENT_CLEARING": True,
    "SAVE_MEMORY_TO_SEPARATE_FILE": True,
    "CORE_MEMORY_DIR": "CoreMemory",
    "ENABLE_TEXT_COMMANDS": True,
    "ENABLE_FORUM_CUSTOM_MODEL": False,
    "FORUM_BASE_URL": OFFICIAL_BASE_URL,
    "FORUM_MODEL": FLASH_MODEL,
    "FORUM_API_KEY": "",
    "FORUM_TEMPERATURE": 1.0,
    "FORUM_MAX_TOKEN": 1200,
    "CHAT_TYPE_OVERRIDES": {},
    # 本地图像生成（ComfyUI：Z-Image-Turbo 720P → SeedVR2 7B 2K）
    "ENABLE_IMAGE_GENERATION": True,
    "COMFYUI_BASE_URL": "http://127.0.0.1:8188",
    "IMAGE_GEN_MODEL": "z_image_turbo_bf16.safetensors",
    "IMAGE_GEN_UPSCALE_MODEL": "seedvr2_7b_int8_convrot.safetensors",
    "IMAGE_GEN_AUTO": True,
    "IMAGE_GEN_ENHANCE_PROMPT": True,
    "IMAGE_GEN_TIMEOUT": 600,
    # Breeze TTS 语音（4.9.0，本地 Breeze TTS + SenseVoice + VB-Cable 虚拟声卡）
    "ENABLE_VOICE_TTS": True,
    "BREEZE_SERVER_URL": "http://127.0.0.1:8797",
    "BREEZE_AUTO_START": True,
    "BREEZE_VOICE_ID": "",
    "BREEZE_VOICE_INSTRUCTION": "一位温柔亲和的年轻女性，声音软糯自然，带一点撒娇的亲昵感，语速自然，口语化生活化。",
    "BREEZE_CFG_SCALE": 2.5,
    "VOICE_REPLY_MODE": "模型判断",
    "VOICE_MAX_SECONDS": 60,
    "ENABLE_VOICE_ASR": True,
    "ENABLE_VOICE_CALL_ANSWER": True,
    "VOICE_CALL_GREETING": "喂？知夏在呢，怎么啦～",
    "VOICE_CALL_MAX_SECONDS": 300,
    # 设置模式（4.10.0）：小白 / 普通 / 专家 —— 设置页顶部切换，决定显示哪些设置
    "SETTINGS_MODE": "普通",
    "CONFIG_SCHEMA_VERSION": 3,
}


GROUPS: tuple[FieldGroup, ...] = (
    FieldGroup(
        id="chat",
        title="对话模型（DeepSeek）",
        description="DeepSeek 官方接口。所有功能默认都使用 DeepSeek；只需在这里填写一次 API Key，其余卡片留空即可共用。",
        fields=(
            Field("DEEPSEEK_BASE_URL", "API 地址", "str", DEFAULTS["DEEPSEEK_BASE_URL"], group="chat", placeholder="https://api.deepseek.com", hint="DeepSeek 官方地址：https://api.deepseek.com"),
            Field("DEEPSEEK_API_KEY", "DeepSeek API Key", "secret", "", group="chat", placeholder="sk-...", hint="在 platform.deepseek.com 创建；仅保存在本机 config.py，其他模型卡片留空时共用此 Key"),
            Field("MODEL", "模型", "str", DEFAULTS["MODEL"], group="chat", placeholder="deepseek-flash"),
            Field("TEMPERATURE", "温度", "float", 1.1, group="chat", min=0, max=2, step=0.1, hint="deepseek-flash 非思考模式由服务端固定为 1.0；使用其他模型时生效"),
            Field("REASONING_EFFORT", "推理等级", "select", DEFAULTS["REASONING_EFFORT"], group="chat", options=("自动", "关闭", "低", "中", "高"), hint="自动=保持默认（DeepSeek 走非思考快速模式，其他服务商不额外指定）；关闭=不推理；低/中/高=逐级加强推理。DeepSeek 官方/DeepSeek 模型会映射为开启/关闭 thinking（高=开启思考），其他 OpenAI 兼容服务商会发送 reasoning_effort 字段（关闭为 none）"),
            Field("MAX_TOKEN", "最大回复 Token", "int", 2000, group="chat", min=64, max=65536, step=100),
            Field("MAX_GROUPS", "上下文轮数", "int", 5, group="chat", min=1, max=200, step=1, hint="发送给模型的最近对话轮数"),
            Field("REMOVE_PARENTHESES", "移除括号里的动作描写", "bool", False, group="chat", hint="开启后会删除 AI 回复中所有括号及括号内的内容"),
        ),
    ),
    FieldGroup(
        id="assistant",
        title="辅助模型（DeepSeek）",
        description="用于表情情绪判断、提醒解析和记忆总结等轻量任务，全部使用 DeepSeek Flash。",
        fields=(
            Field("ENABLE_ASSISTANT_MODEL", "启用辅助模型", "bool", False, group="assistant"),
            Field("ASSISTANT_BASE_URL", "API 地址", "str", DEFAULTS["ASSISTANT_BASE_URL"], group="assistant", placeholder="https://api.deepseek.com"),
            Field("ASSISTANT_API_KEY", "API Key", "secret", "", group="assistant", placeholder="留空则共用 DeepSeek Key", hint="留空自动共用对话模型的 DeepSeek Key"),
            Field("ASSISTANT_MODEL", "模型", "str", DEFAULTS["ASSISTANT_MODEL"], group="assistant", placeholder="deepseek-flash"),
            Field("ASSISTANT_TEMPERATURE", "温度", "float", 0.3, group="assistant", min=0, max=2, step=0.1),
            Field("ASSISTANT_MAX_TOKEN", "最大 Token", "int", 1000, group="assistant", min=64, max=65536, step=100),
            Field("USE_ASSISTANT_FOR_MEMORY_SUMMARY", "用辅助模型做记忆总结", "bool", False, group="assistant"),
        ),
    ),
    FieldGroup(
        id="vision",
        title="图片与表情识别（DeepSeek）",
        description="使用 DeepSeek Flash 的原生图像理解识别聊天中的图片和动画表情，无需第三方视觉模型。",
        fields=(
            Field("ENABLE_IMAGE_RECOGNITION", "识别图片", "bool", True, group="vision"),
            Field("ENABLE_EMOJI_RECOGNITION", "识别动画表情", "bool", True, group="vision"),
            Field("MOONSHOT_BASE_URL", "API 地址", "str", DEFAULTS["MOONSHOT_BASE_URL"], group="vision", placeholder="https://api.deepseek.com"),
            Field("MOONSHOT_API_KEY", "API Key", "secret", "", group="vision", placeholder="留空则共用 DeepSeek Key", hint="留空自动共用对话模型的 DeepSeek Key"),
            Field("MOONSHOT_MODEL", "视觉模型", "str", DEFAULTS["MOONSHOT_MODEL"], group="vision", placeholder="deepseek-flash", hint="图像理解需使用 deepseek-flash"),
            Field("MOONSHOT_TEMPERATURE", "温度", "float", 0.8, group="vision", min=0, max=2, step=0.1),
        ),
    ),
    FieldGroup(
        id="online",
        title="联网搜索与网页阅读（DeepSeek）",
        description="使用 DeepSeek Flash 的服务端工具 deepseek_web_search / deepseek_read_url 完成搜索与读链接，无需单独的联网模型或本地爬虫。",
        fields=(
            Field("ENABLE_ONLINE_API", "启用 DeepSeek 联网搜索", "bool", False, group="online"),
            Field("ONLINE_BASE_URL", "API 地址", "str", DEFAULTS["ONLINE_BASE_URL"], group="online", placeholder="https://api.deepseek.com"),
            Field("ONLINE_API_KEY", "API Key", "secret", "", group="online", placeholder="留空则共用 DeepSeek Key", hint="留空自动共用对话模型的 DeepSeek Key"),
            Field("ONLINE_MODEL", "联网模型", "str", DEFAULTS["ONLINE_MODEL"], group="online", placeholder="deepseek-flash", hint="DeepSeek 服务端联网工具目前仅支持 deepseek-flash"),
            Field("ONLINE_API_TEMPERATURE", "温度（兼容项）", "float", 0.7, group="online", min=0, max=2, step=0.1, hint="联网搜索时由服务端决定，温度参数会被忽略"),
            Field("ONLINE_API_MAX_TOKEN", "最大 Token", "int", 600, group="online", min=64, max=65536, step=100, hint="建议 600-1200；越小回复越快"),
            Field("SEARCH_DETECTION_PROMPT", "联网工具使用提示", "text", DEFAULTS["SEARCH_DETECTION_PROMPT"], group="online", hint="会作为工具使用说明提供给模型：描述哪些问题适合联网搜索"),
            Field("ONLINE_FIXED_PROMPT", "联网补充提示（可选）", "text", "", group="online", placeholder="留空则使用默认说明"),
            Field("ENABLE_ONLINE_FAST_FILTER", "联网快速过滤", "bool", True, group="online", hint="开启后只有消息命中下方关键词或包含链接时才提供联网工具；普通聊天不会附带联网工具（推荐，更快）"),
            Field("ONLINE_DETECTION_KEYWORDS", "联网关键词", "csv", DEFAULTS["ONLINE_DETECTION_KEYWORDS"], group="online", placeholder="天气, 新闻, 最新, 股价 ...", hint="消息包含任一词（或链接）才附带联网搜索工具；用逗号分隔"),
        ),
    ),
    FieldGroup(
        id="imagegen",
        title="图像生成（本地 ComfyUI）",
        description="通过本地 ComfyUI 的 Z-Image-Turbo 生成 720P 画面，再用 SeedVR2 7B 超分到 2K，并作为图片消息发送到聊天。",
        fields=(
            Field("ENABLE_IMAGE_GENERATION", "启用图像生成", "bool", True, group="imagegen", hint="关闭后 /画图 与 AI 配图都不可用；普通聊天不受影响"),
            Field("COMFYUI_BASE_URL", "ComfyUI 地址", "str", "http://127.0.0.1:8188", group="imagegen", placeholder="http://127.0.0.1:8188", hint="ComfyUI Desktop 默认服务地址；需先启动 ComfyUI"),
            Field("IMAGE_GEN_MODEL", "Z-Image Turbo 模型", "str", "z_image_turbo_bf16.safetensors", group="imagegen", hint="ComfyUI 的 diffusion_models 目录中的文件名（默认 z_image_turbo_bf16.safetensors）"),
            Field("IMAGE_GEN_UPSCALE_MODEL", "SeedVR2 7B 超分模型", "str", "seedvr2_7b_int8_convrot.safetensors", group="imagegen", hint="ComfyUI 的 diffusion_models 目录中的文件名（默认 seedvr2_7b_int8_convrot.safetensors）"),
            Field("IMAGE_GEN_AUTO", "AI 聊天可自动配图", "bool", True, group="imagegen", hint="开启后 AI 认为需要图片时可在回复里用 [画图: 画面描述] 触发一次生成并发送"),
            Field("IMAGE_GEN_ENHANCE_PROMPT", "用 DeepSeek 润色画面描述", "bool", True, group="imagegen", hint="短描述或引用对话上下文时，先让 DeepSeek 扩写成具体画面提示词；无 Key 时自动跳过"),
            Field("IMAGE_GEN_TIMEOUT", "单阶段超时（秒）", "int", 600, group="imagegen", min=60, max=1800, step=30, hint="Z-Image 生成与 SeedVR2 超分各自的等待上限；本机实测合计约 40-70 秒"),
        ),
    ),
    FieldGroup(
        id="fetch",
        title="网页链接阅读（DeepSeek）",
        description="消息里包含链接时，由 DeepSeek 的 deepseek_read_url 服务端工具自动读取网页并回答，不再在本地抓取。",
        fields=(
            Field("ENABLE_URL_FETCHING", "启用 DeepSeek 链接阅读", "bool", True, group="fetch", hint="使用 deepseek_read_url 服务端工具；需使用 deepseek-flash 模型"),
        ),
    ),
    FieldGroup(
        id="emoji",
        title="表情包与回复节奏",
        description="控制表情包发送概率、回复速度与拟人化延迟；默认优先响应速度。",
        fields=(
            Field("ENABLE_EMOJI_SENDING", "允许主动发表情包", "bool", True, group="emoji"),
            Field("EMOJI_SENDING_PROBABILITY", "表情包触发概率", "int", 5, group="emoji", min=0, max=100, unit="%"),
            Field("EMOJI_DIR", "表情包目录", "str", "emojis", group="emoji", hint="位于数据目录下，按情绪分文件夹"),
            Field("QUEUE_WAITING_TIME", "合并消息等待（秒）", "int", 2, group="emoji", min=1, max=60, hint="收到连续消息后等待多久统一回复；越小回复越快，建议 1-3 秒"),
            Field("ENABLE_HUMAN_DELAY", "拟人化回复节奏", "bool", False, group="emoji", hint="关闭=尽快发送（推荐）；开启=发送前等待并按打字速度模拟真人节奏"),
            Field("SEPARATE_ROW_SYMBOLS", "允许用换行/\\ 分段发送", "bool", True, group="emoji", hint="AI 回复里的换行或反斜线会被当作分段符，逐条发送"),
            Field("PRE_SEND_DELAY_MIN", "发送前等待下限（秒）", "float", 0.2, group="emoji", min=0, max=10, step=0.1, hint="仅拟人化节奏开启时生效"),
            Field("PRE_SEND_DELAY_MAX", "发送前等待上限（秒）", "float", 0.6, group="emoji", min=0, max=10, step=0.1, hint="仅拟人化节奏开启时生效"),
            Field("AVERAGE_TYPING_SPEED", "平均打字速度（秒/字）", "float", 0.08, group="emoji", min=0, max=2, step=0.01, hint="仅拟人化节奏开启时生效"),
            Field("RANDOM_TYPING_SPEED_MIN", "随机延迟下限（秒）", "float", 0.02, group="emoji", min=0, max=2, step=0.01),
            Field("RANDOM_TYPING_SPEED_MAX", "随机延迟上限（秒）", "float", 0.05, group="emoji", min=0, max=2, step=0.01),
            Field("MAX_SEGMENT_DELAY", "分段最长等待（秒）", "float", 1.5, group="emoji", min=0, max=15, step=0.1, hint="无论文本多长，分段之间最多等待这么久；仅拟人化节奏开启时生效"),
        ),
    ),
    FieldGroup(
        id="group",
        title="群聊消息",
        description="决定机器人在群聊里什么时候开口、回复哪一条消息。",
        fields=(
            Field("ACCEPT_ALL_GROUP_CHAT_MESSAGES", "接收群聊全部消息", "bool", False, group="group", hint="开启后不再需要 @ 或关键词触发"),
            Field("ENABLE_GROUP_AT_REPLY", "被 @ 时回复", "bool", True, group="group"),
            Field("ENABLE_GROUP_KEYWORD_REPLY", "命中关键词时回复", "bool", False, group="group"),
            Field("GROUP_KEYWORD_LIST", "触发关键词", "csv", DEFAULTS["GROUP_KEYWORD_LIST"], group="group", placeholder="你好, 机器人, 在吗", hint="用逗号分隔"),
            Field("GROUP_CHAT_RESPONSE_PROBABILITY", "回复概率", "int", 100, group="group", min=0, max=100, unit="%"),
            Field("GROUP_KEYWORD_REPLY_IGNORE_PROBABILITY", "关键词触发时忽略概率", "bool", True, group="group"),
        ),
    ),
    FieldGroup(
        id="auto",
        title="主动消息",
        description="在安静时段之外，机器人会隔一段时间主动找对方聊天。",
        fields=(
            Field("ENABLE_AUTO_MESSAGE", "启用主动消息", "bool", True, group="auto"),
            Field("AUTO_MESSAGE", "主动消息提示词", "text", DEFAULTS["AUTO_MESSAGE"], group="auto"),
            Field("MIN_COUNTDOWN_HOURS", "最短间隔（小时）", "float", 1.0, group="auto", min=0.05, max=72, step=0.5),
            Field("MAX_COUNTDOWN_HOURS", "最长间隔（小时）", "float", 2.0, group="auto", min=0.05, max=72, step=0.5),
            Field("QUIET_TIME_START", "安静时段开始", "time", "22:00", group="auto"),
            Field("QUIET_TIME_END", "安静时段结束", "time", "8:00", group="auto"),
            Field("IGNORE_GROUP_CHAT_FOR_AUTO_MESSAGE", "群聊不主动发消息", "bool", False, group="auto"),
        ),
    ),
    FieldGroup(
        id="moments",
        title="自动发朋友圈",
        description="在设定时间用 DeepSeek 生成朋友圈文案（可选本地 ComfyUI 配图），由最新微信后端自动发布；仅 wechatauto/wxbot 支持，功能默认关闭。",
        fields=(
            Field("ENABLE_AUTO_MOMENTS", "启用自动发朋友圈", "bool", False, group="moments", hint="开启后 Bot 会在每天设定时间自动生成并发布朋友圈；默认关闭"),
            Field("MOMENTS_DAILY_TIMES", "每天发布时间", "str", DEFAULTS["MOMENTS_DAILY_TIMES"], group="moments", placeholder="09:00, 20:00", hint="24 小时制 HH:MM，用逗号分隔，最多 8 个；例如 09:00, 20:00"),
            Field("MOMENTS_MAX_PER_DAY", "每天最多发布", "int", DEFAULTS["MOMENTS_MAX_PER_DAY"], group="moments", min=1, max=5, unit="条", hint="当天达到上限后，剩余时间点会跳过"),
            Field("MOMENTS_PRIVACY", "可见范围", "select", DEFAULTS["MOMENTS_PRIVACY"], group="moments", options=("公开", "仅自己可见"), hint="公开=所有朋友可见；仅自己可见=私密动态；建议先用下面的“仅自己可见测试”确认效果"),
            Field("MOMENTS_PROMPT", "朋友圈内容要求", "text", DEFAULTS["MOMENTS_PROMPT"], group="moments", hint="生成朋友圈文案的提示词；可加入你的人设/语气要求"),
            Field("MOMENTS_USE_IMAGE", "自动配图（ComfyUI）", "bool", False, group="moments", hint="开启后调用本地 ComfyUI 生成 2K 配图；ComfyUI 未启动或生成失败时自动改发纯文字"),
            Field("MOMENTS_CATCH_UP_MINUTES", "错过时间点的补发窗口（分钟）", "int", DEFAULTS["MOMENTS_CATCH_UP_MINUTES"], group="moments", min=5, max=180, hint="Bot 在计划时间后多久内仍会补发；超过窗口跳过该时间点"),
        ),
    ),
    FieldGroup(
        id="life",
        title="活人感与全局记忆",
        description="让林知夏拥有连续、真实的生活状态，并把所有聊天里重要的人和事汇总成共享全局记忆；聊天、主动消息和朋友圈都会使用同一份状态。",
        fields=(
            Field("ENABLE_LIFE_SIMULATION", "模拟真实生活（活人感）", "bool", True, group="life", hint="根据人设生成每天的生活安排和当前状态（在哪、在做什么、心情），所有聊天/主动消息/朋友圈共用；默认开启"),
            Field("LIFE_PERSONA_PROMPT", "生活人设补充（可选）", "text", "", group="life", hint="可填写城市、学校/工作、作息、爱好、室友等；留空则使用角色提示词（默认 prompts/角色1.md 的人设）"),
            Field("ENABLE_GLOBAL_MEMORY", "全局记忆（跨聊天）", "bool", True, group="life", hint="Bot 会定时把各聊天里值得记住的人和事汇总到 global_memory.json，并注入所有聊天的系统提示；默认开启"),
        ),
    ),
    FieldGroup(
        id="friendaccept",
        title="自动通过好友申请",
        description="定期检查「新的朋友」并自动点击接受。此功能会通过陌生人/营销号，默认关闭；请确认风险后开启。",
        fields=(
            Field("ENABLE_AUTO_ACCEPT_FRIEND", "启用自动通过好友申请", "bool", False, group="friendaccept", hint="仅最新微信后端（wxbot/wechatauto）支持；开启后每 N 分钟检查一次，并受每日上限约束；建议先了解陌生人风险"),
            Field("FRIEND_ACCEPT_MAX_PER_DAY", "每天最多通过", "int", 5, group="friendaccept", min=1, max=50, unit="人", hint="达到当日上限后不再通过新的好友申请；建议先从较低数值开始"),
            Field("FRIEND_ACCEPT_POLL_MINUTES", "检查间隔", "int", 2, group="friendaccept", min=1, max=60, unit="分钟", hint="每隔多久检查一次「新的朋友」；仅在启用自动通过时生效"),
        ),
    ),
    FieldGroup(
        id="memory",
        title="记忆",
        description="把重要聊天内容总结成记忆片段，下次聊天时自动带上。",
        fields=(
            Field("ENABLE_MEMORY", "启用记忆", "bool", True, group="memory"),
            Field("UPLOAD_MEMORY_TO_AI", "聊天时携带记忆", "bool", True, group="memory"),
            Field("SAVE_MEMORY_TO_SEPARATE_FILE", "使用独立核心记忆文件", "bool", True, group="memory"),
            Field("ENABLE_SENSITIVE_CONTENT_CLEARING", "触发敏感内容时清空临时记忆", "bool", True, group="memory"),
            Field("MAX_MESSAGE_LOG_ENTRIES", "临时记忆保留条数", "int", 30, group="memory", min=5, max=500),
            Field("MAX_MEMORY_NUMBER", "核心记忆最大条数", "int", 50, group="memory", min=1, max=500),
        ),
    ),
    FieldGroup(
        id="reminders",
        title="定时提醒",
        description="允许角色在聊天里被要求“几分钟后提醒我”，支持语音提醒（仅私聊）。",
        fields=(
            Field("ENABLE_REMINDERS", "启用提醒功能", "bool", True, group="reminders"),
            Field("ALLOW_REMINDERS_IN_QUIET_TIME", "安静时段也允许提醒", "bool", True, group="reminders"),
            Field("USE_VOICE_CALL_FOR_REMINDERS", "使用语音通话提醒", "bool", False, group="reminders", hint="仅对私聊生效，且需要微信支持语音通话"),
        ),
    ),
    FieldGroup(
        id="voice",
        title="语音（Breeze TTS / 语音消息 / 语音电话）",
        description="用本地 Breeze TTS 合成语音（24kHz），通过 VB-Audio Virtual Cable 虚拟声卡把声音送入微信的麦克风来发送语音消息、接听语音电话；收到的语音消息用本机 SenseVoice 转写。",
        fields=(
            Field("ENABLE_VOICE_TTS", "启用语音功能", "bool", True, group="voice", hint="总开关；关闭后 /语音、语音回复、语音电话都不会合成语音"),
            Field("VOICE_REPLY_MODE", "自动语音回复", "select", "模型判断", group="voice", options=("模型判断", "收到语音消息时", "总是", "关闭"), hint="模型判断（推荐）=由接入的 AI 自己决定这次要不要用语音回（它在回复里带 [语音] 标记就发语音）；收到语音消息时=对方发语音就用语音回，AI 主动标记 [语音] 时也发语音；总是=所有回复都用语音消息；关闭=只发文字（手动 /语音 指令仍可用）"),
            Field("VOICE_MAX_SECONDS", "语音消息最长时长（秒）", "int", 60, group="voice", min=5, max=60, unit="秒", hint="超过会被截断（微信语音消息上限 60 秒）"),
            Field("BREEZE_SERVER_URL", "Breeze TTS 服务地址", "str", "http://127.0.0.1:8797", group="voice", placeholder="http://127.0.0.1:8797", hint="本地 breeze-server.exe 的监听地址；启动后会先查 /health"),
            Field("BREEZE_AUTO_START", "自动启动 Breeze 服务", "bool", True, group="voice", hint="服务未运行时自动拉起数据目录 breeze/breeze-server.exe（冷启动约 1-2 分钟）"),
            Field("BREEZE_VOICE_ID", "自定义音色（Breeze 音色库）", "str", "", group="voice", placeholder="留空 = 用「音色 / 语气描述」设计音色；或选下方音色库里的音色", hint="Breeze 音色库里保存的音色名（声音克隆：参考音频 + 逐字稿）；留空则按「音色 / 语气描述」做语音设计。在下方「自定义音色」面板里选择、试听、新建或删除"),
            Field("BREEZE_VOICE_INSTRUCTION", "音色 / 语气描述", "text", DEFAULTS["BREEZE_VOICE_INSTRUCTION"], group="voice", hint="传给 Breeze TTS 的 instruction，描述说话人语气与风格；选用音色库音色时它作为语气/风格指导"),
            Field("BREEZE_CFG_SCALE", "CFG Scale", "float", 2.5, group="voice", min=0.5, max=5, step=0.1, hint="越大越贴描述、越小越自然；默认 2.5"),
            Field("ENABLE_VOICE_ASR", "语音转文字（SenseVoice）", "bool", True, group="voice", hint="用本机 SenseVoice 识别收到的语音消息与语音电话里对方说的话"),
            Field("ENABLE_VOICE_CALL_ANSWER", "自动接听语音电话", "bool", True, group="voice", hint="检测到微信语音来电弹窗后自动点「接听」，播放开场白并进入语音对话（SenseVoice → DeepSeek → Breeze TTS）"),
            Field("VOICE_CALL_GREETING", "语音电话开场白", "text", "喂？知夏在呢，怎么啦～", group="voice", hint="接通后先说的第一句话"),
            Field("VOICE_CALL_MAX_SECONDS", "语音电话最长通话（秒）", "int", 300, group="voice", min=30, max=1800, unit="秒", hint="超过后自动挂断"),
        ),
    ),
    FieldGroup(
        id="system",
        title="指令与自动重启",
        description="聊天内文字指令，以及长时间运行后的自动重启。",
        fields=(
            Field("ENABLE_TEXT_COMMANDS", "启用聊天指令", "bool", True, group="system", hint="支持 /重启、/总结、/清除临时记忆 等"),
            Field("ENABLE_SCHEDULED_RESTART", "启用定时重启", "bool", True, group="system"),
            Field("RESTART_INTERVAL_HOURS", "运行时长阈值（小时）", "float", 2.0, group="system", min=0.1, max=72, step=0.5),
            Field("RESTART_INACTIVITY_MINUTES", "不活跃阈值（分钟）", "int", 15, group="system", min=1, max=1440),
            Field("SETTINGS_MODE", "设置模式", "select", "普通", group="system", options=("小白", "普通", "专家"), hint="设置页顶部「设置模式」切换条：小白=只显示常用开关；普通=全部常规设置；专家=含技术参数并自动展开高级选项"),
        ),
    ),
    FieldGroup(
        id="update",
        title="自动检测更新",
        description="从公开 GitHub 仓库 YYPDKS1/WeChatBot-Desktop 的 Releases 检查新版本；发现后只提示，下载与安装由你确认。需要联网访问 api.github.com。",
        fields=(
            Field("ENABLE_AUTO_UPDATE", "自动检测更新", "bool", True, group="update", hint="启动时及每隔设定时间检查 GitHub Releases；发现新版本时提示下载，不会静默安装"),
            Field("UPDATE_CHECK_ON_STARTUP", "启动时检查更新", "bool", True, group="update", hint="打开应用后延迟几秒在后台检查；关闭后只在间隔到期或手动检查时检查"),
            Field("UPDATE_CHECK_INTERVAL_HOURS", "自动检查间隔", "int", 24, group="update", min=1, max=168, unit="小时", hint="自动检查的最小间隔；手动「检查更新」不受此限制"),
        ),
    ),
    FieldGroup(
        id="forum",
        title="角色论坛模型（DeepSeek）",
        description="角色论坛生成动态、回复与喜欢内容时使用的模型；默认复用对话模型的 DeepSeek 配置。",
        fields=(
            Field("ENABLE_FORUM_CUSTOM_MODEL", "使用独立论坛模型", "bool", False, group="forum"),
            Field("FORUM_BASE_URL", "API 地址", "str", DEFAULTS["FORUM_BASE_URL"], group="forum", placeholder="https://api.deepseek.com"),
            Field("FORUM_API_KEY", "API Key", "secret", "", group="forum", placeholder="留空则共用 DeepSeek Key", hint="留空自动共用对话模型的 DeepSeek Key"),
            Field("FORUM_MODEL", "模型", "str", DEFAULTS["FORUM_MODEL"], group="forum", placeholder="deepseek-flash"),
            Field("FORUM_TEMPERATURE", "温度", "float", 1.0, group="forum", min=0, max=2, step=0.1),
            Field("FORUM_MAX_TOKEN", "最大 Token", "int", 1200, group="forum", min=64, max=65536, step=100),
        ),
    ),
)

FIELDS: tuple[Field, ...] = tuple(f for g in GROUPS for f in g.fields)
FIELD_MAP: dict[str, Field] = {f.key: f for f in FIELDS}
GROUP_MAP: dict[str, FieldGroup] = {g.id: g for g in GROUPS}

# Non-visual keys that must survive a config round-trip.
HIDDEN_KEYS: tuple[str, ...] = (
    "MEMORY_TEMP_DIR",
    "CORE_MEMORY_DIR",
    "ENABLE_LOGIN_PASSWORD",
    "LOGIN_PASSWORD",
    "PORT",
    "CHAT_TYPE_OVERRIDES",
    "CONFIG_SCHEMA_VERSION",
)

# Keys that are edited by dedicated pages instead of the settings form.
MANAGED_ELSEWHERE: frozenset[str] = frozenset({"LISTEN_LIST", "CHAT_TYPE_OVERRIDES"})


def defaults_for_form() -> dict[str, Any]:
    return {f.key: f.default for f in FIELDS}


def field_keys() -> list[str]:
    return [f.key for f in FIELDS]


def model_choices(group_id: str) -> tuple[str, ...]:
    return GROUP_MODEL_CHOICES.get(group_id, ())
