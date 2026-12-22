# -*- coding: utf-8 -*-

# ***********************************************************************
# Modified based on the KouriChat project
# Copyright of this modification: Copyright (C) 2025, iwyxdxl
# Licensed under GNU GPL-3.0 or higher, see the LICENSE file for details.
# 
# This file is part of WeChatBot, which includes modifications to the KouriChat project.
# The original KouriChat project's copyright and license information are preserved in the LICENSE file.
# For any further details regarding the license, please refer to the LICENSE file.
# ***********************************************************************

# 用户列表(请配置要和bot说话的账号的微信昵称！)
# 例如：LISTEN_LIST = [['微信名1', '角色1'],['微信名2', '角色2']]
LISTEN_LIST = [['文件传输助手', '角色1']]

# ============================ DeepSeek 官方 API ============================
# 所有功能（对话、表情/图片理解、联网搜索、网页阅读、辅助判断、论坛等）都使用
# DeepSeek 官方 API。请在 https://platform.deepseek.com/ 创建 API Key 后填入下面的
# DEEPSEEK_API_KEY；其余模型卡片留空 Key 时会自动共用这个 Key。
DEEPSEEK_API_KEY = ''
# DeepSeek 官方 OpenAI 兼容接口地址
DEEPSEEK_BASE_URL = 'https://api.deepseek.com'
# 推荐模型：deepseek-flash（支持文本、图片、联网工具，速度快）；也可选 deepseek-v4-pro（仅文本）
MODEL = 'deepseek-flash'
# 用户和AI对话轮数
MAX_GROUPS = 100

# 回复最大token
MAX_TOKEN = 16384
# 温度（deepseek-flash 非思考模式下由服务端固定为 1.0，此项会被忽略；保留以兼容其他模型）
TEMPERATURE = 0.7

# 视觉理解（图片/表情识别）：使用 DeepSeek Flash 原生图像理解；Key 留空自动共用上面的 Key
MOONSHOT_API_KEY = ''
MOONSHOT_BASE_URL = 'https://api.deepseek.com'
MOONSHOT_MODEL = 'deepseek-flash'
MOONSHOT_TEMPERATURE = 0.7
ENABLE_IMAGE_RECOGNITION = True
ENABLE_EMOJI_RECOGNITION = True

# 消息队列等待时间（收到连续消息后等待多久统一回复；越短回复越快）
QUEUE_WAITING_TIME = 1

# 表情包存放目录
EMOJI_DIR = 'emojis'
ENABLE_EMOJI_SENDING = True
EMOJI_SENDING_PROBABILITY = 5

# 自动消息配置
AUTO_MESSAGE = '请你模拟系统设置的角色，在微信上找对方继续刚刚的话题或者询问对方在做什么'
ENABLE_AUTO_MESSAGE = False
# 等待时间
MIN_COUNTDOWN_HOURS = 1.0
MAX_COUNTDOWN_HOURS = 2.0
# 消息发送时间限制
QUIET_TIME_START = '22:00'
QUIET_TIME_END = '07:00'
# 不对群聊发送自动消息
IGNORE_GROUP_CHAT_FOR_AUTO_MESSAGE = False

# 自动发朋友圈（4.6.0，默认关闭）：每天设定时间用 DeepSeek 生成文案（可选本机 ComfyUI 配图），
# 由最新微信后端（wxbot/wechatauto）自动发布；发布时会把微信窗口短暂置前并操作鼠标键盘，请勿同时操作。
ENABLE_AUTO_MOMENTS = False
MOMENTS_DAILY_TIMES = '09:00, 20:00'
MOMENTS_MAX_PER_DAY = 2
MOMENTS_PRIVACY = '公开'
MOMENTS_PROMPT = '以账号主人的第一人称，写一条自然、真实、有生活气息的朋友圈，60~150字；内容可围绕日常随想、天气、美食、阅读、音乐、散步等；不要营销、不要标题、不要话题标签、不要重复以前发过的内容。'
MOMENTS_USE_IMAGE = False
MOMENTS_CATCH_UP_MINUTES = 30

# 活人感与全局记忆（4.6.0）：模拟真实生活状态 + 跨聊天全局记忆；聊天、主动消息和朋友圈共用同一份状态。
# 生活状态保存在数据目录的 life_state.json，全局记忆保存在 global_memory.json，由 Bot 在后台定时维护。
ENABLE_LIFE_SIMULATION = True
LIFE_PERSONA_PROMPT = ''
ENABLE_GLOBAL_MEMORY = True

# 自动通过好友申请（4.6.0，默认关闭）：定期检查「新的朋友」并自动点击接受；仅最新微信后端（wxbot/wechatauto）支持。
# 此功能会通过陌生人/营销号，存在风险；开启后会把微信窗口短暂置前并操作鼠标键盘，请勿同时操作。
ENABLE_AUTO_ACCEPT_FRIEND = False
FRIEND_ACCEPT_MAX_PER_DAY = 5
FRIEND_ACCEPT_POLL_MINUTES = 2

# 消息回复时间间隔（仅在“拟人化延迟”开启时生效）
# 间隔时间 = 字数 * (平均时间 + 随机时间)，并受 MAX_SEGMENT_DELAY 上限约束
AVERAGE_TYPING_SPEED = 0.08
RANDOM_TYPING_SPEED_MIN = 0.02
RANDOM_TYPING_SPEED_MAX = 0.06
SEPARATE_ROW_SYMBOLS = True

# 拟人化延迟：关闭后尽快发送回复（默认，响应优先）；开启后按“回复前等待/打字速度”模拟真人节奏
ENABLE_HUMAN_DELAY = True
PRE_SEND_DELAY_MIN = 0.2
PRE_SEND_DELAY_MAX = 0.6
MAX_SEGMENT_DELAY = 1.5

# 记忆功能
# 采用综合评分公式：0.6*重要度 - 0.4*(存在时间小时数)
# 示例：
# 重要度5的旧记忆（存在12小时）得分：0.65 - 0.412 = 3 - 4.8 = -1.8
# 重要度4的新记忆（存在1小时）得分：0.64 - 0.41 = 2.4 - 0.4 = 2.0 → 保留新记忆
ENABLE_MEMORY = True
MEMORY_TEMP_DIR = 'Memory_Temp'
MAX_MESSAGE_LOG_ENTRIES = 30
MAX_MEMORY_NUMBER = 50
UPLOAD_MEMORY_TO_AI = True
# 记忆存储方式：True = 保存到单独的JSON文件，False = 保存到prompt文件中
SAVE_MEMORY_TO_SEPARATE_FILE = True
CORE_MEMORY_DIR = 'CoreMemory'

# 是否接收全部群聊消息
ACCEPT_ALL_GROUP_CHAT_MESSAGES = False
ENABLE_GROUP_AT_REPLY = True
ENABLE_GROUP_KEYWORD_REPLY = True
GROUP_KEYWORD_LIST = []
GROUP_CHAT_RESPONSE_PROBABILITY = 100
GROUP_KEYWORD_REPLY_IGNORE_PROBABILITY = True

# 登录配置编辑器设置
ENABLE_LOGIN_PASSWORD = False
LOGIN_PASSWORD = '123456'
PORT = 5000

# 文字指令识别开关
# 开启后，私聊/群聊（满足触发条件）中以“/”开头的指令将被解析并执行
ENABLE_TEXT_COMMANDS = True

# 定时器/提醒设置
# 启用提醒功能
ENABLE_REMINDERS = True
# 是否允许在安静时间内发送提醒 (True/False)
# 如果设置为 False，则在安静时间内安排的提醒将被跳过。
ALLOW_REMINDERS_IN_QUIET_TIME = True
# 是否使用语音通话进行提醒
# 群聊无法使用语音通话进行提醒
USE_VOICE_CALL_FOR_REMINDERS = False

# 联网搜索与网页阅读（DeepSeek 服务端工具 deepseek_web_search / deepseek_read_url）
# 由 DeepSeek Flash 在服务端完成搜索与抓取，不再需要单独的“联网模型”或本地爬虫。
ENABLE_ONLINE_API = True
ONLINE_BASE_URL = 'https://api.deepseek.com'
# 联网/读链接必须使用 deepseek-flash（DeepSeek 服务端工具目前仅支持该模型）
ONLINE_MODEL = 'deepseek-flash'
# 留空则共用 DEEPSEEK_API_KEY
ONLINE_API_KEY = ''
ONLINE_API_TEMPERATURE = 0.5
ONLINE_API_MAX_TOKEN = 600
# 作为“联网工具使用说明”提供给模型：哪些问题适合调用联网搜索
SEARCH_DETECTION_PROMPT = '是否需要查询今天的天气、最新的新闻事件、特定网站的内容、股票价格、特定人物的最新动态等'
# 可选的补充提示词（会拼接到联网工具说明中）
ONLINE_FIXED_PROMPT = ''
# 联网快速过滤：普通聊天不提供联网工具；只有消息包含关键词或链接时才附加 deepseek_web_search。
# 关闭后每条消息都会附带联网工具，由 DeepSeek 自行决定是否搜索（更慢）。
ENABLE_ONLINE_FAST_FILTER = True
ONLINE_DETECTION_KEYWORDS = ['天气', '新闻', '最新', '实时', '热搜', '股价', '股票', '基金', '汇率', '比分', '赛程', '票房', '航班', '机票', '路况', '限行', '温度', '价格', '上映', '查询', '搜索', '搜一下', '帮我查', '查一下', '网址', 'http://', 'https://', 'www.']

# 链接阅读（DeepSeek 服务端工具 deepseek_read_url）：消息里包含链接时由 DeepSeek 读取网页
ENABLE_URL_FETCHING = True
# 以下为旧版本地抓取参数，保留仅用于兼容旧配置；当前版本不再使用本地抓取
REQUESTS_TIMEOUT = 10
REQUESTS_USER_AGENT = 'Mozilla/5.0 (Linux; Android 10; SM-G975F) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Mobile Safari/537.36'
MAX_WEB_CONTENT_LENGTH = 2000

# 定时重启配置
ENABLE_SCHEDULED_RESTART = True
RESTART_INTERVAL_HOURS = 2.0
RESTART_INACTIVITY_MINUTES = 15

# 自动检测更新（4.7.0）：启动时及每隔设定时间检查 GitHub Releases；只提示新版本，下载与安装由你确认，不会静默安装。
# 检查需要联网访问 api.github.com（公开仓库 YYPDKS1/WeChatBot-Desktop）。
ENABLE_AUTO_UPDATE = True
UPDATE_CHECK_ON_STARTUP = True
UPDATE_CHECK_INTERVAL_HOURS = 24

# 强制移除括号当中的内容
REMOVE_PARENTHESES = True

# 辅助模型（表情情绪判断、提醒解析、记忆总结、论坛 NPC 等）：全部使用 DeepSeek
ENABLE_ASSISTANT_MODEL = True
ASSISTANT_BASE_URL = 'https://api.deepseek.com'
ASSISTANT_MODEL = 'deepseek-flash'
# 留空则共用 DEEPSEEK_API_KEY
ASSISTANT_API_KEY = ''
ASSISTANT_TEMPERATURE = 0.3
ASSISTANT_MAX_TOKEN = 16384
USE_ASSISTANT_FOR_MEMORY_SUMMARY = True

# 敏感词处理配置
# 开启后遇到敏感词时自动清除Memory_Temp文件和聊天上下文
ENABLE_SENSITIVE_CONTENT_CLEARING = True

# 角色论坛模型：默认复用对话模型的 DeepSeek；需要单独配置时可打开 ENABLE_FORUM_CUSTOM_MODEL
ENABLE_FORUM_CUSTOM_MODEL = False
FORUM_BASE_URL = 'https://api.deepseek.com'
FORUM_MODEL = 'deepseek-flash'
FORUM_API_KEY = ''
FORUM_TEMPERATURE = 1.0
FORUM_MAX_TOKEN = 1200

# 本地图像生成（ComfyUI）：Z-Image-Turbo 生成 720P → SeedVR2 7B 超分到 2K → 作为图片发送
# 需要先在本机启动 ComfyUI Desktop（默认 http://127.0.0.1:8188）并准备对应模型
ENABLE_IMAGE_GENERATION = True
COMFYUI_BASE_URL = 'http://127.0.0.1:8188'
IMAGE_GEN_MODEL = 'z_image_turbo_bf16.safetensors'
IMAGE_GEN_UPSCALE_MODEL = 'seedvr2_7b_int8_convrot.safetensors'
IMAGE_GEN_AUTO = True
IMAGE_GEN_ENHANCE_PROMPT = True
IMAGE_GEN_TIMEOUT = 600

# 聊天类型手动指定（可选）：'group' = 群聊，'friend' = 私聊；未列出的聊天由程序自动识别。
# 群聊会自动识别并在回复/上下文中按群聊处理；如自动识别不准，可在此强制指定。
CHAT_TYPE_OVERRIDES = {}

# 配置结构版本（用于升级时自动迁移新默认值，请勿手动修改）
CONFIG_SCHEMA_VERSION = 3

# Breeze TTS 语音（4.9.0）：本地 Breeze TTS 合成语音 → 经 VB-Audio Virtual Cable 发送微信语音消息 / 接听语音电话
# 需要有：VB-Cable 虚拟声卡；breeze/breeze-server.exe + 模型；models/sense-voice 识别模型
ENABLE_VOICE_TTS = True
VOICE_REPLY_MODE = '收到语音消息时'
VOICE_MAX_SECONDS = 60
BREEZE_VOICE_ID = ''
BREEZE_SERVER_URL = 'http://127.0.0.1:8797'
BREEZE_AUTO_START = True
BREEZE_VOICE_INSTRUCTION = '一位温柔亲和的年轻女性，声音软糯自然，带一点撒娇的亲昵感，语速自然，口语化生活化。'
BREEZE_CFG_SCALE = 2.5
ENABLE_VOICE_ASR = True
ENABLE_VOICE_CALL_ANSWER = True
VOICE_CALL_GREETING = '喂？知夏在呢，怎么啦～'
VOICE_CALL_MAX_SECONDS = 300
