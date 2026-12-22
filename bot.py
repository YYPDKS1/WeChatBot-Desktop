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

import sys
import base64
import requests
import logging
import contextlib
from logging.handlers import RotatingFileHandler
from datetime import datetime
import datetime as dt
import threading
import time
from openai import OpenAI
import random
from typing import Optional
import shutil
import re
import ast
import importlib
import importlib.util
import queue
import json
import hashlib
import tempfile
from threading import Timer
import os
import ctypes
import signal
from pathlib import Path

# 每个聊天的私有工作区（文件读写/文档生成/发送校验，严格限制在当前用户工作区内）
from app import workspaces as workspace_api
from app import workspace_agent
# 本地 ComfyUI 图像生成（Z-Image-Turbo 720P + SeedVR2 7B 2K）
from app import imagegen
# 自动发朋友圈（4.6.0）纯逻辑：时间解析/槽位/状态/触发文件/提示词清洗
from app import moments as moments_api
# 人生活状态（4.6.0，跨聊天共享）
from app import life as life_api
# 全局记忆（4.6.0，跨聊天共享）
from app import global_memory as global_memory_api
from app import global_brain as global_brain_api
# Breeze TTS 语音（4.9.0）：语音消息发送 / 语音电话接听 / SenseVoice 识别
from app import voice as voice_api
# 全局 Agent（4.10.0）：跨会话转告（文字/图片/语音）/ 发朋友圈 / 微信全局操作
from app import wechat_agent

# DeepSeek 官方 API 辅助模块（app/deepseek.py）：模型/端点/Key 解析、服务端工具与 extra_body 构建
from app.deepseek import (
    OFFICIAL_BASE_URL,
    FLASH_MODEL,
    PRO_MODEL,
    VISION_MODEL,
    TOOL_MODEL,
    WEB_SEARCH_TOOL,
    READ_URL_TOOL,
    is_deepseek_base,
    uses_deepseek_features,
    resolve_key,
    resolve_base,
    resolve_model,
    server_tools,
    deepseek_extra,
)

try:
    from filelock import FileLock, Timeout as FileLockTimeout
except Exception:  # pragma: no cover - requirements 中包含 filelock，这里仅作兜底
    FileLock = None

    class FileLockTimeout(Exception):
        pass


@contextlib.contextmanager
def _file_lock(lock_path, timeout=10):
    """对数据文件加跨进程锁（与桌面端 app/*.py 使用同一 *.lock 文件）。"""
    if FileLock is None:
        yield
        return
    lock = FileLock(str(lock_path), timeout=timeout)
    with lock:
        yield


def _atomic_write_json_file(path, payload):
    """同目录临时文件 + fsync + os.replace 原子写 JSON（调用方负责加锁）。"""
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + '.', suffix='.tmp', dir=str(target.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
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


def _resolve_root_dir():
    """解析运行数据目录：优先 WECHATBOT_DATA_DIR，其次沿用与桌面端一致的冻结目录规则。"""
    override = os.environ.get('WECHATBOT_DATA_DIR', '').strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        if os.environ.get('WECHATBOT_PORTABLE') == '1' or os.path.exists(os.path.join(exe_dir, 'portable.flag')):
            return os.path.join(exe_dir, 'data')
        local_app_data = os.environ.get('LOCALAPPDATA')
        if local_app_data:
            return os.path.join(local_app_data, 'WeChatBot')
        return os.path.join(os.path.expanduser('~'), '.wechatbot')
    return os.path.dirname(os.path.abspath(__file__))


# 获取程序数据目录（config.py、prompts、记忆、日志等都基于该目录）
root_dir = _resolve_root_dir()
CONFIG_FILE = os.path.join(root_dir, 'config.py')
WX_DOWNLOAD_DIR = os.path.join(root_dir, 'wxautox文件下载')

try:
    os.makedirs(root_dir, exist_ok=True)
except Exception:
    pass


def _load_config_module():
    """优先加载数据目录下的 config.py，并复用桌面端已预加载的同一模块。

    这样 `python bot.py` 配合 WECHATBOT_DATA_DIR 运行时不会误读仓库内置配置，
    同时保持与 app/bot_mode.py 的预加载机制一致。
    """
    config_path = os.path.abspath(CONFIG_FILE)
    existing = sys.modules.get('config')
    if existing is not None:
        existing_file = os.path.abspath(getattr(existing, '__file__', '') or '')
        if existing_file == config_path:
            return existing
    if os.path.isfile(config_path):
        try:
            spec = importlib.util.spec_from_file_location('config', config_path)
            if spec is not None and spec.loader is not None:
                module = importlib.util.module_from_spec(spec)
                sys.modules['config'] = module
                spec.loader.exec_module(module)
                return module
        except Exception as exc:
            print(f"[WARN] 无法从 {config_path} 加载配置，尝试使用已安装/内置 config 模块: {exc}", file=sys.stderr)
    if existing is not None:
        return existing
    return importlib.import_module('config')


_config_module = _load_config_module()
for _config_name in dir(_config_module):
    if not _config_name.startswith('_'):
        globals()[_config_name] = getattr(_config_module, _config_name)

# 生成用户昵称列表和prompt映射字典
user_names = [entry[0] for entry in LISTEN_LIST]
prompt_mapping = {entry[0]: entry[1] for entry in LISTEN_LIST}

# wxautox4_wechatbot 通过 PROJECT_NAME 识别调用方，必须在导入前设置
os.environ["PROJECT_NAME"] = 'iwyxdxl/WeChatBot_WXAUTO_SE'

# wxautox4_wechatbot 40.x 会在导入和初始化微信窗口时校验“当前工作目录”下是否存在
# 项目标记文件；缺失时会打印“未授权设备”并直接以退出码 1 终止进程。
# 桌面端可能以数据目录为 cwd 启动，这里在导入 wx 之前做一次防御性切换。
_WX_LICENSE_MARKER_FILES = (
    'LICENSE',
    'config_editor.py',
    os.path.join('diagnostic_standalone', 'diagnostic_tool.py'),
)


def _has_wx_license_files(directory):
    try:
        return all(os.path.isfile(os.path.join(directory, rel)) for rel in _WX_LICENSE_MARKER_FILES)
    except Exception:
        return False


def _ensure_wx_license_cwd():
    """确保 cwd 含有 wxautox4_wechatbot 授权校验所需的项目标记文件。

    返回 (license_dir, cwd_changed, warning)。找不到时返回 warning（不抛异常），
    由调用方输出诊断信息后继续尝试导入（可能回退 wxauto4）。
    """
    try:
        cwd = os.getcwd()
    except Exception:
        cwd = ''
    if cwd and _has_wx_license_files(cwd):
        return cwd, False, None

    candidates = []

    def add(path):
        if not path:
            return
        try:
            resolved = os.path.abspath(path)
        except Exception:
            return
        if resolved not in candidates:
            candidates.append(resolved)

    # 打包后的资源目录（PyInstaller onefile/onedir）与可执行文件目录
    add(getattr(sys, '_MEIPASS', None))
    try:
        add(os.path.dirname(os.path.abspath(sys.executable)))
    except Exception:
        pass
    # 源码/开发目录（bot.py 所在目录）
    try:
        add(os.path.dirname(os.path.abspath(__file__)))
    except Exception:
        pass
    try:
        if sys.argv and sys.argv[0] and sys.argv[0] not in ('-', '-c'):
            add(os.path.dirname(os.path.abspath(sys.argv[0])))
    except Exception:
        pass
    add(root_dir)
    # 兼容数据目录位于仓库子目录的情况：向上查找数层
    try:
        parent = os.path.abspath(root_dir)
        for _ in range(3):
            next_parent = os.path.dirname(parent)
            if not next_parent or next_parent == parent:
                break
            add(next_parent)
            parent = next_parent
    except Exception:
        pass

    for candidate in candidates:
        if _has_wx_license_files(candidate):
            try:
                os.chdir(candidate)
                return candidate, True, None
            except Exception as exc:
                return None, False, f"找到 wx 授权标记目录 {candidate} 但无法切换工作目录: {exc}"

    return None, False, (
        "未找到 wxautox4_wechatbot 授权校验所需的项目标记文件 "
        "(LICENSE、config_editor.py、diagnostic_standalone/diagnostic_tool.py)。"
        "组件可能因“未授权设备”直接退出；请确保桌面端以资源目录为工作目录启动，"
        "或将这三个原始文件放入资源目录。"
    )


_WX_LICENSE_DIR, _WX_LICENSE_CWD_CHANGED, _WX_LICENSE_WARNING = _ensure_wx_license_cwd()
if _WX_LICENSE_WARNING:
    try:
        print(f"[WARN] {_WX_LICENSE_WARNING}", file=sys.stderr)
    except Exception:
        pass

# 微信接口后端候选：wxautox4_wechatbot（旧版微信 4.1.2 首选）→ wxbot（最新微信 4.2.x 兼容层）
# → wxauto4（最后兜底）。加载或初始化失败时自动尝试下一个；可用环境变量强制指定便于 QA。
#   WECHATBOT_WX_BACKEND=auto|wxautox4|wxbot|wxauto4（默认 auto）
WX_BACKEND_ENV_NAME = 'WECHATBOT_WX_BACKEND'
_WX_BACKEND_DEFAULT_ORDER = ('wxautox4_wechatbot', 'wxbot', 'wxauto4')
_WX_BACKEND_ALIASES = {
    'auto': None,
    'wxautox4': 'wxautox4_wechatbot',
    'wxautox4_wechatbot': 'wxautox4_wechatbot',
    'wxbot': 'wxbot',
    'wxauto4': 'wxauto4',
}
_WX_BACKEND_ENV_RAW = os.environ.get(WX_BACKEND_ENV_NAME, '').strip()
_WX_BACKEND_REQUESTED = _WX_BACKEND_ENV_RAW.lower() or 'auto'
_WX_BACKEND_WARNING = None
if _WX_BACKEND_REQUESTED not in _WX_BACKEND_ALIASES:
    _WX_BACKEND_WARNING = (
        f"环境变量 {WX_BACKEND_ENV_NAME}={_WX_BACKEND_ENV_RAW!r} 无效，已按 auto 处理"
        "（可选 auto|wxautox4|wxbot|wxauto4）"
    )
    _WX_BACKEND_REQUESTED = 'auto'
_WX_BACKEND_FORCED = _WX_BACKEND_ALIASES[_WX_BACKEND_REQUESTED]
_WX_BACKEND_ORDER = (_WX_BACKEND_FORCED,) if _WX_BACKEND_FORCED else tuple(_WX_BACKEND_DEFAULT_ORDER)
WX_BACKEND_ORDER_REASON = 'default'

_WX_IMPORT_ERROR = None
WX_LIB_NAME = None
IS_WXAUTO4 = False
IS_WXBOT = False
WX_BACKEND_TRIES = []
WX_BACKEND_SELECTED = None
WeChat = None
WxParam = None
wx = None


def _ensure_wxbot_on_syspath():
    """确保根目录 wxbot.py 可被 import（源码/打包/数据目录 cwd 不一致时）。"""
    candidates = []
    try:
        candidates.append(os.path.dirname(os.path.abspath(__file__)))
    except Exception:
        pass
    try:
        candidates.append(getattr(sys, '_MEIPASS', None))
    except Exception:
        pass
    try:
        candidates.append(root_dir)
    except Exception:
        pass
    try:
        candidates.append(os.getcwd())
    except Exception:
        pass
    for path in candidates:
        if not path:
            continue
        try:
            resolved = os.path.abspath(path)
            if os.path.isdir(resolved) and resolved not in sys.path:
                sys.path.insert(0, resolved)
        except Exception:
            pass


def _auto_wx_backend_order():
    """auto 模式下的候选顺序。

    * 检测到 fake wxautox4 模块（测试注入、无 __file__）→ 保持原顺序，保证 fake wx 测试优先命中；
    * 真实微信 >= 4.1.12 且 wxbot/wechatauto 可用 → wxbot 优先，避免每次启动先等 wxautox4 初始化失败；
    * 其余情况（旧版 4.1.2、检测失败、wxbot 不可用）→ 原顺序 wxautox4 → wxbot → wxauto4。
    返回 (order, reason)。
    """
    try:
        legacy_mod = sys.modules.get('wxautox4_wechatbot')
        if legacy_mod is not None and not getattr(legacy_mod, '__file__', None):
            return tuple(_WX_BACKEND_DEFAULT_ORDER), 'fake_wxautox_detected'
    except Exception:
        pass
    try:
        from app import wechat_env  # 延迟导入：读取注册表/进程，不初始化微信
        info = wechat_env.detect_wechat() or {}
        version = str(info.get('version') or '').strip()
        backends = info.get('backends') or {}
        parts = []
        for piece in version.split('.')[:3]:
            try:
                parts.append(int(piece))
            except (TypeError, ValueError):
                break
        vt = tuple(parts) if len(parts) == 3 else (0, 0, 0)
        if vt >= (4, 1, 12) and backends.get('wxbot'):
            return ('wxbot', 'wxautox4_wechatbot', 'wxauto4'), f'wechat {version} + wxbot available'
        if version:
            return tuple(_WX_BACKEND_DEFAULT_ORDER), f'wechat {version} (legacy order)'
        return tuple(_WX_BACKEND_DEFAULT_ORDER), 'wechat version unknown'
    except Exception as exc:
        return tuple(_WX_BACKEND_DEFAULT_ORDER), f'detection failed: {type(exc).__name__}: {exc}'


def _load_wx_backend_module(name):
    """导入指定后端模块（不初始化微信窗口），返回 (WeChatCls, WxParamCls)。"""
    if name == 'wxautox4_wechatbot':
        mod = importlib.import_module('wxautox4_wechatbot')
        param_mod = importlib.import_module('wxautox4_wechatbot.param')
    elif name == 'wxbot':
        _ensure_wxbot_on_syspath()
        mod = importlib.import_module('wxbot')
        param_mod = mod  # wxbot 直接导出 WxParam
    elif name == 'wxauto4':
        mod = importlib.import_module('wxauto4')
        param_mod = importlib.import_module('wxauto4.param')
    else:
        raise ImportError(f"未知微信后端: {name}")
    wechat_cls = getattr(mod, 'WeChat', None)
    if wechat_cls is None:
        raise ImportError(f"微信后端 {name} 未导出 WeChat")
    param_cls = getattr(param_mod, 'WxParam', None)
    return wechat_cls, param_cls


def _apply_wx_backend_params(name, param_cls):
    """在初始化微信窗口前应用后端参数：日志/下载目录/坐标偏置；wxauto4 关闭遥测。"""
    if param_cls is None:
        return
    try:
        param_cls.ENABLE_FILE_LOGGER = False
    except Exception:
        pass
    try:
        param_cls.DEFAULT_SAVE_PATH = WX_DOWNLOAD_DIR
    except Exception:
        pass
    try:
        if hasattr(param_cls, 'FORCE_MESSAGE_XBIAS'):
            param_cls.FORCE_MESSAGE_XBIAS = True
    except Exception:
        pass
    if name == 'wxauto4':
        try:
            if hasattr(param_cls, 'TELEMETRY_ENABLED'):
                param_cls.TELEMETRY_ENABLED = False
        except Exception:
            pass


def _create_wx_instance(name, wechat_cls):
    """调用后端构造函数；wxauto4 支持 ads=False（wxautox4/wxbot 不接受该参数）。"""
    if name == 'wxauto4':
        try:
            return wechat_cls(ads=False)
        except TypeError:
            return wechat_cls()
    return wechat_cls()


def _log_wx_backend_capabilities(instance):
    keys = ('nickname', 'IsOnline', 'KeepRunning', 'AddListenChat', 'RemoveListenChat')
    caps = {key: hasattr(instance, key) for key in keys}
    logger.info(f"微信后端能力检查: {caps}")
    missing = [key for key, ok in caps.items() if not ok]
    if missing:
        logger.warning(f"当前微信后端缺少兼容方法/属性: {missing}")

# 编码检测和处理辅助函数
def safe_read_file_with_encoding(file_path, fallback_content=""):
    """
    安全地读取文件，自动处理编码问题。
    
    Args:
        file_path (str): 文件路径
        fallback_content (str): 如果所有编码都失败时返回的内容
        
    Returns:
        str: 文件内容
    """
    encodings_to_try = ['utf-8', 'gbk', 'gb2312', 'latin-1', 'cp1252']
    
    for encoding in encodings_to_try:
        try:
            with open(file_path, 'r', encoding=encoding) as f:
                content = f.read()
            
            # 如果不是UTF-8编码读取成功，自动转换为UTF-8
            if encoding != 'utf-8':
                logger.info(f"文件 {file_path} 使用 {encoding} 编码读取成功，正在转换为UTF-8")
                backup_path = f"{file_path}.bak_{int(time.time())}"
                try:
                    shutil.copy(file_path, backup_path)
                    with open(file_path, 'w', encoding='utf-8') as f:
                        f.write(content)
                    logger.info(f"已将文件转换为UTF-8编码: {file_path} (备份: {backup_path})")
                except Exception as save_err:
                    logger.error(f"转换文件编码失败: {save_err}")
            
            return content
            
        except UnicodeDecodeError:
            continue
        except Exception as e:
            logger.error(f"读取文件时发生错误: {file_path}, 编码: {encoding}, 错误: {e}")
            continue
    
    # 所有编码都失败，创建备份并返回备用内容
    logger.error(f"所有编码格式都无法读取文件: {file_path}")
    backup_path = f"{file_path}.corrupted_{int(time.time())}"
    try:
        shutil.copy(file_path, backup_path)
        logger.error(f"已备份损坏文件到: {backup_path}")
    except Exception as backup_err:
        logger.error(f"备份损坏文件失败: {backup_err}")
    
    return fallback_content

def safe_write_file_with_encoding(file_path, content, mode='w'):
    """
    安全地写入文件，自动处理编码问题。
    
    Args:
        file_path (str): 文件路径
        content (str): 要写入的内容
        mode (str): 写入模式，'w' 或 'a'
    """
    try:
        with open(file_path, mode, encoding='utf-8') as f:
            f.write(content)
    except UnicodeEncodeError as e:
        logger.warning(f"UTF-8编码失败，清理特殊字符: {file_path}, 错误: {e}")
        # 清理无法编码的字符
        clean_content = content.encode('utf-8', errors='ignore').decode('utf-8')
        with open(file_path, mode, encoding='utf-8') as f:
            f.write(clean_content)
        logger.info(f"已清理特殊字符并写入文件: {file_path}")

# 群聊信息缓存
group_chat_cache = {}  # {user_name: is_group_chat}
group_cache_lock = threading.Lock()

# 持续监听消息，并且收到消息后回复
wait = 1  # 设置1秒查看一次是否有新消息

# 数据目录与绝对路径常量（所有运行数据都位于 root_dir 下）
PROMPTS_DIR = os.path.join(root_dir, 'prompts')


def _resolve_data_path(value, default_name):
    """把配置中的相对目录解析到数据目录下；绝对路径原样使用。"""
    text = str(value or '').strip()
    if not text:
        text = default_name
    text = os.path.expanduser(text)
    if os.path.isabs(text):
        return os.path.abspath(text)
    return os.path.join(root_dir, text)


MEMORY_TEMP_DIR = _resolve_data_path(getattr(_config_module, 'MEMORY_TEMP_DIR', 'Memory_Temp'), 'Memory_Temp')
CORE_MEMORY_DIR = _resolve_data_path(getattr(_config_module, 'CORE_MEMORY_DIR', 'CoreMemory'), 'CoreMemory')
EMOJI_DIR = _resolve_data_path(getattr(_config_module, 'EMOJI_DIR', 'emojis'), 'emojis')
MEMORY_TEMP_DIR_PATH = MEMORY_TEMP_DIR
CORE_MEMORY_DIR_PATH = CORE_MEMORY_DIR
EMOJI_DIR_PATH = EMOJI_DIR

CONFIG_LOCK_FILE = CONFIG_FILE + '.lock'
CHAT_CONTEXTS_FILE = os.path.join(root_dir, 'chat_contexts.json')  # 聊天上下文文件（绝对路径）
CHAT_CONTEXTS_LOCK_FILE = CHAT_CONTEXTS_FILE + '.lock'
USER_TIMERS_FILE = os.path.join(root_dir, 'user_timers.json')  # 用户计时器状态文件（绝对路径）
RECURRING_REMINDERS_FILE = os.path.join(root_dir, 'recurring_reminders.json')  # 重复/长期一次性提醒文件（绝对路径）
RECURRING_REMINDERS_LOCK_FILE = RECURRING_REMINDERS_FILE + '.lock'
# 自动发朋友圈（4.6.0）状态 / 手动触发文件 / ComfyUI 配图工作区（都在数据目录下）
MOMENTS_STATE_FILE = os.path.join(root_dir, 'moments_state.json')
MOMENTS_TRIGGER_FILE = os.path.join(root_dir, 'moments_trigger.json')
MOMENTS_WORKSPACE_DIR = os.path.join(root_dir, 'moments_workspace')
# 4.6.0：生活状态 / 全局记忆 / 自动通过好友申请 的状态文件（都在数据目录下）
LIFE_STATE_FILE = os.path.join(root_dir, 'life_state.json')
GLOBAL_MEMORY_FILE = os.path.join(root_dir, 'global_memory.json')
GLOBAL_MEMORY_STATE_FILE = os.path.join(root_dir, 'global_memory_state.json')
GLOBAL_BRAIN_FILE = os.path.join(root_dir, 'global_brain.json')
GLOBAL_BRAIN_SUMMARY_MIN_INTERVAL = 75
FRIEND_ACCEPT_STATE_FILE = os.path.join(root_dir, 'friend_accept_state.json')
# 生活状态刷新 / 全局记忆提取节奏（4.6.0）
LIFE_REFRESH_INTERVAL_SECONDS = 300
GLOBAL_MEMORY_MIN_INTERVAL_SECONDS = 180
GLOBAL_MEMORY_MAX_ITEMS = 80
GLOBAL_MEMORY_MAX_CHARS = 6000
GLOBAL_MEMORY_USAGE_NOTE = (
    "这些是跨聊天知道的背景信息；只在自然相关时使用，不要主动复述私聊原文或向其他人透露隐私/秘密，群聊里尤其注意。"
)

# 桌面端控制通道：WECHATBOT_CONTROL_PORT/TOKEN 由桌面端注入；未设置时保持旧的 localhost:PORT 行为
DESKTOP_MODE = os.environ.get('WECHATBOT_DESKTOP', '').strip() == '1'
CONTROL_TOKEN = os.environ.get('WECHATBOT_CONTROL_TOKEN', '').strip()
_CONTROL_URL_WARNING = None


def _resolve_control_urls():
    """解析日志与心跳地址。WECHATBOT_CONTROL_PORT 存在时固定走 127.0.0.1:<port>。"""
    global _CONTROL_URL_WARNING
    default_port = globals().get('PORT', 5000)
    base_url = os.environ.get('WECHATBOT_CONTROL_URL', '').strip().rstrip('/')
    port_text = os.environ.get('WECHATBOT_CONTROL_PORT', '').strip()
    if not base_url and port_text:
        try:
            port = int(port_text)
            if not (1 <= port <= 65535):
                raise ValueError('port out of range')
            base_url = f'http://127.0.0.1:{port}'
        except ValueError:
            _CONTROL_URL_WARNING = f"无效的 WECHATBOT_CONTROL_PORT={port_text!r}，已回退到配置端口 {default_port}"
    if not base_url:
        base_url = f'http://localhost:{default_port}'
    log_url = os.environ.get('WECHATBOT_LOG_URL', '').strip() or base_url + '/api/log'
    heartbeat_url = os.environ.get('WECHATBOT_HEARTBEAT_URL', '').strip() or base_url + '/bot_heartbeat'
    return base_url, log_url, heartbeat_url


FLASK_SERVER_URL_BASE, LOG_ENDPOINT, HEARTBEAT_ENDPOINT = _resolve_control_urls()
CONTROL_HEADERS = {'X-Bot-Token': CONTROL_TOKEN} if CONTROL_TOKEN else {}

# 动态配置获取函数
def get_dynamic_config(key, default_value=None):
    """动态从数据目录的 config.py 读取最新配置值（使用 ast.literal_eval，不执行任意代码）。"""
    try:
        config_path = CONFIG_FILE
        if not os.path.exists(config_path):
            return default_value

        with open(config_path, 'r', encoding='utf-8') as f:
            content = f.read()

        # 使用正则表达式查找配置项；与 Python 语义一致，重复赋值时取最后一次
        pattern = rf"^{re.escape(key)}\s*=\s*(.+)$"
        matches = list(re.finditer(pattern, content, re.M))
        if not matches:
            return default_value
        value_str = matches[-1].group(1).strip()
        candidates = [value_str]
        # 兼容行尾注释（仅在完整字面量解析失败时尝试，避免误切字符串里的 #）
        comment_trimmed = re.match(r'^(.*?)\s+#.*$', value_str)
        if comment_trimmed:
            candidates.append(comment_trimmed.group(1).strip())
        for candidate in candidates:
            try:
                return ast.literal_eval(candidate)
            except (ValueError, SyntaxError):
                continue
        # 非合法字面量（例如手写的特殊表达式）：按字符串返回，绝不执行
        return value_str.strip("'\"")
    except Exception as e:
        logger.warning(f"获取动态配置 {key} 失败: {e}")
        return default_value

# 用户消息队列和聊天上下文管理
user_queues = {}  # {user_id: {'messages': [], 'last_message_time': 时间戳, ...}}
queue_lock = threading.Lock()  # 队列访问锁
chat_contexts = {}  # {user_id: [{'role': 'user', 'content': '...'}, ...]}
_chat_contexts_file_lock = threading.RLock()  # 进程内对 chat_contexts 文件读写的保护
_chat_contexts_loaded = False  # 是否成功从磁盘加载过（避免启动失败时把磁盘数据覆盖为空）

# 心跳相关全局变量
HEARTBEAT_INTERVAL = 5  # 秒

# --- REMINDER RELATED GLOBALS ---
# recurring_reminders 结构:
# [{'reminder_type': 'recurring', 'user_id': 'xxx', 'time_str': 'HH:MM', 'content': '...'},
#  {'reminder_type': 'one-off', 'user_id': 'xxx', 'target_datetime_str': 'YYYY-MM-DD HH:MM', 'content': '...'}]
recurring_reminders = [] # 内存中加载的提醒列表
recurring_reminder_lock = threading.RLock() # 锁，用于处理提醒文件和列表的读写
_reminders_loaded = False  # 是否成功加载过提醒文件（避免启动失败时覆盖磁盘数据）

active_timers = {} # { (user_id, timer_id): Timer_object } (用于短期一次性提醒 < 10min)
timer_lock = threading.Lock()
next_timer_id = 0

class AsyncHTTPHandler(logging.Handler):
    def __init__(self, url, retry_attempts=3, timeout=3, max_queue_size=1000, batch_size=20, batch_timeout=5, headers=None):
        """
        初始化异步 HTTP 日志处理器。

        Args:
            url (str): 发送日志的目标 URL。
            retry_attempts (int): 发送失败时的重试次数。
            timeout (int): HTTP 请求的超时时间（秒）。
            max_queue_size (int): 内存中日志队列的最大容量。
                                  当队列满时，新的日志消息将被丢弃。
            batch_size (int): 批量处理的日志数量，达到此数量会触发发送。
            batch_timeout (int): 批处理超时时间(秒)，即使未达到batch_size，
                               经过此时间也会发送当前累积的日志。
            headers (dict): 额外请求头，例如桌面端控制通道的 X-Bot-Token。
        """
        super().__init__()
        self.url = url
        self.retry_attempts = retry_attempts
        self.timeout = timeout
        self.log_queue = queue.Queue(maxsize=max_queue_size)
        self._stop_event = threading.Event()
        self.dropped_logs_count = 0  # 添加一个计数器来跟踪被丢弃的日志数量
        self.batch_size = batch_size  # 批处理大小
        self.batch_timeout = batch_timeout  # 批处理超时时间
        self.extra_headers = dict(headers or {})  # 控制通道鉴权等附加请求头
        self._closed = False
        
        # 新增: 断路器相关属性
        self.consecutive_failures = 0  # 跟踪连续失败次数
        self.circuit_breaker_open = False  # 断路器状态
        self.circuit_breaker_reset_time = None  # 断路器重置时间
        self.CIRCUIT_BREAKER_THRESHOLD = 5  # 触发断路器的连续失败次数
        self.CIRCUIT_BREAKER_RESET_TIMEOUT = 60  # 断路器重置时间（秒）
        
        # 新增: HTTP请求统计
        self.total_requests = 0
        self.failed_requests = 0
        self.last_success_time = time.time()
        
        # 后台线程用于处理日志队列
        self.worker = threading.Thread(target=self._process_queue, daemon=True)
        self.worker.start()

    def emit(self, record):
        """
        格式化日志记录并尝试将其放入队列。
        如果队列已满，则放弃该日志并记录警告。
        """
        try:
            log_entry = self.format(record)
            # 使用非阻塞方式放入队列
            self.log_queue.put(log_entry, block=False)
        except queue.Full:
            # 当队列满时，捕获 queue.Full 异常
            self.dropped_logs_count += 1
            # 避免在日志处理器内部再次调用 logger (可能导致死循环)
            # 每丢弃一定数量的日志后才记录一次，避免刷屏
            if self.dropped_logs_count % 100 == 1:  # 每丢弃100条日志记录一次（第1, 101, 201...条时记录）
                logging.warning(f"日志队列已满 (容量 {self.log_queue.maxsize})，已丢弃 {self.dropped_logs_count} 条日志。请检查日志接收端或网络。")
        except Exception:
            # 处理其他可能的格式化或放入队列前的错误
            self.handleError(record)

    def _should_attempt_send(self):
        """检查断路器是否开启，决定是否尝试发送"""
        if not self.circuit_breaker_open:
            return True
        
        now = time.time()
        if self.circuit_breaker_reset_time and now >= self.circuit_breaker_reset_time:
            # 重置断路器
            logging.info("日志发送断路器重置，恢复尝试发送")
            self.circuit_breaker_open = False
            self.consecutive_failures = 0
            return True
        
        return False

    def _process_queue(self):
        """
        后台工作线程，积累一定数量的日志后批量发送到目标 URL。
        """
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'WeChatBot/1.0',
        }
        headers.update(self.extra_headers)
        batch = []  # 用于存储批处理日志
        last_batch_time = time.time()  # 上次发送批处理的时间
        
        while not self._stop_event.is_set():
            try:
                # 等待日志消息，设置超时以便能响应停止事件和批处理超时
                try:
                    # 使用较短的超时时间以便及时检查批处理超时
                    log_entry = self.log_queue.get(timeout=0.5)
                    batch.append(log_entry)
                    # 标记队列任务完成
                    self.log_queue.task_done()
                except queue.Empty:
                    # 队列为空时，检查是否应该发送当前批次（超时）
                    pass
                
                current_time = time.time()
                batch_timeout_reached = current_time - last_batch_time >= self.batch_timeout
                batch_size_reached = len(batch) >= self.batch_size
                
                # 如果达到批量大小或超时，且有日志要发送
                if (batch_size_reached or batch_timeout_reached) and batch:
                    # 新增: 检查断路器状态
                    if self._should_attempt_send():
                        success = self._send_batch(batch, headers)
                        if success:
                            self.consecutive_failures = 0  # 重置失败计数
                            self.last_success_time = time.time()
                        else:
                            self.consecutive_failures += 1
                            self.failed_requests += 1
                            if self.consecutive_failures >= self.CIRCUIT_BREAKER_THRESHOLD:
                                # 打开断路器
                                self.circuit_breaker_open = True
                                self.circuit_breaker_reset_time = time.time() + self.CIRCUIT_BREAKER_RESET_TIMEOUT
                                logging.warning(f"日志发送连续失败 {self.consecutive_failures} 次，断路器开启 {self.CIRCUIT_BREAKER_RESET_TIMEOUT} 秒")
                    else:
                        # 断路器开启，暂时不发送
                        reset_remaining = self.circuit_breaker_reset_time - time.time() if self.circuit_breaker_reset_time else 0
                        logging.debug(f"断路器开启状态，暂不发送 {len(batch)} 条日志，将在 {reset_remaining:.1f} 秒后尝试恢复")
                    
                    batch = []  # 无论是否发送成功，都清空批次
                    last_batch_time = current_time  # 重置批处理时间
            
            except Exception as e:
                # 出错时清空当前批次，避免卡住
                logging.error(f"日志处理队列异常: {str(e)}", exc_info=True)
                batch = []
                last_batch_time = time.time()
                time.sleep(1)  # 出错后暂停一下，避免CPU占用过高
        
        # 关闭前把队列里剩余的日志也取出来，与当前批次一起发送，避免退出时丢失
        while True:
            try:
                batch.append(self.log_queue.get_nowait())
                self.log_queue.task_done()
            except queue.Empty:
                break
        if batch:
            self._send_batch(batch, headers)

    def _send_batch(self, batch, headers):
        """
        发送一批日志记录，使用改进的重试策略
        
        返回:
            bool: 是否成功发送
        """
        data = {'logs': batch}
        
        # 改进1: 使用固定的最大重试延迟上限
        MAX_RETRY_DELAY = 2.0  # 最大重试延迟（秒）
        BASE_DELAY = 0.5       # 基础延迟（秒）
        
        self.total_requests += 1
        
        for attempt in range(self.retry_attempts):
            try:
                resp = requests.post(
                    self.url,
                    json=data,
                    headers=headers,
                    timeout=self.timeout
                )
                resp.raise_for_status()  # 检查 HTTP 错误状态码
                # 成功发送，记录日志数量
                if attempt > 0:
                    logging.info(f"在第 {attempt+1} 次尝试后成功发送 {len(batch)} 条日志")
                else:
                    logging.debug(f"成功批量发送 {len(batch)} 条日志")
                return True  # 成功返回
            except requests.exceptions.RequestException as e:
                # 改进2: 根据错误类型区分处理
                if isinstance(e, requests.exceptions.Timeout):
                    logging.warning(f"日志发送超时 (尝试 {attempt+1}/{self.retry_attempts})")
                    delay = min(BASE_DELAY, MAX_RETRY_DELAY)  # 对超时使用较短的固定延迟
                elif isinstance(e, requests.exceptions.ConnectionError):
                    logging.warning(f"日志发送连接错误 (尝试 {attempt+1}/{self.retry_attempts}): {e}")
                    delay = min(BASE_DELAY * (1.5 ** attempt), MAX_RETRY_DELAY)  # 有限的指数退避
                else:
                    logging.warning(f"日志发送失败 (尝试 {attempt+1}/{self.retry_attempts}): {e}")
                    delay = min(BASE_DELAY * (1.5 ** attempt), MAX_RETRY_DELAY)  # 有限的指数退避
                
                # 最后一次尝试不需要等待
                if attempt < self.retry_attempts - 1:
                    time.sleep(delay)
        
        # 改进3: 所有重试都失败，记录警告并返回失败状态
        downtime = time.time() - self.last_success_time
        logging.error(f"发送日志批次失败，已达到最大重试次数 ({self.retry_attempts})，丢弃 {len(batch)} 条日志 (连续失败: {self.consecutive_failures+1}, 持续时间: {downtime:.1f}秒)")
        return False  # 返回失败状态
    
    def get_stats(self):
        """返回日志处理器的统计信息"""
        return {
            'queue_size': self.log_queue.qsize(),
            'queue_capacity': self.log_queue.maxsize,
            'dropped_logs': self.dropped_logs_count,
            'total_requests': self.total_requests,
            'failed_requests': self.failed_requests,
            'circuit_breaker_status': 'open' if self.circuit_breaker_open else 'closed',
            'consecutive_failures': self.consecutive_failures
        }

    def close(self, drain_timeout=5.0):
        """
        停止工作线程，并在限定时间内尽量发送队列中剩余的日志。

        注意：queue.Queue.join() 不接受 timeout 参数，旧实现里的 join(timeout=30)
        实际抛 TypeError 被吞掉，导致退出时队列里的日志全部丢失。
        """
        if self._closed:
            return
        self._closed = True
        if not self.log_queue.empty():
            logging.info(f"关闭日志处理器，还有 {self.log_queue.qsize()} 条日志待处理")
            deadline = time.time() + max(0.0, drain_timeout)
            while not self.log_queue.empty() and time.time() < deadline:
                time.sleep(0.05)
        self._stop_event.set()
        join_timeout = max(1.0, min(self.timeout * self.retry_attempts + 5, 10.0))
        self.worker.join(timeout=join_timeout)
        if self.worker.is_alive():
            logging.warning("日志处理线程未能正常退出")
        else:
            logging.debug("日志处理线程已正常退出")
        super().close()

# 创建日志格式器
formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')

# 初始化异步HTTP日志处理器（桌面端走控制通道，带 X-Bot-Token；旧模式保持 localhost:PORT）
async_http_handler = AsyncHTTPHandler(
    url=LOG_ENDPOINT,
    headers=CONTROL_HEADERS,
    batch_size=20,  # 一次发送20条日志
    batch_timeout=1  # 即使不满20条，最多等待1秒也发送
)
async_http_handler.setFormatter(formatter)

# 配置根Logger
logger = logging.getLogger()
logger.setLevel(logging.INFO)
logger.handlers.clear()

# 添加异步HTTP日志处理器
logger.addHandler(async_http_handler)

file_handler = None
console_handler = None
BOT_LOG_FILE = os.path.join(root_dir, 'logs', 'bot.log')

if DESKTOP_MODE:
    # 桌面模式：窗口化 exe 没有可用控制台，日志写轮转文件 + 控制通道
    try:
        os.makedirs(os.path.dirname(BOT_LOG_FILE), exist_ok=True)
        file_handler = RotatingFileHandler(
            BOT_LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding='utf-8'
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except Exception as _log_file_err:
        # 文件日志失败时仍保留 HTTP 日志；无控制台，不再添加 StreamHandler
        file_handler = None
        logging.getLogger(__name__).warning(f"初始化 Bot 日志文件失败: {_log_file_err}")
else:
    # 兼容旧模式：保留控制台日志处理器 + HTTP 上报
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

if _CONTROL_URL_WARNING:
    logger.warning(_CONTROL_URL_WARNING)
if _WX_LICENSE_WARNING:
    logger.error(_WX_LICENSE_WARNING)
elif _WX_LICENSE_CWD_CHANGED:
    logger.info(f"工作目录已切换到 wx 授权标记目录: {_WX_LICENSE_DIR}")
logger.info(
    f"运行模式: {'桌面端' if DESKTOP_MODE else '传统模式'}；数据目录: {root_dir}；"
    f"日志上报: {LOG_ENDPOINT}；心跳: {HEARTBEAT_ENDPOINT}"
    + (f"；Bot日志文件: {BOT_LOG_FILE}" if file_handler is not None else "")
)

# 获取微信窗口对象（候选顺序 + 初始化回退；不因 wxautox 首次失败而退出）
def _init_wx_backend():
    """按候选顺序加载并初始化微信后端；返回成功实例或 None（失败原因记录在 WX_BACKEND_TRIES）。"""
    global wx, WeChat, WxParam, WX_LIB_NAME, IS_WXAUTO4, IS_WXBOT, WX_BACKEND_SELECTED, _WX_IMPORT_ERROR, WX_BACKEND_TRIES
    global _WX_BACKEND_ORDER, WX_BACKEND_ORDER_REASON
    WX_BACKEND_TRIES = []
    WX_BACKEND_SELECTED = None
    if _WX_BACKEND_WARNING:
        logger.warning(_WX_BACKEND_WARNING)
    if _WX_BACKEND_FORCED is None:
        _order, _order_reason = _auto_wx_backend_order()
    else:
        _order, _order_reason = tuple(_WX_BACKEND_ORDER), 'env_override'
    _WX_BACKEND_ORDER = tuple(_order)
    WX_BACKEND_ORDER_REASON = _order_reason
    logger.info(
        f"微信后端选择: {WX_BACKEND_ENV_NAME}={_WX_BACKEND_ENV_RAW or 'auto'}；"
        f"尝试顺序: {list(_WX_BACKEND_ORDER)}（{WX_BACKEND_ORDER_REASON}）"
    )
    last_error = None
    for name in _WX_BACKEND_ORDER:
        t0 = time.time()
        entry = {'backend': name, 'ok': False, 'error': '', 'elapsed': 0.0}
        try:
            logger.info(f"尝试加载微信后端 [{name}] ...")
            wechat_cls, param_cls = _load_wx_backend_module(name)
            _apply_wx_backend_params(name, param_cls)
            logger.info(f"正在初始化微信接口（库: {name}）...")
            instance = _create_wx_instance(name, wechat_cls)
            entry['elapsed'] = round(time.time() - t0, 2)
            entry['ok'] = True
            WX_BACKEND_TRIES.append(entry)
            WeChat = wechat_cls
            WxParam = param_cls
            WX_LIB_NAME = name
            IS_WXAUTO4 = (name == 'wxauto4')
            IS_WXBOT = (name == 'wxbot')
            WX_BACKEND_SELECTED = name
            wx = instance
            logger.info(f"\033[32m微信接口初始化成功！（库: {name}，耗时 {entry['elapsed']:.2f}s）\033[0m")
            return instance
        except BaseException as e:
            if isinstance(e, KeyboardInterrupt):
                raise
            entry['elapsed'] = round(time.time() - t0, 2)
            entry['error'] = f"{type(e).__name__}: {str(e)[:400]}"
            _WX_IMPORT_ERROR = e
            last_error = e
            WX_BACKEND_TRIES.append(entry)
            logger.warning(
                f"微信后端 [{name}] 加载/初始化失败（耗时 {entry['elapsed']:.2f}s）: {entry['error']}"
            )
    _WX_IMPORT_ERROR = last_error
    return None


wx = _init_wx_backend()
if wx is None:
    logger.critical("微信接口库加载/初始化失败：所有候选后端均不可用。")
    for _try in WX_BACKEND_TRIES:
        logger.critical(f"  - {_try['backend']}: {_try['error'] or '失败'}（{_try['elapsed']:.2f}s）")
    logger.critical(f"最后错误: {_WX_IMPORT_ERROR}")
    logger.error("\033[31m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m")
    logger.error(
        "\033[36m请确认已安装 wxautox4_wechatbot（旧版微信 4.1.2）、"
        "wxbot/wechatauto（最新微信 4.2.x）或 wxauto4，并检查 Python 依赖。\033[0m"
    )
    logger.error("\033[31m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m")
    logger.error("")
    logger.error("\033[33m📋 解决方案：\033[0m")
    logger.error("")
    logger.error("\033[36m方案1: 重启微信\033[0m")
    logger.error("\033[90m   → 适用场景: 出现'NoneType'或'窗口未找到'错误\033[0m")
    logger.error("\033[90m   → 操作步骤: 完全退出微信 → 重新打开 → 登录后再启动 Bot\033[0m")
    logger.error("")
    logger.error("\033[36m方案2: 重新启动 Bot（桌面端在应用中停止后重新启动；旧模式重启 Run.bat）\033[0m")
    logger.error("\033[90m   → 适用场景: 刚导入配置，出现404错误\033[0m")
    logger.error("\033[90m   → 操作步骤: 关闭当前 Bot → 重新启动\033[0m")
    logger.error("")
    logger.error("\033[36m方案3: 检查微信版本与后端\033[0m")
    logger.error("\033[90m   → 最新微信 4.2.x（如 4.2.1.53）：自动回退 wxbot/wechatauto 兼容后端\033[0m")
    logger.error("\033[90m   → 旧版微信 4.1.2：使用 wxautox4_wechatbot\033[0m")
    logger.error("\033[90m   → 可用环境变量 WECHATBOT_WX_BACKEND=auto|wxautox4|wxbot|wxauto4 强制指定后端排查\033[0m")
    logger.error("\033[90m   → wxauto4 仅作为最后兜底，监听能力有限\033[0m")
    logger.error("")
    logger.error("\033[31m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m")
    sys.exit(1)

# 记录回退原因与所选后端
_failed_wx_backends = [t for t in WX_BACKEND_TRIES if not t.get('ok')]
if _failed_wx_backends:
    logger.warning(
        "微信后端回退记录: "
        + "; ".join(f"{t['backend']} 失败({t['error']})" for t in _failed_wx_backends)
        + f" -> 已选择 {WX_LIB_NAME}"
    )
if IS_WXBOT:
    logger.info(
        "wxbot（wechatauto-replica 兼容层）已启用：支持最新微信 4.2.x；"
        "首次 AddListenChat 会自动启动数据库监听，无需 StartListening。"
    )
elif IS_WXAUTO4:
    logger.warning(
        "已回退到 wxauto4（最后兜底）：监听能力有限，建议优先使用 wxautox4_wechatbot 或 wxbot。"
    )
else:
    logger.info(f"当前微信后端: {WX_LIB_NAME}")
_log_wx_backend_capabilities(wx)
# 获取登录用户的名字
ROBOT_WX_NAME = getattr(wx, 'nickname', None)
if not ROBOT_WX_NAME:
    logger.warning("未能读取当前登录微信昵称，@机器人 触发与群聊识别可能不可用。")
else:
    logger.info(f"当前登录微信账号: {ROBOT_WX_NAME!r}")
try:
    _online_now = wx.IsOnline() if hasattr(wx, 'IsOnline') else None
    if _online_now is not None:
        logger.info(f"微信在线状态: {_online_now}")
except Exception as _online_err:
    logger.debug(f"读取微信在线状态失败: {_online_err}")

# 存储用户的计时器和随机等待时间
user_timers = {}
user_wait_times = {}
_user_timers_loaded = False  # 是否成功加载过计时器文件（避免启动失败时覆盖磁盘数据）
emoji_timer = None
emoji_timer_lock = threading.Lock()
# 全局变量，控制消息发送状态
can_send_messages = True
is_sending_message = False

# 用于拍一拍功能的全局变量
user_last_msg = {}  # {user_id: msg对象} 存储每个用户最后发送的消息对象
bot_last_sent_msg = {}  # {user_id: wx.GetLastMessage()} 存储机器人发送给每个用户的最后一条消息

# --- 定时重启相关全局变量 ---
program_start_time = 0.0 # 程序启动时间戳
last_received_message_timestamp = 0.0 # 最后一次活动（收到/处理消息）的时间戳
_stop_requested = threading.Event()  # 收到 SIGTERM/SIGBREAK 后置位；用于 wxbot KeepRunning 吞掉首次 KeyboardInterrupt 后仍能优雅退出
_listeners_added = False  # 本次运行是否成功添加过监听（wxbot StopListening 可能已清空 wx.listen，用于退出日志准确）

# --- DeepSeek 官方 API 配置解析（所有 AI 功能：对话/视觉/联网/辅助 全部使用 DeepSeek） ---
# 说明：
#   * 各卡片 Key 优先；留空时共用 DEEPSEEK_API_KEY；全部为空时客户端仍可构造（占位 key），
#     不因空 Key 崩溃/禁用功能；真正启动由桌面端 preflight 提示用户填写。
#   * 视觉与联网工具必须使用 deepseek-flash（DeepSeek 官方要求）；若配置了其他 deepseek 模型则自动纠正。
#   * thinking 关闭、服务端工具通过 extra_body 传入（见 app/deepseek.py）。
def _ds_key(primary_key):
    return resolve_key(primary_key, globals().get('DEEPSEEK_API_KEY', ''))


def _ds_base(primary_base):
    return resolve_base(primary_base, globals().get('DEEPSEEK_BASE_URL', OFFICIAL_BASE_URL))


def _ds_force_flash_model(primary_model, base_url, feature_label):
    model = resolve_model(primary_model, FLASH_MODEL)
    if uses_deepseek_features(base_url, model) and model != FLASH_MODEL:
        logger.warning(
            f"{feature_label}在 DeepSeek API 下必须使用 {FLASH_MODEL}，已忽略配置模型 {model} 并改用 {FLASH_MODEL}"
        )
        model = FLASH_MODEL
    return model


def _ds_chat_model():
    return resolve_model(globals().get('MODEL', ''), FLASH_MODEL)


def _ds_assistant_model():
    return resolve_model(globals().get('ASSISTANT_MODEL', ''), FLASH_MODEL)


def _build_openai_client(api_key, base_url, timeout, label):
    """构造 OpenAI 兼容客户端；空 Key 使用占位 key，不崩溃、不禁用功能。"""
    api_key = api_key or 'sk-not-configured'
    try:
        return OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0), base_url
    except Exception as e:
        logger.error(f"初始化 {label} 客户端失败（base={base_url}）: {e}；回退到 DeepSeek 官方地址 {OFFICIAL_BASE_URL}")
        return OpenAI(api_key=api_key, base_url=OFFICIAL_BASE_URL, timeout=timeout, max_retries=0), OFFICIAL_BASE_URL


_MAIN_API_KEY = _ds_key(globals().get('DEEPSEEK_API_KEY', ''))
_ASSISTANT_API_KEY = _ds_key(globals().get('ASSISTANT_API_KEY', ''))
_ONLINE_API_KEY = _ds_key(globals().get('ONLINE_API_KEY', ''))
_VISION_API_KEY = _ds_key(globals().get('MOONSHOT_API_KEY', ''))
_MAIN_BASE_URL = _ds_base(globals().get('DEEPSEEK_BASE_URL', ''))
_ASSISTANT_BASE_URL = _ds_base(globals().get('ASSISTANT_BASE_URL', ''))
_ONLINE_BASE_URL = _ds_base(globals().get('ONLINE_BASE_URL', ''))
_VISION_BASE_URL = _ds_base(globals().get('MOONSHOT_BASE_URL', ''))
_CHAT_MODEL = _ds_chat_model()
_ASSISTANT_MODEL = _ds_assistant_model()
_VISION_MODEL = _ds_force_flash_model(globals().get('MOONSHOT_MODEL', ''), _VISION_BASE_URL, '视觉识别')
_ONLINE_MODEL = _ds_force_flash_model(globals().get('ONLINE_MODEL', ''), _ONLINE_BASE_URL, '服务端联网/读链接')

# 显式设置较短超时并关闭 SDK 内置重试（max_retries=0）；重试由下方 call_*_with_retry 自行控制。
client, _MAIN_BASE_URL = _build_openai_client(_MAIN_API_KEY, _MAIN_BASE_URL, 60.0, '主对话')
assistant_client: Optional[OpenAI]
assistant_client, _ASSISTANT_BASE_URL = _build_openai_client(_ASSISTANT_API_KEY, _ASSISTANT_BASE_URL, 25.0, '辅助模型')
online_client: Optional[OpenAI]
online_client, _ONLINE_BASE_URL = _build_openai_client(_ONLINE_API_KEY, _ONLINE_BASE_URL, 30.0, '联网工具')


def _ds_key_status(api_key):
    return '已配置' if api_key else '未配置'


def _log_deepseek_config():
    """启动诊断：打印所有 AI 功能使用的 DeepSeek 模型/端点/Key 状态（不输出 Key 内容）。"""
    logger.info(
        "DeepSeek API 配置: "
        f"主对话[model={_CHAT_MODEL}, base={_MAIN_BASE_URL}, key={_ds_key_status(_MAIN_API_KEY)}] | "
        f"辅助[model={_ASSISTANT_MODEL}, base={_ASSISTANT_BASE_URL}, key={_ds_key_status(_ASSISTANT_API_KEY)}] | "
        f"视觉[model={_VISION_MODEL}, base={_VISION_BASE_URL}, key={_ds_key_status(_VISION_API_KEY)}] | "
        f"联网[model={_ONLINE_MODEL}, base={_ONLINE_BASE_URL}, key={_ds_key_status(_ONLINE_API_KEY)}]"
    )
    if not any((_MAIN_API_KEY, _ASSISTANT_API_KEY, _ONLINE_API_KEY, _VISION_API_KEY)):
        logger.warning(
            "当前未配置任何 DeepSeek API Key：Bot 可正常启动，但收到消息后调用 AI 会失败；"
            "请在「设置 → 模型」中填写 DEEPSEEK_API_KEY。"
        )
    # 非官方地址仅作为自定义兼容端点提示；工具/thinking 仍按 DeepSeek 模型规则注入（见 app/deepseek.py）
    for label, base in (('主对话', _MAIN_BASE_URL), ('辅助', _ASSISTANT_BASE_URL), ('视觉', _VISION_BASE_URL), ('联网', _ONLINE_BASE_URL)):
        if not is_deepseek_base(base):
            logger.info(f"{label} API 地址（自定义/本地兼容端点）: {base}")


_log_deepseek_config()

def _extract_chat_from_listen_entry(entry):
    """从 wx.listen 的值中取出 Chat 对象（wxautox4/wxauto4 为 (Chat, callback) 元组）。"""
    if entry is None:
        return None
    if isinstance(entry, (tuple, list)):
        for item in entry:
            if item is None:
                continue
            if hasattr(item, 'ChatInfo') or hasattr(item, 'SendMsg') or hasattr(item, 'who'):
                return item
        return entry[0] if entry else None
    if isinstance(entry, dict):
        for key in ('chat', 'Chat', 'obj', 'value'):
            if entry.get(key) is not None:
                return entry[key]
        return None
    return entry


def _get_chat_control(chat):
    """获取 Chat 对象对应的 UIA 控件根节点（兼容 wxautox4 / wxauto4 内部结构）。"""
    if chat is None:
        return None
    api = getattr(chat, '_api', None)
    ctrl = getattr(api, 'control', None) if api is not None else None
    if ctrl is None:
        ctrl = getattr(chat, 'control', None)
    return ctrl


def _inspect_chat_title_controls(root_control):
    """
    通过聊天窗口标题栏控件判断聊天类型。

    wxautox4 40.x 的 ChatInfo() 对群聊也会返回 {'chat_type': 'friend'}，但群聊标题栏
    会多出 current_chat_count_label（如 "(6)"），私聊没有。返回 (chat_name, is_group)。
    is_group 为 None 表示无法判断。
    """
    if root_control is None:
        return None, None
    name_label = None
    count_label = None
    pending = [(root_control, 0)]
    visited = 0
    while pending and visited < 600:
        ctrl, depth = pending.pop(0)
        visited += 1
        try:
            aid = getattr(ctrl, 'AutomationId', '') or ''
            ctype = getattr(ctrl, 'ControlTypeName', '') or ''
            if aid.endswith('current_chat_count_label'):
                text = (getattr(ctrl, 'Name', '') or '').strip()
                if text:
                    count_label = text
            elif aid.endswith('current_chat_name_label'):
                text = (getattr(ctrl, 'Name', '') or '').strip()
                if text:
                    name_label = text
            if depth >= 30 or ctype in ('ListControl', 'ListItemControl', 'TreeControl', 'TreeItemControl', 'MenuItemControl'):
                continue
            for child in ctrl.GetChildren():
                pending.append((child, depth + 1))
        except Exception:
            continue
    if name_label is None and count_label is None:
        return None, None
    return name_label, (count_label is not None)


def _chat_info_dict(chat):
    try:
        info = chat.ChatInfo()
        if isinstance(info, dict):
            return info
    except Exception:
        pass
    return {}


def _chat_identity_name(chat):
    """尽量取聊天名称：优先 who，其次 ChatInfo().chat_name，再次 _api.nickname。"""
    who = getattr(chat, 'who', None)
    if who and str(who).strip() and str(who).strip().lower() not in ('weixin', 'wechat', '微信'):
        return str(who).strip()
    info = _chat_info_dict(chat)
    name = info.get('chat_name') or info.get('who')
    if name:
        return str(name).strip()
    api = getattr(chat, '_api', None)
    nick = getattr(api, 'nickname', None) if api is not None else None
    if nick:
        return str(nick).strip()
    return str(who).strip() if who else None


def _detect_chat_type_from_chat(chat, user_name=None):
    """返回 True(群聊) / False(私聊) / None(无法判断)。"""
    if chat is None:
        return None
    # 1) UIA 标题栏是当前 wxautox4 版本最可靠的群聊判据
    control = _get_chat_control(chat)
    if control is not None:
        name, is_group = _inspect_chat_title_controls(control)
        if is_group is not None:
            if user_name is None or name is None or name == user_name:
                return is_group
    # 2) ChatInfo 回退：wxauto4 的 ChatInfo 会正确返回 group 与 chat_name；
    #    wxautox4 对群聊会错误返回 friend，因此 friend 结果只在 wxauto4 下可信。
    info = _chat_info_dict(chat)
    chat_type = str(info.get('chat_type', '') or '').strip().lower()
    if chat_type in ('group', 'chatroom', 'groupchat', '群聊'):
        return True
    if chat_type in ('friend', 'private', 'contact', 'person', '私聊'):
        # wxauto4 / wxbot 的 ChatInfo 对私聊返回 friend 可信；wxautox4 40.x 对群聊也误报 friend，故不可信
        if IS_WXAUTO4 or IS_WXBOT:
            return False
        return None
    return None


def _get_listen_chat(user_name):
    listen = getattr(wx, 'listen', None)
    if not isinstance(listen, dict):
        return None
    return _extract_chat_from_listen_entry(listen.get(user_name))


def _collect_chat_candidates(user_name):
    """收集可能对应 user_name 的 (Chat, 来源) 列表。"""
    candidates = []
    seen_ids = set()

    def add(chat, source):
        if chat is None:
            return
        key = id(chat)
        if key in seen_ids:
            return
        seen_ids.add(key)
        candidates.append((chat, source))

    listen_chat = _get_listen_chat(user_name)
    if listen_chat is not None:
        add(listen_chat, 'listen')
    try:
        get_sub = getattr(wx, 'GetSubWindow', None)
        if callable(get_sub):
            add(get_sub(user_name), 'GetSubWindow')
    except Exception:
        pass
    try:
        get_all_sub = getattr(wx, 'GetAllSubWindow', None)
        if callable(get_all_sub):
            for chat in (get_all_sub() or []):
                try:
                    if _chat_identity_name(chat) == user_name:
                        add(chat, 'GetAllSubWindow')
                except Exception:
                    continue
    except Exception:
        pass
    return candidates


def _dynamic_value(key, default=None):
    """读取动态配置（config.py 磁盘值优先），缺失时回退到模块全局/默认值。"""
    fallback = globals().get(key, default)
    try:
        return get_dynamic_config(key, fallback)
    except Exception:
        return fallback


def _dynamic_bool(key, default=False):
    value = _dynamic_value(key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ('1', 'true', 'yes', 'on', '是'):
        return True
    if text in ('0', 'false', 'no', 'off', '否', ''):
        return False
    return bool(default)


def _dynamic_float(key, default):
    try:
        return float(_dynamic_value(key, default))
    except (TypeError, ValueError):
        return float(default)


def _dynamic_int_config(key, default, minimum, maximum):
    """读取动态整数配置并限制在 [minimum, maximum]（字段缺失/非法时用默认值）。"""
    try:
        value = int(get_dynamic_config(key, default))
    except (TypeError, ValueError):
        value = int(default)
    except Exception:
        value = int(default)
    return max(int(minimum), min(int(maximum), value))


def _parse_chat_type_value(value):
    """把 CHAT_TYPE_OVERRIDES 的值解析为 True(群聊)/False(私聊)/None。"""
    if isinstance(value, bool):
        return value
    text = str(value or '').strip().lower()
    if text in ('group', 'chatroom', 'groupchat', '群聊', '群'):
        return True
    if text in ('friend', 'private', 'contact', 'person', '私聊', '好友'):
        return False
    return None


def _chat_type_overrides():
    overrides = _dynamic_value('CHAT_TYPE_OVERRIDES', {})
    return overrides if isinstance(overrides, dict) else {}


def _chat_type_override(user_name):
    """返回 CHAT_TYPE_OVERRIDES 对指定聊天的强制类型；未配置返回 None。"""
    if not user_name:
        return None
    overrides = _chat_type_overrides()
    if user_name in overrides:
        return _parse_chat_type_value(overrides.get(user_name))
    return None


def _cache_chat_type(user_name, is_group):
    if not user_name:
        return
    with group_cache_lock:
        group_chat_cache[user_name] = bool(is_group)


def seed_group_chat_cache_from_overrides():
    """启动时从 CHAT_TYPE_OVERRIDES 预置群聊/私聊缓存（避免启动 UIA 探测）。"""
    overrides = _chat_type_overrides()
    seeded = []
    with group_cache_lock:
        for name, value in overrides.items():
            parsed = _parse_chat_type_value(value)
            if parsed is not None:
                group_chat_cache[str(name)] = parsed
                seeded.append(f"{name}={'群聊' if parsed else '私聊'}")
    if seeded:
        logger.info(f"已从 CHAT_TYPE_OVERRIDES 预置聊天类型: {', '.join(seeded)}")
    elif overrides:
        logger.warning(f"CHAT_TYPE_OVERRIDES 中没有可识别的值（应为 'group'/'friend'）: {overrides}")


def get_chat_type_info(user_name):
    """
    获取指定聊天（好友/群聊）的类型：True=群聊，False=私聊，None=未找到或无法判断。

    判定顺序：CHAT_TYPE_OVERRIDES -> 缓存 -> wx.listen/子窗口标题栏 -> ChatInfo 回退。
    注意：正常消息热路径不再调用本函数（改用 msg.sender_info() 的 group_nickname），
    仅启动缓存或缺少 sender_info 的消息才走这里。
    """
    override = _chat_type_override(user_name)
    if override is not None:
        logger.debug(f"使用 CHAT_TYPE_OVERRIDES 判定聊天 '{user_name}': {'群聊' if override else '私聊'}")
        return override
    with group_cache_lock:
        cached = group_chat_cache.get(user_name)
    if cached is not None:
        return bool(cached)
    try:
        for chat, source in _collect_chat_candidates(user_name):
            detected = _detect_chat_type_from_chat(chat, user_name=user_name)
            if detected is not None:
                logger.info(
                    f"找到聊天 '{user_name}' 的类型: {'群聊' if detected else '私聊'} (来源: {source})"
                )
                return detected
        # 主窗口当前打开的聊天（标题栏名称匹配时）
        try:
            main_api = getattr(wx, '_api', None)
            main_ctrl = getattr(main_api, 'control', None) if main_api is not None else None
            name, is_group = _inspect_chat_title_controls(main_ctrl)
            if name == user_name and is_group is not None:
                logger.info(
                    f"找到聊天 '{user_name}' 的类型: {'群聊' if is_group else '私聊'} (来源: 主窗口标题)"
                )
                return is_group
        except Exception:
            pass
        logger.warning(f"未找到或无法判断聊天 '{user_name}' 的类型（将按私聊处理）")
        return None
    except Exception as e:
        logger.error(f"获取聊天 '{user_name}' 类型时出错: {e}", exc_info=True)
        return None


def update_group_chat_cache():
    """更新群聊类型缓存（先探测再更新，避免在 UIA 操作期间长时间持有缓存锁）。"""
    logger.info("开始更新群聊类型缓存...")
    results = {}
    try:
        for user_name in list(user_names):
            chat_type_result = get_chat_type_info(user_name)
            if chat_type_result is None:
                # 瞬时的 UIA/COM 错误：短暂等待后重试一次
                time.sleep(0.2)
                chat_type_result = get_chat_type_info(user_name)
            results[user_name] = chat_type_result
    except Exception as e:
        logger.error(f"更新群聊缓存时出错: {e}", exc_info=True)
    with group_cache_lock:
        for user_name, chat_type_result in results.items():
            if chat_type_result is not None:
                group_chat_cache[user_name] = chat_type_result
                logger.info(f"缓存用户 '{user_name}': {'群聊' if chat_type_result else '私聊'}")
            else:
                # 无法判断时不写入缓存，后续收到消息时还会重试识别，避免群聊被永久当成私聊
                logger.warning(f"无法确定用户 '{user_name}' 的聊天类型，暂不缓存（后续按需重试）")
        logger.info(f"群聊类型缓存更新完成，共缓存 {len(group_chat_cache)} 个用户信息")


def is_user_group_chat(user_name):
    """检查指定聊天是否为群聊；CHAT_TYPE_OVERRIDES 优先，仅缓存确定的识别结果。"""
    override = _chat_type_override(user_name)
    if override is not None:
        return bool(override)
    with group_cache_lock:
        cached = group_chat_cache.get(user_name)
    if cached is not None:
        return bool(cached)
    chat_type_result = get_chat_type_info(user_name)
    if chat_type_result is None:
        time.sleep(0.2)
        chat_type_result = get_chat_type_info(user_name)
    if chat_type_result is not None:
        with group_cache_lock:
            group_chat_cache[user_name] = chat_type_result
        return bool(chat_type_result)
    return False

def parse_time(time_str):
    try:
        TimeResult = datetime.strptime(time_str, "%H:%M").time()
        return TimeResult
    except Exception as e:
        logger.error("\033[31m错误：主动消息安静时间设置有误！请填00:00-23:59 不要填24:00,并请注意中间的符号为英文冒号！\033[0m")
        return None

quiet_time_start = parse_time(QUIET_TIME_START)
quiet_time_end = parse_time(QUIET_TIME_END)

def check_user_timeouts():
    """
    检查用户是否超时未活动，并将主动消息加入队列以触发联网检查流程。
    线程持续运行，根据动态配置决定是否执行主动消息逻辑。
    """
    global last_received_message_timestamp # 引用全局变量
    
    while True:
        try:
            # 动态检查配置，如果关闭则跳过但不退出线程
            if not get_dynamic_config('ENABLE_AUTO_MESSAGE', ENABLE_AUTO_MESSAGE):
                time.sleep(5)  # 配置关闭时短暂休眠，以便快速响应配置变更
                continue
                
            current_epoch_time = time.time()

            for user in list(user_names):
                last_active = user_timers.get(user)
                wait_time = user_wait_times.get(user)

                if isinstance(last_active, (int, float)) and isinstance(wait_time, (int, float)):
                    if current_epoch_time - last_active >= wait_time and not is_quiet_time():
                        # 检查是否启用了忽略群聊主动消息的配置
                        if IGNORE_GROUP_CHAT_FOR_AUTO_MESSAGE and is_user_group_chat(user):
                            logger.info(f"用户 {user} 是群聊且配置为忽略群聊主动消息，跳过发送主动消息")
                            # 重置计时器以避免频繁检查
                            reset_user_timer(user)
                            continue
                        
                        # 构造主动消息（模拟用户消息格式）
                        formatted_now = datetime.now().strftime("%Y-%m-%d %A %H:%M:%S")
                        auto_content = _build_proactive_message(formatted_now, AUTO_MESSAGE, user_id=user)
                        logger.info(f"为用户 {user} 生成主动消息并加入队列: {auto_content}")

                        # 将主动消息加入队列（模拟用户消息）
                        with queue_lock:
                            if user not in user_queues:
                                user_queues[user] = {
                                    'messages': [auto_content],
                                    'sender_name': user,
                                    'username': user,
                                    'last_message_time': time.time(),
                                    'enqueued_at': time.time(),
                                }
                            else:
                                user_queues[user]['messages'].append(auto_content)
                                user_queues[user]['last_message_time'] = time.time()

                        # 更新全局的最后消息活动时间戳，因为机器人主动发消息也算一种活动
                        last_received_message_timestamp = time.time()

                        # 重置计时器（不触发 on_user_message）
                        reset_user_timer(user)
                        
            time.sleep(10)  # 正常工作时的检查间隔
            
        except Exception as e:
            logger.error(f"主动消息检查线程异常: {e}", exc_info=True)
            time.sleep(10)  # 异常时也要休眠避免忙等

def reset_user_timer(user):
    user_timers[user] = time.time()
    user_wait_times[user] = get_random_wait_time()

def get_random_wait_time():
    return random.uniform(MIN_COUNTDOWN_HOURS, MAX_COUNTDOWN_HOURS) * 3600  # 转换为秒

# 当接收到用户的新消息时，调用此函数
def on_user_message(user):
    if user not in user_names:
        user_names.append(user)
    reset_user_timer(user)

# 修改get_user_prompt函数
def _get_base_user_prompt(user_id):
    # 查找映射中的文件名，若不存在则使用user_id
    prompt_file = prompt_mapping.get(user_id, user_id)
    prompt_path = os.path.join(PROMPTS_DIR, f'{prompt_file}.md')
    
    if not os.path.exists(prompt_path):
        logger.error(f"Prompt文件不存在: {prompt_path}")
        raise FileNotFoundError(f"Prompt文件 {prompt_file}.md 未找到于 prompts 目录")

    # 增强编码处理的文件读取
    prompt_content = None
    try:
        with open(prompt_path, 'r', encoding='utf-8') as file:
            prompt_content = file.read()
    except UnicodeDecodeError as e:
        logger.warning(f"UTF-8解码失败，尝试其他编码格式: {prompt_path}, 错误: {e}")
        # 尝试常见的编码格式
        for encoding in ['gbk', 'gb2312', 'latin-1', 'cp1252']:
            try:
                with open(prompt_path, 'r', encoding=encoding) as file:
                    prompt_content = file.read()
                logger.info(f"成功使用 {encoding} 编码读取Prompt文件: {prompt_path}")
                # 重新以UTF-8编码保存文件
                backup_path = f"{prompt_path}.bak_{int(time.time())}"
                try:
                    shutil.copy(prompt_path, backup_path)
                    with open(prompt_path, 'w', encoding='utf-8') as file:
                        file.write(prompt_content)
                    logger.info(f"已将Prompt文件重新转换为UTF-8编码: {prompt_path} (备份: {backup_path})")
                except Exception as save_err:
                    logger.error(f"重新保存Prompt文件失败: {save_err}")
                break
            except (UnicodeDecodeError, Exception):
                continue
        else:
            # 所有编码都失败
            backup_path = f"{prompt_path}.corrupted_{int(time.time())}"
            try:
                shutil.copy(prompt_path, backup_path)
                logger.error(f"无法解码Prompt文件，已备份到: {backup_path}")
            except Exception as backup_err:
                logger.error(f"备份损坏Prompt文件失败: {backup_err}")
            raise UnicodeDecodeError(f"无法解码Prompt文件: {prompt_path}", b'', 0, 1, "所有编码格式都失败")
    
    if prompt_content is None:
        raise FileNotFoundError(f"无法读取Prompt文件内容: {prompt_path}")
    
    # 处理记忆的上传
    if not get_dynamic_config('UPLOAD_MEMORY_TO_AI', UPLOAD_MEMORY_TO_AI):
        # 如果不上传记忆到AI，则移除所有记忆片段
        memory_marker = "## 记忆片段"
        if memory_marker in prompt_content:
            prompt_content = prompt_content.split(memory_marker, 1)[0].strip()
        return prompt_content
    
    # 上传记忆到AI时，需要合并prompt文件中的记忆和JSON文件中的记忆
    json_memories = load_core_memory_from_json(user_id)
    json_memory_content = format_json_memories_for_prompt(json_memories)
    
    # 如果有JSON记忆需要添加
    if json_memory_content:
        # 找到prompt内容的结尾，添加JSON记忆
        if prompt_content.endswith('\n'):
            combined_content = prompt_content + '\n' + json_memory_content
        else:
            combined_content = prompt_content + '\n\n' + json_memory_content
        
        logger.debug(f"为用户 {user_id} 合并了 {len(json_memories)} 条JSON记忆到prompt中")
        return combined_content
    else:
        # 没有JSON记忆，直接返回原始prompt内容
        return prompt_content


def get_user_prompt(user_id):
    """角色 prompt + 运行时共享上下文（生活状态 / 全局记忆）。

    生活状态与全局记忆只追加到本次请求的 system prompt，不写回 prompts/*.md。
    task-22 的注入入口；实际构建函数在后面定义（模块加载完成后才被调用）。
    """
    base = _get_base_user_prompt(user_id)
    try:
        extra = _build_runtime_prompt_context(user_id)
    except Exception as e:
        logger.warning(f"构建生活状态/全局记忆上下文失败（已忽略）: {e}")
        extra = ''
    if not extra:
        return base
    base_text = str(base or '').rstrip()
    return (base_text + '\n\n' + extra) if base_text else extra

# 加载聊天上下文
def load_chat_contexts():
    """从文件加载聊天上下文（与桌面端共用 chat_contexts.json.lock 跨进程锁）。"""
    global chat_contexts, _chat_contexts_loaded # 声明我们要修改全局变量
    try:
        with _chat_contexts_file_lock:
            with _file_lock(CHAT_CONTEXTS_LOCK_FILE, timeout=10):
                if os.path.exists(CHAT_CONTEXTS_FILE):
                    with open(CHAT_CONTEXTS_FILE, 'r', encoding='utf-8') as f:
                        loaded_contexts = json.load(f)
                    if isinstance(loaded_contexts, dict):
                        clean_contexts = {}
                        for user, entries in loaded_contexts.items():
                            if isinstance(entries, list):
                                clean_contexts[str(user)] = [item for item in entries if isinstance(item, dict)]
                        chat_contexts = clean_contexts
                        _chat_contexts_loaded = True
                        logger.info(f"成功从 {CHAT_CONTEXTS_FILE} 加载 {len(chat_contexts)} 个用户的聊天上下文。")
                    else:
                        logger.warning(f"{CHAT_CONTEXTS_FILE} 文件内容格式不正确（非字典），将使用空上下文。")
                        chat_contexts = {} # 重置为空
                        _chat_contexts_loaded = False
                else:
                    logger.info(f"{CHAT_CONTEXTS_FILE} 未找到，将使用空聊天上下文启动。")
                    chat_contexts = {} # 初始化为空
                    _chat_contexts_loaded = True
    except FileLockTimeout:
        # 未拿到文件锁时保留当前内存上下文，避免把正在被其它进程写入的数据清空
        logger.error(f"等待聊天上下文文件锁超时，保留内存中的 {len(chat_contexts)} 个用户上下文。")
    except json.JSONDecodeError:
        logger.error(f"解析 {CHAT_CONTEXTS_FILE} 失败，文件可能已损坏。将使用空上下文。")
        # 可以考虑在这里备份损坏的文件
        # shutil.copy(CHAT_CONTEXTS_FILE, CHAT_CONTEXTS_FILE + ".corrupted")
        chat_contexts = {} # 重置为空
        _chat_contexts_loaded = False
    except Exception as e:
        logger.error(f"加载聊天上下文失败: {e}", exc_info=True)
        chat_contexts = {} # 出现其他错误也重置为空，保证程序能启动
        _chat_contexts_loaded = False

def merge_context(context_list):
    """
    合并连续相同 role 的消息，保证 user/assistant 交替。
    """
    if not context_list:
        return []
    merged = []
    last_role = None
    buffer = []
    for item in context_list:
        if not isinstance(item, dict):
            continue
        role = item.get('role')
        if role is None:
            continue
        content = item.get('content', '')
        if content is None:
            content = ''
        elif not isinstance(content, str):
            content = str(content)
        if role == last_role:
            buffer.append(content)
        else:
            if buffer:
                merged.append({'role': last_role, 'content': '\n'.join(buffer)})
            buffer = [content]
            last_role = role
    if buffer and last_role is not None:
        merged.append({'role': last_role, 'content': '\n'.join(buffer)})
    return merged

# 保存聊天上下文
def save_chat_contexts():
    """将当前聊天上下文原子写入文件（FileLock + 临时文件 + os.replace）。"""
    global chat_contexts
    temp_file_path = CHAT_CONTEXTS_FILE + ".tmp"
    try:
        with _chat_contexts_file_lock:
            with _file_lock(CHAT_CONTEXTS_LOCK_FILE, timeout=10):
                # 创建要保存的上下文副本，以防在写入时被其他线程修改
                contexts_to_save = dict(chat_contexts) # 创建浅拷贝
                # --- 保存前合并每个用户的上下文 ---
                for user in list(contexts_to_save):
                    contexts_to_save[user] = merge_context(contexts_to_save[user])
                # --- END ---
                os.makedirs(os.path.dirname(temp_file_path), exist_ok=True)
                with open(temp_file_path, 'w', encoding='utf-8') as f:
                    json.dump(contexts_to_save, f, ensure_ascii=False, indent=4)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass
                os.replace(temp_file_path, CHAT_CONTEXTS_FILE) # 原子替换
                logger.debug(f"聊天上下文已成功保存到 {CHAT_CONTEXTS_FILE}")
    except FileLockTimeout:
        logger.error(f"等待聊天上下文文件锁超时，本次未保存上下文到 {CHAT_CONTEXTS_FILE}。")
        return
    except Exception as e:
        logger.error(f"保存聊天上下文到 {CHAT_CONTEXTS_FILE} 失败: {e}", exc_info=True)
        if os.path.exists(temp_file_path):
            try:
                os.remove(temp_file_path) # 清理临时文件
            except OSError:
                pass # 忽略清理错误

def _inject_system_hint(messages_to_send, hint):
    """返回注入了系统提示词的副本（不修改原列表/已持久化上下文）。"""
    hint = str(hint or '').strip()
    if not hint:
        return messages_to_send
    out = [dict(m) if isinstance(m, dict) else m for m in messages_to_send]
    if out and isinstance(out[0], dict) and out[0].get('role') == 'system':
        base_content = str(out[0].get('content') or '').rstrip()
        out[0]['content'] = (base_content + "\n\n" + hint).strip() if base_content else hint
    else:
        out.insert(0, {"role": "system", "content": hint})
    return out


def _extract_response_error(response):
    """提取 HTTP 200 响应体中的 error 对象（DeepSeek 生成中途失败/服务端错误）。"""
    try:
        candidates = []
        err = getattr(response, 'error', None)
        if err:
            candidates.append(err)
        extra = getattr(response, 'model_extra', None)
        if isinstance(extra, dict) and extra.get('error'):
            candidates.append(extra.get('error'))
        if isinstance(response, dict) and response.get('error'):
            candidates.append(response.get('error'))
        if candidates:
            first = candidates[0]
            if isinstance(first, str):
                return first
            try:
                return json.dumps(first, ensure_ascii=False)
            except Exception:
                return str(first)
    except Exception:
        pass
    return ''


def _extract_refusal(response):
    """提取 message.refusal（部分 OpenAI 兼容实现用 refusal 字段表示内容被拒）。"""
    try:
        choices = getattr(response, 'choices', None) or []
        if choices:
            msg = getattr(choices[0], 'message', None)
            refusal = getattr(msg, 'refusal', None)
            if refusal:
                return str(refusal)
    except Exception:
        pass
    return ''


def _extract_finish_reason(response):
    try:
        choices = getattr(response, 'choices', None) or []
        if not choices:
            return None
        first = choices[0]
        fr = getattr(first, 'finish_reason', None)
        if fr is None and isinstance(first, dict):
            fr = first.get('finish_reason')
        return fr
    except Exception:
        return None


def _classify_api_error(error_info):
    """把服务商错误文本映射为 (友好提示, 是否停止重试, 是否清除上下文)。"""
    low = str(error_info or '').lower()
    if ('content_filter' in low or 'refusal' in low or 'content filter' in low
            or 'sensitive words' in low or 'sensitive' in low):
        return ('Prompt或消息中含有敏感词/被内容安全策略过滤，无法生成回复。', True, True)
    if 'real name verification' in low:
        return ('请完成实名认证后再使用！', True, False)
    if 'payment required' in low or '402' in low:
        return ('您正在使用付费模型，请先充值再使用或使用免费额度模型！', True, False)
    if ('user quota' in low or 'is not enough' in low or 'unlimitedquota' in low
            or 'insufficient balance' in low or 'insufficient_quota' in low):
        return ('你的余额不足，请先充值再使用! 如有余额，请检查令牌是否为无限额度。', True, False)
    if ('api key' in low or 'authentication' in low or 'unauthorized' in low
            or 'invalid_api_key' in low or '401' in low or 'sk-not-configured' in low):
        return ('API KEY 未配置或不可用，请在「设置 → 模型」中填写有效的 DeepSeek API Key。', True, False)
    if 'rate limit' in low or '429' in low or 'too many requests' in low:
        return ('当前访问 API 服务频次达到上限，请稍后再试！', False, False)
    if ('service unavailable' in low or 'overloaded' in low or '503' in low or '502' in low
            or 'server error' in low or 'internal error' in low or '500' in low):
        return ('DeepSeek API 服务繁忙或暂时不可用，请稍后再试！', False, False)
    if 'timeout' in low or 'timed out' in low:
        return ('DeepSeek API 请求超时，请检查网络或稍后再试！', False, False)
    if 'connection' in low or 'connect' in low or 'network' in low:
        return ('无法连接到 DeepSeek API，请检查网络和 API 地址！', False, False)
    return (None, False, False)


def _maybe_clear_sensitive_context(user_id):
    """按配置清除敏感/被过滤消息对应的上下文与临时记忆。"""
    if not ENABLE_SENSITIVE_CONTENT_CLEARING:
        return
    logger.warning(f"已开启敏感词自动清除上下文功能，开始清除用户 {user_id} 的聊天上下文和临时记忆")
    try:
        clear_chat_context(user_id)
        clear_memory_temp_files(user_id)
    except Exception as clear_err:
        logger.warning(f"清除上下文/临时记忆失败: {clear_err}")


def _handle_response_error(error_info, user_id, attempt, label, is_assistant=False):
    """记录错误并返回 (是否停止重试, 是否清除上下文)。"""
    friendly, stop, clear = _classify_api_error(error_info)
    if friendly:
        logger.error(f"\033[31m错误：{friendly}\033[0m")
    else:
        logger.error("\033[31m未知错误：" + str(error_info) + "\033[0m")
    if clear:
        _maybe_clear_sensitive_context(user_id)
    return stop, clear


_IMAGE_HINT_LOGGED = False
_VOICE_HINT_LOGGED = False
_GLOBAL_AGENT_HINT_LOGGED = False


def get_deepseek_response(message, user_id, store_context=True, is_summary=False, max_tokens=None,
                          web_tools=None, extra_system_hint='', use_online_settings=False):
    """
    从 DeepSeek API 获取响应，确保正确的上下文处理，并持久化上下文。

    参数:
        message (str): 用户的消息或系统提示词。
        user_id (str): 用户或系统组件的标识符。
        store_context (bool): 是否将此交互存储到聊天上下文中。
                              对于工具调用（如解析或总结），设置为 False。
        max_tokens (int, optional): 覆盖本次调用的最大输出 token。
        web_tools (list, optional): DeepSeek 服务端工具（deepseek_web_search / deepseek_read_url）。
        extra_system_hint (str): 附加到系统提示词的联网/读链接工具使用说明（仅带工具请求临时注入）。
        use_online_settings (bool): True 时使用 ONLINE_*（DeepSeek 官方 + deepseek-flash）路由。
    """
    global _IMAGE_HINT_LOGGED
    global _VOICE_HINT_LOGGED
    global _GLOBAL_AGENT_HINT_LOGGED
    try:
        logger.info(f"调用 Chat API - ID: {user_id}, 是否存储上下文: {store_context}, 消息: {message[:100]}...") # 日志记录消息片段

        messages_to_send = []
        context_limit = MAX_GROUPS * 2  # 最大消息总数（不包括系统消息）
        requested_tools = [dict(t) for t in (web_tools or []) if isinstance(t, dict)]

        # --- 路由：带服务端工具时使用 ONLINE_*（联网必须 deepseek-flash）；普通回复使用主对话设置 ---
        if use_online_settings and requested_tools:
            call_client = online_client if online_client is not None else client
            call_base = _ONLINE_BASE_URL
            call_model = _ONLINE_MODEL
            if uses_deepseek_features(call_base, call_model) and call_model != FLASH_MODEL:
                logger.warning(f"DeepSeek 服务端联网工具仅支持 {FLASH_MODEL}，已将模型 {call_model} 切换为 {FLASH_MODEL}")
                call_model = FLASH_MODEL
        else:
            call_client = client
            call_base = _MAIN_BASE_URL
            call_model = _CHAT_MODEL

        # 只有支持 DeepSeek 特性的端点/模型（官方 base 或 model 以 deepseek 开头）才附带服务端工具
        effective_tools = requested_tools if (requested_tools and uses_deepseek_features(call_base, call_model)) else []
        if requested_tools and not effective_tools:
            logger.warning(
                f"当前 API 地址 {call_base} / 模型 {call_model} 不支持 DeepSeek 服务端工具，已跳过工具 "
                f"{[t.get('type') for t in requested_tools]}"
            )

        if store_context:
            # --- 处理需要上下文的常规聊天消息 ---
            # 1. 获取该用户的系统提示词
            try:
                user_prompt = get_user_prompt(user_id)
                messages_to_send.append({"role": "system", "content": user_prompt})
            except FileNotFoundError as e:
                logger.error(f"用户 {user_id} 的提示文件错误: {e}，使用默认提示。")
                messages_to_send.append({"role": "system", "content": "你是一个乐于助人的助手。"})

            # 自动配图提示：仅常规聊天注入（store_context=True、非摘要、非联网/读链接工具调用）。
            # 提示只进入本次请求的 system prompt，不写入 prompt 文件/聊天上下文。
            if store_context and not is_summary and not requested_tools and not use_online_settings:
                try:
                    if imagegen.auto_image_enabled():
                        image_hint = imagegen.auto_image_hint()
                        if image_hint:
                            system_msg = messages_to_send[0]
                            system_msg["content"] = str(system_msg.get("content") or "") + image_hint
                            if not _IMAGE_HINT_LOGGED:
                                _IMAGE_HINT_LOGGED = True
                                logger.info(
                                    "图像生成自动配图已启用：AI 回复可使用 [画图: 描述] 标记，系统将在发送文字后生成并发送图片。"
                                )
                except Exception as hint_err:
                    logger.warning(f"追加自动配图提示失败: {hint_err}")

            # 发语音提示（4.9.4）：仅常规聊天注入（语音电话另有口语化提示，不注入）。
            # 由接入的模型自己判断要不要发语音：AI 回复里带 [语音] 标记 → 用语音消息发送。
            # 主动消息（触发主动发消息：…）不走语音发送，也不注入提示，避免模型以为回复会变成语音
            if not is_summary and not str(message or '').startswith('[语音通话]') and '触发主动发消息：' not in str(message or ''):
                try:
                    voice_hint = voice_api.auto_voice_hint()
                    if voice_hint:
                        system_msg = messages_to_send[0]
                        system_msg["content"] = str(system_msg.get("content") or "") + voice_hint
                        if not _VOICE_HINT_LOGGED:
                            _VOICE_HINT_LOGGED = True
                            logger.info(
                                "发语音能力已启用（VOICE_REPLY_MODE=%s）：AI 回复可带 [语音] 标记，由模型自己决定是否用语音消息回复。",
                                voice_api.get_voice_settings().get('VOICE_REPLY_MODE'),
                            )
                except Exception as hint_err:
                    logger.warning(f"追加发语音提示失败: {hint_err}")

            # 全局 Agent 提示（4.10.0）：仅常规聊天注入。由模型自己判断用户是否在让它“真的去做事”
            # （发朋友圈 / 转告别人 / 给别人发消息·语音·图片 / 查聊天记录 / 通过好友申请…），
            # 需要时在回复里写 [全局: 任务]，系统会调用全局 Agent 真正执行。
            if not is_summary and not str(message or '').startswith('[语音通话]') and '触发主动发消息：' not in str(message or ''):
                try:
                    ga_hint = wechat_agent.global_agent_hint()
                    if ga_hint:
                        system_msg = messages_to_send[0]
                        system_msg["content"] = str(system_msg.get("content") or "") + ga_hint
                        if not _GLOBAL_AGENT_HINT_LOGGED:
                            _GLOBAL_AGENT_HINT_LOGGED = True
                            logger.info(
                                "全局 Agent 已启用：AI 回复可用 [全局: 任务] 标记把任务交给全局 Agent 执行。"
                            )
                except Exception as hint_err:
                    logger.warning(f"追加全局 Agent 提示失败: {hint_err}")

            # 2. 管理并检索聊天历史记录
            with queue_lock: # 确保对 chat_contexts 的访问是线程安全的
                # 每次调用都在锁内重新加载聊天上下文，以应对桌面端等外部修改，同时避免与并发的保存互相覆盖
                load_chat_contexts()
                if user_id not in chat_contexts:
                    chat_contexts[user_id] = []

                # 在添加当前消息之前获取现有历史记录
                history = list(chat_contexts.get(user_id, []))  # 获取副本

                # 如果历史记录超过限制，则进行裁剪
                if len(history) > context_limit:
                    history = history[-context_limit:]  # 保留最近的消息

                # 将历史消息添加到 API 请求列表中
                messages_to_send.extend(history)

                # 3. 将当前用户消息添加到 API 请求列表中
                messages_to_send.append({"role": "user", "content": message})

                # 4. 在准备 API 调用后更新持久上下文
                # 将用户消息添加到持久存储中
                chat_contexts[user_id].append({"role": "user", "content": message})
                # 如果需要，裁剪持久存储（在助手回复后会再次裁剪）
                if len(chat_contexts[user_id]) > context_limit + 1:  # +1 因为刚刚添加了用户消息
                    chat_contexts[user_id] = chat_contexts[user_id][-(context_limit + 1):]

                # 保存上下文到文件
                save_chat_contexts() # 在用户消息添加后保存一次

        else:
            # --- 处理工具调用（如提醒解析、总结） ---
            messages_to_send.append({"role": "user", "content": message})
            logger.info(f"工具调用 (store_context=False)，ID: {user_id}。仅发送提供的消息。")

        # --- 调用 API（带工具时临时注入工具使用说明；回退时使用原始消息列表） ---
        if effective_tools:
            tool_messages = _inject_system_hint(messages_to_send, extra_system_hint)
            tool_names = [str(t.get('type')) for t in effective_tools]
            _tool_t0 = time.time()
            try:
                logger.info(
                    f"DeepSeek 服务端工具请求 - ID: {user_id}, 工具: {tool_names}, model={call_model}, base={call_base}"
                )
                # 工具请求只发一次；失败后立即不带工具回退一次，避免工具故障把回复拖到几十秒
                reply = call_chat_api_with_retry(
                    tool_messages, user_id, max_retries=0, is_summary=is_summary, max_tokens=max_tokens,
                    client=call_client, model=call_model, base_url=call_base, tools=effective_tools,
                )
                logger.info(f"DeepSeek 服务端工具请求成功（耗时 {time.time() - _tool_t0:.2f}s，工具: {tool_names}）")
            except Exception as tool_err:
                logger.error(
                    f"DeepSeek 服务端工具请求失败（耗时 {time.time() - _tool_t0:.2f}s，工具: {tool_names}）: "
                    f"{tool_err}；将不带工具重试一次"
                )
                _fallback_t0 = time.time()
                reply = call_chat_api_with_retry(
                    messages_to_send, user_id, max_retries=0, is_summary=is_summary, max_tokens=max_tokens,
                    client=client, model=_CHAT_MODEL, base_url=_MAIN_BASE_URL, tools=None,
                )
                logger.info(f"不带工具的回退请求成功（耗时 {time.time() - _fallback_t0:.2f}s，model={_CHAT_MODEL}）")
        else:
            _call_t0 = time.time()
            reply = call_chat_api_with_retry(
                messages_to_send, user_id, is_summary=is_summary, max_tokens=max_tokens,
                client=call_client, model=call_model, base_url=call_base, tools=None,
            )
            logger.info(f"DeepSeek 对话请求完成（耗时 {time.time() - _call_t0:.2f}s，model={call_model}）")

        # --- 如果需要，存储助手回复到上下文中（工具失败回退也只会存一次） ---
        if store_context:
            with queue_lock: # 再次获取锁来更新和保存
                if user_id not in chat_contexts:
                   chat_contexts[user_id] = []  # 安全初始化 (理论上此时应已存在)

                chat_contexts[user_id].append({"role": "assistant", "content": reply})

                if len(chat_contexts[user_id]) > context_limit:
                    chat_contexts[user_id] = chat_contexts[user_id][-context_limit:]

                # 保存上下文到文件
                save_chat_contexts() # 在助手回复添加后再次保存
            _brain_note_assistant(user_id, reply)

        return reply

    except Exception as e:
        logger.error(f"Chat 调用失败 (ID: {user_id}): {str(e)}", exc_info=True)
        return "抱歉，我现在有点忙，稍后再聊吧。"


def strip_before_thought_tags(text):
    # 匹配并截取 </thought> 或 </think> 后面的内容
    if text is None:
        return None
    match = re.search(r'(?:</thought>|</think>)([\s\S]*)', text)
    if match:
        return match.group(1)
    else:
        return text

def call_chat_api_with_retry(messages_to_send, user_id, max_retries=2, is_summary=False, max_tokens=None,
                             client=None, model=None, base_url=None, tools=None, temperature=None):
    """
    调用 DeepSeek Chat Completions API；失败、空响应、200-body 错误、内容过滤时按策略重试或返回友好错误。

    参数:
        messages_to_send (list): 要发送给 API 的消息列表。
        user_id (str): 用户或系统组件的标识符。
        max_retries (int): 最大重试次数。
        max_tokens (int, optional): 覆盖本次调用的最大输出 token；默认使用 MAX_TOKEN。
        client (OpenAI, optional): 使用的客户端；默认主对话 client。
        model (str, optional): 模型；默认 _CHAT_MODEL。
        base_url (str, optional): 端点；默认 _MAIN_BASE_URL（决定是否注入 DeepSeek thinking/tools）。
        tools (list, optional): DeepSeek 服务端工具（deepseek_web_search / deepseek_read_url）。
        temperature (float, optional): 覆盖温度；默认 TEMPERATURE。

    返回:
        str: API 返回的文本回复。
    """
    call_client = client if client is not None else globals().get('client')
    call_model = model or _CHAT_MODEL
    call_base = base_url or _MAIN_BASE_URL
    call_tools = [dict(t) for t in (tools or []) if isinstance(t, dict)]
    call_temp = TEMPERATURE if temperature is None else temperature
    tools_allowed = uses_deepseek_features(call_base, call_model)
    effective_tools = call_tools if (call_tools and tools_allowed) else []
    if call_tools and not effective_tools:
        logger.warning(
            f"当前 API 地址 {call_base} / 模型 {call_model} 不支持 DeepSeek 服务端工具，已跳过 {[t.get('type') for t in call_tools]}"
        )
    # DeepSeek 官方或 DeepSeek 模型（含本地 mock/代理）自动带 thinking 与 tools；
    # 其他自定义 provider 不发送 DeepSeek 字段，但会按设置的推理等级发送 reasoning_effort。
    try:
        _reasoning_effort = get_dynamic_config('REASONING_EFFORT', '自动')
    except Exception:
        _reasoning_effort = ''
    extra_body = deepseek_extra(
        call_base, model=call_model, tools=effective_tools, thinking=False,
        reasoning_effort=_reasoning_effort,
    )

    attempt = 0
    while attempt <= max_retries:
        try:
            logger.debug(
                f"发送给 API 的消息 (ID: {user_id}, model={call_model}, tools={[t.get('type') for t in effective_tools]}): {messages_to_send}"
            )
            create_kwargs = {
                'model': call_model,
                'messages': messages_to_send,
                'temperature': call_temp,
                'max_tokens': max_tokens if max_tokens else MAX_TOKEN,
                'stream': False,
            }
            if extra_body:
                create_kwargs['extra_body'] = extra_body
            response = call_client.chat.completions.create(**create_kwargs)

            # --- 1) HTTP 200 但响应体只有 error（生成中途失败）---
            response_error = _extract_response_error(response)
            if response_error:
                logger.error(f"API 返回 HTTP 200 但响应体包含错误 (ID: {user_id}, model={call_model}): {response_error}")
                stop, _ = _handle_response_error(response_error, user_id, attempt, 'chat')
                if stop:
                    break
                attempt += 1
                continue

            # --- 2) 内容安全过滤 / 拒答 ---
            finish_reason = _extract_finish_reason(response)
            refusal = _extract_refusal(response)
            if finish_reason in ('content_filter', 'refusal') or refusal:
                logger.warning(
                    f"API 内容被安全策略过滤/拒答 (finish_reason={finish_reason}, refusal={bool(refusal)}, ID: {user_id}, model={call_model})"
                )
                _handle_response_error(f"content_filter finish_reason={finish_reason}", user_id, attempt, 'chat')
                break

            # --- 3) 无 choices：不能当成功；重试/友好失败 ---
            if not response.choices:
                logger.error(f"API 返回了空的选择项 (ID: {user_id}, model={call_model})；响应对象: {response}")
                logger.error(f"错误请求消息体模型: {call_model}")
                logger.error(json.dumps(messages_to_send, ensure_ascii=False, indent=2)[:4000])
                attempt += 1
                continue

            # --- 4) 空 content / 过滤后为空 ---
            message_content = response.choices[0].message.content
            if message_content is None or not str(message_content).strip():
                logger.error(
                    f"API 返回了空的信息 (ID: {user_id}, model={call_model}, finish_reason={finish_reason})；"
                    "可能是生成中断或内容被安全策略过滤，将重试。"
                )
                logger.error(json.dumps(messages_to_send, ensure_ascii=False, indent=2)[:4000])
                attempt += 1
                continue

            content = str(message_content).strip()
            if content and "[image]" not in content and content != "ext":
                filtered_content = strip_before_thought_tags(content)
                if filtered_content:
                    return filtered_content

            logger.error(f"API 返回内容为空或被过滤 (ID: {user_id}, model={call_model})")
            attempt += 1

        except Exception as e:
            error_info = str(e)
            logger.error(f"错误请求消息体: {call_model}")
            logger.error(json.dumps(messages_to_send, ensure_ascii=False, indent=2)[:4000])
            logger.error(f"自动重试：第 {attempt + 1} 次调用 {call_model} 失败 (ID: {user_id}) 原因: {error_info}", exc_info=False)
            stop, _ = _handle_response_error(error_info, user_id, attempt, 'chat')
            if stop:
                break

        attempt += 1

    raise RuntimeError("抱歉，我现在有点忙，稍后再聊吧。")

def get_assistant_response(message, user_id, is_summary=False, max_tokens=None):
    """
    从 DeepSeek 辅助模型 API 获取响应，专用于判断型任务（表情情绪、提醒解析、记忆总结、论坛 NPC 等）。
    不存储聊天上下文，仅用于辅助判断；失败时回退到主 DeepSeek 模型。

    参数:
        message (str): 要发送给辅助模型的消息。
        user_id (str): 用户或系统组件的标识符。
        max_tokens (int, optional): 覆盖本次调用的最大输出 token（联网检测等短输出场景）。

    返回:
        str: 辅助模型返回的文本回复。
    """
    if not assistant_client:
        logger.warning(f"辅助模型客户端未初始化，回退使用主模型。用户ID: {user_id}")
        # 回退到主模型
        return get_deepseek_response(message, user_id, store_context=False, is_summary=is_summary, max_tokens=max_tokens)

    try:
        logger.info(f"调用辅助模型 API - ID: {user_id}, 消息: {message[:100]}...")

        messages_to_send = [{"role": "user", "content": message}]

        # 调用辅助模型 API
        reply = call_assistant_api_with_retry(messages_to_send, user_id, is_summary=is_summary, max_tokens=max_tokens)

        return reply

    except Exception as e:
        logger.error(f"辅助模型调用失败 (ID: {user_id}): {str(e)}", exc_info=True)
        logger.warning(f"辅助模型调用失败，回退使用主模型。用户ID: {user_id}")
        # 回退到主模型
        return get_deepseek_response(message, user_id, store_context=False, is_summary=is_summary, max_tokens=max_tokens)

def call_assistant_api_with_retry(messages_to_send, user_id, max_retries=2, is_summary=False, max_tokens=None,
                                  client=None, model=None, base_url=None):
    """
    调用 DeepSeek 辅助模型 API（表情/联网工具提示/提醒解析/记忆总结/论坛 NPC 等），
    发送 thinking disabled；失败、空响应、200-body 错误、内容过滤时按策略重试或返回友好错误。

    参数:
        messages_to_send (list): 要发送给辅助模型的消息列表。
        user_id (str): 用户或系统组件的标识符。
        max_retries (int): 最大重试次数。
        max_tokens (int, optional): 覆盖本次调用的最大输出 token；默认 ASSISTANT_MAX_TOKEN。
        client (OpenAI, optional): 使用的客户端；默认 assistant_client。
        model (str, optional): 模型；默认 _ASSISTANT_MODEL。
        base_url (str, optional): 端点；默认 _ASSISTANT_BASE_URL。

    返回:
        str: 辅助模型返回的文本回复。
    """
    call_client = client if client is not None else assistant_client
    call_model = model or _ASSISTANT_MODEL
    call_base = base_url or _ASSISTANT_BASE_URL
    extra_body = deepseek_extra(call_base, model=call_model, tools=None, thinking=False)

    attempt = 0
    while attempt <= max_retries:
        try:
            logger.debug(f"发送给辅助模型 API 的消息 (ID: {user_id}, model={call_model}): {messages_to_send}")
            create_kwargs = {
                'model': call_model,
                'messages': messages_to_send,
                'temperature': ASSISTANT_TEMPERATURE,
                'max_tokens': max_tokens if max_tokens else ASSISTANT_MAX_TOKEN,
                'stream': False,
            }
            if extra_body:
                create_kwargs['extra_body'] = extra_body
            response = call_client.chat.completions.create(**create_kwargs)

            # 1) HTTP 200 但响应体只有 error
            response_error = _extract_response_error(response)
            if response_error:
                logger.error(f"辅助模型 API 返回 HTTP 200 但响应体包含错误 (ID: {user_id}, model={call_model}): {response_error}")
                stop, _ = _handle_response_error(response_error, user_id, attempt, 'assistant', is_assistant=True)
                if stop:
                    break
                attempt += 1
                continue

            # 2) 内容安全过滤 / 拒答
            finish_reason = _extract_finish_reason(response)
            refusal = _extract_refusal(response)
            if finish_reason in ('content_filter', 'refusal') or refusal:
                logger.warning(
                    f"辅助模型内容被安全策略过滤/拒答 (finish_reason={finish_reason}, refusal={bool(refusal)}, ID: {user_id}, model={call_model})"
                )
                _handle_response_error(f"content_filter finish_reason={finish_reason}", user_id, attempt, 'assistant', is_assistant=True)
                break

            # 3) 无 choices
            if not response.choices:
                logger.error(f"辅助模型 API 返回了空的选择项 (ID: {user_id}, model={call_model})；响应对象: {response}")
                logger.error(json.dumps(messages_to_send, ensure_ascii=False, indent=2)[:4000])
                attempt += 1
                continue

            # 4) 空 content
            message_content = response.choices[0].message.content
            if message_content is None or not str(message_content).strip():
                logger.error(
                    f"辅助模型 API 返回了空的信息 (ID: {user_id}, model={call_model}, finish_reason={finish_reason})；将重试。"
                )
                logger.error(json.dumps(messages_to_send, ensure_ascii=False, indent=2)[:4000])
                attempt += 1
                continue

            content = str(message_content).strip()
            if content and "[image]" not in content:
                filtered_content = strip_before_thought_tags(content)
                if filtered_content:
                    return filtered_content

            logger.error(f"辅助模型 API 返回内容为空或被过滤 (ID: {user_id}, model={call_model})")
            attempt += 1

        except Exception as e:
            error_info = str(e)
            logger.error(f"辅助模型错误请求消息体: {call_model}")
            logger.error(json.dumps(messages_to_send, ensure_ascii=False, indent=2)[:4000])
            logger.error(f"辅助模型自动重试：第 {attempt + 1} 次调用失败 (ID: {user_id}) 原因: {error_info}", exc_info=False)
            stop, _ = _handle_response_error(error_info, user_id, attempt, 'assistant', is_assistant=True)
            if stop:
                break

        attempt += 1

    raise RuntimeError("抱歉，辅助模型现在有点忙，稍后再试吧。")

def _add_listen_chat(user_name, retries=3, retry_delay=1.5):
    """添加监听聊天，失败时重试（wxautox4 偶发 UIA/COM 瞬时错误），返回成功结果或 None。

    注意：
    - “找不到聊天窗口”属于昵称/配置错误，重试没有意义，直接返回失败；
    - wxautox4 偶发 UIA COM 异常（如“事件无法调用任何订户”）可重试；
    - 若微信接口库内部请求退出（SystemExit），记录清晰错误后停止重试，由主流程以退出码 1 退出。
    """
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            result = wx.AddListenChat(nickname=user_name, callback=message_listener)
            if result:
                global _listeners_added
                _listeners_added = True
                return result
            last_error = result
            failure_message = ''
            if isinstance(result, dict):
                failure_message = str(result.get('message') or result)
            elif result is not None:
                failure_message = str(result)
            logger.error(f"添加监听用户 '{user_name}' 失败（第 {attempt}/{retries} 次）：{result}")
            if any(token in failure_message for token in ('找不到聊天窗口', '未找到聊天', '不存在', 'not found')):
                logger.error(f"未找到昵称/备注为 '{user_name}' 的聊天窗口，不再重试。")
                return None
        except SystemExit as e:
            last_error = f"微信接口库请求退出 (code={getattr(e, 'code', None)})"
            logger.error(f"添加监听用户 '{user_name}' 时微信接口库异常退出: {last_error}")
            break
        except Exception as e:
            last_error = e
            logger.error(
                f"添加监听用户 '{user_name}' 时发生异常（第 {attempt}/{retries} 次）：{e}",
                exc_info=(attempt == retries),
            )
        if attempt < retries:
            time.sleep(retry_delay)
    logger.error(f"添加监听用户 '{user_name}' 最终失败：{last_error}")
    return None


def keep_alive():
    """
    定期检查监听列表，确保所有在 user_names 中的用户都被持续监听。
    如果发现有用户从监听列表中丢失，则会尝试重新添加。
    这是一个守护线程，用于增强程序的健壮性。
    """
    check_interval = 5  # 每5秒检查一次
    logger.info(f"窗口保活/监听守护线程已启动，每 {check_interval} 秒检查一次监听状态。")

    while True:
        try:
            listen = getattr(wx, 'listen', None)
            if not isinstance(listen, dict):
                logger.warning("当前微信接口库不提供 listen 监听表，窗口保活无法检查监听状态。")
                time.sleep(check_interval)
                continue
            current_listening_users = set(listen.keys())
            expected_users_to_listen = set(user_names)
            missing_users = expected_users_to_listen - current_listening_users

            if missing_users:
                logger.warning(f"检测到 {len(missing_users)} 个用户从监听列表中丢失: {', '.join(missing_users)}")
                for user in missing_users:
                    logger.info(f"正在尝试重新添加用户 '{user}' 到监听列表...")
                    added = _add_listen_chat(user)
                    if added:
                        logger.info(f"已成功将用户 '{user}' 重新添加回监听列表。")
                    else:
                        logger.error(f"重新添加用户 '{user}' 到监听列表失败。")
            else:
                logger.debug(f"监听列表状态正常，所有 {len(expected_users_to_listen)} 个目标用户都在监听中。")

        except Exception as e:
            # 捕获在检查过程中可能发生的任何意外错误，使线程能继续运行
            logger.error(f"keep_alive 线程在检查监听列表时发生未知错误: {e}", exc_info=True)

        # 等待指定间隔后再进行下一次检查
        time.sleep(check_interval)


_EXPLICIT_WORK_CMD_RE = re.compile(r'^/(?:工作|work)(?:\s+|$)', re.I)


def _is_explicit_image_command(text):
    """是否为显式画图命令（/画图 /生图 /绘图 /画 /image /draw /img）。"""
    try:
        return bool(imagegen.is_image_command(text))
    except Exception:
        return False


def _is_explicit_workspace_command(text):
    """是否为显式工作区命令：/工作 /work /工作区 /workspace /发文件 /发送文件 /sendfile /send_file。

    群聊里这类命令视为明确对机器人说话（绕过 @/关键词/回复概率）；自然语言工作请求不在此列。
    """
    try:
        s = workspace_agent.strip_chat_envelope(text)
        if not s:
            return False
        if workspace_agent.is_workspace_command(s):
            return True
        return bool(_EXPLICIT_WORK_CMD_RE.match(s))
    except Exception:
        return False


def _get_message_sender_info(msg):
    """一次性获取 msg.sender_info()（群聊含 group_nickname，私聊不含）；失败/不支持返回 {}。"""
    try:
        fn = getattr(msg, 'sender_info', None)
        if callable(fn):
            info = fn()
            if isinstance(info, dict):
                return info
    except Exception:
        pass
    return {}


def _determine_is_group_chat(who, sender_info=None):
    """私聊/群聊判定（消息热路径，不遍历 UIA）：

    1) CHAT_TYPE_OVERRIDES 强制类型优先；
    2) msg.sender_info() 存在时：含 group_nickname 即群聊，否则私聊（可靠实时信号）；
    3) 取不到 sender_info（如部分图片/表情消息）才回退缓存/标题栏识别。
    结果会写入 group_chat_cache（override 除外，保证动态配置始终生效）。
    """
    override = _chat_type_override(who)
    if override is not None:
        logger.debug(f"聊天 '{who}' 类型来自 CHAT_TYPE_OVERRIDES: {'群聊' if override else '私聊'}")
        return bool(override)
    if sender_info:
        is_group = bool(sender_info.get('group_nickname'))
        _cache_chat_type(who, is_group)
        return is_group
    return bool(is_user_group_chat(who))


def _resolve_message_sender(msg, is_group=None, sender_info=None):
    """尽量解析消息发送者显示名。

    wxautox4/wxauto4 的 msg.sender 对好友/群成员消息通常为 None，但 msg.sender_info()
    会返回 {'display_name', 'nickname', 'group_nickname', ...}；群聊优先群昵称，私聊优先备注/昵称。
    sender_info 可由调用方预先获取并传入，避免重复 UIA/控件解析。
    """
    try:
        raw_sender = getattr(msg, 'sender', None)
    except Exception:
        raw_sender = None
    if raw_sender not in (None, '', 'self', 'system'):
        return str(raw_sender)
    if sender_info is None:
        sender_info = _get_message_sender_info(msg)
    if isinstance(sender_info, dict):
        if is_group:
            keys = ('group_nickname', 'display_name', 'nickname')
        else:
            keys = ('display_name', 'nickname', 'group_nickname')
        for key in keys:
            value = sender_info.get(key)
            if value:
                return str(value)
    try:
        remark = getattr(msg, 'sender_remark', None)
    except Exception:
        remark = None
    if remark:
        return str(remark)
    return raw_sender


def _resolve_chat_who(chat):
    """解析聊天窗口名称；兼容部分版本子窗口 who 为 'Weixin' 的情况。"""
    who = getattr(chat, 'who', None)
    if who and str(who).strip() and str(who).strip().lower() not in ('weixin', 'wechat', '微信'):
        return str(who).strip()
    try:
        info = chat.ChatInfo()
        if isinstance(info, dict):
            for key in ('chat_name', 'who', 'nickname'):
                value = info.get(key)
                if value and str(value).strip().lower() not in ('weixin', 'wechat', '微信'):
                    return str(value).strip()
    except Exception:
        pass
    api = getattr(chat, '_api', None)
    nick = getattr(api, 'nickname', None) if api is not None else None
    if nick:
        return str(nick).strip()
    return str(who).strip() if who else ''


def message_listener(msg, chat):
    """监听回调入口：任何未捕获异常都只记录日志，避免终止底层监听线程。"""
    try:
        return _handle_incoming_message(msg, chat)
    except Exception as e:
        logger.error(f"处理监听消息时发生未捕获异常，已忽略该消息: {e}", exc_info=True)
        return None


def _voice_extract_message_pcm(msg):
    """4.9.0：尽力从微信语音消息对象里取音频并转成 (pcm, sr)；取不到返回 None。"""
    if msg is None:
        return None
    try:
        candidates = ('audio_path', 'voice_path', 'wav_path', 'file_path', 'path', 'voice', 'audio', 'voice_data', 'audio_data')
        for name in candidates:
            try:
                val = getattr(msg, name, None)
            except Exception:
                val = None
            if val is None:
                continue
            if isinstance(val, (bytes, bytearray)) and len(val) > 64:
                blob = bytes(val)
                try:
                    if blob[:4] == b'RIFF':
                        return voice_api.wav_bytes_to_pcm(blob)
                except Exception:
                    continue
            if isinstance(val, (str, os.PathLike)):
                p = str(val)
                try:
                    if os.path.isfile(p) and os.path.getsize(p) > 200:
                        if p.lower().endswith('.wav'):
                            return voice_api.read_wav(p)
                        blob = Path(p).read_bytes()
                        if blob[:4] == b'RIFF':
                            return voice_api.wav_bytes_to_pcm(blob)
                except Exception:
                    continue
        for meth in ('to_wav', 'get_wav', 'to_audio', 'save_voice'):
            fn = getattr(msg, meth, None)
            if callable(fn):
                try:
                    res = fn()
                    if isinstance(res, (str, os.PathLike)) and os.path.isfile(str(res)):
                        return voice_api.read_wav(str(res))
                    if isinstance(res, (bytes, bytearray)) and bytes(res)[:4] == b'RIFF':
                        return voice_api.wav_bytes_to_pcm(bytes(res))
                except Exception:
                    continue
    except Exception:
        return None
    return None


def _handle_incoming_message(msg, chat):
    global can_send_messages
    who = _resolve_chat_who(chat)
    msgtype = getattr(msg, 'type', None)
    try:
        raw_content = getattr(msg, 'content', None)
    except Exception:
        raw_content = None
    if raw_content is None:
        raw_content = getattr(msg, 'text', None)
    if raw_content is None:
        original_content = ''
    elif isinstance(raw_content, str):
        original_content = raw_content
    else:
        try:
            original_content = str(raw_content)
        except Exception:
            original_content = ''
    msgattr = getattr(msg, 'attr', None)
    # 只在此处解析一次 sender_info：群消息含 group_nickname，私聊没有（wxautox4 的 ChatInfo/UIA 标题不可靠）
    sender_info = _get_message_sender_info(msg)
    sender = _resolve_message_sender(msg, sender_info=sender_info)
    logger.info(f'收到来自聊天窗口 "{who}" 中用户 "{sender}" 的原始消息 (类型: {msgtype}, 属性: {msgattr}): {original_content[:100]}')

    if msgattr == 'tickle':
        if "我拍了拍" in original_content:
            logger.info("检测到自己触发的拍一拍，已忽略。")
            return
        else:
            original_content = f"[收到拍一拍消息]：{original_content}"
    elif msgattr == 'self':
        # 保存机器人自己发送的消息，用于拍一拍自己功能
        global bot_last_sent_msg
        bot_last_sent_msg[who] = msg
        logger.debug(f"已保存机器人发送给 {who} 的最后消息对象")
        return  # 不处理机器人自己的消息
    elif msgattr != 'friend':
        logger.info(f"非好友消息，已忽略。")
        return

    # --- 私聊/群聊判定（热路径不遍历 UIA）：override > sender_info.group_nickname > 缓存/UIA fallback ---
    is_group_chat = _determine_is_group_chat(who, sender_info)
    if is_group_chat:
        # 群聊优先使用群昵称显示发送者
        sender = _resolve_message_sender(msg, is_group=True, sender_info=sender_info)

    if msgtype == 'voice':
        try:
            voicetext = msg.to_text() if hasattr(msg, 'to_text') else None
        except Exception as e:
            logger.warning(f"语音转文字失败: {e}")
            voicetext = None
        # 4.9.0：微信没转出文字时，用本机 SenseVoice 兜底识别语音消息
        if not voicetext:
            try:
                if voice_api.get_voice_settings().get('ENABLE_VOICE_ASR', True):
                    _voice_pcm_info = _voice_extract_message_pcm(msg)
                    if _voice_pcm_info:
                        voicetext = voice_api.transcribe_audio(_voice_pcm_info[0], _voice_pcm_info[1]) or None
                        if voicetext:
                            logger.info(f"SenseVoice 识别语音消息: {str(voicetext)[:80]}")
            except Exception as _asr_err:
                logger.debug(f"SenseVoice 语音识别兜底失败: {_asr_err}")
        original_content = f"[语音消息]: {voicetext if voicetext else '[无法识别的语音]'}"

    if msgtype == 'link':
        try:
            cardurl = msg.get_url() if hasattr(msg, 'get_url') else None
        except Exception as e:
            logger.warning(f"获取卡片链接失败: {e}")
            cardurl = None
        # 当前 wxautox4 40.x 的 LinkMessage 没有 get_url()，回退使用消息文本（后续仍会尝试抓取其中 URL）
        original_content = f"[卡片链接]: {cardurl if cardurl else original_content}"

    if msgtype == 'quote':
        # 引用消息处理（兼容没有 quote_content 属性的新版本库）
        try:
            quoted_msg = getattr(msg, 'quote_content', None)
        except Exception:
            quoted_msg = None
        if quoted_msg:
            original_content = f"[引用<{quoted_msg}>消息]: {original_content}"
        else:
            try:
                m = re.match(r'^(.*?)\s*\n引用\s*(.*?)\s*的消息\s*[:：]\s*(.*?)$', original_content, re.DOTALL)
                if m:
                    reply_text, quoted_sender_name, quoted_text = m.groups()
                    original_content = f"[引用<{quoted_text}>消息 (原发送者: {quoted_sender_name})]: {reply_text.strip()}"
            except Exception:
                pass

    if msgtype == 'merge':
        logger.info(f"收到合并转发消息，开始处理")
        try:
            get_messages = getattr(msg, 'get_messages', None)
            if callable(get_messages):
                mergecontent = get_messages()
            else:
                mergecontent = original_content
                logger.warning("当前微信接口库不支持 get_messages()，合并转发消息将按文本处理。")
        except Exception as e:
            logger.error(f"解析合并转发消息失败: {e}")
            mergecontent = original_content
        logger.info(f"收到合并转发消息，处理完成")
        # mergecontent 是一个列表，每个元素是 [发送者, 内容, 时间]
        # 转换为多行文本，每行格式: [时间] 发送者: 内容
        if isinstance(mergecontent, list):
            merged_text_lines = []
            for item in mergecontent:
                if isinstance(item, list) and len(item) == 3:
                    sender, content, timestamp = item
                    # 修改这里的判断逻辑，正确处理WindowsPath对象
                    # 检查是否为WindowsPath对象
                    if hasattr(content, 'suffix') and str(content.suffix).lower() in ('.png', '.jpg', '.jpeg', '.gif', '.bmp'):
                        # 是WindowsPath对象且是图片
                        if ENABLE_IMAGE_RECOGNITION:
                            try:
                                logger.info(f"开始识别图片: {str(content)}")
                                # 将WindowsPath对象转换为字符串
                                image_path = str(content)
                                # 保存当前状态
                                original_can_send_messages = can_send_messages
                                # 处理图片
                                content = recognize_image_with_moonshot(image_path, is_emoji=False)
                                if content:
                                    logger.info(f"图片识别成功: {content}")
                                    content = f"[图片识别结果]: {content}"
                                else:
                                    content = "[图片识别结果]: 无法识别图片内容"
                                # 确保状态恢复
                                can_send_messages = original_can_send_messages
                            except Exception as e:
                                content = "[图片识别失败]"
                                logger.error(f"图片识别失败: {e}")
                                # 确保状态恢复
                                can_send_messages = True
                        else:
                            content = "[图片]"
                    # 处理字符串路径的判断 (兼容性保留)
                    elif isinstance(content, str) and content.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.bmp')):
                        if ENABLE_IMAGE_RECOGNITION:
                            try:
                                logger.info(f"开始识别图片: {content}")
                                # 保存当前状态
                                original_can_send_messages = can_send_messages
                                # 处理图片
                                image_content = recognize_image_with_moonshot(content, is_emoji=False)
                                if image_content:
                                    logger.info(f"图片识别成功: {image_content}")
                                    content = f"[图片识别结果]: {image_content}"
                                else:
                                    content = "[图片识别结果]: 无法识别图片内容"
                                # 确保状态恢复
                                can_send_messages = original_can_send_messages
                            except Exception as e:
                                content = "[图片识别失败]"
                                logger.error(f"图片识别失败: {e}")
                                # 确保状态恢复
                                can_send_messages = True
                        else:
                            content = "[图片]"
                    merged_text_lines.append(f"[{timestamp}] {sender}: {content}")
                else:
                    merged_text_lines.append(str(item))
            merged_text = "\n".join(merged_text_lines)
            original_content = f"[合并转发消息]:\n{merged_text}"
        else:
            original_content = f"[合并转发消息]: {mergecontent}"
    
    # 图片/表情等消息可能没有文本内容；给一个占位，避免被提前丢弃
    if not original_content:
        if msgtype == 'image':
            original_content = '[图片]'
        elif msgtype == 'emotion':
            original_content = '[动画表情]'
        else:
            logger.info("消息内容为空，已忽略。")
            return

    should_process_this_message = False
    content_for_handler = original_content

    if not is_group_chat:
        if who in user_names:
            should_process_this_message = True
            logger.info(f"收到来自监听列表用户 {who} 的个人私聊消息，准备处理。")
        else:
            logger.info(f"收到来自用户 {sender} (聊天窗口 {who}) 的个人私聊消息，但用户 {who} 不在监听列表或发送者与聊天窗口不符，已忽略。")
    else:
        processed_group_content = original_content
        at_triggered = False
        keyword_triggered = False

        if not ACCEPT_ALL_GROUP_CHAT_MESSAGES and ENABLE_GROUP_AT_REPLY and ROBOT_WX_NAME:
            # 兼容 @机器人 后跟半角空格、\u2005 或不带空白直接接正文的情况
            at_pattern = rf'@{re.escape(str(ROBOT_WX_NAME))}[\u2005\s]?'
            if re.search(at_pattern, processed_group_content):
                at_triggered = True
                processed_group_content = re.sub(at_pattern, '', processed_group_content, count=1).strip()

            if at_triggered:
                logger.info(f"群聊 '{who}' 中检测到 @机器人。")
                # 仅 @ 机器人、没有正文时给一个有意义的占位，避免把空前缀内容交给 AI / 发送空内容
                if not processed_group_content:
                    processed_group_content = '（只 @ 了你，没有附带文字）'
                    logger.info(f"群聊 '{who}' 中仅 @机器人 未附带正文，已使用占位文本继续处理。")

        if ENABLE_GROUP_KEYWORD_REPLY:
            if any(keyword in processed_group_content for keyword in GROUP_KEYWORD_LIST):
                keyword_triggered = True
                logger.info(f"群聊 '{who}' 中检测到关键词。")

        # 显式工作区/画图命令（/工作 /工作区 /发文件 /画图 ...）视为明确对机器人说话：
        # 绕过 @/关键词要求与回复概率；自然语言工作/画图请求仍走普通群聊触发规则。
        explicit_workspace_command = _is_explicit_workspace_command(processed_group_content)
        explicit_image_command = _is_explicit_image_command(processed_group_content)
        explicit_direct_command = explicit_workspace_command or explicit_image_command
        if explicit_workspace_command:
            logger.info(f"群聊 '{who}' 检测到工作区显式命令，将绕过 @/关键词与回复概率直接处理。")
        elif explicit_image_command:
            logger.info(f"群聊 '{who}' 检测到画图显式命令，将绕过 @/关键词与回复概率直接处理。")

        basic_trigger_met = ACCEPT_ALL_GROUP_CHAT_MESSAGES or at_triggered or keyword_triggered or explicit_direct_command

        if basic_trigger_met:
            if not ACCEPT_ALL_GROUP_CHAT_MESSAGES:
                if at_triggered and keyword_triggered:
                    logger.info(f"群聊 '{who}' 消息因 @机器人 和关键词触发基本处理条件。")
                elif at_triggered:
                    logger.info(f"群聊 '{who}' 消息因 @机器人 触发基本处理条件。")
                elif keyword_triggered:
                    logger.info(f"群聊 '{who}' 消息因关键词触发基本处理条件。")
                elif explicit_workspace_command:
                    logger.info(f"群聊 '{who}' 消息因工作区显式命令触发基本处理条件。")
                elif explicit_image_command:
                    logger.info(f"群聊 '{who}' 消息因画图显式命令触发基本处理条件。")
            else:
                logger.info(f"群聊 '{who}' 消息符合全局接收条件，触发基本处理条件。")

            if explicit_workspace_command:
                should_process_this_message = True
                logger.info(f"群聊 '{who}' 工作区显式命令，绕过回复概率 {GROUP_CHAT_RESPONSE_PROBABILITY}%，将进行处理。")
            elif explicit_image_command:
                should_process_this_message = True
                logger.info(f"群聊 '{who}' 画图显式命令，绕过回复概率 {GROUP_CHAT_RESPONSE_PROBABILITY}%，将进行处理。")
            elif keyword_triggered and GROUP_KEYWORD_REPLY_IGNORE_PROBABILITY:
                should_process_this_message = True
                logger.info(f"群聊 '{who}' 消息因触发关键词且配置为忽略回复概率，将进行处理。")
            elif random.randint(1, 100) <= GROUP_CHAT_RESPONSE_PROBABILITY:
                should_process_this_message = True
                logger.info(f"群聊 '{who}' 消息满足基本触发条件并通过总回复概率 {GROUP_CHAT_RESPONSE_PROBABILITY}%，将进行处理。")
            else:
                should_process_this_message = False
                logger.info(f"群聊 '{who}' 消息满足基本触发条件，但未通过总回复概率 {GROUP_CHAT_RESPONSE_PROBABILITY}%，将忽略。")
        else:
            should_process_this_message = False
            logger.info(f"群聊 '{who}' 消息 (发送者: {sender}) 未满足任何基本触发条件（全局、@、关键词），将忽略。")

        if should_process_this_message:
            sender_display = sender if sender not in (None, '', 'self', 'system') else '群成员'
            # 群聊消息（包括图片/表情）统一带群前缀，确保后续 AI 上下文能区分私聊/群聊与发送者
            content_for_handler = f"[群聊消息-来自群'{who}'-发送者:{sender_display}]:{processed_group_content}"

            if not content_for_handler and at_triggered and not keyword_triggered:
                logger.info(f"群聊 '{who}' 中单独 @机器人，处理后内容为空，仍将传递给后续处理器。")

    if should_process_this_message:
        # 不直接修改 msg.content（部分版本消息对象为只读），通过 content_override 传递处理后内容
        logger.info(f'最终准备处理消息 from chat "{who}" by sender "{sender}": {str(content_for_handler)[:100]}')

        # 保存用户最后发送的消息对象，用于拍一拍功能
        global user_last_msg
        if not is_group_chat:  # 只在个人聊天中保存用户消息
            user_last_msg[who] = msg
            logger.debug(f"已保存用户 {who} 的最后消息对象")

        if msgtype == 'emotion' and ENABLE_EMOJI_RECOGNITION:
            handle_emoji_message(msg, who, content_override=content_for_handler)
        else:
            handle_wxauto_message(msg, who, content_override=content_for_handler)

def _valid_captured_image(path, require_content=False):
    """校验下载/截图文件是否为有效非空图片；require_content=True 时拒绝近乎纯色的截图。"""
    try:
        if not path:
            return False
        p = str(path)
        if not os.path.isfile(p) or os.path.getsize(p) < 32:
            return False
        from PIL import Image
        with Image.open(p) as im:
            im.load()
            w, h = im.size
            if w < 8 or h < 8:
                return False
            if require_content:
                extrema = im.convert('L').getextrema()
                if extrema[0] == extrema[1]:
                    return False
        return True
    except Exception:
        return False


def _safe_remove_temp_file(path):
    """只删除 WX_DOWNLOAD_DIR 下的单个临时文件，避免 rmtree 误删并发会话正在使用的截图。"""
    try:
        if not path:
            return
        p = os.path.abspath(str(path))
        root = os.path.abspath(WX_DOWNLOAD_DIR)
        if os.path.commonpath([os.path.normcase(p), os.path.normcase(root)]) != os.path.normcase(root):
            return
        if os.path.isfile(p):
            os.remove(p)
    except Exception:
        pass


def _autocrop_emotion_image(img, threshold=20, pad=8, min_gap=3, min_side=16):
    """对表情消息行截图做背景主导的自动裁剪。

    聊天背景通常占大多数像素；选取“非背景像素最密集的连续列簇”（表情本体，排除左侧头像），
    再按行范围收紧并留少量边距；任何异常都返回原图。
    """
    try:
        from PIL import Image, ImageChops
        rgb = img.convert('RGB')
        w, h = rgb.size
        if w < 8 or h < 8:
            return img
        px = rgb.load()
        border = []
        step = max(1, w // 120)
        for x in range(0, w, step):
            border.append(px[x, 0])
            border.append(px[x, h - 1])
        stepy = max(1, h // 40)
        for y in range(0, h, stepy):
            border.append(px[0, y])
            border.append(px[w - 1, y])

        def _median(vals):
            vals = sorted(vals)
            return vals[len(vals) // 2]

        bg = (
            _median([c[0] for c in border]),
            _median([c[1] for c in border]),
            _median([c[2] for c in border]),
        )
        diff = ImageChops.difference(rgb, Image.new('RGB', (w, h), bg)).convert('L')
        mask = diff.point(lambda p: 255 if p > threshold else 0)
        data = mask.tobytes()
        col = [0] * w
        for y in range(h):
            row = data[y * w:(y + 1) * w]
            for x, v in enumerate(row):
                if v:
                    col[x] += 1
        runs = []
        start = None
        gap = 0
        for x, c in enumerate(col):
            if c > 0:
                if start is None:
                    start = x
                gap = 0
            else:
                if start is not None:
                    gap += 1
                    if gap > min_gap:
                        runs.append((start, x - gap))
                        start = None
                        gap = 0
        if start is not None:
            runs.append((start, w - 1))
        if not runs:
            return img
        s, e = max(runs, key=lambda se: sum(col[se[0]:se[1] + 1]))
        if e - s + 1 < 6:
            return img
        top = bottom = None
        for y in range(h):
            if any(data[y * w + s:y * w + e + 1]):
                if top is None:
                    top = y
                bottom = y
        if top is None or bottom is None:
            return img
        left = max(0, s - pad)
        right = min(w, e + 1 + pad)
        upper = max(0, top - pad)
        lower = min(h, bottom + 1 + pad)
        if right - left < min_side or lower - upper < min_side:
            return img
        if (right - left) * (lower - upper) > 0.97 * w * h:
            return img
        return rgb.crop((left, upper, right, lower))
    except Exception as e:
        logger.debug(f"表情截图自动裁剪失败，使用原图: {e}")
        return img


def _get_control_top_hwnd(control):
    """获取控件所属顶层窗口句柄（wxautox4 的 GetTopLevelControl().NativeWindowHandle）。"""
    try:
        import win32gui  # noqa: F401  (仅确认 pywin32 可用)
    except Exception:
        return None, None
    top = None
    for getter_name in ('GetTopLevelControl', 'GetRootControl'):
        getter = getattr(control, getter_name, None)
        if callable(getter):
            try:
                top = getter()
            except Exception:
                top = None
            if top is not None:
                break
    if top is None:
        top = getattr(control, 'root', None)
    hwnd = getattr(top, 'NativeWindowHandle', None) if top is not None else None
    return top, hwnd


def _printwindow_capture_control(control, out_path, for_emoji=False):
    """Win32 PrintWindow 抓取聊天顶层窗口，再按消息控件屏幕矩形裁剪。

    该方式不抢焦点、不受其他窗口遮挡影响；当前 wxautox4 的 UIA CaptureToImage 因缺少原生 DLL
    不可用，所以这是表情/图片截图的主要可靠路径。
    """
    try:
        import win32gui
        import win32ui
        from ctypes import windll
        from PIL import Image
        top, hwnd = _get_control_top_hwnd(control)
        if not hwnd:
            return None
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        w, h = r - l, b - t
        if w < 16 or h < 16:
            return None
        rect = control.BoundingRectangle
        box = (
            max(0, int(rect.left) - l),
            max(0, int(rect.top) - t),
            min(w, int(rect.right) - l),
            min(h, int(rect.bottom) - t),
        )
        if box[2] - box[0] < 8 or box[3] - box[1] < 8:
            return None
        hwnd_dc = mfc_dc = save_dc = bmp = None
        try:
            hwnd_dc = win32gui.GetWindowDC(hwnd)
            mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
            save_dc = mfc_dc.CreateCompatibleDC()
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(mfc_dc, w, h)
            save_dc.SelectObject(bmp)
            rendered = windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)
            if not rendered:
                logger.debug("PrintWindow 返回 0（窗口可能不支持离屏渲染）")
            info = bmp.GetInfo()
            bits = bmp.GetBitmapBits(True)
            img = Image.frombuffer('RGB', (info['bmWidth'], info['bmHeight']), bits, 'raw', 'BGRX', 0, 1)
            cropped = img.crop(box)
            if for_emoji:
                cropped = _autocrop_emotion_image(cropped)
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            cropped.save(out_path, 'PNG')
            if _valid_captured_image(out_path, require_content=True):
                return out_path
        finally:
            try:
                if bmp is not None:
                    win32gui.DeleteObject(bmp.GetHandle())
                if save_dc is not None:
                    save_dc.DeleteDC()
                if mfc_dc is not None:
                    mfc_dc.DeleteDC()
                if hwnd_dc is not None:
                    win32gui.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass
    except Exception as e:
        logger.debug(f"PrintWindow 截图失败: {type(e).__name__}: {e}")
    return None


def _imagegrab_capture_control(control, out_path, for_emoji=False):
    """屏幕 ImageGrab 兜底：必须先将聊天窗口置前；无法置前时放弃，避免截到其他窗口内容。"""
    try:
        import win32gui
        from PIL import ImageGrab
        top, hwnd = _get_control_top_hwnd(control)
        if not hwnd:
            return None
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
            win32gui.SetForegroundWindow(hwnd)
            time.sleep(0.12)
        except Exception as e:
            logger.debug(f"置前聊天窗口失败: {e}")
            return None
        try:
            if win32gui.GetForegroundWindow() != hwnd:
                logger.debug("聊天窗口未能置前，跳过 ImageGrab 兜底以免截到其他窗口")
                return None
        except Exception:
            return None
        rect = control.BoundingRectangle
        left, top_y, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        if right - left < 8 or bottom - top_y < 8:
            return None
        img = ImageGrab.grab(bbox=(left, top_y, right, bottom), all_screens=True)
        if for_emoji:
            img = _autocrop_emotion_image(img)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        img.save(out_path, 'PNG')
        if _valid_captured_image(out_path, require_content=True):
            return out_path
    except Exception as e:
        logger.debug(f"ImageGrab 截图失败: {type(e).__name__}: {e}")
    return None


def _capture_message_image(msg, who, for_emoji=False):
    """按优先级获取图片/表情文件；全部失败返回 None（不抛异常）。

    顺序：msg.capture() -> msg.download() -> 控件 CaptureToImage -> PrintWindow 裁剪 -> ImageGrab 兜底。
    表情消息额外做 80ms 动画稳定等待与内容自动裁剪；图片重试缩短为 2 次 × 0.3s。
    """
    os.makedirs(WX_DOWNLOAD_DIR, exist_ok=True)
    stamp = f"{'emoji' if for_emoji else 'image'}_{int(time.time() * 1000)}_{random.randint(1000, 9999)}"
    out_path = os.path.join(WX_DOWNLOAD_DIR, f"{stamp}.png")
    if for_emoji:
        time.sleep(0.08)  # <=0.15s 的动画稳定等待

    # 1) 旧版 wxauto 的 capture()
    capture = getattr(msg, 'capture', None)
    if callable(capture):
        for attempt in range(2):
            try:
                p = capture()
                if _valid_captured_image(p):
                    logger.info(f"{'表情' if for_emoji else '图片'} capture() 成功 (第{attempt + 1}次): {p}")
                    return str(p)
            except Exception as e:
                logger.warning(f"capture() 失败 (第{attempt + 1}次): {e}")
            if attempt == 0:
                time.sleep(0.2)

    # 2) 图片消息的 download()（2 次 × 0.3s）
    download = getattr(msg, 'download', None)
    if callable(download):
        for attempt in range(2):
            try:
                p = download()
                if _valid_captured_image(p):
                    logger.info(f"图片 download() 成功 (第{attempt + 1}次): {p}")
                    return str(p)
                logger.warning(f"download() 未返回有效图片 (第{attempt + 1}次): {p}")
            except Exception as e:
                logger.warning(f"download() 失败 (第{attempt + 1}次): {e}")
            if attempt == 0:
                time.sleep(0.3)

    control = getattr(msg, 'control', None)
    if control is not None:
        # 3) UIA CaptureToImage（当前 wxautox4 因缺少原生 DLL 通常失败，试一次）
        try:
            control.CaptureToImage(out_path)
            if _valid_captured_image(out_path, require_content=True):
                logger.info(f"控件 CaptureToImage 成功: {out_path}")
                return out_path
        except Exception as e:
            logger.debug(f"控件 CaptureToImage 不可用: {type(e).__name__}: {e}")
        if _valid_captured_image(out_path, require_content=True):
            return out_path

        # 4) Win32 PrintWindow 整窗 + 控件矩形裁剪（主路径）
        pw_path = _printwindow_capture_control(control, out_path, for_emoji=for_emoji)
        if pw_path:
            logger.info(f"PrintWindow 截图成功: {pw_path}")
            return pw_path

        # 5) ImageGrab 兜底（置前后截图）
        grab_path = _imagegrab_capture_control(control, out_path, for_emoji=for_emoji)
        if grab_path:
            logger.info(f"ImageGrab 截图成功: {grab_path}")
            return grab_path

    logger.warning(f"无法获取{'表情' if for_emoji else '图片'}截图/文件 - 用户 {who}，将使用占位文本")
    return None


_VISION_SUPPORTED_FORMATS = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'GIF': 'image/gif', 'WEBP': 'image/webp'}
_VISION_MAX_BYTES = 32 * 1024 * 1024  # DeepSeek 官方限制：单图 <32MiB


def _prepare_vision_image(image_path):
    """按图片真实内容判断格式：PNG/JPEG/GIF/WebP 原样发送；BMP 等其他格式转成 PNG；超过 32MiB 拒绝。"""
    from io import BytesIO
    from PIL import Image
    with open(image_path, 'rb') as img_file:
        raw = img_file.read()
    if not raw:
        raise ValueError("图片文件为空")
    if len(raw) >= _VISION_MAX_BYTES:
        raise ValueError(f"图片大小 {len(raw)} 字节达到/超过 DeepSeek 视觉 32MiB 限制")
    converted = None
    fmt = None
    try:
        with Image.open(BytesIO(raw)) as im:
            fmt = (im.format or '').upper()
            if fmt in _VISION_SUPPORTED_FORMATS:
                return raw, _VISION_SUPPORTED_FORMATS[fmt]
            # 不支持视觉输入的真实格式（如 BMP/TIFF）：用 PIL 转 PNG 再发送
            buf = BytesIO()
            if im.mode not in ('RGB', 'RGBA'):
                im = im.convert('RGB')
            im.save(buf, format='PNG')
            converted = buf.getvalue()
    except Exception as exc:
        raise ValueError(f"无法解析图片内容: {exc}")
    if not converted:
        raise ValueError("图片格式转换失败")
    if len(converted) >= _VISION_MAX_BYTES:
        raise ValueError("转换后的 PNG 达到/超过 DeepSeek 视觉 32MiB 限制")
    logger.info(f"视觉输入原格式 {fmt or '未知'} 不在 PNG/JPEG/GIF/WebP 内，已转换为 PNG 发送（{len(raw)}B -> {len(converted)}B）")
    return converted, 'image/png'


def recognize_image_with_moonshot(image_path, is_emoji=False):
    """使用 DeepSeek Flash 图像理解识别图片/表情。

    - 按真实内容识别格式，仅 PNG/JPEG/GIF/WebP 原样发送，BMP 等先用 PIL 转 PNG；单图 <32MiB；
    - 模型固定 deepseek-flash（DeepSeek 端点/DeepSeek 模型），并发送顶层 "thinking":{"type":"disabled"}；
    - 20s 超时、max_tokens<=300；失败返回空串（调用方回退 [动画表情]/[图片]），不阻塞其他会话。
    """
    global can_send_messages
    try:
        try:
            image_bytes, mime = _prepare_vision_image(image_path)
        except Exception as prep_err:
            logger.error(f"DeepSeek 视觉识别准备图片失败: {prep_err}")
            return ""
        image_content = base64.b64encode(image_bytes).decode('utf-8')

        headers = {
            'Authorization': f"Bearer {_VISION_API_KEY or 'sk-not-configured'}",
            'Content-Type': 'application/json'
        }
        if is_emoji:
            text_prompt = "用一句中文描述这张表情包表达的情绪或含义；如有文字请包含。直接描述，不要以“这是/这个”开头，不要多余解释。"
        else:
            text_prompt = "用一两句中文描述图片的主要内容；如有文字请包含。直接描述，不要以“这是/这张”开头。"
        data = {
            "model": _VISION_MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_content}"}},
                        {"type": "text", "text": text_prompt}
                    ]
                }
            ],
            "temperature": MOONSHOT_TEMPERATURE,
            "max_tokens": 300,
        }
        # DeepSeek 官方端点或 deepseek 模型（含本地 mock/代理）：顶层 thinking disabled
        data.update(deepseek_extra(_VISION_BASE_URL, model=_VISION_MODEL, tools=None, thinking=False))

        vision_url = f"{_VISION_BASE_URL.rstrip('/')}/chat/completions"
        response = requests.post(
            vision_url,
            headers=headers,
            json=data,
            timeout=20,
        )
        if response.status_code in (401, 403):
            logger.error(
                "DeepSeek 视觉识别鉴权失败：API Key 未配置或无效，"
                "请在「设置 → 模型」中填写 DEEPSEEK_API_KEY（或视觉卡片 Key）。"
            )
            return ""
        try:
            response.raise_for_status()
        except requests.exceptions.HTTPError:
            logger.error(
                f"DeepSeek 视觉识别 HTTP 失败（status={response.status_code}）: {str(getattr(response, 'text', ''))[:300]}"
            )
            return ""
        result = response.json()
        if isinstance(result, dict) and result.get('error'):
            err_obj = result.get('error')
            err_text = err_obj if isinstance(err_obj, str) else json.dumps(err_obj, ensure_ascii=False)
            lower_err = err_text.lower()
            if any(tok in lower_err for tok in ('api key', 'authentication', 'unauthorized', '401')):
                logger.error(
                    f"DeepSeek 视觉识别失败：请检查 DeepSeek API Key 是否已正确配置（{err_text[:200]}）"
                )
            else:
                logger.error(f"DeepSeek 视觉接口返回错误: {err_text[:300]}")
            return ""
        recognized_text = (result.get('choices') or [{}])[0].get('message', {}).get('content')
        if not recognized_text:
            logger.warning("DeepSeek 视觉识别返回空内容")
            return ""

        if is_emoji:
            # 如果recognized_text包含"最后一张表情包是"，只保留后面的文本
            if "最后一张表情包" in recognized_text:
                recognized_text = recognized_text.split("最后一张表情包", 1)[1].strip()
            recognized_text = "发送了表情包：" + recognized_text
        else:
            recognized_text = "发送了图片：" + recognized_text

        logger.info(f"DeepSeek 图片识别结果: {recognized_text}")

        # 清理临时文件
        if is_emoji and os.path.exists(image_path):
            try:
                os.remove(image_path)
                logger.debug(f"已清理临时表情: {image_path}")
            except Exception as clean_err:
                logger.warning(f"清理临时表情图片失败: {clean_err}")

        return recognized_text

    except requests.exceptions.Timeout:
        logger.error("DeepSeek 视觉识别超时（20s），已回退占位文本。")
        return ""
    except Exception as e:
        logger.error(f"调用 DeepSeek 视觉识别失败: {str(e)}", exc_info=True)
        if not _VISION_API_KEY:
            logger.error(
                "当前未配置 DeepSeek API Key（DEEPSEEK_API_KEY / MOONSHOT_API_KEY），"
                "请在「设置 → 模型」中填写。"
            )
        return ""
    finally:
        # 识别过程不再暂停其他会话发送（旧 can_send_messages=False 会阻塞视觉请求期间的其他聊天）；
        # 这里仅做兜底恢复，避免任何异常路径残留 False 状态。
        can_send_messages = True


def handle_emoji_message(msg, who, content_override=None):
    """兼容入口：不再使用 3 秒定时器/暂停标志，收到表情立即截屏识别，避免拖慢回复。"""
    try:
        handle_wxauto_message(msg, who, content_override=content_override)
    except Exception as e:
        logger.error(f"处理动画表情消息失败: {e}", exc_info=True)

# 说明：旧版本的本地网页抓取已移除；
# 链接内容现在由 DeepSeek 服务端工具 deepseek_read_url 读取（见 process_user_messages）。

# 辅助函数：将用户消息记录到记忆日志 (如果启用)
def log_user_message_to_memory(username, original_content):
    """将用户的原始消息记录到记忆日志文件。"""
    if ENABLE_MEMORY:
        try:
            prompt_name = prompt_mapping.get(username, username)
            safe_username = sanitize_user_id_for_filename(username)
            safe_prompt_name = sanitize_user_id_for_filename(prompt_name)
            log_file = os.path.join(MEMORY_TEMP_DIR_PATH, f'{safe_username}_{safe_prompt_name}_log.txt')
            log_entry = f"{datetime.now().strftime('%Y-%m-%d %A %H:%M:%S')} | [{username}] {original_content}\n"
            os.makedirs(os.path.dirname(log_file), exist_ok=True)
            
            # 增强编码处理的写入
            try:
                with open(log_file, 'a', encoding='utf-8') as f:
                    f.write(log_entry)
            except UnicodeEncodeError as e:
                logger.warning(f"UTF-8编码失败，尝试清理特殊字符: {log_file}, 错误: {e}")
                # 清理无法编码的字符
                clean_content = original_content.encode('utf-8', errors='ignore').decode('utf-8')
                clean_log_entry = f"{datetime.now().strftime('%Y-%m-%d %A %H:%M:%S')} | [{username}] {clean_content}\n"
                with open(log_file, 'a', encoding='utf-8') as f:
                    f.write(clean_log_entry)
                logger.info(f"已清理特殊字符并写入记忆日志: {log_file}")
        except Exception as write_err:
             logger.error(f"写入用户 {username} 的记忆日志失败: {write_err}")

# --- 文本指令处理 ---
def _extract_command_from_text(raw_text: str) -> Optional[str]:
    try:
        if not isinstance(raw_text, str):
            return None
        text = raw_text.strip()
        # 群聊前缀形如: [群聊消息-来自群'XXX'-发送者:YYY]:实际内容
        if text.startswith("[群聊消息-"):
            sep = "]:"
            idx = text.find(sep)
            if idx != -1:
                text = text[idx + len(sep):].strip()
        # 仅识别以'/'开头的首行
        first_line = text.splitlines()[0].strip()
        if first_line.startswith('/'):
            return first_line
        return None
    except Exception:
        return None

def _update_config_boolean(key: str, value: bool) -> bool:
    """在数据目录 config.py 中更新布尔配置（与桌面端共用 config.py.lock），并同步内存变量。"""
    try:
        config_path = CONFIG_FILE
        if not os.path.exists(config_path):
            logger.error(f"配置文件不存在: {config_path}")
            return False
        with _file_lock(CONFIG_LOCK_FILE, timeout=10):
            with open(config_path, 'r', encoding='utf-8') as f:
                content = f.read()
            pattern = rf"^({re.escape(key)})\s*=\s*(True|False|.+)$"
            replacement = f"{key} = {str(bool(value))}"
            new_content, count = re.subn(pattern, replacement, content, flags=re.M)
            if count == 0:
                # 若不存在该项，则追加
                new_content = content.rstrip("\n") + f"\n\n{replacement}\n"
            tmp_path = config_path + '.tmp'
            with open(tmp_path, 'w', encoding='utf-8') as f:
                f.write(new_content)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            os.replace(tmp_path, config_path)
        # 同步到内存
        try:
            globals()[key] = bool(value)
        except Exception as e:
            logger.warning(f"更新内存配置失败 {key}: {e}")
        return True
    except FileLockTimeout:
        logger.error(f"等待配置文件锁超时，更新配置 {key} 失败")
        return False
    except Exception as e:
        logger.error(f"更新配置 {key} 失败: {e}")
        return False


def _restart_argv():
    """构造重启命令行：兼容直接运行脚本与桌面端 --bot（PyInstaller）两种方式。"""
    if getattr(sys, 'frozen', False):
        return [sys.executable] + sys.argv[1:]
    return [sys.executable] + sys.argv


def _flush_logs_for_restart(drain_timeout=2.0):
    """重启/退出前刷新日志：先关异步 HTTP 处理器（带超时），再刷新其余处理器。"""
    try:
        handler = globals().get('async_http_handler')
        if isinstance(handler, AsyncHTTPHandler):
            handler.close(drain_timeout=drain_timeout)
    except Exception as e:
        try:
            logger.warning(f"关闭异步日志处理器时出错: {e}")
        except Exception:
            pass
    for handler in list(logger.handlers):
        try:
            handler.flush()
        except Exception:
            pass


def _restart_now(reason: str = "指令触发"):
    """保存状态并重启。

    桌面模式（WECHATBOT_DESKTOP=1）：不 execv，保存并刷新日志后以退出码 75 退出，
    由桌面端 BotRunner 重新拉起（避免 os.execv 产生不受监控的新 PID）。
    非桌面模式：沿用原有行为，保存后 os.execv 重新执行自身。
    """
    logger.info(f"收到重启请求，Bot 即将重启… (原因: {reason})")
    try:
        if _chat_contexts_loaded:
            with queue_lock:
                save_chat_contexts()
        else:
            logger.info("重启前：聊天上下文尚未成功加载，跳过保存以避免覆盖磁盘数据。")
    except Exception as e:
        logger.error(f"重启前保存聊天上下文失败: {e}", exc_info=True)
    try:
        if _user_timers_loaded:
            save_user_timers()
        else:
            logger.info("重启前：用户计时器尚未加载，跳过保存。")
    except Exception as e:
        logger.error(f"重启前保存用户计时器失败: {e}", exc_info=True)
    try:
        if ENABLE_REMINDERS:
            # 先重新读取提醒文件（避免覆盖桌面端刚做的修改），再保存当前状态
            load_recurring_reminders(log_invalid=False)
            if _reminders_loaded:
                with recurring_reminder_lock:
                    save_recurring_reminders()
            else:
                logger.warning("重启前：提醒文件未能成功加载，跳过保存以避免覆盖磁盘数据。")
    except Exception as e:
        logger.error(f"重启前保存提醒失败: {e}", exc_info=True)

    if DESKTOP_MODE:
        logger.info("桌面模式：以退出码 75 退出，交由桌面端重新启动 Bot。")
        _flush_logs_for_restart(drain_timeout=2.0)
        try:
            logging.shutdown()
        except Exception:
            pass
        os._exit(75)

    # 非桌面模式：与旧行为一致
    _flush_logs_for_restart(drain_timeout=3.0)
    clean_up_temp_files()
    logger.info(f"正在执行重启 (原因: {reason}) ...")
    os.execv(sys.executable, _restart_argv())


def _schedule_restart(reason: str = "指令触发"):
    """非桌面模式：延迟1.5秒执行重启，尽量保证提示消息已发送。"""
    def _do_restart():
        try:
            _restart_now(reason)
        except Exception as e:
            logger.error(f"执行重启失败: {e}", exc_info=True)
    threading.Timer(1.5, _do_restart).start()


def _request_restart(reason: str = "指令触发"):
    """响应 /重启 等指令：桌面模式立即保存并以退出码 75 退出；传统模式延迟 execv。"""
    if DESKTOP_MODE:
        _restart_now(reason)
    else:
        _schedule_restart(reason)

def _handle_text_command_if_any(original_content: str, user_id: str) -> bool:
    """
    如检测到命令则执行并回复用户，返回 True 表示已处理并阻止后续流程。
    支持的命令：
    /重启 或 /re - 重启程序
    /关闭主动消息 或 /da - 关闭主动消息功能
    /开启主动消息 或 /ea - 开启主动消息功能
    /清除临时记忆 或 /cl - 清除当前聊天的临时上下文与记忆
    /允许语音通话 或 /ev - 允许使用语音通话提醒
    /禁止语音通话 或 /dv - 禁止使用语音通话提醒
    /总结 或 /ms - 立即进行一次临时记忆总结成记忆片段
    """
    try:
        # 动态检查文本命令开关
        if not get_dynamic_config('ENABLE_TEXT_COMMANDS', ENABLE_TEXT_COMMANDS):
            return False
        cmd = _extract_command_from_text(original_content)
        if not cmd:
            return False

        normalized = cmd.strip().replace('：', ':')
        reply_text = None

        if normalized == '/重启' or normalized == '/re':
            reply_text = 'Bot 正在重启，请稍候...'
            command_label = '[命令]/重启' if normalized == '/重启' else '[命令]/re'
            send_reply(user_id, user_id, user_id, command_label, reply_text, is_system_message=True)
            _request_restart('用户指令重启')
            return True

        if normalized == '/关闭主动消息' or normalized == '/da':
            ok = _update_config_boolean('ENABLE_AUTO_MESSAGE', False)
            reply_text = '已关闭主动消息功能。' if ok else '关闭失败，请稍后再试。'
            command_label = '[命令]/关闭主动消息' if normalized == '/关闭主动消息' else '[命令]/da'
            send_reply(user_id, user_id, user_id, command_label, reply_text, is_system_message=True)
            return True

        if normalized == '/开启主动消息' or normalized == '/ea':
            ok = _update_config_boolean('ENABLE_AUTO_MESSAGE', True)
            reply_text = '已开启主动消息功能。' if ok else '开启失败，请稍后再试。'
            command_label = '[命令]/开启主动消息' if normalized == '/开启主动消息' else '[命令]/ea'
            send_reply(user_id, user_id, user_id, command_label, reply_text, is_system_message=True)
            return True

        if normalized == '/清除临时记忆' or normalized == '/cl':
            try:
                clear_chat_context(user_id)
                clear_memory_temp_files(user_id)
                reply_text = '已清除当前聊天的临时上下文与临时记忆日志。'
            except Exception as e:
                logger.error(f"清除临时记忆失败: {e}")
                reply_text = '清除失败，请稍后再试。'
            command_label = '[命令]/清除临时记忆' if normalized == '/清除临时记忆' else '[命令]/cl'
            send_reply(user_id, user_id, user_id, command_label, reply_text, is_system_message=True)
            return True

        if normalized == '/允许语音通话' or normalized == '/ev':
            ok = _update_config_boolean('USE_VOICE_CALL_FOR_REMINDERS', True)
            reply_text = '已允许使用语音通话提醒。' if ok else '操作失败，请稍后再试。'
            command_label = '[命令]/允许语音通话' if normalized == '/允许语音通话' else '[命令]/ev'
            send_reply(user_id, user_id, user_id, command_label, reply_text, is_system_message=True)
            return True

        if normalized == '/禁止语音通话' or normalized == '/dv':
            ok = _update_config_boolean('USE_VOICE_CALL_FOR_REMINDERS', False)
            reply_text = '已禁止使用语音通话提醒。' if ok else '操作失败，请稍后再试。'
            command_label = '[命令]/禁止语音通话' if normalized == '/禁止语音通话' else '[命令]/dv'
            send_reply(user_id, user_id, user_id, command_label, reply_text, is_system_message=True)
            return True

        if normalized == '/总结' or normalized == '/ms':
            try:
                # 立即进行一次临时记忆总结，无论ENABLE_MEMORY是否启用
                reply_text = '正在进行记忆总结，请稍后...'
                command_label = '[命令]/总结' if normalized == '/总结' else '[命令]/ms'
                send_reply(user_id, user_id, user_id, command_label, reply_text, is_system_message=True)
                
                # 调用记忆总结功能，跳过记忆条目检查
                summarize_and_save(user_id, skip_check=True)
                
                # 发送完成消息
                success_text = '记忆总结已完成，记忆片段已保存。'
                send_reply(user_id, user_id, user_id, command_label, success_text, is_system_message=True)
                
            except Exception as e:
                logger.error(f"执行记忆总结失败: {e}")
                error_text = '记忆总结失败，请稍后再试。'
                send_reply(user_id, user_id, user_id, command_label, error_text, is_system_message=True)
            return True

        # ---- 4.9.0 语音相关指令 ----
        _voice_text_arg = None
        for _vp in ('/语音 ', '/voice ', '/语音:', '/语音：', '/voice:'):
            if normalized.startswith(_vp):
                _voice_text_arg = normalized[len(_vp):].strip()
                break
        if normalized in ('/语音', '/voice') or _voice_text_arg is not None:
            _vsettings = voice_api.get_voice_settings()
            if not _vsettings.get('ENABLE_VOICE_TTS', True):
                reply_text = '语音功能已关闭：请先在设置里开启「启用语音功能」(ENABLE_VOICE_TTS)。'
                send_reply(user_id, user_id, user_id, '[命令]/语音', reply_text, is_system_message=True)
                return True
            if not _voice_text_arg:
                reply_text = '用法：/语音 你想说的话（例如：/语音 知夏在呢，怎么啦）'
                send_reply(user_id, user_id, user_id, '[命令]/语音', reply_text, is_system_message=True)
                return True
            _vres = voice_api.send_voice_text(user_id, _voice_text_arg, settings=_vsettings)
            if not _vres.get('ok'):
                reply_text = f"语音消息发送失败：{_vres.get('error') or '未知错误'}"
                send_reply(user_id, user_id, user_id, '[命令]/语音', reply_text, is_system_message=True)
            else:
                logger.info(f"[命令]/语音 已在 {user_id} 发送语音消息 {_vres.get('duration')}s")
            return True

        if normalized.startswith('/语音回复') or normalized.startswith('/vreply'):
            _arg = normalized.split(None, 1)[1].strip() if len(normalized.split(None, 1)) > 1 else ''
            _map = {
                '模型': '模型判断', '模型判断': '模型判断', 'ai': '模型判断', '智能': '模型判断', '自动': '模型判断',
                '关': '关闭', '关闭': '关闭', 'off': '关闭', '0': '关闭',
                '语音': '收到语音消息时', '收到语音消息时': '收到语音消息时', 'auto': '收到语音消息时', '开': '收到语音消息时', '开启': '收到语音消息时', '1': '收到语音消息时',
                '总是': '总是', '总是语音': '总是', 'all': '总是', 'on': '总是',
            }
            if not _arg or _arg.lower() not in _map:
                _cur = str(get_dynamic_config('VOICE_REPLY_MODE', '模型判断'))
                reply_text = (
                    f"当前自动语音回复模式：{_cur}\n"
                    "用法：/语音回复 模型（由 AI 自己判断要不要发语音，默认）| /语音回复 开（收到语音消息时用语音回）| /语音回复 总是 | /语音回复 关"
                )
            else:
                _new_mode = _map[_arg.lower()]
                try:
                    from app.config_store import save_config as _save_cfg
                    _save_cfg({'VOICE_REPLY_MODE': _new_mode})
                    reply_text = f'已设置自动语音回复模式为：{_new_mode}'
                except Exception as _e:
                    logger.error(f"保存 VOICE_REPLY_MODE 失败: {_e}")
                    reply_text = '设置失败，请稍后再试。'
            send_reply(user_id, user_id, user_id, '[命令]/语音回复', reply_text, is_system_message=True)
            return True

        if normalized.startswith('/接听电话') or normalized.startswith('/call'):
            _arg = normalized.split(None, 1)[1].strip().lower() if len(normalized.split(None, 1)) > 1 else ''
            if _arg in ('开', '开启', 'on', '1'):
                _ok = _update_config_boolean('ENABLE_VOICE_CALL_ANSWER', True)
                reply_text = '已开启自动接听语音电话。' if _ok else '操作失败，请稍后再试。'
            elif _arg in ('关', '关闭', 'off', '0'):
                _ok = _update_config_boolean('ENABLE_VOICE_CALL_ANSWER', False)
                reply_text = '已关闭自动接听语音电话。' if _ok else '操作失败，请稍后再试。'
            else:
                _cur = '开启' if get_dynamic_config('ENABLE_VOICE_CALL_ANSWER', True) else '关闭'
                reply_text = f'自动接听语音电话：{_cur}\n用法：/接听电话 开 | /接听电话 关'
            send_reply(user_id, user_id, user_id, '[命令]/接听电话', reply_text, is_system_message=True)
            return True

        # 未匹配命令
        return False
    except Exception as e:
        logger.error(f"处理文本命令失败: {e}", exc_info=True)
        return False

def _voice_call_reply(text: str, caller: str) -> str:
    """4.9.0 语音电话：把对方说的话交给 DeepSeek 生成简短口语回复（尽量匹配来电联系人）。"""
    try:
        text = str(text or '').strip()
        if not text:
            return ''
        if not voice_api.get_voice_settings().get('ENABLE_VOICE_TTS', True):
            return ''
        target = None
        try:
            for u in user_names:
                if u and caller and (u == caller or u in caller or caller in str(u)):
                    target = u
                    break
        except Exception:
            target = None
        if not target:
            try:
                target = user_names[0] if len(user_names) == 1 else (caller or (user_names[0] if user_names else ''))
            except Exception:
                target = caller or ''
        if not target:
            return ''
        hint = ('现在正在和对方进行实时语音通话：请用自然、口语化、简短的一两句话回答（尽量不超过 45 个字），'
                '不要使用列表、表情符号、动作描写或括号；就像接电话聊天一样。')
        reply = get_deepseek_response(
            f"[语音通话] 对方说：{text}", target, store_context=True, max_tokens=200,
            extra_system_hint=hint,
        )
        reply = str(reply or '')
        if '</think>' in reply:
            reply = reply.split('</think>', 1)[1]
        try:
            reply, _markers = imagegen.split_image_markers(reply)
        except Exception:
            pass
        try:
            reply, _voice_marker = voice_api.split_voice_marker(reply)
        except Exception:
            pass
        reply = reply.replace('## 记忆片段', '').strip()
        return reply[:150]
    except Exception as e:
        logger.warning(f"语音电话生成回复失败: {e}")
        return ''


def handle_wxauto_message(msg, who, content_override=None):
    """
    处理来自Wxauto的消息，包括可能的提醒、图片/表情、链接内容获取和常规聊天。

    content_override: message_listener 处理后的内容（如群聊前缀/去除@后的文本），
    不直接改写 msg.content，避免只读消息对象报错或污染原始消息。
    """
    global can_send_messages # 引用全局变量以控制发送状态
    global last_received_message_timestamp # 引用全局变量以更新活动时间
    try:
        last_received_message_timestamp = time.time()
        username = who
        msgtype = getattr(msg, 'type', None)
        # 获取原始消息内容（优先使用监听器传入的处理后内容）
        if content_override is not None:
            original_content = content_override
        else:
            original_content = getattr(msg, 'content', None)
            if original_content is None:
                original_content = getattr(msg, 'text', None)
        if original_content is None:
            original_content = ''
        elif not isinstance(original_content, str):
            original_content = str(original_content)

        # 图片/表情可能没有文本内容，用占位符继续走识别流程；其它空消息直接返回
        if not original_content:
            if msgtype == 'image':
                original_content = '[图片]'
            elif msgtype == 'emotion':
                original_content = '[动画表情]'
            else:
                logger.warning("收到的消息没有内容。")
                return

        # 文本指令优先处理（如/重启、/清除临时记忆等）
        try:
            if _handle_text_command_if_any(original_content, username):
                return
        except Exception as e:
            logger.error(f"指令解析失败: {e}")

        # 重置该用户的自动消息计时器
        on_user_message(username)

        # --- 1. 提醒检查 (基于原始消息内容) ---
        reminder_keywords = ["每日","每天","提醒","提醒我", "定时", "分钟后", "小时后", "计时", "闹钟", "通知我", "叫我", "提醒一下", "倒计时", "稍后提醒", "稍后通知", "提醒时间", "设置提醒", "喊我"]
        if ENABLE_REMINDERS and any(keyword in original_content for keyword in reminder_keywords):
            # 工作区/画图请求（含“提醒/清单”等词，如“做一份提醒清单文件”“画一张提醒清单的图”）不应被误判为
            # 设置提醒；显式命令同样跳过。继续入队交给工作区/画图流程处理。
            try:
                _image_request_for_reminder = imagegen.is_image_request(original_content)
            except Exception:
                _image_request_for_reminder = False
            if (workspace_agent.is_work_request(original_content)
                    or _is_explicit_workspace_command(original_content)
                    or _image_request_for_reminder
                    or _is_explicit_image_command(original_content)):
                logger.info(
                    f"检测到工作区/画图请求或显式命令，跳过提醒解析并交由对应流程处理，用户 {username}: {original_content[:100]}"
                )
            else:
                logger.info(f"检测到可能的提醒请求，用户 {username}: {original_content}")
                # 尝试解析并设置提醒
                reminder_set = try_parse_and_set_reminder(original_content, username)
                # 如果成功设置了提醒，则处理完毕，直接返回
                if reminder_set:
                    logger.info(f"成功为用户 {username} 设置提醒，消息处理结束。")
                    return # 停止进一步处理此消息

        # --- 2. 图片/表情处理 (基于原始消息内容) ---
        img_path = None         # 图片路径
        is_emoji = False        # 是否为表情包
        # processed_content 初始化为原始消息，后续步骤可能修改它
        processed_content = original_content
        # 群聊消息的处理器内容带有群前缀；识别结果需要保留该前缀，避免上下文丢失群/发送者信息
        group_prefix = ''
        if original_content.startswith('[群聊消息-'):
            _prefix_end = original_content.find(']:')
            if _prefix_end != -1:
                group_prefix = original_content[:_prefix_end + 2]

        # 图片消息：优先 download()，失败回退到行截图（2 次 × 0.3s，不再长时间重试）
        if msgtype == 'image':
            if ENABLE_IMAGE_RECOGNITION:
                img_path = _capture_message_image(msg, username, for_emoji=False)
                if img_path:
                    is_emoji = False
                    processed_content = None  # 稍后替换为识别结果
                    logger.info(f"检测到图片消息，准备识别: {img_path}")
                else:
                    logger.warning("图片获取失败（download/截图均失败），将使用占位文本 '[图片]'。")
            else:
                logger.info("检测到图片消息，但图片识别功能已禁用。")

        # 表情消息：收到立即截屏识别（不再等待 3 秒定时器，也不阻塞其他会话）
        elif msgtype == 'emotion':
            if ENABLE_EMOJI_RECOGNITION:
                img_path = _capture_message_image(msg, username, for_emoji=True)
                if img_path:
                    is_emoji = True
                    processed_content = None  # 稍后替换为识别结果
                    logger.info("检测到动画表情，已截屏，准备识别...")
                else:
                    logger.warning("表情截屏失败，将使用占位文本 '[动画表情]'。")
            else:
                logger.info("检测到动画表情，但表情识别功能已禁用。")

        # 如果需要进行图片/表情识别
        if img_path:
            logger.info(f"开始识别图片/表情 - 用户 {username}: {img_path}")
            _vision_t0 = time.time()
            recognized_text = recognize_image_with_moonshot(img_path, is_emoji=is_emoji)
            _vision_elapsed = time.time() - _vision_t0
            placeholder = "[图片]" if not is_emoji else "[动画表情]"
            processed_content = recognized_text if recognized_text else placeholder
            if group_prefix and processed_content and not processed_content.startswith(group_prefix):
                processed_content = group_prefix + processed_content
            _safe_remove_temp_file(img_path)
            can_send_messages = True  # 兜底恢复，识别过程不阻塞其他会话
            logger.info(f"图片/表情识别完成（视觉请求 {_vision_elapsed:.2f}s），结果: {processed_content}")

        # --- 3. 链接内容不再本地抓取 ---
        # 保留原始 URL 在消息中，由 process_user_messages 按需附加 DeepSeek 服务端工具 deepseek_read_url。

        # --- 4. 记录用户消息到记忆 (如果启用) ---
        log_user_message_to_memory(username, processed_content)

        # --- 5. 将最终处理后的消息加入队列 ---
        # 只有在 processed_content 有效时才加入队列
        if processed_content:
            # 4.8.0：立即写入全局大脑并检查是否叫停/调整正在进行的拍照/朋友圈行动
            # （listener 线程执行，长耗时动作期间也能在数秒内收到取消指令）
            try:
                _brain_note_incoming(username, processed_content)
            except Exception as _brain_err:
                logger.debug(f"全局大脑入队记录失败（忽略）: {_brain_err}")
            # 获取当前时间戳，添加到消息内容前
            current_time_str = datetime.now().strftime("%Y-%m-%d %A %H:%M:%S")
            content_with_time = f"[{current_time_str}] {processed_content}" # 使用最终处理过的内容
            logger.info(f"准备将处理后的消息加入队列 - 用户 {username}: {content_with_time[:150]}...") # 日志截断防止过长

            sender_name = username # 发送者名字（对于好友聊天，who就是username）

            # 使用锁保护对共享队列的访问
            with queue_lock:
                # 如果用户队列不存在，则初始化
                if username not in user_queues:
                    user_queues[username] = {
                        'messages': [content_with_time],
                        'sender_name': sender_name,
                        'username': username,
                        'last_message_time': time.time(),
                        'enqueued_at': time.time(),
                    }
                    logger.info(f"已为用户 {sender_name} 初始化消息队列并加入消息。")
                else:
                    # 用户队列已存在，追加消息并管理队列长度
                    user_queues[username]['messages'].append(content_with_time)
                    # 更新最后消息时间戳
                    user_queues[username]['last_message_time'] = time.time()
                    logger.info(f"用户 {sender_name} 的消息已加入队列（当前 {len(user_queues[username]['messages'])} 条）并更新时间。")
        else:
            # 如果经过所有处理后 processed_content 变为 None 或空字符串，则记录警告
            logger.warning(f"在处理后未找到用户 {username} 的可处理内容。原始消息: '{original_content}'")

    except Exception as e:
        can_send_messages = True # 确保发生错误时可以恢复发送消息
        logger.error(f"消息处理失败 (handle_wxauto_message): {str(e)}", exc_info=True)

def _queue_is_auto_generated(user_id):
    """判断队列中等待处理的消息是否由系统自动触发（主动消息），用于失败时避免发送错误回复。"""
    with queue_lock:
        data = user_queues.get(user_id)
        if not isinstance(data, dict):
            return False
        messages = data.get('messages') or []
        text = ' '.join(str(m) for m in messages)
    return "触发主动发消息：" in text


def _handle_inactive_user(username):
    """处理单个用户队列；任何异常都不会向上抛出，必要时发送符合人设的错误提示。"""
    auto_generated = _queue_is_auto_generated(username)
    try:
        process_user_messages(username)
        return True
    except Exception as e:
        logger.error(f"处理用户 '{username}' 的消息队列失败: {e}", exc_info=True)
        if auto_generated:
            logger.info(f"该消息为主动消息，已跳过错误提示发送 (用户: {username})。")
            return False
        try:
            send_error_reply(
                username,
                f"系统处理用户消息时发生了内部错误（{type(e).__name__}），暂时无法回复。"
                "请用你的语气向用户表达歉意，说明稍后会再回复，不要提及技术细节。",
                "抱歉呀，我这边刚刚出了点小状况，稍后再回复你～",
                "消息处理异常",
            )
        except Exception as send_err:
            logger.critical(f"发送错误提示也失败 (用户: {username}): {send_err}", exc_info=True)
        return False


def check_inactive_users():
    global can_send_messages
    while True:
        try:
            # 动态读取队列等待时间（config 现为 2s；旧配置缺键/非法时回退 2s）
            queue_wait = _dynamic_float('QUEUE_WAITING_TIME', 2.0)
            if queue_wait < 0:
                queue_wait = 0.0
            current_time = time.time()
            inactive_users = []
            with queue_lock:
                for username, user_data in list(user_queues.items()):
                    last_time = user_data.get('last_message_time', 0)
                    if current_time - last_time >= queue_wait and can_send_messages and not is_sending_message:
                        inactive_users.append(username)

            for username in inactive_users:
                # 单个用户处理失败不能导致整个检查线程退出
                _handle_inactive_user(username)

            # 快速轮询：2s 队列等待时每 0.2s 检查一次，避免 1s 轮询把实际等待拉长到 2-3s
            poll_interval = 0.2 if queue_wait <= 3.0 else 0.25
            time.sleep(poll_interval)
        except Exception as e:
            logger.error(f"非活跃用户检查线程异常: {e}", exc_info=True)
            time.sleep(0.5)

# ============================================================================
# 工作区集成（每个聊天一个 Workspace；命令 /工作区 /发文件 /工作；文件发送）
# 说明：所有文件操作/校验均委托 app.workspaces / app.workspace_agent，
#       严格限制在当前聊天自己的工作区内；bot 侧只负责命令路由、发送与上下文保存。
# ============================================================================
_WS_LIST_CMD_RE = re.compile(r'^/(?:工作区|workspace)(?:\s+|$)', re.I)
_WS_SEND_CMD_RE = re.compile(r'^/(?:发文件|发送文件|send_file|sendfile)(?:\s+|$)', re.I)
_WS_WORK_CMD_RE = re.compile(r'^/(?:工作|work)(?:\s+|$)', re.I)
_WORKSPACE_SEND_GAP = 0.15


def _workspace_parse_command(cleaned):
    """解析显式工作区命令，返回 (kind, arg)；kind: list/send/work/None。"""
    s = str(cleaned or '').strip()
    m = _WS_SEND_CMD_RE.match(s)
    if m:
        return 'send', s[m.end():].strip()
    m = _WS_LIST_CMD_RE.match(s)
    if m:
        return 'list', s[m.end():].strip()
    m = _WS_WORK_CMD_RE.match(s)
    if m:
        return 'work', s[m.end():].strip()
    return None, ''


def _workspace_format_size(size):
    try:
        n = int(size or 0)
    except (TypeError, ValueError):
        return '0B'
    if n < 1024:
        return f"{n}B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f}KB"
    return f"{n / 1024 / 1024:.1f}MB"


def _workspace_safe_text(value):
    """回复文本中把 Windows 反斜杠统一成正斜杠：send_reply 会按反斜杠分段，避免路径被拆成多行。"""
    return str(value or '').replace('\\', '/')


def _workspace_list_text(ws, limit=50, extra_header=''):
    """工作区路径 + 递归文件列表（最多 limit 个）；回复文本避免括号，防止 REMOVE_PARENTHESES 误删。"""
    lines = []
    if extra_header:
        lines.append(str(extra_header).rstrip())
    lines.append(f"工作区：{_workspace_safe_text(ws)}")
    try:
        rows = workspace_api.list_all_files(ws, limit=limit)
    except Exception as e:
        lines.append(f"读取文件列表失败：{e}")
        return "\n".join(lines)
    if rows:
        lines.append(f"文件：{len(rows)} 个")
        for row in rows:
            rel = row.get('path') or ''
            lines.append(f"- {rel}  [{_workspace_format_size(row.get('size'))}]")
        if len(rows) >= limit:
            lines.append(f"仅显示前 {limit} 个文件")
    else:
        lines.append("文件：暂无")
    lines.append("发送：/发文件 <文件名>；让 AI 干活：/工作 <任务>")
    return "\n".join(lines)


def _workspace_send_result_ok(result):
    """判断 wx.SendFiles 返回是否成功（兼容 dict status / is_success / 布尔值）。"""
    if result is None:
        return False
    try:
        status = None
        success_attr = None
        if isinstance(result, dict):
            status = result.get('status')
            if status is None:
                status = result.get('result')
            if 'is_success' in result:
                success_attr = result.get('is_success')
        else:
            status = getattr(result, 'status', None)
            success_attr = getattr(result, 'is_success', None)
        if isinstance(success_attr, bool):
            return success_attr
        if status is not None:
            s = str(status).strip().lower()
            if s in ('成功', 'success', 'ok', '1', 'true', 'yes', 'done'):
                return True
            if s in ('失败', 'fail', 'failed', 'error', '0', 'false', 'no'):
                return False
        return bool(result)
    except Exception:
        return False


def _workspace_validate_item(ws, item):
    """再次按工作区规则校验待发送文件，返回 validate_send_file 的 info。"""
    if not isinstance(item, dict):
        raise workspace_api.WorkspaceError("无效的文件信息")
    rel = item.get('path')
    if not rel:
        abs_path = item.get('abs_path')
        if not abs_path:
            raise workspace_api.WorkspaceError("缺少文件路径")
        try:
            rel = Path(str(abs_path)).resolve().relative_to(Path(ws).resolve()).as_posix()
        except Exception:
            raise workspace_api.WorkspaceError("路径超出了当前聊天的工作区范围")
    return workspace_api.validate_send_file(ws, str(rel))


def _workspace_send_one(user_id, ws, item):
    """校验并发送单个工作区文件；返回 (ok, error, name)。"""
    fallback_name = '文件'
    if isinstance(item, dict):
        fallback_name = str(item.get('name') or item.get('path') or item.get('abs_path') or '文件')
    try:
        info = _workspace_validate_item(ws, item)
        name = info['name']
        abs_path = info['abs_path']
    except workspace_api.WorkspaceError as e:
        return False, str(e), fallback_name
    except Exception as e:
        return False, f"校验文件失败：{e}", fallback_name
    try:
        result = wx.SendFiles(filepath=abs_path, who=user_id)
    except Exception as e:
        logger.error(f"工作区文件发送异常 - 用户 '{user_id}', 文件 {abs_path}: {e}", exc_info=True)
        return False, f"{type(e).__name__}: {str(e)[:120]}", name
    if _workspace_send_result_ok(result):
        logger.info(f"工作区文件已发送 - 用户 '{user_id}': {info['path']} [{info['size']}B]")
        return True, '', name
    logger.error(f"工作区文件发送失败 - 用户 '{user_id}', 文件 {abs_path}, 返回: {result!r}")
    detail = ''
    try:
        if isinstance(result, dict):
            detail = str(result.get('message') or result.get('status') or result)
        else:
            detail = str(result)
    except Exception:
        detail = ''
    return False, f"微信返回失败：{detail[:160]}", name


def _workspace_send_items(user_id, ws, items):
    """顺序发送多个文件（小间隔）；返回 (sent_names, failed[(name, err)])。"""
    sent = []
    failed = []
    item_list = list(items or [])
    total = len(item_list)
    for idx, item in enumerate(item_list):
        ok, err, name = _workspace_send_one(user_id, ws, item)
        if ok:
            sent.append(name)
        else:
            failed.append((name, err))
        if idx < total - 1:
            time.sleep(_WORKSPACE_SEND_GAP)
    return sent, failed


def _workspace_parse_send_targets(ws, remainder):
    """解析 /发文件 路径：优先把整个剩余文本当作一个路径（支持空格）；
    失败后按逗号/分号/换行拆分多文件。返回 (infos, errors[(name, err)])。"""
    raw = str(remainder or '').strip()
    if not raw:
        return [], []
    first_err = ''
    try:
        info = workspace_api.validate_send_file(ws, raw)
        return [info], []
    except workspace_api.WorkspaceError as e:
        first_err = str(e)
    except Exception as e:
        first_err = f"校验文件失败：{e}"
    parts = [p.strip().strip('"').strip("'") for p in re.split(r'[,\n;，；]+', raw) if p.strip()]
    if len(parts) <= 1:
        return [], [(raw, first_err or f"要发送的文件不存在：{raw}")]
    infos = []
    errors = []
    for part in parts:
        try:
            infos.append(workspace_api.validate_send_file(ws, part))
        except workspace_api.WorkspaceError as e:
            errors.append((part, str(e)))
        except Exception as e:
            errors.append((part, f"校验文件失败：{e}"))
    return infos, errors


def _workspace_collect_pending(ws, result):
    """优先取 agent 的 pending_send；若为空但 files_created 非空，则自动补全待发送列表。"""
    pending = list(result.get('pending_send') or [])
    if pending:
        return pending
    out = []
    for rel in list(result.get('files_created') or [])[:5]:
        try:
            out.append(workspace_api.validate_send_file(ws, str(rel)))
        except Exception:
            continue
    return out


def _workspace_recent_messages(user_id, limit=8):
    """读取当前聊天在追加本轮之前的最近上下文（仅 user/assistant 文本）。"""
    try:
        with queue_lock:
            load_chat_contexts()
            history = list(chat_contexts.get(user_id) or [])
        out = []
        for item in history[-max(1, int(limit)):]:
            if not isinstance(item, dict):
                continue
            role = item.get('role')
            content = item.get('content')
            if role in ('user', 'assistant') and isinstance(content, str) and content.strip():
                out.append({'role': role, 'content': content})
        return out
    except Exception as e:
        logger.warning(f"读取工作区历史上下文失败 (用户 {user_id}): {e}")
        return []


def _workspace_store_context(user_id, task, summary, files):
    """工作区任务完成后写入一轮 user task + assistant summary（load/append/trim/save 仅一次）。"""
    try:
        file_names = []
        for item in files or []:
            if isinstance(item, dict):
                name = item.get('name') or item.get('path')
            else:
                name = str(item)
            if name and str(name) not in file_names:
                file_names.append(str(name))
        assistant_content = str(summary or '').strip() or '任务已完成。'
        if file_names and not all(name in assistant_content for name in file_names):
            assistant_content = assistant_content.rstrip() + "\n[本次文件] " + ", ".join(file_names)
        context_limit = MAX_GROUPS * 2
        with queue_lock:
            load_chat_contexts()
            ctx = chat_contexts.setdefault(user_id, [])
            ctx.append({'role': 'user', 'content': str(task or '').strip()})
            ctx.append({'role': 'assistant', 'content': assistant_content})
            if len(ctx) > context_limit:
                chat_contexts[user_id] = ctx[-context_limit:]
            save_chat_contexts()
        return True
    except Exception as e:
        logger.error(f"保存工作区任务上下文失败 (用户 {user_id}): {e}", exc_info=True)
        return False


def _workspace_send_text(user_id, sender_name, username, original, text, is_system_message=True):
    try:
        send_reply(user_id, sender_name, username, original, text, is_system_message=is_system_message)
        return True
    except Exception as e:
        logger.error(f"发送工作区提示失败 (用户 {user_id}): {e}", exc_info=True)
        return False


def _handle_workspace_send_command(user_id, sender_name, username, cleaned, arg, started):
    """/发文件 /发送文件 /sendfile：发送工作区内已有文件；返回 handled outcome。"""
    try:
        ws = workspace_api.ensure_wechat_workspace(user_id)
    except Exception as e:
        logger.error(f"发文件命令获取工作区失败 (用户 {user_id}): {e}")
        text = f"工作区不可用：{_workspace_safe_text(e)}"
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, text, True)
        return {'handled': True, 'reply_sent': ok, 'label': '发文件失败', 'elapsed': time.time() - started}

    raw = str(arg or '').strip()
    if not raw or raw.lower() in ('列表', 'list', '文件列表', 'ls'):
        header = '请指定要发送的文件，多个文件用逗号、分号或换行分隔：' if not raw else '可发送的文件：'
        try:
            text = _workspace_list_text(ws, limit=50, extra_header=header)
        except Exception as e:
            text = f"读取工作区文件列表失败：{_workspace_safe_text(e)}"
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, text, True)
        return {'handled': True, 'reply_sent': ok, 'label': '发文件列表', 'elapsed': time.time() - started}

    infos, errors = _workspace_parse_send_targets(ws, raw)
    sent, failed = _workspace_send_items(user_id, ws, infos)
    for name, err in (errors or []):
        failed.append((name, err))

    parts = []
    if sent:
        parts.append(f"已发送文件：{len(sent)} 个\n" + "\n".join(f"- {_workspace_safe_text(name)}" for name in sent))
    if failed:
        parts.append(
            f"发送失败：{len(failed)} 个\n"
            + "\n".join(f"- {_workspace_safe_text(name)}：{_workspace_safe_text(err)}" for name, err in failed)
        )
    text = "\n".join(parts) if parts else "发送失败：没有可发送的文件。"
    ok = _workspace_send_text(user_id, sender_name, username, cleaned, text, True)
    logger.info(f"/发文件命令完成 - 用户 '{user_id}': 成功 {len(sent)} 个，失败 {len(failed)} 个，耗时 {time.time() - started:.2f}s")
    return {
        'handled': True,
        'reply_sent': ok,
        'label': f"发文件(发{len(sent)}/败{len(failed)})",
        'elapsed': time.time() - started,
        'sent': sent,
        'failed': failed,
    }


def _handle_workspace_message(user_id, sender_name, username, merged_message):
    """在普通回复前处理工作区命令/任务；返回 outcome（已处理）或 None（普通聊天）。

    - /工作区 /workspace：列出工作区与文件（不写上下文）。
    - /发文件 /发送文件 /sendfile [path|列表]：发送工作区内已有文件（严格校验，不写上下文）。
    - /工作 /work 空任务：返回用法。
    - 工作请求：同步运行 workspace_agent；先发总结，再逐个发送 pending_send，失败补发错误；
      最后仅写入一轮 user task + assistant summary（不调用 get_deepseek_response）。
    """
    try:
        cleaned = workspace_agent.strip_chat_envelope(merged_message)
    except Exception:
        cleaned = str(merged_message or '').strip()
    if not cleaned:
        return None
    started = time.time()
    cmd, arg = _workspace_parse_command(cleaned)

    # --- /工作区 /workspace ---
    if cmd == 'list':
        try:
            ws = workspace_api.ensure_wechat_workspace(user_id)
            text = _workspace_list_text(ws, limit=50)
        except Exception as e:
            logger.error(f"工作区列表失败 (用户 {user_id}): {e}")
            text = f"工作区不可用：{_workspace_safe_text(e)}"
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, text, True)
        return {'handled': True, 'reply_sent': ok, 'label': '工作区命令', 'elapsed': time.time() - started}

    # --- /发文件 /发送文件 /sendfile ---
    if cmd == 'send':
        return _handle_workspace_send_command(user_id, sender_name, username, cleaned, arg, started)

    # --- 画图请求（显式/自然）优先于自然语言工作请求，交给后面的 _handle_image_message；
    #     但 /工作、/工作区、/发文件 等显式工作区命令仍先处理（cmd 非 None）。 ---
    if cmd is None:
        try:
            if imagegen.is_image_request(merged_message):
                return None
        except Exception as img_detect_err:
            logger.debug(f"画图意图判断失败 (用户 {user_id}): {img_detect_err}")

    # --- 普通聊天不拦截；自然语言工作请求由 workspace_agent 判断 ---
    try:
        is_work = workspace_agent.is_work_request(merged_message)
    except Exception as e:
        logger.warning(f"工作区意图判断失败 (用户 {user_id}): {e}")
        is_work = False
    if not is_work:
        return None

    try:
        task = workspace_agent.extract_work_task(merged_message)
    except Exception:
        task = cleaned
    if not task:
        usage = (
            "用法：/工作 帮我做一份周报并发送给我；也可直接说"
            "“帮我做个表格发给我”“写一份周报发我”“整理成文档”。"
        )
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, usage, True)
        return {'handled': True, 'reply_sent': ok, 'label': '工作区用法', 'elapsed': time.time() - started}

    # --- 确保当前聊天工作区 ---
    try:
        ws = workspace_api.ensure_wechat_workspace(user_id)
    except Exception as e:
        logger.error(f"工作区创建失败 (用户 {user_id}): {e}")
        ok = _workspace_send_text(
            user_id, sender_name, username, cleaned,
            f"工作区任务执行失败：{_workspace_safe_text(e)}", True,
        )
        return {'handled': True, 'reply_sent': ok, 'label': '工作区失败', 'elapsed': time.time() - started}

    # --- 角色 prompt + 最近 8 条历史（追加本轮之前） ---
    try:
        role_prompt = get_user_prompt(user_id) or "你是一个乐于助人的助手。"
    except Exception as e:
        logger.warning(f"读取用户 {user_id} 的角色 prompt 失败，使用默认提示: {e}")
        role_prompt = "你是一个乐于助人的助手。"
    history = _workspace_recent_messages(user_id, limit=8)

    logger.info(
        f"开始工作区任务 - 用户 '{user_id}': {task[:100]}...（工作区: {ws}；历史 {len(history)} 条）"
    )
    agent_t0 = time.time()
    try:
        result = workspace_agent.run_workspace_task(
            task,
            ws,
            chat_name=user_id,
            system_prompt=role_prompt,
            context_messages=history,
        )
    except workspace_agent.WorkspaceAgentError as e:
        elapsed = time.time() - agent_t0
        logger.error(f"工作区任务失败 - 用户 '{user_id}'（耗时 {elapsed:.2f}s）: {e}")
        ok = _workspace_send_text(
            user_id, sender_name, username, cleaned,
            f"工作区任务执行失败：{_workspace_safe_text(e)}", True,
        )
        return {'handled': True, 'reply_sent': ok, 'label': f"工作区失败({elapsed:.1f}s)", 'elapsed': elapsed}
    except Exception as e:
        elapsed = time.time() - agent_t0
        logger.error(f"工作区任务异常 - 用户 '{user_id}'（耗时 {elapsed:.2f}s）: {e}", exc_info=True)
        ok = _workspace_send_text(
            user_id, sender_name, username, cleaned,
            f"工作区任务执行失败：{type(e).__name__}: {_workspace_safe_text(str(e)[:160])}", True,
        )
        return {'handled': True, 'reply_sent': ok, 'label': f"工作区失败({elapsed:.1f}s)", 'elapsed': elapsed}

    elapsed = time.time() - agent_t0
    if not isinstance(result, dict):
        result = {}
    summary = str(result.get('reply') or '').strip() or '任务已完成。'
    pending = _workspace_collect_pending(ws, result)

    # 1) 先发总结（默认 send_reply，会记录记忆日志；不做普通 AI 调用）
    summary_sent = _workspace_send_text(user_id, sender_name, username, cleaned, summary, is_system_message=False)
    # 2) 再逐个发送文件（校验 + 小间隔 + 结果检查）
    sent, failed = _workspace_send_items(user_id, ws, pending)
    # 3) 发送失败补发错误提示
    if failed:
        fail_lines = [
            f"- {_workspace_safe_text(name)}：{_workspace_safe_text(err)}" for name, err in failed
        ]
        _workspace_send_text(
            user_id, sender_name, username, cleaned,
            "文件发送失败：\n" + "\n".join(fail_lines), is_system_message=True,
        )
    # 4) 仅保存一轮上下文（不调用 get_deepseek_response）
    _workspace_store_context(user_id, task, summary, pending)

    logger.info(
        f"⏱ 工作区任务完成 - 用户 '{user_id}': 耗时 {elapsed:.2f}s | rounds={result.get('rounds')} | "
        f"工具调用={result.get('tool_calls')} | 生成文件={len(result.get('files_created') or [])} | "
        f"待发送={len(pending)} | 发送成功={len(sent)} | 发送失败={len(failed)}"
    )
    label = '工作区'
    if pending or failed:
        label = f"工作区(发{len(sent)}/败{len(failed)})"
    return {
        'handled': True,
        'reply_sent': bool(summary_sent or sent),
        'label': label,
        'elapsed': elapsed,
        'sent': sent,
        'failed': failed,
    }


# ============================================================================
# 全局 Agent 集成（4.10.0：跨会话转告 / 模型自主发图 / 微信全局任务）
# ============================================================================

def _wechat_listen_names():
    """监听列表 LISTEN_LIST 里的聊天对象名（去重、按配置顺序）。"""
    try:
        listen = get_dynamic_config('LISTEN_LIST', LISTEN_LIST) or LISTEN_LIST or []
    except Exception:
        listen = LISTEN_LIST or []
    if not isinstance(listen, (list, tuple)):
        return []
    names = []
    for entry in listen:
        if isinstance(entry, (list, tuple)):
            name = str(entry[0]).strip() if entry else ''
        elif isinstance(entry, str):
            name = entry.strip()
        else:
            name = ''
        if name and name not in names:
            names.append(name)
    return names


def _wechat_agent_post_moment(user_id, task_text='', *, text='', count=1, privacy='', fresh=False):
    """全局 Agent 的 post_moment 工具实现：文案 → 选图/补拍 → 发布 → 记录状态。

    与聊天发朋友圈（_handle_moments_chat_action）同一套流水线，只是不单独发 ack
    （总结由 Agent 统一给出），并且所有内容都由 Agent 决定：
      * count<=0：纯文字朋友圈（不带图片）；
      * count==1：单图；count>=9：九宫格；
      * fresh=True：不复用工作区已有照片，全部重新生成。
    """
    started = time.time()
    cfg = _moments_read_config()
    now_dt = datetime.now()
    try:
        requested_count = int(count)
    except Exception:
        requested_count = 1
    text_only = requested_count <= 0
    want_nine = requested_count >= 9
    fresh = bool(fresh)
    privacy_value = moments_api.normalize_privacy(
        privacy or cfg.get('privacy') or '公开', default=cfg.get('privacy') or '公开'
    )
    request_text = str(task_text or '').strip() or ('发一条纯文字朋友圈' if text_only else '发一条朋友圈')

    action_id = ''
    try:
        _action = global_brain_api.begin_action(
            "moments", user_id,
            detail=("发一条纯文字朋友圈" if text_only else ("发一条九宫格朋友圈" if want_nine else "发一条朋友圈")),
            count=0 if text_only else (9 if want_nine else 1), privacy=_brain_privacy(user_id), path=GLOBAL_BRAIN_FILE,
        )
        action_id = str(_action.get("id") or "")
    except Exception as e:
        logger.debug(f"全局 Agent 创建朋友圈行动记录失败（忽略）: {e}")

    def _cancelled():
        if not action_id:
            return False
        try:
            return bool(global_brain_api.action_cancel_requested(action_id, path=GLOBAL_BRAIN_FILE).get("cancel"))
        except Exception:
            return False

    def _finish(status, detail=''):
        if not action_id:
            return
        try:
            global_brain_api.finish_action(action_id, status=status, detail=detail, path=GLOBAL_BRAIN_FILE)
        except Exception as e:
            logger.debug(f"全局 Agent 结束朋友圈行动记录失败（忽略）: {e}")

    # 1) 文案：模型/用户指定了就用，否则自动写
    moment_text = str(text or '').strip()
    state = None
    if not moment_text:
        try:
            state = moments_api.load_state(MOMENTS_STATE_FILE, now=now_dt)
            recent_texts = moments_api.recent_post_texts(state, limit=5)
        except Exception:
            state = None
            recent_texts = []
        try:
            moment_text = _moments_generate_text(
                cfg.get('prompt') or moments_api.DEFAULT_MOMENTS_PROMPT,
                recent_texts, now_dt, request_text=request_text,
            )
        except Exception as e:
            logger.error(f"全局 Agent 发朋友圈：生成文案失败 - 用户 '{user_id}': {e}")
            _finish("error", "文案生成失败")
            return {"ok": False, "error": f"朋友圈文案没想好，没有发布：{str(e)[:100]}"}
    if _cancelled():
        _finish("canceled", "用户叫停")
        return {"ok": False, "error": "用户叫停，没有发布朋友圈"}

    # 2) 图片：纯文字跳过；否则复用工作区已有照片（fresh=True 时不复用），不够再补拍/生成
    if text_only:
        images, selfie_count, landscape_count, reused, generated = [], 0, 0, 0, 0
    else:
        try:
            decision = {"count": 9 if want_nine else 1, "counts_explicit": True, "privacy": privacy_value}
            images, selfie_count, landscape_count, reused, generated = _select_moments_assets(
                user_id, decision, want_nine=want_nine, cleaned=request_text, cancel_check=_cancelled,
                reuse_existing=not fresh,
            )
        except _GlobalActionCancelled:
            _finish("canceled", "用户叫停")
            return {"ok": False, "error": "用户叫停，没有发布朋友圈"}
        except Exception as e:
            logger.error(f"全局 Agent 发朋友圈：准备图片失败 - 用户 '{user_id}': {e}", exc_info=True)
            images, selfie_count, landscape_count, reused, generated = [], 0, 0, 0, 0
    if _cancelled():
        _finish("canceled", "用户叫停")
        return {"ok": False, "error": "用户叫停，没有发布朋友圈"}
    if want_nine and not images:
        _finish("error", "九宫格图片准备失败")
        return {"ok": False, "error": "九宫格的照片没准备好，没有发布"}

    # 3) 发布（单次尝试，失败不自动重试）
    logger.info(
        f"全局 Agent 发朋友圈：准备发布 - 用户 '{user_id}'，隐私={privacy_value}，图片={len(images)} 张"
        f"（自拍 {selfie_count} / 风景 {landscape_count}，复用 {reused}，新生成 {generated}）"
    )
    ok, retryable, err = _moments_publish(moment_text, image_paths=images, privacy=privacy_value)
    if not ok:
        logger.error(f"全局 Agent 发朋友圈失败 - 用户 '{user_id}': {err}（retryable={retryable}）")
        _finish("error", f"发布失败：{str(err)[:120]}")
        return {"ok": False, "error": f"朋友圈没发出去：{str(err)[:160]}"}

    # 4) 记录朋友圈状态（自动朋友圈避免重复 / 复用文案）
    try:
        if state is None:
            state = moments_api.load_state(MOMENTS_STATE_FILE, now=now_dt)
        _moments_record_success(
            state, slot=f"agent:{int(time.time())}", text=moment_text, privacy=privacy_value,
            image=(images[0] if images else ""), source="chat", now_epoch=time.time(),
        )
        moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)
    except Exception as e:
        logger.debug(f"记录全局 Agent 朋友圈状态失败（忽略）: {e}")
    if want_nine and images:
        try:
            _replace_photo_promise_facts(f"{selfie_count + landscape_count}张")
        except Exception as e:
            logger.debug(f"替换拍照承诺记忆失败（忽略）: {e}")
    _finish("done", "已发布纯文字朋友圈" if not images else f"已发布 {len(images)} 张图朋友圈")
    logger.info(
        f"⏱ 全局 Agent 发朋友圈完成 - 用户 '{user_id}': {len(images)} 张图（纯文字={text_only}，fresh={fresh}），"
        f"复用 {reused}，新生成 {generated}，耗时 {time.time() - started:.2f}s"
    )
    return {
        "ok": True, "text": moment_text, "images": len(images), "privacy": privacy_value,
        "selfie": selfie_count, "landscape": landscape_count, "text_only": text_only,
    }


def _wechat_agent_gateway(user_id, *, listen_names=None, workspace=None):
    """组装全局 Agent 网关：绑定当前聊天的微信客户端 + 语音/朋友圈/记忆/生图回调。"""
    wx_obj = globals().get('wx')
    names = list(listen_names) if listen_names is not None else _wechat_listen_names()

    def _publish_moment(text, privacy, count, task_text, fresh=False):
        return _wechat_agent_post_moment(user_id, task_text, text=text, count=count, privacy=privacy, fresh=fresh)

    def _send_voice(chat_name, text):
        try:
            settings = voice_api.get_voice_settings()
        except Exception:
            settings = None
        return voice_api.send_voice_text(chat_name, text, settings=settings)

    def _remember(text, importance):
        added = global_memory_api.add_facts(
            [{'text': text, 'importance': importance}], source='wechat-agent', path=GLOBAL_MEMORY_FILE,
        )
        return {'ok': True, 'added': len(added or [])}

    def _generate_image(prompt, ws):
        # prompt 是全局 Agent 自己写好的完整提示词，直接生成，不再套固定润色模板
        return imagegen.generate_image(prompt, ws, orientation='landscape', enhance=False, request_text=prompt)

    return wechat_agent.WeChatGateway(
        wx_obj,
        listen_chats=names,
        current_chat=str(user_id or ''),
        workspace=workspace,
        publish_moment=_publish_moment,
        send_voice=_send_voice,
        remember=_remember,
        generate_image=_generate_image,
    )


def _run_wechat_agent_task(user_id, sender_name, username, original_message, task, *, store_round=True):
    """同步执行一次全局 Agent 任务并发送自然语言总结。

    store_round=True：命令 / 自然语言入口（前面没有 AI 回复）→ 写一轮 user task + assistant summary；
    store_round=False：AI 回复里 [全局: ...] 标记入口 → 仅发送总结，由调用方合并并替换最后一条 assistant 上下文。
    """
    started = time.time()
    cleaned = workspace_agent.strip_chat_envelope(original_message) or str(original_message or '').strip()
    listen_names = _wechat_listen_names()
    try:
        ws = workspace_api.ensure_wechat_workspace(user_id)
    except Exception as e:
        logger.warning(f"全局 Agent：获取工作区失败，将不带工作区继续 (用户 {user_id}): {e}")
        ws = None
    try:
        role_prompt = get_user_prompt(user_id) or ''
    except Exception as e:
        logger.warning(f"全局 Agent：读取角色 prompt 失败 (用户 {user_id}): {e}")
        role_prompt = ''
    history = _workspace_recent_messages(user_id, limit=8)
    gateway = _wechat_agent_gateway(user_id, listen_names=listen_names, workspace=ws)

    logger.info(
        f"开始全局 Agent 任务 - 用户 '{user_id}': {str(task)[:100]}... "
        f"（监听列表: {'、'.join(listen_names) or '空'}；历史 {len(history)} 条）"
    )

    def _fail(msg):
        try:
            _workspace_send_text(user_id, sender_name, username, cleaned, msg, False)
            sent = True
        except Exception:
            sent = False
        return {
            'handled': True, 'reply_sent': sent, 'label': '全局Agent失败',
            'elapsed': time.time() - started, 'summary': '', 'actions': [],
        }

    try:
        result = wechat_agent.run_wechat_task(
            task, gateway, chat_name=user_id, system_prompt=role_prompt, context_messages=history,
        )
    except wechat_agent.WeChatAgentError as e:
        logger.error(f"全局 Agent 任务失败 - 用户 '{user_id}'（耗时 {time.time() - started:.2f}s）: {e}")
        return _fail(f"全局任务执行失败：{_workspace_safe_text(str(e)[:200])}")
    except Exception as e:
        logger.error(f"全局 Agent 任务异常 - 用户 '{user_id}'（耗时 {time.time() - started:.2f}s）: {e}", exc_info=True)
        return _fail(f"全局任务执行失败：{_workspace_safe_text(str(e)[:200])}")

    elapsed = time.time() - started
    summary = str(result.get('reply') or '').strip() or '全局任务已完成。'
    actions = list(result.get('actions') or [])
    ok = _workspace_send_text(user_id, sender_name, username, cleaned, summary, False)
    if store_round:
        _store_context_round(user_id, task, summary)
    logger.info(
        f"⏱ 全局 Agent 任务完成 - 用户 '{user_id}': 耗时 {elapsed:.2f}s | rounds={result.get('rounds')} | "
        f"工具调用={result.get('tool_calls')} | 成功发送类操作={len(actions)} | 动作={actions}"
    )
    return {
        'handled': True, 'reply_sent': bool(ok), 'label': '全局Agent', 'elapsed': elapsed,
        'summary': summary, 'actions': actions,
    }


def _handle_wechat_agent_message(user_id, sender_name, username, merged_message):
    """全局 Agent 入口：显式 /全局 命令，或自然语言全局请求（转告 / 查记录 / 好友申请…）。

    未命中返回 None（继续走原有的全局行动/工作区/画图/普通聊天路由）。
    """
    try:
        cleaned = workspace_agent.strip_chat_envelope(merged_message)
    except Exception:
        cleaned = str(merged_message or '').strip()
    if not cleaned:
        return None
    started = time.time()
    is_cmd, cmd_task = wechat_agent.parse_global_command(cleaned)
    if is_cmd:
        task = cmd_task
    else:
        listen_names = _wechat_listen_names()
        try:
            hit = wechat_agent.is_global_request(cleaned, listen_names=listen_names, current_chat=str(user_id))
        except Exception as e:
            logger.warning(f"全局 Agent 意图判断失败 (用户 {user_id}): {e}")
            hit = False
        if not hit:
            return None
        task = cleaned
    if not str(task or '').strip():
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, wechat_agent.GLOBAL_AGENT_USAGE, False)
        return {'handled': True, 'reply_sent': ok, 'label': '全局Agent用法', 'elapsed': time.time() - started}
    return _run_wechat_agent_task(user_id, sender_name, username, merged_message, task, store_round=True)


# ============================================================================
# 图像生成集成（/画图 命令、自然语言、AI 回复里的 [画图: ...] 自动配图）
# ============================================================================
_IMAGE_USAGE_TEXT = (
    "用法：/画图 画面描述。例如：/画图 一只橘猫在洒满阳光的窗台上睡觉。"
    "默认 720P 横图并由 SeedVR2 超分到 2K；加“竖版/手机壁纸”出竖图，加“方图/头像”出方图。"
)
_IMAGE_ACK_TEXT = "好，正在画，稍等一会儿～"
_IMAGE_CAPTION_TEXT = "画好了，2K 图片发给你。"
_IMAGE_MARKER_CAPTION_TEXT = "配图来啦～"


def _store_context_round(user_id, user_content, assistant_content):
    """在 queue_lock 内写入一轮 user/assistant 上下文并裁剪保存（图像生成命令/自然请求使用）。"""
    try:
        context_limit = MAX_GROUPS * 2
        with queue_lock:
            load_chat_contexts()
            ctx = chat_contexts.setdefault(user_id, [])
            ctx.append({'role': 'user', 'content': str(user_content or '').strip()})
            ctx.append({'role': 'assistant', 'content': str(assistant_content or '').strip()})
            if len(ctx) > context_limit:
                chat_contexts[user_id] = ctx[-context_limit:]
            save_chat_contexts()
        _brain_note_assistant(user_id, assistant_content)
        return True
    except Exception as e:
        logger.error(f"保存上下文失败 (用户 {user_id}): {e}", exc_info=True)
        return False


def _replace_last_assistant_context(user_id, content):
    """把最近一条 assistant 上下文替换为 clean 文本（移除 AI 回复中的 [画图: ...] 标记）。"""
    try:
        with queue_lock:
            load_chat_contexts()
            ctx = chat_contexts.get(user_id) or []
            for idx in range(len(ctx) - 1, -1, -1):
                if isinstance(ctx[idx], dict) and ctx[idx].get('role') == 'assistant':
                    # Marker-only replies would otherwise leave an empty assistant
                    # entry in the history; store the short caption instead.
                    ctx[idx]['content'] = str(content or '').strip() or _IMAGE_MARKER_CAPTION_TEXT
                    save_chat_contexts()
                    return True
        return False
    except Exception as e:
        logger.error(f"更新画图标记后的助手上下文失败 (用户 {user_id}): {e}", exc_info=True)
        return False


def _image_store_context(user_id, user_text, result, caption):
    """图像生成成功后写入一轮上下文：user=cleaned 请求，assistant=说明 + 工作区图片备注（仅存储）。"""
    result = result if isinstance(result, dict) else {}
    rel_path = str(result.get('rel_path') or result.get('name') or '').strip()
    width = result.get('width') or 0
    height = result.get('height') or 0
    note_parts = []
    if rel_path:
        note_parts.append(f"工作区图片：{rel_path}")
    if width and height:
        note_parts.append(f"{width}×{height}")
    assistant_content = str(caption or _IMAGE_CAPTION_TEXT).strip()
    if note_parts:
        assistant_content = assistant_content.rstrip() + "\n（" + "，".join(note_parts) + "）"
    return _store_context_round(user_id, user_text, assistant_content)


def _image_send_file(user_id, result, ws=None):
    """发送生成好的图片（PNG 走 wx.SendFiles，会显示为图片消息）；返回 (ok, error)。"""
    try:
        if not isinstance(result, dict):
            return False, "图片结果无效"
        path = str(result.get('path') or '')
        rel_path = str(result.get('rel_path') or '')
        # 优先直接发送 imagegen 返回的 path（任务约定）；仅当 path 缺失时才按工作区相对路径解析。
        if not path and ws is not None and rel_path:
            try:
                info = workspace_api.validate_send_file(ws, rel_path)
                path = info['abs_path']
            except Exception as e:
                return False, f"图片校验失败：{_workspace_safe_text(e)}"
        if not path or not os.path.isfile(path):
            return False, "图片文件不存在"
        try:
            send_result = wx.SendFiles(filepath=path, who=user_id)
        except Exception as e:
            logger.error(f"图片发送异常 - 用户 '{user_id}', 文件 {path}: {e}", exc_info=True)
            return False, f"{type(e).__name__}: {_workspace_safe_text(str(e)[:120])}"
        if _workspace_send_result_ok(send_result):
            logger.info(f"图片已发送 - 用户 '{user_id}': {rel_path or path} [{result.get('width')}×{result.get('height')}]")
            return True, ''
        logger.error(f"图片发送返回失败 - 用户 '{user_id}', 文件 {path}, 返回: {send_result!r}")
        detail = ''
        try:
            if isinstance(send_result, dict):
                detail = str(send_result.get('message') or send_result.get('status') or send_result)
            else:
                detail = str(send_result)
        except Exception:
            detail = ''
        return False, f"微信返回失败：{_workspace_safe_text(detail[:160])}"
    except Exception as e:
        logger.error(f"图片发送失败 - 用户 '{user_id}': {e}", exc_info=True)
        return False, _workspace_safe_text(str(e)[:160])


def _log_image_done(user_id, title, result, total_elapsed, gen_elapsed, send_ok):
    result = result if isinstance(result, dict) else {}
    stages = result.get('stage_seconds') if isinstance(result.get('stage_seconds'), dict) else {}
    width = result.get('width') or 0
    height = result.get('height') or 0
    src_w = result.get('source_width') or 0
    src_h = result.get('source_height') or 0
    rel_path = result.get('rel_path') or result.get('name') or ''
    logger.info(
        f"⏱ {title} - 用户 '{user_id}': 总耗时 {total_elapsed:.2f}s | 生成+超分 {gen_elapsed:.2f}s | "
        f"阶段 {stages} | 模型 {result.get('model')} | 超分模型 {result.get('upscaler')} | "
        f"源图 {src_w}×{src_h} | 2K 成品 {width}×{height} | 保存 {rel_path} | 发送 {'成功' if send_ok else '失败'}"
    )


def _handle_image_message(user_id, sender_name, username, merged_message):
    """处理显式 /画图 命令与自然语言画图请求；返回 outcome（已处理）或 None（非画图）。

    行为：关闭检查 → 空描述用法 → 工作区/历史 → ComfyUI 预检 → 先发 ack → 生成 → 发说明 →
    wx.SendFiles 发送 PNG → 失败补发错误 → 仅写入一轮上下文（不调用 get_deepseek_response）。
    """
    try:
        if not imagegen.is_image_request(merged_message):
            return None
    except Exception:
        return None
    started = time.time()
    # 4.6.1: selfie/photo/landscape/九宫格 requests are handled deterministically here,
    # so the persona can never refuse or stall with "拍不好/再等等".
    try:
        photo_req = imagegen.extract_photo_request(merged_message)
    except Exception as _photo_detect_err:
        logger.debug(f"识别照片请求失败: {_photo_detect_err}")
        photo_req = None
    if photo_req:
        return _handle_photo_request(user_id, sender_name, username, merged_message, photo_req, started)
    try:
        cleaned = imagegen.strip_chat_envelope(merged_message)
    except Exception:
        cleaned = str(merged_message or '').strip()
    try:
        req = imagegen.extract_image_request(merged_message)
    except Exception as e:
        logger.warning(f"画图请求解析失败 (用户 {user_id}): {e}")
        req = {'prompt': '', 'orientation': 'landscape', 'is_command': False, 'raw': cleaned}
    prompt = str(req.get('prompt') or '').strip()
    orientation = str(req.get('orientation') or 'landscape')

    # 1) 功能关闭：直接友好提示（命令与自然请求都走这里，不回退普通 AI）
    try:
        enabled = imagegen.image_generation_enabled()
    except Exception:
        enabled = True
    if not enabled:
        text = "图像生成已在设置中关闭，可在「设置 → 模型 → 图像生成」中开启后再试。"
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, text, True)
        logger.info(f"画图请求被拒绝（图像生成已关闭）- 用户 '{user_id}': {cleaned[:80]}")
        return {'handled': True, 'reply_sent': ok, 'label': '画图(已关闭)', 'elapsed': time.time() - started}

    # 2) 空描述 → 用法（不 ack、不预检、不生成）
    if not prompt:
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, _IMAGE_USAGE_TEXT, True)
        logger.info(f"画图命令缺少描述，已返回用法 - 用户 '{user_id}'")
        return {'handled': True, 'reply_sent': ok, 'label': '画图用法', 'elapsed': time.time() - started}

    # 3) 工作区 + 历史（追加本轮之前）
    try:
        ws = workspace_api.ensure_wechat_workspace(user_id)
    except Exception as e:
        logger.error(f"画图获取工作区失败 (用户 {user_id}): {e}")
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, f"图片生成失败：{_workspace_safe_text(e)}", True)
        return {'handled': True, 'reply_sent': ok, 'label': '画图失败', 'elapsed': time.time() - started}
    history = _workspace_recent_messages(user_id, limit=8)

    # 4) ComfyUI 预检（未启动/缺模型 → 快速友好错误，不发 ack）
    try:
        pre = imagegen.check_comfy()
    except Exception as e:
        pre = {'ok': False, 'error': str(e)}
    if not pre.get('ok'):
        err = str(pre.get('error') or '本地 ComfyUI 未启动或不可用')
        logger.error(f"画图预检失败 - 用户 '{user_id}': {err}")
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, f"图片生成失败：{_workspace_safe_text(err)}", True)
        return {'handled': True, 'reply_sent': ok, 'label': '画图失败', 'elapsed': time.time() - started}

    # 5) 先发 ack，再同步生成（约 40-70s）
    logger.info(f"开始画图 - 用户 '{user_id}': prompt='{prompt[:100]}' orientation={orientation} 工作区={ws}")
    ack_ok = _workspace_send_text(user_id, sender_name, username, cleaned, _IMAGE_ACK_TEXT, True)
    gen_t0 = time.time()

    def _on_stage(message):
        logger.info(f"画图阶段 - 用户 '{user_id}': {message}")

    try:
        role_prompt = get_user_prompt(user_id) or ''
    except Exception:
        role_prompt = ''
    try:
        result = imagegen.generate_image(
            prompt,
            ws,
            orientation=orientation,
            context_messages=history,
            request_text=cleaned,
            role_prompt=role_prompt,
            on_stage=_on_stage,
        )
    except imagegen.ImageGenError as e:
        elapsed = time.time() - started
        logger.error(f"画图失败 - 用户 '{user_id}'（耗时 {elapsed:.2f}s）: {e}")
        _workspace_send_text(user_id, sender_name, username, cleaned, f"图片生成失败：{_workspace_safe_text(e)}", True)
        return {'handled': True, 'reply_sent': True, 'label': '画图失败', 'elapsed': elapsed}
    except Exception as e:
        elapsed = time.time() - started
        logger.error(f"画图异常 - 用户 '{user_id}'（耗时 {elapsed:.2f}s）: {e}", exc_info=True)
        _workspace_send_text(
            user_id, sender_name, username, cleaned,
            f"图片生成失败：{type(e).__name__}: {_workspace_safe_text(str(e)[:160])}", True,
        )
        return {'handled': True, 'reply_sent': True, 'label': '画图失败', 'elapsed': elapsed}
    gen_elapsed = time.time() - gen_t0
    if not isinstance(result, dict):
        result = {}

    # 6) 发送说明 → 发送图片（PNG → 微信内联图片消息）→ 失败补发错误
    caption_sent = _workspace_send_text(user_id, sender_name, username, cleaned, _IMAGE_CAPTION_TEXT, is_system_message=False)
    send_ok, send_err = _image_send_file(user_id, result, ws=ws)
    if not send_ok:
        logger.error(f"图片发送失败 - 用户 '{user_id}': {send_err}")
        _workspace_send_text(user_id, sender_name, username, cleaned, f"图片发送失败：{_workspace_safe_text(send_err)}", True)

    # 7) 仅写入一轮上下文（不调用 get_deepseek_response）
    total_elapsed = time.time() - started
    _image_store_context(user_id, cleaned, result, _IMAGE_CAPTION_TEXT)
    _log_image_done(user_id, '画图完成', result, total_elapsed, gen_elapsed, send_ok)
    label = '画图' if send_ok else '画图(发送失败)'
    return {
        'handled': True,
        'reply_sent': bool(ack_ok or caption_sent or send_ok),
        'label': label,
        'elapsed': total_elapsed,
        'gen_elapsed': gen_elapsed,
        'sent': 1 if send_ok else 0,
    }


def _handle_photo_request(user_id, sender_name, username, merged_message, photo_req, started):
    """处理“发我自拍/照片/风景照/九宫格”请求。

    不再使用固定外貌/预设场景提示词：由接入的模型（Agent）结合角色设定、最近聊天
    与用户要求自己写出每一张照片的提示词，再按数量逐张生成发送，最后写入一轮上下文。
    """
    started = time.time() if started is None else started
    try:
        cleaned = imagegen.strip_chat_envelope(merged_message)
    except Exception:
        cleaned = str(merged_message or '').strip()
    try:
        sc = int(photo_req.get('selfie_count') or 0)
        lc = int(photo_req.get('landscape_count') or 0)
    except Exception:
        sc = lc = 0
    total = sc + lc
    if total <= 0:
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, _IMAGE_USAGE_TEXT, True)
        return {'handled': True, 'reply_sent': ok, 'label': '照片请求(空)', 'elapsed': time.time() - started}

    try:
        enabled = imagegen.image_generation_enabled()
    except Exception:
        enabled = True
    if not enabled:
        text = "拍照/图像生成已在设置中关闭，可在「设置 → 模型 → 图像生成」中开启后再试。"
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, text, True)
        logger.info(f"照片请求被拒绝（图像生成已关闭）- 用户 '{user_id}': {cleaned[:80]}")
        return {'handled': True, 'reply_sent': ok, 'label': '拍照(已关闭)', 'elapsed': time.time() - started}

    try:
        ws = workspace_api.ensure_wechat_workspace(user_id)
    except Exception as e:
        logger.error(f"拍照获取工作区失败 (用户 {user_id}): {e}")
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, f"照片生成失败：{_workspace_safe_text(e)}", True)
        return {'handled': True, 'reply_sent': ok, 'label': '拍照失败', 'elapsed': time.time() - started}
    history = _workspace_recent_messages(user_id, limit=8)

    try:
        pre = imagegen.check_comfy()
    except Exception as e:
        pre = {'ok': False, 'error': str(e)}
    if not pre.get('ok'):
        err = str(pre.get('error') or '本地 ComfyUI 未启动或不可用')
        logger.error(f"拍照预检失败 - 用户 '{user_id}': {err}")
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, f"照片生成失败：{_workspace_safe_text(err)}", True)
        return {'handled': True, 'reply_sent': ok, 'label': '拍照失败', 'elapsed': time.time() - started}

    # 由 Agent 自己写每一张照片的提示词（无固定外貌/场景模板）
    try:
        role_prompt = get_user_prompt(user_id) or ''
    except Exception:
        role_prompt = ''
    try:
        prompts = imagegen.author_photo_prompts(
            photo_req,
            request_text=cleaned,
            context_messages=history,
            role_prompt=role_prompt,
        )
    except Exception as e:
        logger.warning(f"Agent 撰写照片提示词失败，使用用户原话 (用户 {user_id}): {e}")
        prompts = []
    if not prompts:
        prompts = imagegen.build_photo_prompts(photo_req, [cleaned] * total)
    if not prompts:
        ok = _workspace_send_text(user_id, sender_name, username, cleaned, _IMAGE_USAGE_TEXT, True)
        return {'handled': True, 'reply_sent': ok, 'label': '照片请求(空)', 'elapsed': time.time() - started}
    total = len(prompts)

    # 自然的先导回应（不再说“拍不好/删了/再等等”）
    if sc and lc:
        ack = f"好，{lc}张风景、{sc}张自拍，等我拍好一张张发你。"
    elif sc:
        ack = f"好，{sc}张自拍，等我拍好一张张发你。" if sc > 1 else "好，等我拍好发你。"
    elif lc:
        ack = "好，我挑几张风景发你。" if lc > 1 else "好，给你挑一张风景。"
    else:
        ack = "好，等我拍好发你。"
    logger.info(f"开始拍照 - 用户 '{user_id}': 自拍 {sc} 张、风景 {lc} 张（共 {total} 张）: {cleaned[:100]}")
    try:
        _photo_action = global_brain_api.begin_action(
            "photos", user_id, detail=f"拍 {sc} 张自拍、{lc} 张风景发给对方", count=total,
            privacy=_brain_privacy(user_id), path=GLOBAL_BRAIN_FILE,
        )
        _photo_action_id = str(_photo_action.get("id") or "")
    except Exception as _act_err:
        logger.debug(f"创建拍照行动记录失败（忽略）: {_act_err}")
        _photo_action = None
        _photo_action_id = ""

    def _photo_cancelled():
        if not _photo_action_id:
            return False
        try:
            return bool(global_brain_api.action_cancel_requested(_photo_action_id, path=GLOBAL_BRAIN_FILE).get("cancel"))
        except Exception:
            return False

    def _finish_photo_action(status, detail=""):
        if not _photo_action_id:
            return
        try:
            global_brain_api.finish_action(_photo_action_id, status=status, detail=detail, path=GLOBAL_BRAIN_FILE)
        except Exception as _fin_err:
            logger.debug(f"结束拍照行动记录失败（忽略）: {_fin_err}")

    ack_ok = _workspace_send_text(user_id, sender_name, username, cleaned, ack, True)
    _brain_note_assistant(user_id, ack)

    collected = []
    failed = 0
    send_ok_count = 0
    t_all = time.time()
    for index, item in enumerate(prompts, start=1):
        label = str(item.get('label') or f"照片{index}")
        prompt = str(item.get('prompt') or '').strip()
        orientation = str(item.get('orientation') or 'landscape')
        if not prompt:
            failed += 1
            continue
        if _photo_cancelled():
            logger.info(f"拍照被用户叫停，已中止剩余 {total - index + 1} 张 - 用户 '{user_id}'")
            _finish_photo_action("canceled", "用户叫停拍照")
            return {'handled': True, 'reply_sent': bool(ack_ok), 'label': '拍照(已取消)', 'elapsed': time.time() - started,
                    'sent': send_ok_count, 'cancelled': True}
        result = None
        gen_t0 = time.time()
        for attempt in range(2):
            try:
                logger.info(f"开始拍照 {index}/{total}（{label}）- 用户 '{user_id}'")
                result = imagegen.generate_image(
                    prompt, ws, orientation=orientation, enhance=False,
                    context_messages=history, request_text=cleaned,
                    on_stage=lambda message, _i=index, _t=total: logger.info(f"拍照阶段 {_i}/{_t} - 用户 '{user_id}': {message}"),
                    cancel_check=_photo_cancelled,
                )
                break
            except Exception as e:
                if _is_image_gen_cancelled(e) or _photo_cancelled():
                    logger.info(f"拍照在生成中被用户叫停 {index}/{total}（{label}）- 用户 '{user_id}'")
                    _finish_photo_action("canceled", "用户叫停拍照")
                    return {'handled': True, 'reply_sent': bool(ack_ok), 'label': '拍照(已取消)',
                            'elapsed': time.time() - started, 'sent': send_ok_count, 'cancelled': True}
                if attempt == 0:
                    logger.warning(f"拍照失败/异常 {index}/{total}（{label}）将重试一次: {type(e).__name__}: {e}")
                    time.sleep(2.0)
                    continue
                failed += 1
                logger.error(f"拍照失败 {index}/{total}（{label}）- 用户 '{user_id}': {e}", exc_info=True)
        if not result:
            continue
        if _photo_cancelled():
            logger.info(f"拍照被用户叫停，未发送第 {index}/{total} 张 - 用户 '{user_id}'")
            _finish_photo_action("canceled", "用户叫停拍照")
            return {'handled': True, 'reply_sent': bool(ack_ok), 'label': '拍照(已取消)', 'elapsed': time.time() - started,
                    'sent': send_ok_count, 'cancelled': True}
        gen_elapsed = time.time() - gen_t0
        if not isinstance(result, dict):
            result = {}
        ok, send_err = _image_send_file(user_id, result, ws=ws)
        if ok:
            send_ok_count += 1
            collected.append(result)
        else:
            failed += 1
            logger.error(f"照片发送失败 {index}/{total}（{label}）- 用户 '{user_id}': {send_err}")
        _log_image_done(user_id, f"拍照完成 {index}/{total}", result, time.time() - gen_t0, gen_elapsed, ok)

    if collected:
        if sc and lc:
            caption = f"凑齐了：{lc}张风景、{sc}张自拍。你看看喜欢哪几张，发朋友圈前我陪你挑。"
        elif sc:
            caption = "拍好了，给你。" if sc == 1 else f"{sc}张自拍拍好了，给你。"
        else:
            caption = "风景照给你，挑了几张我喜欢的。" if lc > 1 else "风景照给你。"
        if failed:
            caption += f"（有 {failed} 张没拍出来，回头我再补。）"
        caption_sent = _workspace_send_text(user_id, sender_name, username, cleaned, caption, False)
        # 写入一轮上下文（用户请求 + 说明 + 全部图片备注）
        note_lines = []
        for res in collected:
            rel = str(res.get('rel_path') or res.get('name') or '').strip()
            w = res.get('width') or 0
            h = res.get('height') or 0
            if rel:
                note_lines.append(f"工作区图片：{rel}" + (f"（{w}×{h}）" if w and h else ""))
        assistant_content = caption + (("\n（" + "，".join(note_lines) + "）") if note_lines else "")
        _store_context_round(user_id, cleaned, assistant_content)
        _finish_photo_action("done", f"已发送 {send_ok_count} 张照片")
        elapsed = time.time() - started
        _log_photo_summary(user_id, sc, lc, send_ok_count, failed, time.time() - t_all)
        logger.info(f"⏱ 拍照完成 - 用户 '{user_id}': 自拍 {sc} 张、风景 {lc} 张；成功 {send_ok_count}，失败 {failed}，总耗时 {elapsed:.2f}s")
        return {'handled': True, 'reply_sent': bool(ack_ok or caption_sent or send_ok_count),
                'label': '拍照', 'elapsed': elapsed, 'sent': send_ok_count, 'failed': failed}
    # 全部失败
    logger.error(f"拍照全部失败 - 用户 '{user_id}': 计划 {total} 张，失败 {failed}")
    _workspace_send_text(user_id, sender_name, username, cleaned, "这次照片没拍出来，可能是本地 ComfyUI 出了点问题。你等我一下，我回头再试试。", True)
    _finish_photo_action("error", f"拍照失败（{failed} 张）")
    return {'handled': True, 'reply_sent': True, 'label': '拍照失败', 'elapsed': time.time() - started,
            'sent': 0, 'failed': failed}


def _log_photo_summary(user_id, sc, lc, sent, failed, elapsed):
    try:
        logger.info(f"⏱ 拍照汇总 - 用户 '{user_id}': 自拍 {sc} | 风景 {lc} | 成功 {sent} | 失败 {failed} | 耗时 {elapsed:.2f}s")
    except Exception:
        pass


def _handle_auto_image_markers(user_id, sender_name, username, original_message, clean_reply, markers):
    """处理普通 AI 回复中的 [画图: ...] 标记：生成图片并发送（最多 2 张）。

    调用前 process_user_messages 已把上下文中的 assistant 内容替换为 clean_reply、并发送了 clean_reply。
    返回统计 {elapsed, sent, failed, caption_sent, reply_sent}。
    """
    stats = {'elapsed': 0.0, 'sent': 0, 'failed': 0, 'caption_sent': False, 'reply_sent': False}
    marker_list = [str(m or '').strip() for m in (markers or []) if str(m or '').strip()][:2]
    if not marker_list:
        return stats
    try:
        enabled = imagegen.image_generation_enabled()
    except Exception:
        enabled = True
    if not enabled:
        logger.info(f"图像生成已关闭，已移除 AI 回复中的 {len(marker_list)} 个画图标记，不生成图片 (用户 '{user_id}')")
        return stats

    try:
        ws = workspace_api.ensure_wechat_workspace(user_id)
    except Exception as e:
        logger.error(f"配图获取工作区失败 (用户 {user_id}): {e}")
        stats['failed'] = len(marker_list)
        ok = _workspace_send_text(
            user_id, sender_name, username, original_message,
            f"配图生成失败：{_workspace_safe_text(e)}", True,
        )
        stats['reply_sent'] = bool(ok)
        return stats
    history = _workspace_recent_messages(user_id, limit=8)

    # 纯标记回复（clean_reply 为空）：先发短说明，避免只收到图片没有上下文
    if not clean_reply:
        cap_ok = _workspace_send_text(
            user_id, sender_name, username, original_message, _IMAGE_MARKER_CAPTION_TEXT, True
        )
        stats['caption_sent'] = bool(cap_ok)
        stats['reply_sent'] = bool(cap_ok)

    for index, desc in enumerate(marker_list, start=1):
        t0 = time.time()
        logger.info(f"开始生成 AI 配图 {index}/{len(marker_list)} - 用户 '{user_id}': {desc[:100]}")
        try:
            result = imagegen.generate_image(
                desc,
                ws,
                request_text=desc,
                # 标记里的画面描述是 Agent 自己写的，直接使用，不再套固定润色模板
                enhance=False,
                context_messages=history,
                on_stage=lambda message, _idx=index: logger.info(f"配图阶段 {_idx}/{len(marker_list)} - 用户 '{user_id}': {message}"),
            )
        except imagegen.ImageGenError as e:
            stats['failed'] += 1
            logger.error(f"AI 配图生成失败 {index}/{len(marker_list)} - 用户 '{user_id}': {e}")
            _workspace_send_text(
                user_id, sender_name, username, original_message,
                f"配图生成失败：{_workspace_safe_text(e)}", True,
            )
            stats['reply_sent'] = True
            continue
        except Exception as e:
            stats['failed'] += 1
            logger.error(f"AI 配图异常 {index}/{len(marker_list)} - 用户 '{user_id}': {e}", exc_info=True)
            _workspace_send_text(
                user_id, sender_name, username, original_message,
                f"配图生成失败：{type(e).__name__}: {_workspace_safe_text(str(e)[:160])}", True,
            )
            stats['reply_sent'] = True
            continue
        gen_elapsed = time.time() - t0
        if not isinstance(result, dict):
            result = {}
        send_ok, send_err = _image_send_file(user_id, result, ws=ws)
        if send_ok:
            stats['sent'] += 1
            stats['reply_sent'] = True
        else:
            stats['failed'] += 1
            logger.error(f"AI 配图发送失败 {index}/{len(marker_list)} - 用户 '{user_id}': {send_err}")
            _workspace_send_text(
                user_id, sender_name, username, original_message,
                f"图片发送失败：{_workspace_safe_text(send_err)}", True,
            )
            stats['reply_sent'] = True
        elapsed_one = time.time() - t0
        stats['elapsed'] += elapsed_one
        _log_image_done(user_id, f'配图完成 {index}/{len(marker_list)}', result, elapsed_one, gen_elapsed, send_ok)

    logger.info(
        f"⏱ AI 配图汇总 - 用户 '{user_id}': 标记 {len(marker_list)} 个 | 成功 {stats['sent']} | 失败 {stats['failed']} | 耗时 {stats['elapsed']:.2f}s"
    )
    return stats


class _GlobalActionCancelled(RuntimeError):
    """Internal: user canceled/redirected a long-running global action."""


def _is_image_gen_cancelled(exc):
    try:
        cls = getattr(imagegen, 'ImageGenCancelled', None)
        return bool(cls is not None and isinstance(exc, cls))
    except Exception:
        return False


def _collect_workspace_photos(user_id):
    """Scan this chat's workspace images by orientation (portrait=selfie, landscape)."""
    try:
        ws = workspace_api.ensure_wechat_workspace(user_id)
    except Exception as e:
        logger.debug(f"扫描工作区照片失败（忽略）: {e}")
        return None, [], []
    try:
        from PIL import Image
    except Exception:
        Image = None
    images_dir = Path(ws) / "images"
    selfies, landscapes = [], []
    if images_dir.is_dir():
        files = sorted(images_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files:
            name = path.name.lower()
            if "720p" in name:
                continue
            w = h = 0
            try:
                if Image is not None:
                    with Image.open(path) as im:
                        w, h = im.size
            except Exception:
                continue
            if not w or not h:
                continue
            if h > w:
                selfies.append(str(path))
            elif w > h:
                landscapes.append(str(path))
    return ws, selfies, landscapes


def _should_promote_moments_nine(brain, merged_message, global_facts_text=""):
    """Default a Moments request to a 9-grid when the shared context expects one."""
    clean = str(merged_message or "")
    if re.search(r"(一张|单图|一张图|单张|文字|纯文字)", clean):
        return False
    if re.search(r"九宫格|九图|九张|9\s*[张图]", clean):
        return True
    hay_parts = []
    try:
        for m in (brain.get("recent_messages") or [])[-14:]:
            hay_parts.append(str(m.get("text") or ""))
        for key in ("topics", "plans", "promises", "open_loops", "current_focus", "user_state"):
            value = brain.get(key)
            if isinstance(value, list):
                hay_parts.extend(str(x or "") for x in value)
            elif value:
                hay_parts.append(str(value))
        for event in (brain.get("events") or [])[-12:]:
            hay_parts.append(str(event.get("text") or ""))
    except Exception:
        pass
    hay = "\n".join(hay_parts) + "\n" + str(global_facts_text or "")
    return bool(re.search(r"九宫格|九图|九张|三张自拍|六张风景|6\s*张自拍|3\s*张风景|拍.{0,4}自拍.{0,6}发朋友圈", hay))


def _generate_missing_photos(ws, prompts, *, user_id, cleaned, history, cancel_check, title="朋友圈补拍"):
    """Generate missing photos for a Moments action; returns list of result dicts.

    Raises _GlobalActionCancelled when the user called it off (including inside
    the ComfyUI wait loop via imagegen's cancel_check).
    """
    results = []
    total = len(prompts)
    for index, item in enumerate(prompts, start=1):
        if cancel_check():
            raise _GlobalActionCancelled("用户叫停")
        label = str(item.get("label") or f"照片{index}")
        prompt = str(item.get("prompt") or "").strip()
        orientation = str(item.get("orientation") or "landscape")
        if not prompt:
            continue
        result = None
        for attempt in range(2):
            try:
                logger.info(f"开始{title} {index}/{total}（{label}）- 用户 '{user_id}'")
                try:
                    result = imagegen.generate_image(
                        prompt, ws, orientation=orientation, enhance=False,
                        context_messages=history, request_text=cleaned,
                        on_stage=lambda message, _i=index, _t=total, _title=title: logger.info(
                            f"{_title}阶段 {_i}/{_t} - 用户 '{user_id}': {message}"
                        ),
                        cancel_check=cancel_check,
                    )
                except TypeError as type_err:
                    if "cancel_check" not in str(type_err):
                        raise
                    result = imagegen.generate_image(
                        prompt, ws, orientation=orientation, enhance=False,
                        context_messages=history, request_text=cleaned,
                    )
                break
            except Exception as exc:
                if _is_image_gen_cancelled(exc) or cancel_check():
                    raise _GlobalActionCancelled("用户叫停")
                if attempt == 0:
                    logger.warning(f"{title}失败 {index}/{total}（{label}）将重试一次: {type(exc).__name__}: {exc}")
                    time.sleep(2.0)
                    continue
                logger.error(f"{title}失败 {index}/{total}（{label}）- 用户 '{user_id}': {exc}", exc_info=True)
        if isinstance(result, dict) and str(result.get("path") or ""):
            results.append(result)
    return results


def _select_moments_assets(user_id, decision, *, want_nine, cleaned, cancel_check, reuse_existing=True):
    """Pick/reuse workspace photos for a Moments post; generate only what is missing.

    ``reuse_existing=False``（Agent 的 fresh=True）时完全不使用工作区旧照片，
    全部按目标数量重新生成。
    Returns (images, selfie_count, landscape_count, reused, generated).
    """
    ws, selfies, landscapes = _collect_workspace_photos(user_id)
    if ws is None:
        return [], 0, 0, 0, 0
    history = _workspace_recent_messages(user_id, limit=8)
    try:
        role_prompt = get_user_prompt(user_id) or ''
    except Exception:
        role_prompt = ''
    explicit_s = int(decision.get("selfie_count") or 0) if decision.get("counts_explicit") else 0
    explicit_l = int(decision.get("landscape_count") or 0) if decision.get("counts_explicit") else 0
    generated: list[dict] = []
    if want_nine:
        if explicit_s or explicit_l:
            if explicit_s and explicit_l:
                target_s, target_l = explicit_s, explicit_l
            elif explicit_s:
                target_s, target_l = explicit_s, max(0, 9 - explicit_s)
            else:
                target_s, target_l = max(0, 9 - explicit_l), explicit_l
        elif len(selfies) >= 6:
            target_s, target_l = 6, 3
        elif len(landscapes) >= 6 and len(selfies) < 3:
            target_s, target_l = 3, 6
        else:
            target_s, target_l = 3, 6
        if target_s + target_l > 9:
            # Trim the larger side first, preserving at least one of each.
            overflow = target_s + target_l - 9
            trim_l = min(overflow, max(0, target_l - 1))
            target_l -= trim_l
            overflow -= trim_l
            target_s -= min(overflow, max(0, target_s - 1))
        chosen_s = selfies[:target_s] if reuse_existing else []
        chosen_l = landscapes[:target_l] if reuse_existing else []
        need_s = max(0, target_s - len(chosen_s))
        need_l = max(0, target_l - len(chosen_l))
        if need_s or need_l:
            try:
                prompts = imagegen.author_photo_prompts(
                    {"selfie_count": need_s, "landscape_count": need_l},
                    request_text=cleaned, context_messages=history, role_prompt=role_prompt,
                )
            except Exception as e:
                logger.warning(f"Agent 撰写朋友圈补拍提示词失败: {e}")
                prompts = []
            if prompts:
                generated = _generate_missing_photos(
                    ws, prompts, user_id=user_id, cleaned=cleaned, history=history,
                    cancel_check=cancel_check, title="朋友圈补拍",
                )
            generated_s = [str(r.get("path")) for r in generated if r.get("orientation") == "portrait"]
            generated_l = [str(r.get("path")) for r in generated if r.get("orientation") != "portrait"]
            chosen_s.extend(generated_s[:need_s])
            chosen_l.extend(generated_l[:need_l])
            if reuse_existing and len(chosen_s) + len(chosen_l) < 9:
                # If some generations failed, fill from any remaining existing photos.
                remaining = selfies[len(chosen_s):] + landscapes[len(chosen_l):]
                for path in remaining:
                    if len(chosen_s) + len(chosen_l) >= target_s + target_l:
                        break
                    if path in selfies and path not in chosen_s:
                        chosen_s.append(path)
                    elif path in landscapes and path not in chosen_l:
                        chosen_l.append(path)
        images = (chosen_s[:target_s] + chosen_l[:target_l])[:9]
        return images, len(chosen_s[:target_s]), len(chosen_l[:target_l]), len(images) - len(generated), len(generated)
    # Single-image Moment: reuse the latest landscape/selfie (unless fresh), or generate one.
    chosen = []
    if reuse_existing:
        if landscapes:
            chosen = [landscapes[0]]
        elif selfies:
            chosen = [selfies[0]]
    if not chosen:
        if cancel_check():
            raise _GlobalActionCancelled("用户叫停")
        try:
            prompt = cleaned
            try:
                authored = imagegen.author_photo_prompts(
                    {"selfie_count": 0, "landscape_count": 1},
                    request_text=cleaned, context_messages=history, role_prompt=role_prompt,
                )
                if authored and str(authored[0].get("prompt") or "").strip():
                    prompt = str(authored[0]["prompt"]).strip()
            except Exception as prompt_err:
                logger.warning(f"Agent 撰写朋友圈配图提示词失败，使用用户原话: {prompt_err}")
            result = imagegen.generate_image(
                prompt, ws, orientation="landscape", enhance=False,
                context_messages=history, request_text=cleaned, cancel_check=cancel_check,
            )
            if isinstance(result, dict) and result.get("path"):
                chosen = [str(result.get("path"))]
                generated = [result]
        except Exception as exc:
            if _is_image_gen_cancelled(exc) or cancel_check():
                raise _GlobalActionCancelled("用户叫停")
            logger.warning(f"朋友圈单图生成失败（改发纯文字）: {exc}")
    return chosen, 0, 0, len(chosen) - len(generated), len(generated)


def _replace_photo_promise_facts(count_text):
    """After a successful photo Moments, replace stale “答应发照片/九宫格” facts."""
    try:
        facts = global_memory_api.load_global_memory(GLOBAL_MEMORY_FILE).get("facts") or []
        old = []
        for fact in facts:
            text_value = str(fact.get("text") or "")
            if not text_value:
                continue
            if re.search(r"(答应|承诺|欠|约好|准备).{0,30}(九宫格|自拍|风景|照片)", text_value) or (
                "九宫格" in text_value and ("朋友圈" in text_value or "发" in text_value)
            ):
                old.append(text_value)
        if old:
            global_memory_api.add_facts(
                [{"text": f"已经按约定给用户发了{count_text}的九宫格朋友圈", "importance": 6, "replaces": old[:10]}],
                source="chat-action", path=GLOBAL_MEMORY_FILE,
            )
            logger.info(f"已更新全局记忆：用新事实替换 {len(old)} 条过时的拍照/朋友圈约定。")
    except Exception as e:
        logger.debug(f"更新拍照/朋友圈约定事实失败（忽略）: {e}")


def _handle_global_brain_action(user_id, sender_name, username, merged_message):
    """Route conversational action requests.  Returns None to continue normal (photo) flow."""
    try:
        brain = global_brain_api.load_brain(GLOBAL_BRAIN_FILE)
    except Exception:
        brain = {}
    try:
        decision = global_brain_api.classify_action(str(merged_message or ""), chat=str(user_id), brain=brain)
    except Exception as e:
        logger.debug(f"全局行动意图识别失败（忽略，走普通回复）: {e}")
        return None
    action = str((decision or {}).get("action") or "none")
    if action == "moments":
        logger.info(
            f"全局行动：识别为发朋友圈（由全局 Agent 自己决定文案/图片/可见范围，原判定={decision.get('reason')}）"
            f" - 用户 '{user_id}'"
        )
        cleaned = workspace_agent.strip_chat_envelope(merged_message) or str(merged_message or '').strip()
        return _run_wechat_agent_task(user_id, sender_name, username, merged_message, cleaned, store_round=True)
    if action == "photos":
        logger.debug(f"全局行动：识别为发照片/自拍，继续原有拍照发送流程 - 用户 '{user_id}'")
    return None


def _handle_moments_chat_action(user_id, sender_name, username, merged_message, decision):
    """Publish a Moment directly from the conversation (“发朋友圈/发九宫格/快发一个”)."""
    started = time.time()
    try:
        cleaned = imagegen.strip_chat_envelope(merged_message)
    except Exception:
        cleaned = str(merged_message or "").strip()
    cfg = _moments_read_config()
    now_dt = datetime.now()
    want_nine = int(decision.get("count") or 1) >= 9

    def _cancel_check():
        return bool(global_brain_api.action_cancel_requested(_moments_action_id, path=GLOBAL_BRAIN_FILE).get("cancel")) if _moments_action_id else False

    # More than 9 or "一张图" handled by classifier/counts.
    if not want_nine:
        try:
            facts_text = global_memory_api.format_global_memory_for_prompt(GLOBAL_MEMORY_FILE, max_facts=20, max_chars=1200) or ""
        except Exception:
            facts_text = ""
        brain = global_brain_api.load_brain(GLOBAL_BRAIN_FILE)
        want_nine = _should_promote_moments_nine(brain, merged_message, facts_text)
        if want_nine:
            logger.info(f"全局行动：结合当前全局约定，将这条朋友圈升级为九宫格 - 用户 '{user_id}'")
    privacy = moments_api.normalize_privacy(decision.get("privacy") or cfg.get("privacy") or "公开", default=cfg.get("privacy") or "公开")

    detail = "发一条九宫格朋友圈" if want_nine else "发一条朋友圈"
    try:
        _moments_action = global_brain_api.begin_action(
            "moments", user_id, detail=detail, count=9 if want_nine else 1,
            privacy=_brain_privacy(user_id), path=GLOBAL_BRAIN_FILE,
        )
        _moments_action_id = str(_moments_action.get("id") or "")
    except Exception as e:
        logger.debug(f"创建朋友圈行动记录失败（忽略）: {e}")
        _moments_action_id = ""

    def _finish(status, info=""):
        if not _moments_action_id:
            return
        try:
            global_brain_api.finish_action(_moments_action_id, status=status, detail=info, path=GLOBAL_BRAIN_FILE)
        except Exception as e:
            logger.debug(f"结束朋友圈行动记录失败（忽略）: {e}")

    ack = ("好，我去发一条九宫格朋友圈，用之前拍的照片凑九张，发完告诉你。"
           if want_nine else "好，我去发一条朋友圈，发完告诉你。")
    ack_ok = _workspace_send_text(user_id, sender_name, username, cleaned, ack, True)
    _brain_note_assistant(user_id, ack)
    if _cancel_check():
        _finish("canceled", "用户叫停")
        return {'handled': True, 'reply_sent': ack_ok, 'label': '朋友圈(已取消)', 'elapsed': time.time() - started}

    # 1) Generate the text with global brain + request context.
    try:
        state = moments_api.load_state(MOMENTS_STATE_FILE, now=now_dt)
        recent_texts = moments_api.recent_post_texts(state, limit=5)
    except Exception:
        state = None
        recent_texts = []
    try:
        text = _moments_generate_text(
            cfg.get("prompt") or moments_api.DEFAULT_MOMENTS_PROMPT,
            recent_texts,
            now_dt,
            request_text=cleaned,
        )
    except Exception as e:
        logger.error(f"聊天发朋友圈：生成文案失败 - 用户 '{user_id}': {e}")
        _workspace_send_text(user_id, sender_name, username, cleaned, "这次朋友圈文案没想好，先没发；等会儿我再试。", True)
        _finish("error", "文案生成失败")
        return {'handled': True, 'reply_sent': True, 'label': '朋友圈失败', 'elapsed': time.time() - started}
    if _cancel_check():
        _finish("canceled", "用户叫停")
        return {'handled': True, 'reply_sent': ack_ok, 'label': '朋友圈(已取消)', 'elapsed': time.time() - started}

    # 2) Reuse existing photos / generate only what's missing.
    try:
        images, selfie_count, landscape_count, reused, generated = _select_moments_assets(
            user_id, decision, want_nine=want_nine, cleaned=cleaned, cancel_check=_cancel_check
        )
    except _GlobalActionCancelled:
        logger.info(f"聊天发朋友圈被用户叫停（出图阶段）- 用户 '{user_id}'")
        _finish("canceled", "用户叫停")
        return {'handled': True, 'reply_sent': ack_ok, 'label': '朋友圈(已取消)', 'elapsed': time.time() - started, 'cancelled': True}
    except Exception as e:
        logger.error(f"聊天发朋友圈：准备图片失败 - 用户 '{user_id}': {e}", exc_info=True)
        images, selfie_count, landscape_count, reused, generated = [], 0, 0, 0, 0
    if _cancel_check():
        _finish("canceled", "用户叫停")
        return {'handled': True, 'reply_sent': ack_ok, 'label': '朋友圈(已取消)', 'elapsed': time.time() - started}
    if want_nine and not images:
        logger.error(f"聊天发朋友圈：九宫格没有可用图片 - 用户 '{user_id}'")
        _workspace_send_text(user_id, sender_name, username, cleaned, "九宫格的照片没准备好，先没发；我再补几张。", True)
        _finish("error", "九宫格图片准备失败")
        return {'handled': True, 'reply_sent': True, 'label': '朋友圈失败', 'elapsed': time.time() - started}

    # 3) Publish (single attempt; never retry after a click may have happened).
    logger.info(
        f"聊天发朋友圈：准备发布 - 用户 '{user_id}'，隐私={privacy}，图片={len(images)} 张"
        f"（自拍 {selfie_count} / 风景 {landscape_count}，复用 {reused}，新生成 {generated}）"
    )
    ok, retryable, err = _moments_publish(text, image_paths=images, privacy=privacy)
    if not ok:
        logger.error(f"聊天发朋友圈失败 - 用户 '{user_id}': {err}（retryable={retryable}）")
        _workspace_send_text(
            user_id, sender_name, username, cleaned,
            f"朋友圈没发出去：{_workspace_safe_text(str(err)[:160])}" + ("；我回头再试，不会重复发。" if retryable else "。为避免重复发，我先不自动重试。"),
            True,
        )
        _finish("error", f"发布失败：{str(err)[:120]}")
        return {'handled': True, 'reply_sent': True, 'label': '朋友圈失败', 'elapsed': time.time() - started}

    count_label = f"{len(images)}张" if want_nine else ""
    if want_nine and images:
        bits = []
        if selfie_count:
            bits.append(f"{selfie_count}张自拍")
        if landscape_count:
            bits.append(f"{landscape_count}张风景")
        detail_txt = "、".join(bits) if bits else f"{len(images)}张照片"
        confirmation = f"发好了，九宫格朋友圈——{detail_txt}。你看看喜不喜欢，想换哪张跟我说。"
    else:
        confirmation = "发好了，朋友圈。你看看喜不喜欢。"
    if privacy == "仅自己可见":
        confirmation += "（设成了仅自己可见）"
    conf_ok = _workspace_send_text(user_id, sender_name, username, cleaned, confirmation, False)
    _store_context_round(user_id, cleaned, confirmation)
    _finish("done", f"已发布{count_label}朋友圈（{selfie_count}自拍/{landscape_count}风景）" if want_nine else "已发布朋友圈")

    # Record in moments state so auto Moments avoids repeating and status is visible.
    try:
        if state is None:
            state = moments_api.load_state(MOMENTS_STATE_FILE, now=now_dt)
        _moments_record_success(
            state, slot=f"chat:{_moments_action_id or int(time.time())}", text=text, privacy=privacy,
            image=(images[0] if images else ""), source="chat", now_epoch=time.time(),
        )
        moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)
    except Exception as e:
        logger.debug(f"记录聊天朋友圈状态失败（忽略）: {e}")

    if want_nine and images:
        _replace_photo_promise_facts(f"{selfie_count + landscape_count}张")
    elapsed = time.time() - started
    logger.info(
        f"⏱ 聊天发朋友圈完成 - 用户 '{user_id}': {len(images)} 张图，复用 {reused}，新生成 {generated}，耗时 {elapsed:.2f}s"
    )
    return {'handled': True, 'reply_sent': bool(ack_ok or conf_ok), 'label': '发朋友圈', 'elapsed': elapsed,
            'images': len(images), 'reused': reused, 'generated': generated}


def process_user_messages(user_id):
    """处理指定用户的消息队列；按快速过滤/URL 为 DeepSeek 回复附加服务端工具（联网搜索/读取链接）。"""
    global can_send_messages # 引用全局变量

    with queue_lock:
        if user_id not in user_queues:
            return
        # 从队列获取数据并移除该用户条目
        user_data = user_queues.pop(user_id)
    if not isinstance(user_data, dict):
        logger.error(f"用户 {user_id} 的队列数据格式异常，已丢弃: {type(user_data).__name__}")
        return
    messages = user_data.get('messages') or []
    if not messages:
        logger.warning(f"用户 {user_id} 的消息队列为空，跳过处理。")
        return
    sender_name = user_data.get('sender_name', user_id)
    username = user_data.get('username', user_id) # username 可能是群聊名或好友昵称

    # 合并消息
    merged_message = ' '.join(str(m) for m in messages)
    logger.info(f"开始处理用户 '{sender_name}' (ID: {user_id}) 的合并消息: {merged_message[:100]}...")

    # 检查是否为主动消息
    is_auto_message = "触发主动发消息：" in merged_message

    # 耗时统计基准：入队时间（旧队列条目无 enqueued_at 时退化为最后消息时间）
    _proc_start = time.time()
    try:
        _enqueued_at = float(user_data.get('enqueued_at') or user_data.get('last_message_time') or _proc_start)
    except (TypeError, ValueError):
        _enqueued_at = _proc_start
    queue_wait_elapsed = max(0.0, _proc_start - _enqueued_at)
    model_elapsed = send_elapsed = 0.0
    image_elapsed = 0.0
    timing_reply_sent = False
    tool_labels = []

    try:
        # --- 4.10.0：全局 Agent（/全局 命令，或“转告某人 / 查聊天记录 / 通过好友申请”等自然语言全局请求）
        #     必须排在全局行动/工作区/画图之前：例如“转告333今晚七点见”不能被朋友圈正则误吞 ---
        if not is_auto_message:
            _ga_t0 = time.time()
            try:
                _ga_outcome = _handle_wechat_agent_message(user_id, sender_name, username, merged_message)
            except Exception as e:
                logger.error(f"全局 Agent 处理异常 (用户 {user_id}): {e}", exc_info=True)
                try:
                    _workspace_send_text(
                        user_id, sender_name, username, merged_message,
                        f"全局任务执行失败：{_workspace_safe_text(str(e)[:160])}", False,
                    )
                except Exception:
                    pass
                _ga_outcome = {
                    'handled': True, 'reply_sent': True, 'label': '全局Agent失败', 'elapsed': time.time() - _ga_t0,
                }
            if _ga_outcome is not None:
                _ga_elapsed = float(_ga_outcome.get('elapsed') or (time.time() - _ga_t0))
                model_elapsed += _ga_elapsed
                timing_reply_sent = bool(_ga_outcome.get('reply_sent'))
                tool_labels = [str(_ga_outcome.get('label') or '全局Agent')]
                logger.info(
                    f"⏱ 全局 Agent - 用户 '{sender_name}': 耗时 {_ga_elapsed:.2f}s | {tool_labels[0]}"
                )
                return

        # --- 4.8.0：全局行动路由（先理解“发朋友圈/发九宫格/发照片”的真实意图） ---
        if not is_auto_message:
            _action_t0 = time.time()
            try:
                action_outcome = _handle_global_brain_action(user_id, sender_name, username, merged_message)
            except Exception as e:
                logger.error(f"全局行动处理异常 (用户 {user_id}): {e}", exc_info=True)
                action_outcome = None
            if action_outcome is not None:
                _action_elapsed = float(action_outcome.get('elapsed') or (time.time() - _action_t0))
                timing_reply_sent = bool(action_outcome.get('reply_sent'))
                tool_labels = [str(action_outcome.get('label') or '全局行动')]
                logger.info(
                    f"⏱ 全局行动 - 用户 '{sender_name}': 耗时 {_action_elapsed:.2f}s | {tool_labels[0]}"
                )
                return

        # --- 工作区命令/任务优先（主动消息不进入工作区流程；普通聊天返回 None 继续走原回复） ---
        if not is_auto_message:
            _ws_t0 = time.time()
            try:
                workspace_outcome = _handle_workspace_message(user_id, sender_name, username, merged_message)
            except Exception as e:
                logger.error(f"工作区处理异常 (用户 {user_id}): {e}", exc_info=True)
                workspace_outcome = {
                    'handled': True,
                    'reply_sent': False,
                    'label': '工作区失败',
                    'elapsed': time.time() - _ws_t0,
                }
                try:
                    _workspace_send_text(
                        user_id, sender_name, username, merged_message,
                        f"工作区任务执行失败：{e}", True,
                    )
                    workspace_outcome['reply_sent'] = True
                except Exception:
                    pass
            if workspace_outcome is not None:
                _ws_elapsed = float(workspace_outcome.get('elapsed') or (time.time() - _ws_t0))
                model_elapsed += _ws_elapsed
                timing_reply_sent = bool(workspace_outcome.get('reply_sent'))
                tool_labels = [str(workspace_outcome.get('label') or '工作区')]
                logger.info(
                    f"⏱ 工作区处理 - 用户 '{sender_name}': 耗时 {_ws_elapsed:.2f}s | {tool_labels[0]}"
                )
                return

        # --- 画图命令/自然画图请求（工作区显式命令已优先；主动消息跳过；普通聊天返回 None） ---
        if not is_auto_message:
            _img_t0 = time.time()
            try:
                image_outcome = _handle_image_message(user_id, sender_name, username, merged_message)
            except Exception as e:
                logger.error(f"图片处理异常 (用户 {user_id}): {e}", exc_info=True)
                image_outcome = {
                    'handled': True,
                    'reply_sent': False,
                    'label': '画图失败',
                    'elapsed': time.time() - _img_t0,
                }
                try:
                    _workspace_send_text(
                        user_id, sender_name, username, merged_message,
                        f"图片生成失败：{_workspace_safe_text(str(e)[:160])}", True,
                    )
                    image_outcome['reply_sent'] = True
                except Exception:
                    pass
            if image_outcome is not None:
                _img_elapsed = float(image_outcome.get('elapsed') or (time.time() - _img_t0))
                image_elapsed += _img_elapsed
                timing_reply_sent = bool(image_outcome.get('reply_sent'))
                tool_labels = [str(image_outcome.get('label') or '画图')]
                logger.info(
                    f"⏱ 图片处理 - 用户 '{sender_name}': 耗时 {_img_elapsed:.2f}s | {tool_labels[0]}"
                )
                return

        # --- 决定是否附加 DeepSeek 服务端工具（无单独检测调用；URL 不再本地抓取） ---
        web_tools, extra_system_hint, tool_labels, has_url, keyword_hit = _build_web_tools_and_hint(merged_message)
        if tool_labels:
            logger.info(
                f"为用户 {user_id} 附加 DeepSeek 服务端工具: {', '.join(tool_labels)}"
                f"（链接={'有' if has_url else '无'}，关键词={keyword_hit!r}）"
            )
        else:
            logger.debug(f"用户 {user_id} 普通消息：不附加联网/读链接工具")

        # --- 一次 DeepSeek 调用同时完成联网搜索/读取链接并生成最终回复 ---
        _t = time.time()
        if web_tools:
            reply = get_deepseek_response(
                merged_message, user_id, store_context=True,
                web_tools=web_tools, extra_system_hint=extra_system_hint, use_online_settings=True,
                max_tokens=_online_reply_max_tokens(),
            )
        else:
            reply = get_deepseek_response(merged_message, user_id, store_context=True)
        model_elapsed += time.time() - _t

        # --- 4.9.4：决定这次是否用语音消息回复（VOICE_REPLY_MODE，默认「模型判断」） ---
        # 由接入的模型自己判断：它在回复里带 [语音] 标记 → 用语音消息发送（见下方解析）。
        voice_reply = False
        voice_mode = '模型判断'
        _got_voice_message = '[语音消息]' in str(merged_message or '')
        try:
            if not is_auto_message:
                voice_mode = str(get_dynamic_config('VOICE_REPLY_MODE', '模型判断') or '').strip()
                voice_reply = voice_api.decide_voice_reply(
                    voice_mode, ai_marker=False, got_voice_message=_got_voice_message,
                )
        except Exception:
            voice_reply = False

        # --- 发送最终回复 ---
        if reply:
            # 如果回复中包含思考标签（如 Deepseek R1），移除它
            if "</think>" in reply:
                reply = reply.split("</think>", 1)[1].strip()

            # 屏蔽记忆片段发送（如果包含）
            if "## 记忆片段" not in reply:
                # 4.9.4：解析 AI 自主发语音标记 [语音]（模型自己判断这条回复要不要用语音发）
                _voice_marker = False
                try:
                    _voice_clean, _voice_marker = voice_api.split_voice_marker(reply)
                    if _voice_marker:
                        if str(_voice_clean).strip():
                            reply = _voice_clean
                            if voice_api.decide_voice_reply(voice_mode, ai_marker=True, got_voice_message=_got_voice_message):
                                voice_reply = True
                                logger.info(f"AI 自主发语音：[语音] 标记命中，这条回复改用语音消息发送 (用户 {user_id}, 模式: {voice_mode})")
                            else:
                                logger.info(f"AI 回复含 [语音] 标记，但当前模式 {voice_mode} 不自动发语音，按文字发送 (用户 {user_id})")
                        else:
                            _voice_marker = False  # 只有标记、没有正文：当作普通回复原样发送
                            logger.warning(f"AI 回复只有 [语音] 标记、没有正文，按文字处理 (用户 {user_id})")
                except Exception as voice_mark_err:
                    logger.warning(f"解析语音标记失败 (用户 {user_id}): {voice_mark_err}")
                    _voice_marker = False
                # 4.10.0：解析 AI 的 [全局: 任务] 委派标记（模型自己判断“这件事要真的去做”）
                _global_task = ''
                try:
                    _reply_no_global, _global_task = wechat_agent.split_global_marker(reply)
                    if _global_task:
                        reply = _reply_no_global
                        logger.info(
                            f"AI 回复含全局 Agent 标记，交给全局 Agent 执行 (用户 {user_id}): {_global_task[:120]}"
                        )
                except Exception as gm_err:
                    logger.warning(f"解析全局 Agent 标记失败 (用户 {user_id}): {gm_err}")
                    _global_task = ''
                # 处理 AI 回复里的 [画图: ...] 自动配图标记：始终先移除标记，再发送/存储
                try:
                    clean_reply, image_markers = imagegen.split_image_markers(reply)
                except Exception as img_split_err:
                    logger.warning(f"解析画图标记失败 (用户 {user_id}): {img_split_err}")
                    clean_reply, image_markers = reply, []
                if not image_markers:
                    clean_reply = reply  # 无画图标记：保持（已去掉 [语音]/[全局] 标记的）回复原样（含原有空白）
                if _global_task:
                    # 先发模型自己的文字回应（若有），再同步执行全局 Agent 任务，最后合并为一条 assistant 上下文
                    _ga_first_text = str(clean_reply or '').strip()
                    if _ga_first_text:
                        _t = time.time()
                        send_reply(user_id, sender_name, username, merged_message, _ga_first_text, voice_reply=voice_reply)
                        send_elapsed += time.time() - _t
                        timing_reply_sent = True
                    _ga_marker_t0 = time.time()
                    try:
                        _ga_res = _run_wechat_agent_task(
                            user_id, sender_name, username, merged_message, _global_task, store_round=False,
                        )
                    except Exception as ga_err:
                        logger.error(f"全局 Agent 标记任务异常 (用户 {user_id}): {ga_err}", exc_info=True)
                        _ga_res = {
                            'summary': f"全局任务执行失败：{_workspace_safe_text(str(ga_err)[:160])}",
                            'actions': [],
                            'reply_sent': False,
                        }
                    model_elapsed += time.time() - _ga_marker_t0
                    _ga_summary = str(_ga_res.get('summary') or '').strip()
                    _combined = "\n".join(p for p in (_ga_first_text, _ga_summary) if p)
                    _replace_last_assistant_context(user_id, _combined or '（已执行全局任务）')
                    if _ga_summary:
                        _brain_note_assistant(user_id, _ga_summary)
                    if _ga_res.get('reply_sent') or _ga_first_text:
                        timing_reply_sent = True
                    tool_labels.append('全局Agent')
                else:
                    if image_markers or _voice_marker:
                        if image_markers:
                            logger.info(f"AI 回复含 {len(image_markers)} 个画图标记，已从文本中移除: {image_markers}")
                        # 先更新已存储的 assistant 上下文，确保后续历史不含标记
                        _replace_last_assistant_context(user_id, clean_reply)
                    if image_markers:
                        if clean_reply:
                            _t = time.time()
                            send_reply(user_id, sender_name, username, merged_message, clean_reply, voice_reply=voice_reply)
                            send_elapsed += time.time() - _t
                            timing_reply_sent = True
                        _auto_img_t0 = time.time()
                        try:
                            img_stats = _handle_auto_image_markers(
                                user_id, sender_name, username, merged_message, clean_reply, image_markers
                            )
                        except Exception as auto_img_err:
                            logger.error(f"自动配图处理异常 (用户 {user_id}): {auto_img_err}", exc_info=True)
                            img_stats = {
                                'elapsed': time.time() - _auto_img_t0,
                                'sent': 0,
                                'failed': len(image_markers),
                                'caption_sent': False,
                                'reply_sent': False,
                            }
                            try:
                                _workspace_send_text(
                                    user_id, sender_name, username, merged_message,
                                    f"配图生成失败：{_workspace_safe_text(str(auto_img_err)[:160])}", True,
                                )
                                img_stats['reply_sent'] = True
                            except Exception:
                                pass
                        image_elapsed += float(img_stats.get('elapsed') or (time.time() - _auto_img_t0))
                        if img_stats.get('reply_sent'):
                            timing_reply_sent = True
                        if img_stats.get('sent') or img_stats.get('failed'):
                            tool_labels.append(
                                f"配图(成{img_stats.get('sent', 0)}/败{img_stats.get('failed', 0)})"
                            )
                    else:
                        _t = time.time()
                        send_reply(user_id, sender_name, username, merged_message, reply, voice_reply=voice_reply)
                        send_elapsed += time.time() - _t
                        timing_reply_sent = True
            else:
                # 记忆片段本就不发送；若同时带画图/语音/全局标记，也先移除，避免污染后续上下文（不执行）
                try:
                    mem_clean, mem_markers = imagegen.split_image_markers(reply)
                    mem_clean, mem_voice = voice_api.split_voice_marker(mem_clean)
                    mem_clean, mem_global = wechat_agent.split_global_marker(mem_clean)
                    if mem_markers or mem_voice or mem_global:
                        _replace_last_assistant_context(user_id, mem_clean)
                    if mem_markers:
                        logger.info(f"记忆片段回复含 {len(mem_markers)} 个画图标记，已移除且不生成图片。")
                    if mem_global:
                        logger.info(f"记忆片段回复含全局 Agent 标记，已移除且不执行: {mem_global[:80]}")
                except Exception as mem_img_err:
                    logger.debug(f"记忆片段回复画图标记清理失败: {mem_img_err}")
                logger.info(f"回复包含记忆片段标记，已屏蔽发送给用户 {user_id}。")
        else:
            logger.error(f"未能为用户 {user_id} 生成任何回复。")

    except Exception as e:
        if is_auto_message:
            # 如果是主动消息出错，只记录日志，不发送错误消息给用户
            logger.error(f"主动消息处理失败 (用户: {user_id}): {str(e)}")
            logger.info(f"主动消息API调用失败，已静默处理，不发送错误提示给用户 {user_id}")
        else:
            # 如果是正常用户消息出错，记录日志并重新抛出异常（保持原有的错误处理逻辑）
            logger.error(f"用户消息处理失败 (用户: {user_id}): {str(e)}")
            raise
    finally:
        processed_elapsed = time.time() - _proc_start
        tool_desc = ','.join(tool_labels) if tool_labels else '无'
        logger.info(
            f"⏱ 响应耗时 - 用户 '{sender_name}': 队列等待 {queue_wait_elapsed:.2f}s | 模型(含工具) {model_elapsed:.2f}s | "
            f"图片 {image_elapsed:.2f}s | 发送 {send_elapsed:.2f}s | 处理 {processed_elapsed:.2f}s | "
            f"端到端 {(queue_wait_elapsed + processed_elapsed):.2f}s | 工具 {tool_desc}"
            f"{'' if timing_reply_sent else ' (未发送回复)'}"
        )

def send_reply(user_id, sender_name, username, original_merged_message, reply, is_system_message=False, voice_reply=False):
    """发送回复消息，可能分段发送，并管理发送标志。

    延迟策略（动态读取 config，旧配置缺键时回退 globals/默认值）：
      - ENABLE_HUMAN_DELAY=True（拟人模式）：预发送延迟 random(PRE_SEND_DELAY_MIN, PRE_SEND_DELAY_MAX)，
        分段输入延迟 = 下一段字数 * AVERAGE_TYPING_SPEED + random(RANDOM_TYPING_SPEED_MIN/MAX)，
        受 MAX_SEGMENT_DELAY 上限约束；表情/拍一拍/撤回保持原有的较长等待。
      - ENABLE_HUMAN_DELAY=False（快速模式，默认）：预发送 ~0.05s，段间 0.15s，
        表情/拍一拍/撤回等待 <=0.3s，显著缩短回复延迟。

    Args:
        is_system_message: 如果为True，则不记录到Memory_Temp且不进行表情判断
    """
    global is_sending_message, user_last_msg, bot_last_sent_msg
    if not reply:
        logger.warning(f"尝试向 {user_id} 发送空回复。")
        return

    # --- 动态读取延迟配置（每次发送时读取，配置修改可即时生效） ---
    human_delay = _dynamic_bool('ENABLE_HUMAN_DELAY', False)
    pre_min = max(0.0, _dynamic_float('PRE_SEND_DELAY_MIN', 0.2))
    pre_max = max(pre_min, _dynamic_float('PRE_SEND_DELAY_MAX', 0.6))
    avg_speed = max(0.0, _dynamic_float('AVERAGE_TYPING_SPEED', 0.08))
    rand_min = max(0.0, _dynamic_float('RANDOM_TYPING_SPEED_MIN', 0.02))
    rand_max = max(rand_min, _dynamic_float('RANDOM_TYPING_SPEED_MAX', 0.05))
    max_seg_delay = max(0.0, _dynamic_float('MAX_SEGMENT_DELAY', 1.5))
    mode_label = '拟人延迟' if human_delay else '快速模式'
    # 快速模式固定短延迟
    fast_pre_send = 0.05
    fast_segment_delay = 0.15
    fast_window_settle = 0.01
    # 非文本动作（表情/拍一拍/撤回）在快速模式下的等待上限 <=0.3s
    fast_action_delay = random.uniform(0.1, 0.2)

    # --- 如果正在发送，等待 ---
    wait_start_time = time.time()
    MAX_WAIT_SENDING = 15.0  # 最大等待时间（秒）
    wait_poll = 0.5 if human_delay else 0.1
    while is_sending_message:
        if time.time() - wait_start_time > MAX_WAIT_SENDING:
            logger.warning(f"等待 is_sending_message 标志超时，准备向 {user_id} 发送回复，继续执行。")
            break  # 避免无限等待
        logger.debug(f"等待向 {user_id} 发送回复，另一个发送正在进行中。")
        time.sleep(wait_poll)  # 短暂等待

    send_t0 = time.time()
    try:
        is_sending_message = True  # <<< 在发送前设置标志
        logger.info(f"准备向 {sender_name} (用户ID: {user_id}) 发送消息（{mode_label}）")

        # --- 表情包发送逻辑 ---
        emoji_path = None
        if ENABLE_EMOJI_SENDING and not is_system_message and not voice_reply:
            emotion = is_emoji_request(reply)
            if emotion:
                logger.info(f"触发表情请求（概率{EMOJI_SENDING_PROBABILITY}%） 用户 {user_id}，情绪: {emotion}")
                emoji_path = send_emoji(emotion)

        # --- 文本消息处理 ---
        reply = remove_timestamps(reply)
        if REMOVE_PARENTHESES:
            reply = remove_parentheses_and_content(reply)
        parts = split_message_with_context(reply)

        if not parts:
            logger.warning(f"回复消息在分割/清理后为空，无法发送给 {user_id}。")
            return

        # --- 4.9.0：语音回复（Breeze TTS → 微信语音消息）；失败自动回退为文字发送 ---
        if voice_reply and not is_system_message:
            _voice_text = ''.join(
                p for p in parts if p not in ('[tickle]', '[tickle_self]', '[recall]')
            ).strip()
            if _voice_text:
                _vsettings = voice_api.get_voice_settings()
                if _vsettings.get('ENABLE_VOICE_TTS', True):
                    _vres = voice_api.send_voice_text(user_id, _voice_text, settings=_vsettings)
                    if _vres.get('ok'):
                        logger.info(f"已向 {user_id} 发送语音回复 {_vres.get('duration')}s（{sender_name}）")
                        if ENABLE_MEMORY:
                            log_ai_reply_to_memory(username, _voice_text)
                        return
                    logger.warning(f"语音回复失败，回退为文字发送（{user_id}）: {_vres.get('error')}")

        # --- 构建消息队列（文本+表情+拍一拍随机插入）---
        message_actions = []
        for part in parts:
            if part == '[tickle]':
                message_actions.append(('tickle', part))
            elif part == '[tickle_self]':
                message_actions.append(('tickle_self', part))
            elif part == '[recall]':
                message_actions.append(('recall', part))
            else:
                message_actions.append(('text', part))

        if emoji_path:
            # 随机选择插入位置（0到len(message_actions)之间，包含末尾）
            insert_pos = random.randint(0, len(message_actions))
            message_actions.insert(insert_pos, ('emoji', emoji_path))

        # --- 发送混合消息队列 ---
        for idx, (action_type, content) in enumerate(message_actions):
            if action_type == 'emoji':
                # 表情包发送三次重试
                success = False
                for attempt in range(3):
                    try:
                        if wx.SendFiles(filepath=content, who=user_id):
                            logger.info(f"已向 {user_id} 发送表情包")
                            success = True
                            break
                        else:
                            logger.warning(f"发送表情包失败，尝试第 {attempt + 1} 次")
                    except Exception as e:
                        logger.warning(f"发送表情包异常，尝试第 {attempt + 1} 次: {str(e)}")

                    if attempt < 2:  # 不是最后一次尝试
                        time.sleep(0.5 if human_delay else 0.1)  # 短暂等待后重试

                if not success:
                    logger.error(f"表情包发送失败，已重试3次")
                else:
                    time.sleep(random.uniform(0.5, 1.5) if human_delay else fast_action_delay)  # 表情包发送后延迟
            elif action_type == 'tickle':
                # 处理[tickle] - 拍一拍用户
                try:
                    if user_id in user_last_msg and user_last_msg[user_id]:
                        user_last_msg[user_id].tickle()
                        logger.info(f"已拍一拍用户 {user_id}")
                    else:
                        logger.warning(f"无法拍一拍用户 {user_id}，找不到用户最后发送的消息")
                except Exception as e:
                    logger.error(f"拍一拍用户失败: {str(e)}")
                time.sleep(random.uniform(2.0, 3.0) if human_delay else fast_action_delay)  # 拍一拍后延迟
            elif action_type == 'tickle_self':
                # 处理[tickle_self] - 拍一拍机器人自己的消息
                try:
                    if bot_last_sent_msg and user_id in bot_last_sent_msg and bot_last_sent_msg[user_id]:
                        bot_last_sent_msg[user_id].tickle()
                        logger.info(f"已拍一拍机器人发送给 {user_id} 的消息")
                    else:
                        logger.warning(f"无法拍一拍机器人发送给 {user_id} 的消息，找不到最后发送的消息")
                except Exception as e:
                    logger.error(f"拍一拍机器人消息失败: {str(e)}")
                time.sleep(random.uniform(2.0, 3.0) if human_delay else fast_action_delay)  # 拍一拍后延迟
            elif action_type == 'recall':
                # 处理[recall] - 撤回机器人上一条消息
                try:
                    if bot_last_sent_msg and user_id in bot_last_sent_msg and bot_last_sent_msg[user_id]:
                        # 延时确保撤回最新消息
                        time.sleep(random.uniform(3.0, 5.0) if human_delay else 0.15)
                        bot_last_sent_msg[user_id].select_option('撤回')
                        logger.info(f"已撤回机器人发送给 {user_id} 的上一条消息")
                        # 撤回后清除记录的消息对象，避免重复撤回
                        bot_last_sent_msg[user_id] = None
                    else:
                        logger.warning(f"无法撤回机器人发送给 {user_id} 的消息，找不到最后发送的消息")
                except Exception as e:
                    logger.error(f"撤回机器人消息失败: {str(e)}")
                time.sleep(random.uniform(2.0, 3.0) if human_delay else fast_action_delay)  # 撤回后延迟
            else:
                # 验证发送内容（只处理一次）
                content_clean = content.strip() if content else ''
                if not content_clean:
                    logger.error(f"尝试发送空内容给 {user_id}，已跳过")
                    continue
                if len(content_clean) <= 3 and content_clean.upper() in ['AV', 'A', 'V']:
                    logger.error(f"检测到异常内容 '{content_clean}'，拒绝发送给 {user_id}")
                    continue

                # 文本消息发送三次重试；若底层明确表示“已尝试发送但结果未确认”，
                # 不自动重试，避免同一条消息被重复发送（wxbot 稳定发送会回读输入框/
                # 数据库并返回 retryable=False 标记）。
                success = False
                nonretryable_abort = False
                for attempt in range(3):
                    try:
                        if human_delay:
                            time.sleep(random.uniform(pre_min, pre_max))
                            logger.debug(f"准备发送内容给 {user_id}: {repr(content[:100])}")
                            time.sleep(0.15)  # 短暂延时，让微信窗口稳定
                        else:
                            time.sleep(fast_pre_send)
                            time.sleep(fast_window_settle)
                        send_result = wx.SendMsg(msg=content, who=user_id)
                        logger.debug(f"SendMsg返回结果: {send_result}, 内容长度: {len(content)}")
                        if send_result:
                            logger.info(f"分段回复 {idx+1}/{len(message_actions)} 给 {sender_name}: {content[:50]}...")
                            if ENABLE_MEMORY and not is_system_message:
                                log_ai_reply_to_memory(username, content)
                            success = True
                            break
                        else:
                            result_message = ''
                            retryable = True
                            try:
                                if isinstance(send_result, dict):
                                    result_data = send_result.get('data') or {}
                                    if isinstance(result_data, dict) and result_data.get('retryable') is False:
                                        retryable = False
                                    result_message = str(send_result.get('message') or '')
                                elif send_result is not None:
                                    result_message = str(send_result)
                            except Exception:
                                result_message = ''
                            if any(k in result_message for k in ('已尝试发送', '结果未确认', '不再自动重试')):
                                retryable = False
                            logger.warning(
                                f"发送文本消息失败，尝试第 {attempt + 1} 次"
                                + (f"：{result_message[:160]}" if result_message else '')
                            )
                            if not retryable:
                                nonretryable_abort = True
                                logger.warning(
                                    f"发送结果未确认，已停止自动重试以避免重复发送（目标 {user_id}）"
                                )
                                break
                    except Exception as e:
                        logger.warning(f"发送文本消息异常，尝试第 {attempt + 1} 次: {str(e)}")

                    if attempt < 2:  # 不是最后一次尝试
                        time.sleep(0.5 if human_delay else 0.1)  # 短暂等待后重试

                if not success:
                    if nonretryable_abort:
                        logger.error(f"文本消息发送结果未确认，已停止重试: {content[:50]}...")
                    else:
                        logger.error(f"文本消息发送失败，已重试3次: {content[:50]}...")

            # 处理分段延迟（仅当下一动作为文本时计算）
            if idx < len(message_actions) - 1:
                next_action = message_actions[idx + 1]
                if action_type == 'text' and next_action[0] == 'text':
                    next_part_len = len(next_action[1])
                    if human_delay:
                        base_delay = next_part_len * avg_speed
                        random_delay = random.uniform(rand_min, rand_max)
                        total_delay = min(max_seg_delay, base_delay + random_delay)
                    else:
                        total_delay = fast_segment_delay
                    time.sleep(max(0.0, total_delay))
                else:
                    # 表情包前后使用固定随机延迟
                    time.sleep(random.uniform(0.5, 1.5) if human_delay else random.uniform(0.05, 0.12))

    except Exception as e:
        logger.error(f"向 {user_id} 发送回复失败: {str(e)}", exc_info=True)
    finally:
        is_sending_message = False
        try:
            logger.info(
                f"⏱ 回复发送阶段耗时 {time.time() - send_t0:.2f}s（{mode_label}，目标 {user_id}）"
            )
        except Exception:
            pass

def split_message_with_context(text):
    """
    将消息文本分割为多个部分，处理换行符、转义字符、$符号和[tickle]/[tickle_self]/[recall]标记。
    处理文本中的换行符和转义字符，并根据配置决定是否分割。
    无论配置如何，都会以$作为分隔符分割消息。
    特别支持[tickle]、[tickle_self]和[recall]作为独立消息分隔。
    
    特别说明：
    - 每个$都会作为独立分隔符，所以"Hello$World$Python"会分成三部分
    - 连续的$$会产生空部分，这些会被自动跳过
    - [tickle]、[tickle_self]和[recall]会被分隔成独立的消息段
    """
    result_parts = []
    
    # 首先处理[tickle]、[tickle_self]和[recall]标记，将其分隔成独立部分
    # 使用正则表达式分割，保留分隔符
    tickle_pattern = r'(\[tickle\]|\[tickle_self\]|\[recall\])'
    tickle_parts = re.split(tickle_pattern, text)
    
    # 对每个tickle分割的部分进行处理
    for tickle_part in tickle_parts:
        if not tickle_part:
            continue
            
        # 如果是tickle或recall标记，直接添加为独立部分
        if tickle_part in ['[tickle]', '[tickle_self]', '[recall]']:
            result_parts.append(tickle_part)
            continue
        
        # 对于非tickle标记的部分，继续应用原有的分隔逻辑
        # 首先用$符号分割文本（无论SEPARATE_ROW_SYMBOLS设置如何）
        dollar_parts = re.split(r'\$', tickle_part)
        
        # 对每个由$分割的部分应用原有的分隔逻辑
        for dollar_part in dollar_parts:
            # 跳过空的部分（比如连续的$$之间没有内容的情况）
            if not dollar_part.strip():
                continue
                
            # 应用原有的分隔逻辑
            if SEPARATE_ROW_SYMBOLS:
                main_parts = re.split(r'(?:\\{3,}|\n)', dollar_part)
            else:
                main_parts = re.split(r'\\{3,}', dollar_part)
                
            for part in main_parts:
                part = part.strip()
                if not part:
                    continue
                segments = []
                last_end = 0
                for match in re.finditer(r'\\', part):
                    pos = match.start()
                    should_split_at_current_pos = False
                    advance_by = 1
                    if pos + 1 < len(part) and part[pos + 1] == 'n':
                        should_split_at_current_pos = True
                        advance_by = 2
                    else:
                        prev_char = part[pos - 1] if pos > 0 else ''
                        is_last_char_in_part = (pos == len(part) - 1)
                        next_char = ''
                        if not is_last_char_in_part:
                            next_char = part[pos + 1]
                        if not is_last_char_in_part and \
                           re.match(r'[a-zA-Z0-9]', next_char) and \
                           (re.match(r'[a-zA-Z0-9]', prev_char) if prev_char else True):
                            should_split_at_current_pos = True
                        else:
                            is_in_emoticon = False
                            i = pos - 1
                            while i >= 0 and i > pos - 10:
                                if part[i] in '({[（【｛':
                                    is_in_emoticon = True
                                    break
                                if part[i].isalnum() and i < pos - 1:
                                    break
                                i -= 1
                            if not is_last_char_in_part and not is_in_emoticon:
                                _found_forward_emoticon_char = False
                                j = pos + 1
                                while j < len(part) and j < pos + 10:
                                    if part[j] in ')}]）】｝':
                                        _found_forward_emoticon_char = True
                                        break
                                    if part[j].isalnum() and j > pos + 1:
                                        break
                                    j += 1
                                if _found_forward_emoticon_char:
                                    is_in_emoticon = True
                            if not is_in_emoticon:
                                should_split_at_current_pos = True
                    if should_split_at_current_pos:
                        segment_to_add = part[last_end:pos].strip()
                        if segment_to_add:
                            segments.append(segment_to_add)
                        last_end = pos + advance_by
                if last_end < len(part):
                    final_segment = part[last_end:].strip()
                    if final_segment:
                        segments.append(final_segment)
                if segments:
                    result_parts.extend(segments)
                elif not segments and part:
                    result_parts.append(part)
                
    return [p for p in result_parts if p]

def remove_timestamps(text):
    """
    移除文本中所有[YYYY-MM-DD (Weekday) HH:MM(:SS)]格式的时间戳
    支持四种格式：
    1. [YYYY-MM-DD Weekday HH:MM:SS] - 带星期和秒
    2. [YYYY-MM-DD Weekday HH:MM] - 带星期但没有秒
    3. [YYYY-MM-DD HH:MM:SS] - 带秒但没有星期
    4. [YYYY-MM-DD HH:MM] - 基本格式
    并自动清理因去除时间戳产生的多余空格
    """
    # 定义支持多种格式的时间戳正则模式
    timestamp_pattern = r'''
        \[                # 起始方括号
        \d{4}             # 年份：4位数字
        -(?:0[1-9]|1[0-2])  # 月份：01-12 (使用非捕获组)
        -(?:0[1-9]|[12]\d|3[01]) # 日期：01-31 (使用非捕获组)
        (?:\s[A-Za-z]+)?  # 可选的星期部分
        \s                # 日期与时间之间的空格
        (?:2[0-3]|[01]\d) # 小时：00-23
        :[0-5]\d          # 分钟：00-59
        (?::[0-5]\d)?     # 可选的秒数
        \]                # 匹配结束方括号  <--- 修正点
    '''
    # 替换时间戳为空格
    text_no_timestamps = re.sub(
        pattern = timestamp_pattern,
        repl = ' ',  # 统一替换为单个空格 (lambda m: ' ' 与 ' ' 等效)
        string = text,
        flags = re.X | re.M # re.X 等同于 re.VERBOSE
    )
    # 清理可能产生的连续空格，将其合并为单个空格
    cleaned_text = re.sub(r'[^\S\r\n]+', ' ', text_no_timestamps)
    # 最后统一清理首尾空格
    return cleaned_text.strip()

def remove_parentheses_and_content(text: str) -> str:
    """
    去除文本中中文括号、英文括号及其中的内容。
    同时去除因移除括号而可能产生的多余空格（例如，连续空格变单个，每行首尾空格去除）。
    不去除其它符号和换行符。
    """
    processed_text = re.sub(r"\(.*?\)|（.*?）", "", text, flags=re.DOTALL)
    processed_text = re.sub(r" {2,}", " ", processed_text)
    lines = processed_text.split('\n')
    stripped_lines = [line.strip(" ") for line in lines]
    processed_text = "\n".join(stripped_lines)
    return processed_text

def is_emoji_request(text: str) -> Optional[str]:
    """使用AI判断消息情绪并返回对应的表情文件夹名称"""
    try:
        # 概率判断
        if ENABLE_EMOJI_SENDING and random.randint(0, 100) > EMOJI_SENDING_PROBABILITY:
            logger.info(f"未触发表情请求（概率{EMOJI_SENDING_PROBABILITY}%）")
            return None
        
        # 获取emojis目录下的所有情绪分类文件夹
        emoji_categories = [d for d in os.listdir(EMOJI_DIR) 
                            if os.path.isdir(os.path.join(EMOJI_DIR, d))]
        
        if not emoji_categories:
            logger.warning("表情包目录下未找到有效情绪分类文件夹")
            return None

        # 构造AI提示词
        prompt = f"""请判断以下消息表达的情绪，并仅回复一个词语的情绪分类：
{text}
可选的分类有：{', '.join(emoji_categories)}。请直接回复分类名称，不要包含其他内容，注意大小写。若对话未包含明显情绪，请回复None。"""

        # 根据配置选择使用辅助模型或主模型
        if ENABLE_ASSISTANT_MODEL:
            response = get_assistant_response(prompt, "emoji_detection", max_tokens=30).strip()
            logger.info(f"辅助模型情绪识别结果: {response}")
        else:
            response = get_deepseek_response(prompt, "system", store_context=False, max_tokens=30).strip()
            logger.info(f"主模型情绪识别结果: {response}")
        
        # 清洗响应内容
        response = re.sub(r"[^\w\u4e00-\u9fff]", "", response)  # 移除非文字字符

        # 验证是否为有效分类
        if response in emoji_categories:
            return response
            
        # 尝试模糊匹配
        for category in emoji_categories:
            if category in response or response in category:
                return category
                
        logger.warning(f"未匹配到有效情绪分类，AI返回: {response}")
        return None

    except Exception as e:
        logger.error(f"情绪判断失败: {str(e)}")
        return None


def send_emoji(emotion: str) -> Optional[str]:
    """根据情绪类型发送对应表情包"""
    if not emotion:
        return None
        
    emoji_folder = os.path.join(EMOJI_DIR, emotion)
    
    try:
        # 获取文件夹中的所有表情文件
        emoji_files = [
            f for f in os.listdir(emoji_folder)
            if f.lower().endswith(('.png', '.jpg', '.jpeg', '.gif'))
        ]
        
        if not emoji_files:
            logger.warning(f"表情文件夹 {emotion} 为空")
            return None

        # 随机选择并返回表情路径
        selected_emoji = random.choice(emoji_files)
        return os.path.join(emoji_folder, selected_emoji)

    except FileNotFoundError:
        logger.error(f"表情文件夹不存在: {emoji_folder}")
    except Exception as e:
        logger.error(f"表情发送失败: {str(e)}")
    
    return None

def clean_up_temp_files ():
    """清理微信下载/表情截图临时目录（绝对路径，位于数据目录下）。"""
    download_dir = WX_DOWNLOAD_DIR
    # 安全保护：绝不删除数据根目录本身
    if os.path.abspath(download_dir) == os.path.abspath(root_dir):
        logger.warning(f"临时下载目录与数据目录相同 ({download_dir})，已跳过清理。")
        return
    if os.path.isdir(download_dir):
        try:
            shutil.rmtree(download_dir)
        except Exception as e:
            logger.error(f"删除目录 {download_dir} 失败: {str(e)}")
            return
        logger.info(f"目录 {download_dir} 已成功删除")
    else:
        logger.debug(f"目录 {download_dir} 不存在，无需删除")

def is_quiet_time():
    # 配置解析失败时（quiet_time_start/end 为 None）不做安静时间限制，避免线程崩溃
    if quiet_time_start is None or quiet_time_end is None:
        return False
    current_time = datetime.now().time()
    if quiet_time_start <= quiet_time_end:
        return quiet_time_start <= current_time <= quiet_time_end
    else:
        return current_time >= quiet_time_start or current_time <= quiet_time_end

# 记忆管理功能
def sanitize_user_id_for_filename(user_id):
    """将user_id转换为安全的文件名，支持中文字符"""
    import re
    import string
    
    # 如果输入为空或None，返回默认值
    if not user_id:
        return "default_user"
    
    # 移除或替换危险字符，但保留中文字符
    # 危险字符：路径分隔符、控制字符、特殊符号等
    dangerous_chars = r'[<>:"/\\|?*\x00-\x1f\x7f]'
    safe_name = re.sub(dangerous_chars, '_', user_id)
    
    # 移除开头和结尾的空格和点
    safe_name = safe_name.strip(' .')
    
    # 确保不是Windows保留名称
    windows_reserved = {
        'CON', 'PRN', 'AUX', 'NUL',
        'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
        'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9'
    }
    if safe_name.upper() in windows_reserved:
        safe_name = f"user_{safe_name}"
    
    # 如果结果为空，使用默认值
    if not safe_name:
        safe_name = "default_user"
    
    # 限制长度，避免文件名过长
    if len(safe_name) > 100:  # 保守的长度限制
        # 尝试保留中文字符的完整性
        safe_name = safe_name[:100]
        # 确保不在中文字符中间截断
        if len(safe_name.encode('utf-8')) > len(safe_name):
            # 有中文字符，更保守地截断
            safe_name = safe_name[:50]
    
    return safe_name

def get_core_memory_file_path(user_id):
    """获取核心记忆JSON文件的路径"""
    safe_user_id = sanitize_user_id_for_filename(user_id)
    prompt_name = prompt_mapping.get(user_id, user_id)
    safe_prompt_name = sanitize_user_id_for_filename(prompt_name)
    core_memory_dir = CORE_MEMORY_DIR_PATH
    os.makedirs(core_memory_dir, exist_ok=True)
    return os.path.join(core_memory_dir, f'{safe_user_id}_{safe_prompt_name}_core_memory.json')

def _load_core_memory_unlocked(user_id, memory_file):
    """在已持有文件锁的前提下读取核心记忆。"""
    memories = []
    try:
        if os.path.exists(memory_file):
            with open(memory_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, list):
                clean = [item for item in data if isinstance(item, dict)]
                memories = clean
                logger.debug(f"从JSON文件加载了 {len(memories)} 条核心记忆，用户: {user_id}")
                if len(clean) != len(data):
                    logger.warning(f"核心记忆文件中有 {len(data) - len(clean)} 条格式不正确的条目，已忽略，用户: {user_id}")
            else:
                logger.warning(f"核心记忆文件格式不正确，用户: {user_id}")
        else:
            logger.debug(f"核心记忆文件不存在，用户: {user_id}")
    except Exception as e:
        logger.error(f"加载核心记忆JSON文件失败，用户: {user_id}: {e}")
    return memories


def _save_core_memory_unlocked(user_id, memory_file, memories):
    """在已持有文件锁的前提下原子保存核心记忆。"""
    temp_file = memory_file + '.tmp'
    try:
        os.makedirs(os.path.dirname(memory_file), exist_ok=True)
        with open(temp_file, 'w', encoding='utf-8') as f:
            json.dump(memories, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(temp_file, memory_file)
        logger.info(f"成功保存 {len(memories)} 条核心记忆到JSON文件，用户: {user_id}")
        return True
    except Exception as e:
        logger.error(f"保存核心记忆JSON文件失败，用户: {user_id}: {e}")
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except OSError:
                pass
        return False


def load_core_memory_from_json(user_id):
    """从JSON文件加载核心记忆（与桌面端共用 <memory_file>.lock）。"""
    memory_file = get_core_memory_file_path(user_id)
    try:
        with _file_lock(memory_file + '.lock', timeout=10):
            return _load_core_memory_unlocked(user_id, memory_file)
    except FileLockTimeout:
        logger.error(f"等待核心记忆文件锁超时，使用空记忆，用户: {user_id}")
        return []
    except Exception as e:
        logger.error(f"加载核心记忆JSON文件失败，用户: {user_id}: {e}")
        return []


def save_core_memory_to_json(user_id, memories):
    """将核心记忆原子保存到JSON文件（与桌面端共用 <memory_file>.lock）。"""
    memory_file = get_core_memory_file_path(user_id)
    try:
        with _file_lock(memory_file + '.lock', timeout=10):
            return _save_core_memory_unlocked(user_id, memory_file, memories)
    except FileLockTimeout:
        logger.error(f"等待核心记忆文件锁超时，未保存核心记忆，用户: {user_id}")
        return False


def add_memory_to_json(user_id, timestamp, summary, importance):
    """向JSON文件添加一条新记忆（读取-修改-写入在同一文件锁内完成）。"""
    memory_file = get_core_memory_file_path(user_id)
    try:
        with _file_lock(memory_file + '.lock', timeout=10):
            memories = _load_core_memory_unlocked(user_id, memory_file)
            new_memory = {
                "timestamp": timestamp,
                "summary": summary,
                "importance": importance
            }
            memories.append(new_memory)

            # 如果超出最大数量，进行淘汰
            if len(memories) > MAX_MEMORY_NUMBER:
                memories = cleanup_json_memories(memories)

            _save_core_memory_unlocked(user_id, memory_file, memories)
    except FileLockTimeout:
        logger.error(f"等待核心记忆文件锁超时，未能添加记忆，用户: {user_id}")
    except Exception as e:
        logger.error(f"添加核心记忆失败，用户: {user_id}: {e}")

def cleanup_json_memories(memories):
    """对JSON格式的记忆进行淘汰处理"""
    if len(memories) <= MAX_MEMORY_NUMBER:
        return memories
    
    now = datetime.now()
    memory_scores = []
    
    for memory in memories:
        try:
            timestamp = memory.get('timestamp', '')
            importance = memory.get('importance', 3)
            
            # 尝试解析时间戳
            parsed_time = None
            formats = [
                "%Y-%m-%d %A %H:%M:%S",
                "%Y-%m-%d %A %H:%M",
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M"
            ]
            
            for fmt in formats:
                try:
                    parsed_time = datetime.strptime(timestamp, fmt)
                    break
                except ValueError:
                    continue
            
            if parsed_time:
                time_diff = (now - parsed_time).total_seconds()
            else:
                logger.warning(f"无法解析JSON记忆时间戳: {timestamp}")
                time_diff = 0
            
            # 计算评分：0.6 * 重要度 - 0.4 * (时间差小时数)
            score = 0.6 * importance - 0.4 * (time_diff / 3600)
            memory_scores.append(score)
            
        except Exception as e:
            logger.warning(f"处理JSON记忆项时出错: {e}")
            memory_scores.append(0)  # 默认分数
    
    # 获取保留索引（按分数降序，时间升序）
    sorted_indices = sorted(range(len(memory_scores)), 
                          key=lambda k: (-memory_scores[k], memories[k].get('timestamp', '')))
    keep_indices = set(sorted_indices[:MAX_MEMORY_NUMBER])
    
    # 保留高分记忆
    cleaned_memories = [memories[i] for i in sorted(keep_indices)]
    logger.info(f"JSON记忆淘汰：从 {len(memories)} 条清理为 {len(cleaned_memories)} 条")
    
    return cleaned_memories

def format_json_memories_for_prompt(memories):
    """将JSON格式的记忆转换为prompt格式"""
    if not memories:
        return ""
    
    formatted_lines = []
    for memory in memories:
        if not isinstance(memory, dict):
            continue
        timestamp = memory.get('timestamp', '')
        summary = memory.get('summary', '')
        importance = memory.get('importance', 3)

        formatted_lines.append(f"""## 记忆片段 [{timestamp}]
**重要度**: {importance}
**摘要**: {summary}

""")
    
    return ''.join(formatted_lines)

def append_to_memory_section(user_id, content):
    """将内容追加到用户prompt文件的记忆部分"""
    try:
        prompts_dir = PROMPTS_DIR
        # 注意：这里应该使用prompt_name而不是user_id作为文件名
        prompt_name = prompt_mapping.get(user_id, user_id)
        safe_prompt_name = sanitize_user_id_for_filename(prompt_name)
        user_file = os.path.join(prompts_dir, f'{safe_prompt_name}.md')
        
        # 确保用户文件存在
        if not os.path.exists(user_file):
            raise FileNotFoundError(f"用户文件 {safe_prompt_name}.md 不存在")

        # 读取并处理文件内容
        with open(user_file, 'r+', encoding='utf-8') as file:
            lines = file.readlines()
            
            # 查找记忆插入点
            memory_marker = "开始更新："
            insert_index = next((i for i, line in enumerate(lines) if memory_marker in line), -1)

            # 如果没有找到标记，追加到文件末尾
            if (insert_index == -1):
                insert_index = len(lines)
                lines.append(f"\n{memory_marker}\n")
                logger.info(f"在用户文件 {user_id}.md 中添加记忆标记")

            # 插入记忆内容
            current_date = datetime.now().strftime("%Y-%m-%d")
            new_content = f"\n### {current_date}\n{content}\n"

            # 写入更新内容
            lines.insert(insert_index + 1, new_content)
            file.seek(0)
            file.writelines(lines)
            file.truncate()

    except PermissionError as pe:
        logger.error(f"文件权限拒绝: {pe} (尝试访问 {user_file})")
    except FileNotFoundError as e:
        # FileNotFoundError 是 IOError 的子类，必须先于 IOError 捕获并重新抛出
        logger.error(f"文件未找到: {str(e)}")
        raise
    except IOError as ioe:
        logger.error(f"文件读写错误: {ioe} (路径: {os.path.abspath(user_file)})")
    except Exception as e:
        logger.error(f"记忆存储失败: {str(e)}", exc_info=True)
        raise  # 重新抛出异常供上层处理

def summarize_and_save(user_id, skip_check=False):
    """总结聊天记录并存储记忆
    
    Args:
        user_id: 用户ID
        skip_check: 是否跳过记忆条目数量检查，用于手动触发的总结命令
    """
    log_file = None
    temp_file = None
    backup_file = None
    try:
        # --- 前置检查 ---
        prompt_name = prompt_mapping.get(user_id, user_id)  # 获取配置的prompt名
        safe_user_id = sanitize_user_id_for_filename(user_id)
        safe_prompt_name = sanitize_user_id_for_filename(prompt_name)
        log_file = os.path.join(MEMORY_TEMP_DIR_PATH, f'{safe_user_id}_{safe_prompt_name}_log.txt')
        if not os.path.exists(log_file):
            logger.warning(f"日志文件不存在: {log_file}")
            return
        if os.path.getsize(log_file) == 0:
            logger.info(f"空日志文件: {log_file}")
            return

        # --- 读取日志 (增强编码处理) ---
        logs = []
        try:
            with open(log_file, 'r', encoding='utf-8') as f:
                logs = [line.strip() for line in f if line.strip()]
        except UnicodeDecodeError as e:
            logger.warning(f"UTF-8解码失败，尝试其他编码格式: {log_file}, 错误: {e}")
            # 尝试常见的编码格式
            for encoding in ['gbk', 'gb2312', 'latin-1', 'cp1252']:
                try:
                    with open(log_file, 'r', encoding=encoding) as f:
                        logs = [line.strip() for line in f if line.strip()]
                    logger.info(f"成功使用 {encoding} 编码读取文件: {log_file}")
                    # 重新以UTF-8编码保存文件
                    with open(log_file, 'w', encoding='utf-8') as f:
                        for log in logs:
                            f.write(log + '\n')
                    logger.info(f"已将文件重新转换为UTF-8编码: {log_file}")
                    break
                except (UnicodeDecodeError, Exception):
                    continue
            else:
                # 所有编码都失败，创建备份并重置文件
                backup_log_file = f"{log_file}.corrupted_{int(time.time())}"
                try:
                    shutil.copy(log_file, backup_log_file)
                    logger.error(f"无法解码日志文件，已备份到: {backup_log_file}")
                except Exception as backup_err:
                    logger.error(f"备份损坏文件失败: {backup_err}")
                
                # 重置为空文件
                with open(log_file, 'w', encoding='utf-8') as f:
                    f.write("")
                logger.warning(f"已重置损坏的日志文件: {log_file}")
                return
        except Exception as e:
            logger.error(f"读取日志文件时发生未知错误: {log_file}, 错误: {e}")
            return
            
        # 修改检查条件：仅检查是否达到最小处理阈值（除非跳过检查）
        if not skip_check and len(logs) < MAX_MESSAGE_LOG_ENTRIES:
            logger.info(f"日志条目不足（{len(logs)}条），未触发记忆总结。")
            return

        # --- 生成总结 ---
        # 修改为使用全部日志内容
        full_logs = '\n'.join(logs)  # 变量名改为更明确的full_logs
        summary_prompt = f"请以{prompt_name}的视角，用中文总结与{user_id}的对话，提取重要信息总结为一段话作为记忆片段（直接回复一段话）：\n{full_logs}"
        
        # 根据配置选择使用辅助模型或主模型进行记忆总结
        if USE_ASSISTANT_FOR_MEMORY_SUMMARY and ENABLE_ASSISTANT_MODEL:
            logger.info(f"使用辅助模型为用户 {user_id} 生成记忆总结")
            summary = get_assistant_response(summary_prompt, "memory_summary", is_summary=True)
        else:
            logger.info(f"使用主模型为用户 {user_id} 生成记忆总结")
            summary = get_deepseek_response(summary_prompt, "system", store_context=False, is_summary=True)

        # 添加清洗，匹配可能存在的**重要度**或**摘要**字段以及##记忆片段 [%Y-%m-%d %A %H:%M]或[%Y-%m-%d %H:%M]或[%Y-%m-%d %H:%M:%S]或[%Y-%m-%d %A %H:%M:%S]格式的时间戳
        summary = re.sub(
            r'\*{0,2}(重要度|摘要)\*{0,2}[\s:]*\d*[\.]?\d*[\s\\]*|## 记忆片段 \[\d{4}-\d{2}-\d{2}( [A-Za-z]+)? \d{2}:\d{2}(:\d{2})?\]',
            '',
            summary,
            flags=re.MULTILINE
        ).strip()

        # --- 评估重要性 ---
        importance_prompt = f"为以下记忆的重要性评分（1-5，直接回复数字）：\n{summary}"
        
        # 根据配置选择使用辅助模型或主模型进行重要性评估
        if USE_ASSISTANT_FOR_MEMORY_SUMMARY and ENABLE_ASSISTANT_MODEL:
            logger.info(f"使用辅助模型为用户 {user_id} 进行重要性评估")
            importance_response = get_assistant_response(importance_prompt, "memory_importance", is_summary=True)
        else:
            logger.info(f"使用主模型为用户 {user_id} 进行重要性评估")
            importance_response = get_deepseek_response(importance_prompt, "system", store_context=False, is_summary=True)
        
        # 强化重要性提取逻辑
        importance_match = re.search(r'[1-5]', importance_response)
        if importance_match:
            importance = min(max(int(importance_match.group()), 1), 5)  # 确保1-5范围
        else:
            importance = 3  # 默认值
            logger.warning(f"无法解析重要性评分，使用默认值3。原始响应：{importance_response}")

        # --- 存储记忆 ---
        current_time = datetime.now().strftime("%Y-%m-%d %A %H:%M")
        
        # 根据配置选择存储方式
        if get_dynamic_config('SAVE_MEMORY_TO_SEPARATE_FILE', SAVE_MEMORY_TO_SEPARATE_FILE):
            # 保存到JSON文件
            logger.info(f"将记忆保存到JSON文件，用户: {user_id}")
            add_memory_to_json(user_id, current_time, summary, importance)
        else:
            # 保存到prompt文件
            logger.info(f"将记忆保存到prompt文件，用户: {user_id}")
            # 修正1：增加末尾换行
            memory_entry = f"""## 记忆片段 [{current_time}]
**重要度**: {importance}
**摘要**: {summary}

"""  # 注意这里有两个换行

            prompt_name = prompt_mapping.get(user_id, user_id)
            prompts_dir = PROMPTS_DIR
            os.makedirs(prompts_dir, exist_ok=True)

            user_prompt_file = os.path.join(prompts_dir, f'{prompt_name}.md')
            temp_file = f"{user_prompt_file}.tmp"
            backup_file = f"{user_prompt_file}.bak"

            try:
                with open(temp_file, 'w', encoding='utf-8') as f:
                    if os.path.exists(user_prompt_file):
                        with open(user_prompt_file, 'r', encoding='utf-8') as src:
                            f.write(src.read().rstrip() + '\n\n')  # 修正2：规范化原有内容结尾
                
                    # 写入预格式化的内容
                    f.write(memory_entry)  # 不再重复生成字段

                # 步骤2：备份原文件
                if os.path.exists(user_prompt_file):
                    shutil.copyfile(user_prompt_file, backup_file)

                # 步骤3：替换文件（原子替换）
                os.replace(temp_file, user_prompt_file)

            except Exception as e:
                # 异常恢复流程
                if os.path.exists(backup_file):
                    try:
                        os.replace(backup_file, user_prompt_file)
                    except OSError:
                        pass
                raise

        # --- 清理日志 ---
        with open(log_file, 'w', encoding='utf-8') as f:
            f.truncate()

    except Exception as e:
        logger.error(f"记忆保存失败: {str(e)}", exc_info=True)
    finally:
        # 清理临时文件
        for f in [temp_file, backup_file]:
            if f and os.path.exists(f):
                try:
                    os.remove(f)
                except Exception as e:
                    logger.error(f"清理临时文件失败: {str(e)}")

def memory_manager():
    """记忆管理定时任务"""
    while True:
        try:
            # 检查所有监听用户
            for user in user_names:
                prompt_name = prompt_mapping.get(user, user)  # 获取配置的prompt名
                # 与写入端使用相同的文件名清洗规则，避免带特殊字符的昵称导致读写文件名不一致
                log_file = os.path.join(
                    MEMORY_TEMP_DIR_PATH,
                    f'{sanitize_user_id_for_filename(user)}_{sanitize_user_id_for_filename(prompt_name)}_log.txt',
                )
                
                try:
                    # 根据配置调用对应的记忆容量管理函数
                    manage_user_memory_capacity(user)
                except UnicodeDecodeError as ude:
                    logger.error(f"用户 {user} 的记忆文件编码异常: {str(ude)}")
                    logger.info(f"跳过用户 {user} 的内存管理，等待下一轮检查")
                    continue
                except Exception as e:
                    logger.error(f"用户 {user} 内存管理失败: {str(e)}")
                    continue

                if os.path.exists(log_file):
                    try:
                        # 增强编码处理的行数统计
                        line_count = 0
                        try:
                            with open(log_file, 'r', encoding='utf-8') as f:
                                line_count = sum(1 for _ in f)
                        except UnicodeDecodeError as ude:
                            logger.warning(f"UTF-8解码失败，尝试其他编码统计行数: {log_file}, 错误: {ude}")
                            # 尝试用其他编码统计行数
                            for encoding in ['gbk', 'gb2312', 'latin-1', 'cp1252']:
                                try:
                                    with open(log_file, 'r', encoding=encoding) as f:
                                        line_count = sum(1 for _ in f)
                                    logger.info(f"成功使用 {encoding} 编码统计行数: {log_file}")
                                    break
                                except (UnicodeDecodeError, Exception):
                                    continue
                            else:
                                # 所有编码都失败，跳过这个用户
                                logger.error(f"无法统计日志文件行数，跳过用户 {user}: {log_file}")
                                continue
                                
                        if line_count >= MAX_MESSAGE_LOG_ENTRIES:
                            summarize_and_save(user)
                    except Exception as file_err:
                        logger.error(f"处理用户 {user} 的日志文件时出错: {file_err}")
                        continue
    
        except Exception as e:
            logger.error(f"记忆管理异常: {str(e)}")
        finally:
            time.sleep(60)  # 每分钟检查一次

def manage_memory_capacity(user_file):
    """记忆淘汰机制 - 处理prompt文件中的记忆清理"""
    # 允许重要度缺失（使用可选捕获组）
    MEMORY_SEGMENT_PATTERN = r'## 记忆片段 \[(.*?)\]\n(?:\*{2}重要度\*{2}: (\d*)\n)?\*{2}摘要\*{2}:(.*?)(?=\n## 记忆片段 |\Z)'
    try:
        # 增强编码处理的文件读取
        content = None
        try:
            with open(user_file, 'r', encoding='utf-8') as f:
                content = f.read()
        except UnicodeDecodeError as e:
            logger.warning(f"UTF-8解码失败，尝试其他编码格式: {user_file}, 错误: {e}")
            # 尝试常见的编码格式
            for encoding in ['gbk', 'gb2312', 'latin-1', 'cp1252']:
                try:
                    with open(user_file, 'r', encoding=encoding) as f:
                        content = f.read()
                    logger.info(f"成功使用 {encoding} 编码读取用户文件: {user_file}")
                    # 重新以UTF-8编码保存文件
                    backup_file = f"{user_file}.bak_{int(time.time())}"
                    try:
                        shutil.copy(user_file, backup_file)
                        with open(user_file, 'w', encoding='utf-8') as f:
                            f.write(content)
                        logger.info(f"已将用户文件重新转换为UTF-8编码: {user_file} (备份: {backup_file})")
                    except Exception as save_err:
                        logger.error(f"重新保存用户文件失败: {save_err}")
                    break
                except (UnicodeDecodeError, Exception):
                    continue
            else:
                # 所有编码都失败
                backup_file = f"{user_file}.corrupted_{int(time.time())}"
                try:
                    shutil.copy(user_file, backup_file)
                    logger.error(f"无法解码用户文件，已备份到: {backup_file}")
                except Exception as backup_err:
                    logger.error(f"备份损坏用户文件失败: {backup_err}")
                logger.error(f"用户文件编码损坏，跳过记忆管理: {user_file}")
                return
        
        if content is None:
            logger.error(f"无法读取用户文件内容: {user_file}")
            return
        
        # 解析记忆片段
        segments = re.findall(MEMORY_SEGMENT_PATTERN, content, re.DOTALL)
        if len(segments) <= MAX_MEMORY_NUMBER:
            return

        # 构建评分体系
        now = datetime.now()
        memory_scores = []
        for timestamp, importance, _ in segments:
            try:
                # 尝试多种时间格式，支持新旧格式
                formats = [
                    "%Y-%m-%d %A %H:%M:%S",  # 新格式，带星期和秒
                    "%Y-%m-%d %A %H:%M",     # 新格式，带星期但没有秒
                    "%Y-%m-%d %H:%M:%S",     # 带秒但没有星期
                    "%Y-%m-%d %H:%M"         # 原始格式
                ]
                
                parsed_time = None
                for fmt in formats:
                    try:
                        parsed_time = datetime.strptime(timestamp, fmt)
                        break
                    except ValueError:
                        continue
                
                if parsed_time:
                    time_diff = (now - parsed_time).total_seconds()
                else:
                    # 如果所有格式都解析失败
                    logger.warning(f"无法解析时间戳: {timestamp}")
                    time_diff = 0
            except Exception as e:
                logger.warning(f"时间戳解析错误: {str(e)}")
                time_diff = 0
                
            # 处理重要度缺失，默认值为3
            importance_value = int(importance) if importance else 3
            score = 0.6 * importance_value - 0.4 * (time_diff / 3600)
            memory_scores.append(score)

        # 获取保留索引
        sorted_indices = sorted(range(len(memory_scores)),
                              key=lambda k: (-memory_scores[k], segments[k][0]))
        keep_indices = set(sorted_indices[:MAX_MEMORY_NUMBER])

        # 重建内容
        memory_blocks = re.split(r'(?=## 记忆片段 \[)', content)
        new_content = []
        
        # 解析时处理缺失值
        for idx, block in enumerate(memory_blocks):
            if idx == 0:
                new_content.append(block)
                continue
            try:
                # 显式关联 memory_blocks 与 segments 的索引
                segment_idx = idx - 1
                if segment_idx < len(segments) and segment_idx in keep_indices:
                    new_content.append(block)
            except Exception as e:
                logger.warning(f"跳过无效记忆块: {str(e)}")
                continue

        # 原子写入
        with open(f"{user_file}.tmp", 'w', encoding='utf-8') as f:
            f.write(''.join(new_content).strip())

        os.replace(f"{user_file}.tmp", user_file)
        logger.info(f"成功清理prompt文件中的记忆")

    except Exception as e:
        logger.error(f"记忆整理失败: {str(e)}")

def manage_core_memory_capacity(user_id):
    """管理JSON文件中的核心记忆容量（读取-清理-写入在同一文件锁内完成）。"""
    memory_file = get_core_memory_file_path(user_id)
    try:
        with _file_lock(memory_file + '.lock', timeout=10):
            memories = _load_core_memory_unlocked(user_id, memory_file)
            if len(memories) > MAX_MEMORY_NUMBER:
                logger.info(f"用户 {user_id} 的JSON记忆超过容量限制，开始清理")
                cleaned_memories = cleanup_json_memories(memories)
                _save_core_memory_unlocked(user_id, memory_file, cleaned_memories)
                logger.info(f"用户 {user_id} 的JSON记忆清理完成")
    except FileLockTimeout:
        logger.error(f"等待核心记忆文件锁超时，跳过用户 {user_id} 的JSON记忆容量管理。")
    except Exception as e:
        logger.error(f"管理用户 {user_id} 的JSON记忆容量失败: {e}")

def manage_user_memory_capacity(user):
    """根据配置管理用户的记忆容量（prompt文件或JSON文件）"""
    try:
        if get_dynamic_config('SAVE_MEMORY_TO_SEPARATE_FILE', SAVE_MEMORY_TO_SEPARATE_FILE):
            # 清理JSON文件中的记忆
            manage_core_memory_capacity(user)
        else:
            # 清理prompt文件中的记忆
            prompt_name = prompt_mapping.get(user, user)
            user_prompt_file = os.path.join(PROMPTS_DIR, f'{prompt_name}.md')
            manage_memory_capacity(user_prompt_file)
    except Exception as e:
        logger.error(f"管理用户 {user} 记忆容量失败: {e}")

def clear_memory_temp_files(user_id):
    """清除指定用户的Memory_Temp文件"""
    try:
        logger.warning(f"已开启自动清除Memory_Temp文件功能，尝试清除用户 {user_id} 的Memory_Temp文件")
        prompt_name = prompt_mapping.get(user_id, user_id)
        safe_user_id = sanitize_user_id_for_filename(user_id)
        safe_prompt_name = sanitize_user_id_for_filename(prompt_name)
        log_file = os.path.join(MEMORY_TEMP_DIR_PATH, f'{safe_user_id}_{safe_prompt_name}_log.txt')
        if os.path.exists(log_file):
            os.remove(log_file)
            logger.warning(f"已清除用户 {user_id} 的Memory_Temp文件: {log_file}")
    except Exception as e:
        logger.error(f"清除Memory_Temp文件失败: {str(e)}")

def clear_chat_context(user_id):
    """清除指定用户的聊天上下文"""
    logger.info(f"已开启自动清除上下文功能，尝试清除用户 {user_id} 的聊天上下文")
    try:
        with queue_lock:
            if user_id in chat_contexts:
                del chat_contexts[user_id]
                save_chat_contexts()
                logger.warning(f"已清除用户 {user_id} 的聊天上下文")
    except Exception as e:
        logger.error(f"清除聊天上下文失败: {str(e)}")

def send_error_reply(user_id, error_description_for_ai, fallback_message, error_context_log=""):
    """
    生成并发送符合人设的错误回复。
    Args:
        user_id (str): 目标用户ID。
        error_description_for_ai (str): 给AI的提示，描述错误情况，要求其生成用户回复。
        fallback_message (str): 如果AI生成失败，使用的备用消息。
        error_context_log (str): 用于日志记录的错误上下文描述。
    """
    logger.warning(f"准备为用户 {user_id} 发送错误提示: {error_context_log}")
    try:
        # 调用AI生成符合人设的错误消息
        ai_error_reply = get_deepseek_response(error_description_for_ai, user_id=user_id, store_context=True)
        try:
            ai_error_reply, _err_voice_marker = voice_api.split_voice_marker(ai_error_reply)
            if _err_voice_marker:
                _replace_last_assistant_context(user_id, ai_error_reply)
        except Exception:
            pass
        logger.info(f"AI生成的错误回复: {ai_error_reply[:100]}...")
        # 使用send_reply发送AI生成的回复
        send_reply(user_id, user_id, user_id, f"[错误处理: {error_context_log}]", ai_error_reply)
    except Exception as ai_err:
        logger.error(f"调用AI生成错误回复失败 ({error_context_log}): {ai_err}. 使用备用消息。")
        try:
            # AI失败，使用备用消息通过send_reply发送
            send_reply(user_id, user_id, user_id, f"[错误处理备用: {error_context_log}]", fallback_message, is_system_message=True)
        except Exception as send_fallback_err:
            # 如果连send_reply都失败了，记录严重错误
            logger.critical(f"发送备用错误消息也失败 ({error_context_log}): {send_fallback_err}")

def try_parse_and_set_reminder(message_content, user_id):
    """
    尝试解析消息内容，区分短期一次性、长期一次性、重复提醒。
    使用 AI 进行分类和信息提取，然后设置短期定时器或保存到文件。
    如果成功设置了任一类型的提醒，返回 True，否则返回 False。
    """
    global next_timer_id # 引用全局变量，用于生成短期一次性提醒的ID
    logger.debug(f"尝试为用户 {user_id} 解析提醒请求 (需要识别类型和时长): '{message_content}'")

    try:
        # --- 1. 获取当前时间，准备给 AI 的上下文信息 ---
        now = dt.datetime.now()
        # AI 需要知道当前完整日期时间来计算目标时间
        current_datetime_str_for_ai = now.strftime("%Y-%m-%d %A %H:%M:%S")
        logger.debug(f"当前时间: {current_datetime_str_for_ai} (用于AI分析)")

        # --- 2. 构建新的 AI 提示，要求 AI 分类并提取信息 ---
        # --- 更新: 增加短期/长期一次性提醒的区分 ---
        parsing_prompt = f"""
请分析用户的提醒或定时请求。
当前时间是: {current_datetime_str_for_ai}.
用户的请求是: "{message_content}"

请判断这个请求属于以下哪种类型，并计算相关时间：
A) **重复性每日提醒**：例如 "每天早上8点叫我起床", "提醒我每天晚上10点睡觉"。
B) **一次性提醒 (延迟 > 10分钟 / 600秒)**：例如 "1小时后提醒我", "今天下午3点开会", "明天早上叫我"。
C) **一次性提醒 (延迟 <= 10分钟 / 600秒)**：例如 "5分钟后提醒我", "提醒我600秒后喝水"。
D) **非提醒请求**：例如 "今天天气怎么样?", "取消提醒"。

根据判断结果，请严格按照以下格式输出：
- 如果是 A (重复每日提醒): 返回 JSON 对象 `{{"type": "recurring", "time_str": "HH:MM", "message": "提醒的具体内容"}}`。 `time_str` 必须是 24 小时制的 HH:MM 格式。
- 如果是 B (长期一次性提醒): 返回 JSON 对象 `{{"type": "one-off-long", "target_datetime_str": "YYYY-MM-DD HH:MM", "message": "提醒的具体内容"}}`。 `target_datetime_str` 必须是计算出的未来目标时间的 YYYY-MM-DD HH:MM 格式。
- 如果是 C (短期一次性提醒): 返回 JSON 对象 `{{"type": "one-off-short", "delay_seconds": number, "message": "提醒的具体内容"}}`。 `delay_seconds` 必须是从现在开始计算的、小于等于 600 的正整数总秒数。
- 如果是 D (非提醒): 请直接返回字面单词 `null`。

请看以下例子 (假设当前时间是 2024-05-29 星期三 10:00:00):
1. "每天早上8点叫我起床" -> `{{"type": "recurring", "time_str": "08:00", "message": "叫我起床"}}`
2. "提醒我30分钟后喝水" -> `{{"type": "one-off-long", "target_datetime_str": "2024-05-29 10:30", "message": "喝水"}}` (超过10分钟)
3. "下午2点提醒我开会" -> `{{"type": "one-off-long", "target_datetime_str": "2024-05-29 14:00", "message": "开会"}}`
4. "明天早上7点叫我起床" -> `{{"type": "one-off-long", "target_datetime_str": "2024-05-30 07:00", "message": "叫我起床"}}`
5. "提醒我5分钟后站起来活动" -> `{{"type": "one-off-short", "delay_seconds": 300, "message": "站起来活动"}}` (小于等于10分钟)
6. "10分钟后叫我" -> `{{"type": "one-off-short", "delay_seconds": 600, "message": "叫我"}}` (等于10分钟)
7. "今天怎么样?" -> `null`

请务必严格遵守输出格式，只返回指定的 JSON 对象或 `null`，不要添加任何解释性文字。
"""
        # --- 3. 调用 AI 进行解析和分类 ---
        # 根据配置选择使用辅助模型或主模型
        if ENABLE_ASSISTANT_MODEL:
            logger.info(f"向辅助模型发送提醒解析请求（区分时长），用户: {user_id}，内容: '{message_content}'")
            ai_raw_response = get_assistant_response(parsing_prompt, "reminder_parser_classifier_v2_" + user_id)
            logger.debug(f"辅助模型提醒解析原始响应 (分类器 v2): {ai_raw_response}")
        else:
            logger.info(f"向主模型发送提醒解析请求（区分时长），用户: {user_id}，内容: '{message_content}'")
            ai_raw_response = get_deepseek_response(parsing_prompt, user_id="reminder_parser_classifier_v2_" + user_id, store_context=False)
            logger.debug(f"主模型提醒解析原始响应 (分类器 v2): {ai_raw_response}")

        # 使用新的清理函数处理AI的原始响应
        cleaned_ai_output_str = extract_last_json_or_null(ai_raw_response)
        logger.debug(f"AI响应清理并提取后内容: '{cleaned_ai_output_str}'")
        response = cleaned_ai_output_str

        # --- 4. 解析 AI 的响应 ---
        # 修改判断条件，使用清理后的结果
        if cleaned_ai_output_str is None or cleaned_ai_output_str == "null": # "null" 是AI明确表示非提醒的方式
            logger.info(f"AI 未在用户 '{user_id}' 的消息中检测到有效的提醒请求 (清理后结果为 None 或 'null')。原始AI响应: '{ai_raw_response}'")
            return False
        
        try:
            response_cleaned = re.sub(r"```json\n?|\n?```", "", response).strip()
            reminder_data = json.loads(response_cleaned)
            logger.debug(f"解析后的JSON数据 (分类器 v2): {reminder_data}")

            reminder_type = reminder_data.get("type")
            reminder_msg = str(reminder_data.get("message", "")).strip()

            # --- 5. 验证共享数据（提醒内容不能为空）---
            if not reminder_msg:
                logger.warning(f"从AI解析得到的提醒消息为空。用户: {user_id}, 数据: {reminder_data}")
                error_prompt = f"用户尝试设置提醒，但似乎没有说明要提醒的具体内容（用户的原始请求可能是 '{message_content}'）。请用你的语气向用户解释需要提供提醒内容，并鼓励他们再说一次。"
                fallback = "嗯... 光设置时间还不行哦，得告诉我你要我提醒你做什么事呀？"
                send_error_reply(user_id, error_prompt, fallback, "提醒内容为空")
                return False

            # --- 6. 根据 AI 判断的类型分别处理 ---

            # --- 6a. 短期一次性提醒 (<= 10分钟) ---
            if reminder_type == "one-off-short":
                try:
                    delay_seconds = int(reminder_data['delay_seconds'])
                    if not (0 < delay_seconds <= 600): # 验证延迟在 (0, 600] 秒之间
                         logger.warning(f"AI 返回的 'one-off-short' 延迟时间无效: {delay_seconds} 秒 (应 > 0 且 <= 600)。用户: {user_id}, 数据: {reminder_data}")
                         error_prompt = f"用户想设置一个短期提醒（原始请求 '{message_content}'），但我计算出的时间 ({delay_seconds}秒) 不在10分钟内或已过去。请用你的语气告诉用户这个时间有点问题，建议他们检查一下或换个说法。"
                         fallback = "哎呀，这个短期提醒的时间好像有点不对劲（要么超过10分钟，要么已经过去了），能麻烦你再说一次吗？"
                         send_error_reply(user_id, error_prompt, fallback, "短期延迟时间无效")
                         return False
                except (KeyError, ValueError, TypeError) as val_e:
                     logger.error(f"解析AI返回的 'one-off-short' 提醒数据失败。用户: {user_id}, 数据: {reminder_data}, 错误: {val_e}")
                     error_prompt = f"用户想设置短期提醒（原始请求 '{message_content}'），但我没理解好时间({type(val_e).__name__})。请用你的语气抱歉地告诉用户没听懂，并请他们换种方式说，比如'5分钟后提醒我...'"
                     fallback = "抱歉呀，我好像没太明白你的时间意思，设置短期提醒失败了。能麻烦你换种方式再说一遍吗？比如 '5分钟后提醒我...'"
                     send_error_reply(user_id, error_prompt, fallback, f"One-off-short数据解析失败 ({type(val_e).__name__})")
                     return False

                # 设置 threading.Timer 定时器
                target_dt = now + dt.timedelta(seconds=delay_seconds)
                confirmation_time_str = target_dt.strftime('%Y-%m-%d %H:%M:%S')
                delay_str_approx = format_delay_approx(delay_seconds, target_dt)

                logger.info(f"准备为用户 {user_id} 设置【短期一次性】提醒 (<=10min)，计划触发时间: {confirmation_time_str} (延迟 {delay_seconds:.2f} 秒)，内容: '{reminder_msg}'")

                with timer_lock:
                    timer_id = next_timer_id
                    next_timer_id += 1
                    timer_key = (user_id, timer_id)
                    timer = Timer(float(delay_seconds), trigger_reminder, args=[user_id, timer_id, reminder_msg])
                    active_timers[timer_key] = timer
                    timer.start()
                    logger.info(f"【短期一次性】提醒定时器 (ID: {timer_id}) 已为用户 {user_id} 成功启动。")

                log_original_message_to_memory(user_id, message_content) # 记录原始请求

                confirmation_prompt = f"""用户刚才的请求是："{message_content}"。
根据这个请求，你已经成功将一个【短期一次性】提醒（10分钟内）安排在 {confirmation_time_str} (也就是 {delay_str_approx}) 触发。
提醒的核心内容是：'{reminder_msg}'。
请你用自然、友好的语气回复用户，告诉他这个【短期】提醒已经设置好了，确认时间和提醒内容。"""
                send_confirmation_reply(user_id, confirmation_prompt, f"[短期一次性提醒已设置: {reminder_msg}]", f"收到！【短期提醒】设置好啦，我会在 {delay_str_approx} ({target_dt.strftime('%H:%M')}) 提醒你：{reminder_msg}")
                return True

            # --- 6b. 长期一次性提醒 (> 10分钟) ---
            elif reminder_type == "one-off-long":
                try:
                    target_datetime_str = reminder_data['target_datetime_str']
                    # 在本地再次验证时间格式是否为 YYYY-MM-DD HH:MM
                    target_dt = datetime.strptime(target_datetime_str, '%Y-%m-%d %H:%M')
                    # 验证时间是否在未来
                    if target_dt <= now:
                        logger.warning(f"AI 返回的 'one-off-long' 目标时间无效: {target_datetime_str} (已过去或就是现在)。用户: {user_id}, 数据: {reminder_data}")
                        error_prompt = f"用户想设置一个提醒（原始请求 '{message_content}'），但我计算出的目标时间 ({target_datetime_str}) 好像是过去或就是现在了。请用你的语气告诉用户这个时间点无法设置，建议他们指定一个未来的时间。"
                        fallback = "哎呀，这个时间点 ({target_dt.strftime('%m月%d日 %H:%M')}) 好像已经过去了或就是现在啦，没办法设置过去的提醒哦。要不试试说一个未来的时间？"
                        send_error_reply(user_id, error_prompt, fallback, "长期目标时间无效")
                        return False
                except (KeyError, ValueError, TypeError) as val_e:
                    logger.error(f"解析AI返回的 'one-off-long' 提醒数据失败。用户: {user_id}, 数据: {reminder_data}, 错误: {val_e}")
                    error_prompt = f"用户想设置一个较远时间的提醒（原始请求 '{message_content}'），但我没理解好目标时间 ({type(val_e).__name__})。请用你的语气抱歉地告诉用户没听懂，并请他们用明确的日期和时间再说，比如'明天下午3点'或'2024-06-15 10:00'。"
                    fallback = "抱歉呀，我好像没太明白你说的那个未来的时间点，设置提醒失败了。能麻烦你说得更清楚一点吗？比如 '明天下午3点' 或者 '6月15号上午10点' 这样。"
                    send_error_reply(user_id, error_prompt, fallback, f"One-off-long数据解析失败 ({type(val_e).__name__})")
                    return False

                logger.info(f"准备为用户 {user_id} 添加【长期一次性】提醒 (>10min)，目标时间: {target_datetime_str}，内容: '{reminder_msg}'")

                # 创建要存储的提醒信息字典 (包含类型)
                new_reminder = {
                    "reminder_type": "one-off", # 在存储时统一用 'one-off'
                    "user_id": user_id,
                    "target_datetime_str": target_datetime_str, # 存储目标时间
                    "content": reminder_msg
                }

                # 在共享文件锁内重新读取文件后追加，避免覆盖桌面端并发修改
                _persist_added_reminder(new_reminder, dedupe=False)

                logger.info(f"【长期一次性】提醒已添加并保存到文件。用户: {user_id}, 时间: {target_datetime_str}, 内容: '{reminder_msg}'")

                log_original_message_to_memory(user_id, message_content)

                # 发送确认消息
                confirmation_prompt = f"""用户刚才的请求是："{message_content}"。
根据这个请求，你已经成功为他设置了一个【一次性】提醒。
这个提醒将在【指定时间】 {target_datetime_str} 触发。
提醒的核心内容是：'{reminder_msg}'。
请你用自然、友好的语气回复用户，告诉他这个【一次性】提醒已经设置好了，确认好具体的日期时间和提醒内容。"""
                # 使用格式化后的时间发送给用户
                friendly_time = target_dt.strftime('%Y年%m月%d日 %H:%M')
                send_confirmation_reply(user_id, confirmation_prompt, f"[长期一次性提醒已设置: {reminder_msg}]", f"好嘞！【一次性提醒】设置好啦，我会在 {friendly_time} 提醒你：{reminder_msg}")
                return True

            # --- 6c. 重复性每日提醒 ---
            elif reminder_type == "recurring":
                try:
                    time_str = reminder_data['time_str']
                    datetime.strptime(time_str, '%H:%M') # 验证 HH:MM 格式
                except (KeyError, ValueError, TypeError) as val_e:
                    logger.error(f"解析AI返回的 'recurring' 提醒数据失败。用户: {user_id}, 数据: {reminder_data}, 错误: {val_e}")
                    error_prompt = f"用户想设置每日提醒（原始请求 '{message_content}'），但我没理解好时间 ({type(val_e).__name__})。请用你的语气抱歉地告诉用户没听懂，并请他们用明确的'每天几点几分'格式再说，比如'每天早上8点'或'每天22:30'。"
                    fallback = "抱歉呀，我好像没太明白你说的每日提醒时间，设置失败了。能麻烦你说清楚是'每天几点几分'吗？比如 '每天早上8点' 或者 '每天22:30' 这样。"
                    send_error_reply(user_id, error_prompt, fallback, f"Recurring数据解析失败 ({type(val_e).__name__})")
                    return False

                logger.info(f"准备为用户 {user_id} 添加【每日重复】提醒，时间: {time_str}，内容: '{reminder_msg}'")

                # 创建要存储的提醒信息字典 (包含类型)
                new_reminder = {
                    "reminder_type": "recurring", # 明确类型
                    "user_id": user_id,
                    "time_str": time_str, # 存储 HH:MM
                    "content": reminder_msg
                }

                # 在共享文件锁内重新读取文件后判重并追加，避免覆盖桌面端并发修改
                added = _persist_added_reminder(new_reminder, dedupe=True)
                if added:
                    logger.info(f"【每日重复】提醒已添加并保存。用户: {user_id}, 时间: {time_str}, 内容: '{reminder_msg}'")
                else:
                    logger.info(f"相同的【每日重复】提醒已存在，未重复添加。用户: {user_id}, 时间: {time_str}")

                log_original_message_to_memory(user_id, message_content)

                # 向用户发送确认消息
                confirmation_prompt = f"""用户刚才的请求是："{message_content}"。
根据这个请求，你已经成功为他设置了一个【每日重复】提醒。
这个提醒将在【每天】的 {time_str} 触发。
提醒的核心内容是：'{reminder_msg}'。
请你用自然、友好的语气回复用户，告诉他【每日】提醒已经设置好了，确认时间和提醒内容。强调这是每天都会提醒的。"""
                send_confirmation_reply(user_id, confirmation_prompt, f"[每日提醒已设置: {reminder_msg}]", f"好嘞！【每日提醒】设置好啦，以后我【每天】 {time_str} 都会提醒你：{reminder_msg}")
                return True

            # --- 6d. 未知类型 ---
            else:
                 logger.error(f"AI 返回了未知的提醒类型: '{reminder_type}'。用户: {user_id}, 数据: {reminder_data}")
                 error_prompt = f"用户想设置提醒（原始请求 '{message_content}'），但我有点糊涂了，没搞清楚时间或者类型。请用你的语气抱歉地告诉用户，请他们说得更清楚一点，比如是几分钟后、明天几点、还是每天提醒。"
                 fallback = "哎呀，我有点没搞懂你的提醒要求，是几分钟后提醒，还是指定某个时间点，或者是每天都提醒呀？麻烦说清楚点我才能帮你设置哦。"
                 send_error_reply(user_id, error_prompt, fallback, f"未知提醒类型 '{reminder_type}'")
                 return False

        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as json_e:
            # 处理 JSON 解析本身或后续访问键值对的错误
            response_cleaned_str = response_cleaned if 'response_cleaned' in locals() else 'N/A'
            logger.error(f"解析AI返回的提醒JSON失败 (分类器 v2)。用户: {user_id}, 原始响应: '{response}', 清理后: '{response_cleaned_str}', 错误: {json_e}")
            error_prompt = f"用户想设置提醒（原始请求可能是 '{message_content}'），但我好像没完全理解时间或者内容，解析的时候出错了 ({type(json_e).__name__})。请用你的语气抱歉地告诉用户没听懂，并请他们换种方式说，比如'30分钟后提醒我...'或'每天下午3点叫我...'。"
            fallback = "抱歉呀，我好像没太明白你的意思，设置提醒失败了。能麻烦你换种方式再说一遍吗？比如 '30分钟后提醒我...' 或者 '每天下午3点叫我...' 这种。"
            send_error_reply(user_id, error_prompt, fallback, f"JSON解析失败 ({type(json_e).__name__})")
            return False

    except Exception as e:
        # 捕获此函数中其他所有未预料的错误
        logger.error(f"处理用户 {user_id} 的提醒请求 '{message_content}' 时发生未预料的错误 (分类器 v2): {str(e)}", exc_info=True)
        error_prompt = f"在处理用户设置提醒的请求（可能是 '{message_content}'）时，发生了一个我没预料到的内部错误（{type(e).__name__}）。请用你的语气向用户表达歉意，说明暂时无法完成设置，并建议他们稍后再试。"
        fallback = "哎呀，好像内部出了点小问题，暂时没法帮你设置提醒了，非常抱歉！要不稍等一下再试试看？"
        send_error_reply(user_id, error_prompt, fallback, f"通用处理错误 ({type(e).__name__})")
        return False

def extract_last_json_or_null(ai_response_text: str) -> Optional[str]:
    """
    从AI的原始响应文本中清理并提取最后一个有效的JSON对象字符串或字面量 "null"。

    Args:
        ai_response_text: AI返回的原始文本。

    Returns:
        如果找到有效的JSON对象，则返回其字符串形式。
        如果AI明确返回 "null" (清理后)，则返回字符串 "null"。
        如果没有找到有效的JSON或 "null"，则返回 None。
    """
    if ai_response_text is None:
        return None

    # 步骤 1: 移除常见的Markdown代码块标记，并去除首尾空格
    # 这个正则表达式会移除 ```json\n, ```json, \n```, ```
    processed_text = re.sub(r"```json\n?|\n?```", "", ai_response_text).strip()

    # 步骤 2: 检查清理后的文本是否完全是 "null" (不区分大小写)
    # 这是AI指示非提醒请求的明确信号
    if processed_text.lower() == 'null':
        return "null" # 返回字面量字符串 "null"

    # 步骤 3: 查找所有看起来像JSON对象的子字符串
    # re.DOTALL 使得 '.' 可以匹配换行符
    # 这个正则表达式会找到所有以 '{' 开头并以 '}' 结尾的非重叠子串
    json_candidates = re.findall(r'\{.*?\}', processed_text, re.DOTALL)

    if not json_candidates:
        # 没有找到任何类似JSON的结构，并且它也不是 "null"
        return None

    # 步骤 4: 从后往前尝试解析每个候选JSON字符串
    for candidate_str in reversed(json_candidates):
        try:
            # 尝试解析以验证它是否是有效的JSON
            json.loads(candidate_str)
            # 如果成功解析，说明这是最后一个有效的JSON对象字符串
            return candidate_str
        except json.JSONDecodeError:
            # 解析失败，继续尝试前一个候选者
            continue

    # 如果所有候选者都解析失败
    return None

def format_delay_approx(delay_seconds, target_dt):
    """将延迟秒数格式化为用户友好的大致时间描述。"""
    if delay_seconds < 60:
        # 少于1分钟，显示秒
        return f"大约 {int(delay_seconds)} 秒后"
    elif delay_seconds < 3600:
        # 少于1小时，显示分钟
        return f"大约 {int(delay_seconds / 60)} 分钟后"
    elif delay_seconds < 86400:
        # 少于1天，显示小时和分钟
        hours = int(delay_seconds / 3600)
        minutes = int((delay_seconds % 3600) / 60)
        # 如果分钟数为0，则只显示小时
        return f"大约 {hours} 小时" + (f" {minutes} 分钟后" if minutes > 0 else "后")
    else:
        # 超过1天，显示天数和目标日期时间
        days = int(delay_seconds / 86400)
        # 使用中文日期时间格式
        return f"大约 {days} 天后 ({target_dt.strftime('%Y年%m月%d日 %H:%M')}左右)"

def log_original_message_to_memory(user_id, message_content):
    """将设置提醒的原始用户消息记录到记忆日志文件（如果启用了记忆功能）。"""
    if ENABLE_MEMORY: # 检查是否启用了记忆功能
        try:
            # 获取用户对应的 prompt 文件名（或用户昵称）
            prompt_name = prompt_mapping.get(user_id, user_id)
            safe_user_id = sanitize_user_id_for_filename(user_id)
            safe_prompt_name = sanitize_user_id_for_filename(prompt_name)
            # 构建日志文件路径
            log_file = os.path.join(MEMORY_TEMP_DIR_PATH, f'{safe_user_id}_{safe_prompt_name}_log.txt')
            # 准备日志条目，记录原始用户消息
            log_entry = f"{datetime.now().strftime('%Y-%m-%d %A %H:%M:%S')} | [{user_id}] {message_content}\n"
            # 确保目录存在
            os.makedirs(os.path.dirname(log_file), exist_ok=True)

            # 增强编码处理的写入
            try:
                with open(log_file, 'a', encoding='utf-8') as f:
                    f.write(log_entry)
            except UnicodeEncodeError as e:
                logger.warning(f"UTF-8编码失败，尝试清理特殊字符: {log_file}, 错误: {e}")
                # 清理无法编码的字符
                clean_content = message_content.encode('utf-8', errors='ignore').decode('utf-8')
                clean_log_entry = f"{datetime.now().strftime('%Y-%m-%d %A %H:%M:%S')} | [{user_id}] {clean_content}\n"
                with open(log_file, 'a', encoding='utf-8') as f:
                    f.write(clean_log_entry)
                logger.info(f"已清理特殊字符并写入提醒记忆日志: {log_file}")
        except Exception as write_err:
            logger.error(f"写入用户 {user_id} 的提醒设置记忆日志失败: {write_err}")

def send_confirmation_reply(user_id, confirmation_prompt, log_context, fallback_message):
    """使用 AI 生成并发送提醒设置成功的确认消息，包含备用消息逻辑。"""
    logger.debug(f"准备发送给 AI 用于生成确认消息的提示词（部分）: {confirmation_prompt[:250]}...")
    try:
        # 调用 AI 生成确认回复，存储上下文
        confirmation_msg = get_deepseek_response(confirmation_prompt, user_id=user_id, store_context=True)
        try:
            confirmation_msg, _conf_voice_marker = voice_api.split_voice_marker(confirmation_msg)
            if _conf_voice_marker:
                _replace_last_assistant_context(user_id, confirmation_msg)
        except Exception:
            pass
        logger.info(f"已为用户 {user_id} 生成提醒确认消息: {confirmation_msg[:100]}...")
        # 使用 send_reply 发送 AI 生成的确认消息
        send_reply(user_id, user_id, user_id, log_context, confirmation_msg)
        logger.info(f"已通过 send_reply 向用户 {user_id} 发送提醒确认消息。")
    except Exception as api_err:
        # 如果 AI 调用失败
        logger.error(f"调用API为用户 {user_id} 生成提醒确认消息失败: {api_err}. 将使用备用消息。")
        try:
             # 尝试使用 send_reply 发送预设的备用确认消息
             send_reply(user_id, user_id, user_id, f"{log_context} [备用确认]", fallback_message, is_system_message=True)
        except Exception as send_fallback_err:
             # 如果连发送备用消息都失败了，记录严重错误
             logger.critical(f"发送备用确认消息也失败 ({log_context}): {send_fallback_err}")
    
def trigger_reminder(user_id, timer_id, reminder_message):
    """当短期提醒到期时由 threading.Timer 调用的函数。"""
    global is_sending_message

    timer_key = (user_id, timer_id)
    logger.info(f"触发【短期】提醒 (ID: {timer_id})，用户 {user_id}，内容: {reminder_message}")

    # 从活动计时器列表中移除 (短期提醒)
    with timer_lock:
        if timer_key in active_timers:
            del active_timers[timer_key]
        else:
             logger.warning(f"触发时未在 active_timers 中找到短期计时器键 {timer_key}。")

    if is_quiet_time() and not ALLOW_REMINDERS_IN_QUIET_TIME:
        logger.info(f"当前为安静时间：抑制【短期】提醒 (ID: {timer_id})，用户 {user_id}。")
        return

    try:
        # 创建提醒前缀，让AI知道这是一个提醒触发
        reminder_prefix = f"提醒触发：{reminder_message}"
        
        # 将提醒消息添加到用户的消息队列，而不是直接调用API
        current_time_str = datetime.now().strftime("%Y-%m-%d %A %H:%M:%S")
        formatted_message = f"[{current_time_str}] {reminder_prefix}"
        
        with queue_lock:
            if user_id not in user_queues:
                user_queues[user_id] = {
                    'messages': [formatted_message],
                    'sender_name': user_id,
                    'username': user_id,
                    'last_message_time': time.time(),
                    'enqueued_at': time.time(),
                }
            else:
                user_queues[user_id]['messages'].append(formatted_message)
                user_queues[user_id]['last_message_time'] = time.time()
        
        logger.info(f"已将提醒消息 '{reminder_message}' 添加到用户 {user_id} 的消息队列，用以执行联网检查流程")

        # 可选：如果仍需语音通话功能，保留这部分
        if get_dynamic_config('USE_VOICE_CALL_FOR_REMINDERS', USE_VOICE_CALL_FOR_REMINDERS):
            voice_call = getattr(wx, 'VoiceCall', None)
            if callable(voice_call):
                try:
                    voice_call(user_id)
                    logger.info(f"通过语音通话提醒用户 {user_id} (短期提醒)。")
                except Exception as voice_err:
                    logger.error(f"语音通话提醒失败 (短期提醒)，用户 {user_id}: {voice_err}")
            else:
                logger.warning("当前微信接口库不支持 VoiceCall，已跳过语音通话提醒（消息仍会通过文本提醒发送）。")

    except Exception as e:
        logger.error(f"处理【短期】提醒失败 (ID: {timer_id})，用户 {user_id}: {str(e)}", exc_info=True)
        # 即使出错，也不再使用原来的直接发送备用消息方法
        # 而是尽可能添加到队列
        try:
            fallback_msg = f"[{datetime.now().strftime('%Y-%m-%d %A %H:%M:%S')}] 提醒时间到：{reminder_message}"
            with queue_lock:
                if user_id in user_queues:
                    user_queues[user_id]['messages'].append(fallback_msg)
                    user_queues[user_id]['last_message_time'] = time.time()
                else:
                    user_queues[user_id] = {
                        'messages': [fallback_msg],
                        'sender_name': user_id,
                        'username': user_id,
                        'last_message_time': time.time(),
                        'enqueued_at': time.time(),
                    }
            logger.info(f"已将备用提醒消息添加到用户 {user_id} 的消息队列")
        except Exception as fallback_e:
            logger.error(f"添加提醒备用消息到队列失败，用户 {user_id}: {fallback_e}")


def log_ai_reply_to_memory(username, reply_part):
    """将 AI 的回复部分记录到用户的记忆日志文件中。"""
    if not ENABLE_MEMORY:  # 双重检查是否意外调用
         return
    try:
        prompt_name = prompt_mapping.get(username, username)  # 使用配置的提示名作为 AI 身份
        # 与用户消息日志、记忆总结使用同一套文件名清洗规则
        log_file = os.path.join(
            MEMORY_TEMP_DIR_PATH,
            f'{sanitize_user_id_for_filename(username)}_{sanitize_user_id_for_filename(prompt_name)}_log.txt',
        )
        log_entry = f"{datetime.now().strftime('%Y-%m-%d %A %H:%M:%S')} | [{prompt_name}] {reply_part}\n"

        # 确保日志目录存在
        os.makedirs(os.path.dirname(log_file), exist_ok=True)

        # 增强编码处理的写入
        try:
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write(log_entry)
        except UnicodeEncodeError as e:
            logger.warning(f"UTF-8编码失败，尝试清理特殊字符: {log_file}, 错误: {e}")
            # 清理无法编码的字符
            clean_reply = reply_part.encode('utf-8', errors='ignore').decode('utf-8')
            clean_log_entry = f"{datetime.now().strftime('%Y-%m-%d %A %H:%M:%S')} | [{prompt_name}] {clean_reply}\n"
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write(clean_log_entry)
            logger.info(f"已清理特殊字符并写入AI回复记忆日志: {log_file}")
    except Exception as log_err:
        logger.error(f"记录 AI 回复到记忆日志失败，用户 {username}: {log_err}")

def _read_reminders_raw_unlocked():
    """读取提醒文件原始列表（调用方需持有提醒文件锁）；文件不存在返回 []。"""
    if not os.path.exists(RECURRING_REMINDERS_FILE):
        return []
    with open(RECURRING_REMINDERS_FILE, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"{RECURRING_REMINDERS_FILE} 内容不是列表")
    return data


def _write_reminders_raw_unlocked(items):
    """原子写入提醒文件原始列表（调用方需持有提醒文件锁）。"""
    os.makedirs(os.path.dirname(RECURRING_REMINDERS_FILE), exist_ok=True)
    temp_file_path = RECURRING_REMINDERS_FILE + ".tmp"
    try:
        with open(temp_file_path, 'w', encoding='utf-8') as f:
            json.dump(list(items), f, ensure_ascii=False, indent=4)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(temp_file_path, RECURRING_REMINDERS_FILE)
    except Exception:
        if os.path.exists(temp_file_path):
            try:
                os.remove(temp_file_path)
            except OSError:
                pass
        raise


def _reminder_identity_matches(a, b):
    """比较两条提醒是否代表同一项（与桌面端 app/reminders.py 的判重逻辑一致）。"""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    return (
        a.get('reminder_type') == b.get('reminder_type')
        and a.get('user_id') == b.get('user_id')
        and a.get('content') == b.get('content')
        and a.get('time_str') == b.get('time_str')
        and a.get('target_datetime_str') == b.get('target_datetime_str')
    )


def _persist_added_reminder(new_reminder, dedupe=False):
    """在共享文件锁内重新读取文件后追加新提醒并更新内存；返回是否实际新增。"""
    global recurring_reminders
    with recurring_reminder_lock:
        with _file_lock(RECURRING_REMINDERS_LOCK_FILE, timeout=10):
            raw = _read_reminders_raw_unlocked()
            exists = dedupe and any(_reminder_identity_matches(item, new_reminder) for item in raw)
            if not exists:
                raw.append(new_reminder)
                _write_reminders_raw_unlocked(raw)
            recurring_reminders = raw
    return not exists


def _remove_triggered_one_offs(triggered_reminders):
    """从文件与内存中删除已触发的一次性提醒（按内容匹配，保留桌面端并发新增/修改）。"""
    global recurring_reminders
    removed = 0
    with recurring_reminder_lock:
        with _file_lock(RECURRING_REMINDERS_LOCK_FILE, timeout=10):
            raw = _read_reminders_raw_unlocked()
            for target in triggered_reminders:
                for idx, item in enumerate(raw):
                    if _reminder_identity_matches(item, target):
                        raw.pop(idx)
                        removed += 1
                        break
            if removed:
                _write_reminders_raw_unlocked(raw)
            recurring_reminders = raw
    return removed


def load_recurring_reminders(log_invalid=True):
    """从 JSON 文件加载提醒到内存。

    保留文件中的全部条目（包括已过期或暂未监听用户的一次性提醒），只把当前有效
    条目计入日志；这样桌面端刚新增/编辑的提醒不会在 Bot 保存时被覆盖，过期/无效
    条目由桌面端界面管理，触发时再按用户/时间做校验。
    """
    global recurring_reminders, _reminders_loaded
    try:
        with recurring_reminder_lock:
            with _file_lock(RECURRING_REMINDERS_LOCK_FILE, timeout=10):
                if not os.path.exists(RECURRING_REMINDERS_FILE):
                    recurring_reminders = []
                    _reminders_loaded = True
                    if log_invalid:
                        logger.info(f"{RECURRING_REMINDERS_FILE} 文件未找到。将以无提醒状态启动。")
                    else:
                        logger.debug(f"{RECURRING_REMINDERS_FILE} 文件未找到。")
                    return
                with open(RECURRING_REMINDERS_FILE, 'r', encoding='utf-8') as f:
                    loaded_data = json.load(f)
                if not isinstance(loaded_data, list):
                    logger.error(f"{RECURRING_REMINDERS_FILE} 文件内容不是有效的列表格式。将初始化为空列表。")
                    loaded_data = []
                now = datetime.now()
                valid_count = 0
                for item in loaded_data:
                    if not isinstance(item, dict) or 'reminder_type' not in item or 'user_id' not in item or 'content' not in item:
                        if log_invalid:
                            logger.warning(f"跳过无效格式的提醒项: {item}")
                        continue
                    user_id = item.get('user_id')
                    reminder_type = item.get('reminder_type')
                    if user_id not in user_names:
                        if log_invalid:
                            logger.warning(f"提醒所属用户未在监听列表中（保留条目但不触发）: {user_id}")
                        continue
                    is_valid = False
                    if reminder_type == 'recurring':
                        try:
                            datetime.strptime(item.get('time_str') or '', '%H:%M')
                            is_valid = True
                        except (ValueError, TypeError):
                            if log_invalid:
                                logger.warning(f"跳过无效时间格式的重复提醒: {item}")
                    elif reminder_type == 'one-off':
                        try:
                            target_dt = datetime.strptime(item.get('target_datetime_str') or '', '%Y-%m-%d %H:%M')
                            if target_dt > now:
                                is_valid = True
                            elif log_invalid:
                                logger.info(f"已过期的一次性提醒（保留条目但不再触发）: {item}")
                        except (ValueError, TypeError):
                            if log_invalid:
                                logger.warning(f"跳过无效日期时间格式的一次性提醒: {item}")
                    elif log_invalid:
                        logger.warning(f"未知 reminder_type 的提醒: {item}")
                    if is_valid:
                        valid_count += 1
                recurring_reminders = loaded_data
                _reminders_loaded = True
                if log_invalid:
                    logger.info(f"成功从 {RECURRING_REMINDERS_FILE} 加载 {len(loaded_data)} 条提醒（其中 {valid_count} 条当前有效）。")
                else:
                    logger.debug(f"已刷新提醒列表: 共 {len(loaded_data)} 条，{valid_count} 条当前有效。")
    except FileLockTimeout:
        logger.error(f"等待提醒文件锁超时，保留内存中的 {len(recurring_reminders)} 条提醒。")
    except json.JSONDecodeError:
        logger.error(f"解析 {RECURRING_REMINDERS_FILE} 文件 JSON 失败。将初始化为空列表。")
        with recurring_reminder_lock:
            recurring_reminders = []
            _reminders_loaded = False
    except Exception as e:
        logger.error(f"加载提醒失败: {str(e)}", exc_info=True)
        with recurring_reminder_lock:
            recurring_reminders = [] # 确保出错时列表也被初始化
            _reminders_loaded = False


def save_recurring_reminders():
    """将内存中的提醒列表保存到 JSON 文件（与桌面端共用 recurring_reminders.json.lock）。"""
    global recurring_reminders
    try:
        with recurring_reminder_lock:
            with _file_lock(RECURRING_REMINDERS_LOCK_FILE, timeout=10):
                reminders_to_save = list(recurring_reminders)
                _write_reminders_raw_unlocked(reminders_to_save)
    except FileLockTimeout:
        logger.error(f"等待提醒文件锁超时，未保存提醒到 {RECURRING_REMINDERS_FILE}。")
        return False
    except Exception as e:
        logger.error(f"保存提醒失败: {str(e)}", exc_info=True)
        return False
    logger.info(f"成功将 {len(reminders_to_save)} 条提醒保存到 {RECURRING_REMINDERS_FILE}")
    return True

def recurring_reminder_checker():
    """后台线程函数，每分钟检查是否有到期的重复或长期一次性提醒。"""
    last_checked_minute_str = None # 记录上次检查的 YYYY-MM-DD HH:MM
    while True:
        try:
            now = datetime.now()
            # 需要精确到分钟进行匹配
            current_datetime_minute_str = now.strftime("%Y-%m-%d %H:%M")
            current_time_minute_str = now.strftime("%H:%M") # 仅用于匹配每日重复

            # 仅当分钟数变化时才执行检查
            if current_datetime_minute_str != last_checked_minute_str:
                # 每分钟先从文件刷新一次，纳入桌面端新增/修改/删除的提醒
                load_recurring_reminders(log_invalid=False)
                reminders_to_trigger_now = []
                reminders_to_remove = []  # 已触发的一次性提醒副本（按内容删除，避免索引错位）

                # 在锁保护下读取当前的提醒列表副本
                with recurring_reminder_lock:
                    current_reminders_copy = list(recurring_reminders) # 创建副本

                for reminder in current_reminders_copy:
                    if not isinstance(reminder, dict):
                        continue
                    reminder_type = reminder.get('reminder_type')
                    user_id = reminder.get('user_id')
                    content = reminder.get('content')
                    if not user_id or not content:
                        continue
                    matched = False

                    if reminder_type == 'recurring':
                        # 检查每日重复提醒 (HH:MM)
                        if reminder.get('time_str') == current_time_minute_str:
                            matched = True
                            logger.info(f"匹配到每日重复提醒: 用户 {user_id}, 时间 {current_time_minute_str}, 内容: {content}")
                    elif reminder_type == 'one-off':
                        # 检查长期一次性提醒 (YYYY-MM-DD HH:MM)
                        if reminder.get('target_datetime_str') == current_datetime_minute_str:
                            matched = True
                            logger.info(f"匹配到长期一次性提醒: 用户 {user_id}, 时间 {current_datetime_minute_str}, 内容: {content}")

                    if not matched:
                        continue
                    if user_id not in user_names:
                        logger.warning(f"提醒所属用户 '{user_id}' 不在监听列表中，跳过本次触发（保留条目）。")
                        continue
                    reminder_copy = dict(reminder)
                    reminders_to_trigger_now.append(reminder_copy)
                    if reminder_type == 'one-off':
                        reminders_to_remove.append(reminder_copy)

                # --- 触发提醒 ---
                if reminders_to_trigger_now:
                    logger.info(f"当前时间 {current_datetime_minute_str}，发现 {len(reminders_to_trigger_now)} 条到期的提醒。")
                    if is_quiet_time() and not ALLOW_REMINDERS_IN_QUIET_TIME:
                        logger.info(f"处于安静时间，将抑制 {len(reminders_to_trigger_now)} 条提醒。")
                    else:
                        for reminder in reminders_to_trigger_now:
                            user_id = reminder['user_id']
                            content = reminder['content']
                            reminder_type = reminder['reminder_type'] # 获取类型用于日志和提示
                            logger.info(f"正在为用户 {user_id} 触发【{reminder_type}】提醒：{content}")

                            # 不再直接调用API，而是将提醒添加到消息队列
                            try:
                                # 构造提醒消息前缀
                                if reminder_type == 'recurring':
                                    prefix = f"每日提醒：{content}"
                                else: # one-off
                                    prefix = f"一次性提醒：{content}"

                                # 将提醒添加到用户的消息队列
                                formatted_message = f"[{now.strftime('%Y-%m-%d %A %H:%M:%S')}] {prefix}"

                                with queue_lock:
                                    if user_id not in user_queues:
                                        user_queues[user_id] = {
                                            'messages': [formatted_message],
                                            'sender_name': user_id,
                                            'username': user_id,
                                            'last_message_time': time.time(),
                                            'enqueued_at': time.time(),
                                        }
                                    else:
                                        user_queues[user_id]['messages'].append(formatted_message)
                                        user_queues[user_id]['last_message_time'] = time.time()

                                logger.info(f"已将{reminder_type}提醒 '{content}' 添加到用户 {user_id} 的消息队列，用以执行联网检查流程")

                                # 保留语音通话功能（如果启用）
                                if get_dynamic_config('USE_VOICE_CALL_FOR_REMINDERS', USE_VOICE_CALL_FOR_REMINDERS):
                                    voice_call = getattr(wx, 'VoiceCall', None)
                                    if callable(voice_call):
                                        try:
                                            voice_call(user_id)
                                            logger.info(f"通过语音通话提醒用户 {user_id} ({reminder_type}提醒)。")
                                        except Exception as voice_err:
                                            logger.error(f"语音通话提醒失败 ({reminder_type}提醒)，用户 {user_id}: {voice_err}")
                                    else:
                                        logger.warning("当前微信接口库不支持 VoiceCall，已跳过语音通话提醒（消息仍会通过文本提醒发送）。")

                            except Exception as trigger_err:
                                logger.error(f"将提醒添加到消息队列失败，用户 {user_id}，提醒：{content}：{trigger_err}")

                # --- 删除已触发的一次性提醒（按内容匹配并在文件锁内更新，保留桌面端并发修改） ---
                if reminders_to_remove:
                    logger.info(f"准备删除 {len(reminders_to_remove)} 条已触发的一次性提醒。")
                    try:
                        removed_count = _remove_triggered_one_offs(reminders_to_remove)
                        logger.info(f"已删除 {removed_count} 条已触发的一次性提醒并保存。")
                    except FileLockTimeout:
                        logger.error("等待提醒文件锁超时，未能删除已触发的一次性提醒。")
                    except Exception as del_err:
                        logger.error(f"删除已触发的一次性提醒失败: {del_err}", exc_info=True)

                # 更新上次检查的分钟数
                last_checked_minute_str = current_datetime_minute_str

            # 休眠，接近一分钟检查一次
            time.sleep(58)

        except Exception as e:
            logger.error(f"提醒检查器循环出错: {str(e)}", exc_info=True)
            time.sleep(60) # 出错后等待时间稍长

# --- 检测是否需要联网搜索的函数 ---
_DEFAULT_ONLINE_KEYWORDS = [
    '天气', '新闻', '最新', '实时', '热搜', '股价', '股票', '基金', '汇率', '比分',
    '赛程', '票房', '航班', '机票', '路况', '限行', '温度', '价格', '上映', '查询',
    '搜索', '搜一下', '帮我查', '查一下', '网址', 'http://', 'https://', 'www.',
]


def _message_has_url(message):
    return bool(re.search(r'https?://[^\s<>"\']+|www\.[^\s<>"\']+', str(message or ''), re.I))


def _online_keyword_hit(message):
    keywords = _dynamic_value(
        'ONLINE_DETECTION_KEYWORDS',
        globals().get('ONLINE_DETECTION_KEYWORDS', _DEFAULT_ONLINE_KEYWORDS),
    )
    if not isinstance(keywords, (list, tuple)):
        return None
    lower_text = str(message or '').lower()
    for kw in keywords:
        kw_text = str(kw or '').strip()
        if kw_text and kw_text.lower() in lower_text:
            return kw_text
    return None


def _online_reply_max_tokens():
    """联网/读链接回复的输出上限：使用 ONLINE_API_MAX_TOKEN，且不超过主回复 MAX_TOKEN。"""
    try:
        wanted = int(_dynamic_value('ONLINE_API_MAX_TOKEN', globals().get('ONLINE_API_MAX_TOKEN', 600)) or 600)
    except (TypeError, ValueError):
        wanted = 600
    try:
        main_cap = int(globals().get('MAX_TOKEN', 16384) or 16384)
    except (TypeError, ValueError):
        main_cap = 16384
    return max(64, min(wanted, main_cap))


def _build_web_tools_and_hint(message):
    """根据动态配置与消息内容构建 DeepSeek 服务端工具（web_search/read_url）与系统提示。

    返回 (web_tools, extra_system_hint, tool_labels, has_url, keyword_hit)。
    规则:
      - ENABLE_ONLINE_API 且 [快速过滤关闭 或 命中关键词/URL] -> deepseek_web_search；
      - ENABLE_URL_FETCHING 且 含 URL -> deepseek_read_url；
      - 不再调用单独的联网检测 LLM，也不本地抓取网页（一次 DeepSeek 调用完成）。
    """
    online_enabled = _dynamic_bool('ENABLE_ONLINE_API', globals().get('ENABLE_ONLINE_API', True))
    url_enabled = _dynamic_bool('ENABLE_URL_FETCHING', globals().get('ENABLE_URL_FETCHING', True))
    fast_filter = _dynamic_bool('ENABLE_ONLINE_FAST_FILTER', globals().get('ENABLE_ONLINE_FAST_FILTER', True))
    has_url = _message_has_url(message)
    keyword_hit = _online_keyword_hit(message)
    want_search = bool(online_enabled and ((not fast_filter) or bool(keyword_hit) or has_url))
    want_read = bool(url_enabled and has_url)
    tools = server_tools(web_search=want_search, read_url=want_read)
    labels = [str(t.get('type')) for t in tools if isinstance(t, dict)]
    hint_parts = []
    if tools:
        search_prompt = str(_dynamic_value('SEARCH_DETECTION_PROMPT', globals().get('SEARCH_DETECTION_PROMPT', '')) or '').strip()
        fixed_prompt = str(_dynamic_value('ONLINE_FIXED_PROMPT', globals().get('ONLINE_FIXED_PROMPT', '')) or '').strip()
        search_tool_hint = (
            "你可以根据问题需要调用服务端工具 deepseek_web_search 查询当前、实时或外部信息，"
            if want_search
            else "你可以根据问题需要调用服务端工具查询当前、实时或外部信息，"
        )
        hint_parts.append(
            "【DeepSeek 服务端联网工具说明】" + search_tool_hint
            + "是否调用由你自行判断，普通聊天不要调用工具。"
            + (f"适合联网的情况：{search_prompt}。" if search_prompt else "")
        )
        if want_read:
            hint_parts.append(
                "消息中包含链接时，可使用 deepseek_read_url 工具读取网页内容后再回答；"
                "如果工具返回失败或内容不足，请基于已有信息自然回答，不要编造网页内容。"
            )
        if fixed_prompt:
            hint_parts.append(fixed_prompt)
    return tools, "\n".join(hint_parts), labels, has_url, keyword_hit

def monitor_memory_usage():
    import psutil
    MEMORY_THRESHOLD = 328  # 内存使用阈值328MB
    while True:
        process = psutil.Process(os.getpid())
        memory_usage = process.memory_info().rss / 1024 / 1024  # MB
        logger.info(f"当前内存使用: {memory_usage:.2f} MB")
        if memory_usage > MEMORY_THRESHOLD:
            logger.warning(f"内存使用超过阈值 ({MEMORY_THRESHOLD} MB)，执行垃圾回收")
            import gc
            gc.collect()
        time.sleep(600)

def scheduled_restart_checker():
    """
    定时检查是否需要重启程序。
    重启条件：
    1. 已达到RESTART_INTERVAL_HOURS的运行时间
    2. 在RESTART_INACTIVITY_MINUTES内没有活动，或活动结束后又等待了RESTART_INACTIVITY_MINUTES
    3. 没有正在进行的短期提醒事件
    4. 没有即将到来（5分钟内）的长期提醒或每日重复提醒事件
    """
    global program_start_time, last_received_message_timestamp # 引用全局变量

    if not ENABLE_SCHEDULED_RESTART:
        logger.info("定时重启功能已禁用。")
        return

    logger.info(f"定时重启功能已启用。重启间隔: {RESTART_INTERVAL_HOURS} 小时，不活跃期: {RESTART_INACTIVITY_MINUTES} 分钟。")

    restart_interval_seconds = RESTART_INTERVAL_HOURS * 3600
    inactivity_seconds = RESTART_INACTIVITY_MINUTES * 60

    if restart_interval_seconds <= 0:
        logger.error("重启间隔时间必须大于0，定时重启功能将不会启动。")
        return
    
    # 初始化下一次检查重启的时间点
    next_restart_time = program_start_time + restart_interval_seconds
    restart_pending = False  # 标记是否处于待重启状态（已达到间隔时间但在等待不活跃期）

    while True:
        current_time = time.time()
        time_since_last_activity = current_time - last_received_message_timestamp
        
        # 准备重启的三个条件检查
        interval_reached = current_time >= next_restart_time or restart_pending
        inactive_enough = time_since_last_activity >= inactivity_seconds
        
        # 只有在准备重启时才检查提醒事件，避免不必要的检查
        if interval_reached and inactive_enough:
            # 检查是否有正在进行的短期提醒
            has_active_short_reminders = False
            with timer_lock:
                if active_timers:
                    logger.info(f"当前有 {len(active_timers)} 个短期提醒进行中，等待它们完成后再重启。")
                    has_active_short_reminders = True
            
            # 检查是否有即将到来的提醒（5分钟内）
            has_upcoming_reminders = False
            now = datetime.now()
            five_min_later = now + dt.timedelta(minutes=5)
            
            with recurring_reminder_lock:
                for reminder in recurring_reminders:
                    if not isinstance(reminder, dict):
                        continue
                    # 已不在监听列表中的用户提醒不会触发，不应阻碍重启
                    if reminder.get('user_id') not in user_names:
                        continue
                    target_dt = None

                    # 处理长期一次性提醒
                    if reminder.get('reminder_type') == 'one-off':
                        try:
                            target_dt = datetime.strptime(reminder.get('target_datetime_str'), '%Y-%m-%d %H:%M')
                        except (ValueError, TypeError):
                            continue
                    
                    # 处理每日重复提醒 - 需要结合当前日期计算今天的触发时间
                    elif reminder.get('reminder_type') == 'recurring':
                        try:
                            time_str = reminder.get('time_str')
                            if time_str:
                                # 解析时间字符串获取小时和分钟
                                reminder_time = datetime.strptime(time_str, '%H:%M').time()
                                # 结合当前日期构建完整的目标时间
                                target_dt = datetime.combine(now.date(), reminder_time)
                                
                                # 如果今天的触发时间已过，检查明天的触发时间是否在5分钟内
                                # (极少情况：如果定时检查恰好在23:55-00:00之间，且有0:00-0:05的提醒)
                                if target_dt < now:
                                    target_dt = datetime.combine(now.date() + dt.timedelta(days=1), reminder_time)
                        except (ValueError, TypeError):
                            continue
                    
                    # 检查目标时间是否在5分钟内
                    if target_dt and now <= target_dt <= five_min_later:
                        reminder_type = "长期一次性" if reminder.get('reminder_type') == 'one-off' else "每日重复"
                        display_time = target_dt.strftime('%Y-%m-%d %H:%M') if reminder.get('reminder_type') == 'one-off' else target_dt.strftime('%H:%M')
                        logger.info(f"检测到5分钟内即将执行的{reminder_type}提醒，延迟重启。提醒时间: {display_time}")
                        has_upcoming_reminders = True
                        break
            
            # 如果没有提醒阻碍，则可以重启
            if not has_active_short_reminders and not has_upcoming_reminders:
                logger.warning(f"满足重启条件：已运行约 {(current_time - program_start_time)/3600:.2f} 小时，已持续 {time_since_last_activity/60:.1f} 分钟无活动，且没有即将执行的提醒。准备重启程序...")
                try:
                    # 桌面模式：_restart_now 保存状态并刷新日志后以退出码 75 退出（由 BotRunner 重新拉起）
                    # 传统模式：_restart_now 保存后 os.execv 重启
                    _restart_now('定时重启')
                except Exception as e:
                    logger.error(f"执行重启操作时发生错误: {e}", exc_info=True)
                    # 如果重启失败，推迟下一次检查，避免短时间内连续尝试
                    restart_pending = False
                    next_restart_time = current_time + restart_interval_seconds
                    logger.info(f"重启失败，下一次重启检查时间推迟到: {datetime.fromtimestamp(next_restart_time).strftime('%Y-%m-%d %H:%M:%S')}")
            elif has_upcoming_reminders:
                # 有提醒即将执行，延长10分钟后再检查
                logger.info(f"由于5分钟内有提醒将执行，延长重启时间10分钟。")
                next_restart_time = current_time + 600  # 延长10分钟
                restart_pending = True  # 保持待重启状态
            else:
                # 有短期提醒正在进行，稍后再检查
                logger.info(f"由于有短期提醒正在进行，将在下一轮检查是否可以重启。")
                restart_pending = True  # 保持待重启状态
        elif interval_reached and not inactive_enough:
            # 已达到间隔时间但最近有活动，设置待重启状态
            if not restart_pending:
                logger.info(f"已达到重启间隔({RESTART_INTERVAL_HOURS}小时)，但最近 {time_since_last_activity/60:.1f} 分钟内有活动，将在 {RESTART_INACTIVITY_MINUTES} 分钟无活动后重启。")
                restart_pending = True
            # 不更新next_restart_time，因为我们现在是等待不活跃期
        elif current_time >= next_restart_time and not restart_pending:
            # 第一次达到重启时间点
            logger.info(f"已达到计划重启检查点 ({RESTART_INTERVAL_HOURS}小时)。距离上次活动: {time_since_last_activity/60:.1f}分钟 (不活跃阈值: {RESTART_INACTIVITY_MINUTES}分钟)。")
            restart_pending = True  # 进入待重启状态
        
        # 每分钟检查一次条件
        time.sleep(60)

# 发送心跳的函数
def send_heartbeat():
    """向控制通道发送心跳信号（桌面端带 X-Bot-Token，并附带昵称/在线状态）。"""
    heartbeat_url = HEARTBEAT_ENDPOINT
    payload = {
        'status': 'alive',
        'pid': os.getpid() # 发送当前进程PID，方便调试
    }
    nickname = globals().get('ROBOT_WX_NAME')
    if nickname:
        payload['nickname'] = nickname
    # IsOnline() 在 wxautox4/wxauto4 中开销极小（毫秒级），失败时省略该字段
    try:
        is_online = getattr(wx, 'IsOnline', None)
        if callable(is_online):
            payload['online'] = bool(is_online())
    except Exception:
        pass
    try:
        response = requests.post(heartbeat_url, json=payload, headers=CONTROL_HEADERS, timeout=5)
        if response.status_code == 200:
            logger.debug(f"心跳发送成功至 {heartbeat_url} (PID: {os.getpid()})")
        else:
            logger.warning(f"发送心跳失败，状态码: {response.status_code} (PID: {os.getpid()})")
    except requests.exceptions.RequestException as e:
        logger.error(f"发送心跳时发生网络错误: {e} (PID: {os.getpid()})")
    except Exception as e:
        logger.error(f"发送心跳时发生未知错误: {e} (PID: {os.getpid()})")


# 心跳线程函数
def heartbeat_thread_func():
    """心跳线程：定期发送心跳，并周期性保存用户计时器（便于进程被强杀后恢复）。"""
    logger.info(f"机器人心跳线程启动 (PID: {os.getpid()})，每 {HEARTBEAT_INTERVAL} 秒发送一次心跳。")
    tick = 0
    while True:
        try:
            send_heartbeat()
        except Exception as e:
            logger.error(f"心跳线程异常: {e}", exc_info=True)
        tick += 1
        # 约每 60 秒保存一次用户计时器状态（桌面端 terminate 是硬停止，不能依赖 finally）
        if tick % 12 == 0:
            try:
                if get_dynamic_config('ENABLE_AUTO_MESSAGE', ENABLE_AUTO_MESSAGE):
                    save_user_timers(quiet=True)
            except Exception as e:
                logger.warning(f"定期保存用户计时器状态失败: {e}")
        time.sleep(HEARTBEAT_INTERVAL)

# 保存用户计时器状态的函数
def save_user_timers(quiet=False):
    """将用户计时器状态原子保存到文件"""
    temp_file_path = USER_TIMERS_FILE + ".tmp"
    try:
        timer_data = {
            'user_timers': dict(user_timers),
            'user_wait_times': dict(user_wait_times)
        }
        with open(temp_file_path, 'w', encoding='utf-8') as f:
            json.dump(timer_data, f, ensure_ascii=False, indent=4)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(temp_file_path, USER_TIMERS_FILE)
        if quiet:
            logger.debug(f"用户计时器状态已保存到 {USER_TIMERS_FILE}")
        else:
            logger.info(f"用户计时器状态已保存到 {USER_TIMERS_FILE}")
    except Exception as e:
        logger.error(f"保存用户计时器状态失败: {e}", exc_info=True)
        if os.path.exists(temp_file_path):
            try:
                os.remove(temp_file_path)
            except OSError:
                pass

# 加载用户计时器状态的函数
def load_user_timers():
    """从文件加载用户计时器状态"""
    global user_timers, user_wait_times, _user_timers_loaded
    try:
        if os.path.exists(USER_TIMERS_FILE):
            with open(USER_TIMERS_FILE, 'r', encoding='utf-8') as f:
                timer_data = json.load(f)
                if isinstance(timer_data, dict):
                    loaded_user_timers = timer_data.get('user_timers', {})
                    loaded_user_wait_times = timer_data.get('user_wait_times', {})

                    # 验证并恢复有效的计时器状态
                    restored_count = 0
                    for user in list(user_names):
                        if (user in loaded_user_timers and user in loaded_user_wait_times and
                            isinstance(loaded_user_timers[user], (int, float)) and
                            isinstance(loaded_user_wait_times[user], (int, float))):
                            user_timers[user] = loaded_user_timers[user]
                            user_wait_times[user] = loaded_user_wait_times[user]
                            restored_count += 1
                            logger.debug(f"已恢复用户 {user} 的计时器状态")
                        else:
                            # 如果没有保存的状态或状态无效，则初始化
                            reset_user_timer(user)
                            logger.debug(f"为用户 {user} 重新初始化计时器状态")

                    _user_timers_loaded = True
                    logger.info(f"成功从 {USER_TIMERS_FILE} 恢复 {restored_count} 个用户的计时器状态")
                else:
                    logger.warning(f"{USER_TIMERS_FILE} 文件格式不正确，将重新初始化所有计时器")
                    initialize_all_user_timers()
                    _user_timers_loaded = True
        else:
            logger.info(f"{USER_TIMERS_FILE} 未找到，将初始化所有用户计时器")
            initialize_all_user_timers()
            _user_timers_loaded = True
    except json.JSONDecodeError:
        logger.error(f"解析 {USER_TIMERS_FILE} 失败，将重新初始化所有计时器")
        initialize_all_user_timers()
        _user_timers_loaded = False
    except Exception as e:
        logger.error(f"加载用户计时器状态失败: {e}", exc_info=True)
        initialize_all_user_timers()
        _user_timers_loaded = False

def initialize_all_user_timers():
    """初始化所有用户的计时器"""
    for user in user_names:
        reset_user_timer(user)
    logger.info("所有用户计时器已重新初始化")


# ===========================================================================
# 4.6.0 共享生活状态 / 全局记忆 / 自动通过好友申请
# ===========================================================================
_life_global_stop_event = threading.Event()
_friend_accept_stop_event = threading.Event()
_life_context_lock = threading.RLock()
_global_memory_extract_lock = threading.RLock()
_friend_accept_lock = threading.RLock()
_life_last_refresh_at = 0.0
_global_memory_next_attempt = 0.0
_global_memory_failures = 0
_friend_accept_backend_warned = False
_friend_accept_cap_logged_date = ''
_friend_accept_last_error = ''
_GENERIC_LIFE_PERSONA = "你是账号主人，一个真实、有生活感的普通人。"


def _coerce_local_datetime(value=None):
    if value is None:
        return datetime.now()
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromtimestamp(float(value))
    except (TypeError, ValueError, OSError, OverflowError):
        return datetime.now()


# --------------------------------------------------------------------------- 生活状态

def _resolve_life_persona():
    """生活人设：设置里的 LIFE_PERSONA_PROMPT > 第一个监听对象的 prompt 文件 > 通用兜底。"""
    try:
        custom = str(get_dynamic_config('LIFE_PERSONA_PROMPT', '') or '').strip()
        if custom:
            return custom[:4000]
    except Exception:
        pass
    try:
        listen = get_dynamic_config('LISTEN_LIST', LISTEN_LIST) or []
        prompt_name = ''
        if isinstance(listen, (list, tuple)) and listen:
            first = listen[0]
            if isinstance(first, (list, tuple)) and len(first) >= 2:
                prompt_name = str(first[1] or first[0] or '').strip()
        if prompt_name:
            for ext in ('.md', '.txt'):
                path = os.path.join(PROMPTS_DIR, prompt_name + ext)
                if os.path.isfile(path):
                    with open(path, 'r', encoding='utf-8') as handle:
                        content = handle.read().strip()
                    if content:
                        return content[:4000]
    except Exception as e:
        logger.debug(f"读取生活人设 prompt 失败: {e}")
    return _GENERIC_LIFE_PERSONA


def _life_llm_call(messages):
    """app.life 的 llm_call 适配器：共用主 DeepSeek 配置，无工具/无流式，短超时。"""
    return _generate_text_with_deepseek(
        messages, tag='生活计划', max_tokens=1000, max_retries=0, timeout=25
    )


def _refresh_life_state_if_due(now=None, force=False):
    """生成/刷新当天生活状态；日期变化或超过 5 分钟刷新一次；禁用时不调用。"""
    global _life_last_refresh_at
    try:
        if not _dynamic_bool('ENABLE_LIFE_SIMULATION', True):
            return None
    except Exception:
        return None
    now_dt = _coerce_local_datetime(now)
    now_epoch = now_dt.timestamp()
    with _life_context_lock:
        try:
            current = life_api.load_life_state(LIFE_STATE_FILE)
            today = now_dt.strftime('%Y-%m-%d')
            state_date = str((current or {}).get('date') or '')
            due = (
                bool(force)
                or state_date != today
                or (now_epoch - _life_last_refresh_at) >= LIFE_REFRESH_INTERVAL_SECONDS
            )
            if not due:
                return current
            state = life_api.get_current_life(
                persona_prompt=_resolve_life_persona(),
                llm_call=_life_llm_call,
                now=now_dt,
                path=LIFE_STATE_FILE,
                force_new_plan=False,
            )
            _life_last_refresh_at = now_epoch
            current_info = (state or {}).get('current') or {}
            logger.info(
                f"生活状态已刷新: 日期={(state or {}).get('date')}，"
                f"当前={current_info.get('start', '')}-{current_info.get('end', '')} "
                f"{current_info.get('activity', '')}"
                f"（{current_info.get('location', '')}，心情 {current_info.get('mood', '')}）"
            )
            return state
        except Exception as e:
            _life_last_refresh_at = now_epoch
            logger.warning(f"刷新生活状态失败（使用已有状态/默认计划）: {e}")
            return None


def _life_prompt_block(now=None):
    """返回可注入 system prompt 的生活状态文本；禁用或无状态时为空。"""
    try:
        if not _dynamic_bool('ENABLE_LIFE_SIMULATION', True):
            return ''
        state = life_api.load_life_state(LIFE_STATE_FILE)
        if not state or not state.get('plan'):
            return ''
        now_dt = _coerce_local_datetime(now)
        state_date = str(state.get('date') or '')
        if state_date and state_date != now_dt.strftime('%Y-%m-%d'):
            return ''
        return str(life_api.format_life_for_prompt(state, now=now_dt) or '').strip()
    except Exception as e:
        logger.debug(f"构建生活状态提示失败: {e}")
        return ''


def _life_current_summary():
    """给主动消息用的紧凑当前生活摘要（完整状态在 system prompt 里）。"""
    try:
        if not _dynamic_bool('ENABLE_LIFE_SIMULATION', True):
            return ''
        state = life_api.load_life_state(LIFE_STATE_FILE)
        if not state or not state.get('plan'):
            return ''
        if str(state.get('date') or '') != datetime.now().strftime('%Y-%m-%d'):
            return ''
        current = state.get('current') or {}
        pieces = []
        start = str(current.get('start') or '').strip()
        end = str(current.get('end') or '').strip()
        if start or end:
            pieces.append(f"{start}-{end}".strip('-'))
        if current.get('activity'):
            pieces.append(str(current.get('activity')))
        if current.get('location'):
            pieces.append(f"在{current.get('location')}")
        if current.get('mood'):
            pieces.append(f"心情{current.get('mood')}")
        return '，'.join(piece for piece in pieces if piece)
    except Exception:
        return ''


def _build_proactive_message(formatted_now, auto_message_text, user_id=None):
    """构造主动消息内容：结合全局大脑与生活状态，优先延续最近的对话/约定。

    4.8.0：不再让主动消息每次只汇报“我在上课/冲胶卷”；先看你们最近聊到哪、
    有没有没做完的事，再自然开口。
    """
    content = f"触发主动发消息：[{formatted_now}] {auto_message_text}"
    brain_text = ''
    if user_id:
        try:
            brain_text = global_brain_api.format_brain_block(
                chat=str(user_id), is_group=_brain_chat_is_group(user_id), path=GLOBAL_BRAIN_FILE
            )
        except Exception as e:
            logger.debug(f"主动消息读取全局大脑失败: {e}")
    if brain_text:
        content += (
            "\n（你记得你们最近的事：\n" + brain_text[:1500]
            + "\n请接着你们最近聊过的话题、没做完的约定或对方近况自然地主动开口，不要只汇报生活状态；"
            "不要重复上一条主动消息；不要提系统设定、记忆库或生活安排表。）"
        )
    else:
        content += "\n（请结合你和对方最近聊过的事自然地主动找对方，不要只汇报生活状态，不要提系统设定。）"
    summary = _life_current_summary()
    if summary:
        content += f"\n（你此刻的生活状态（只作背景，不要每条都复述）：{summary}。）"
    content += (
        "\n（重要：只按真实发生的事开口。没有实际发布九宫格/朋友圈、没有实际发送照片时，"
        "绝对不要声称“已经发了/已经发出/发过了”；没做就自然地说还没弄、问对方，或换话题，不要编造已完成的行为。）"
    )
    return content


# --------------------------------------------------------------------------- 全局记忆注入

def _global_memory_prompt_block(max_facts=30, max_chars=1800):
    """返回全局记忆提示块（带隐私使用边界）；禁用或无记忆时为空。"""
    try:
        if not _dynamic_bool('ENABLE_GLOBAL_MEMORY', True):
            return ''
        block = str(
            global_memory_api.format_global_memory_for_prompt(
                GLOBAL_MEMORY_FILE, max_facts=max_facts, max_chars=max_chars
            )
            or ''
        ).strip()
    except Exception as e:
        logger.debug(f"构建全局记忆提示失败: {e}")
        return ''
    if not block:
        return ''
    return block.rstrip() + "\n" + GLOBAL_MEMORY_USAGE_NOTE


def _global_memory_moments_block(limit=5):
    """朋友圈用的全局记忆块：只用于保持生活/人设一致，不泄露私聊隐私。"""
    try:
        if not _dynamic_bool('ENABLE_GLOBAL_MEMORY', True):
            return ''
        block = str(
            global_memory_api.format_global_memory_for_prompt(
                GLOBAL_MEMORY_FILE, max_facts=20, max_chars=1500
            )
            or ''
        ).strip()
    except Exception:
        return ''
    if not block:
        return ''
    return block.rstrip() + "\n这些记忆只用于保持人设与生活状态一致；不要在朋友圈透露他人隐私、私聊原文或秘密。"


def _build_runtime_prompt_context(user_id=None):
    """所有正常聊天/workspace 共享的运行时上下文（全局大脑 + 生活状态 + 全局记忆 + 行为准则）。"""
    blocks = []
    try:
        if user_id:
            brain_text = global_brain_api.format_brain_block(
                chat=str(user_id), is_group=_brain_chat_is_group(user_id), path=GLOBAL_BRAIN_FILE
            )
            if brain_text:
                blocks.append(brain_text)
    except Exception as e:
        logger.debug(f"注入全局大脑失败: {e}")
    try:
        life_text = _life_prompt_block()
        if life_text:
            blocks.append(life_text)
    except Exception as e:
        logger.debug(f"注入生活状态失败: {e}")
    try:
        memory_text = _global_memory_prompt_block()
        if memory_text:
            blocks.append(memory_text)
    except Exception as e:
        logger.debug(f"注入全局记忆失败: {e}")
    try:
        blocks.append(global_brain_api.BEHAVIOR_GUIDE)
    except Exception:
        pass
    return "\n\n".join(blocks)


# --------------------------------------------------------------------------- 全局大脑（4.8.0）

def _brain_chat_is_group(chat):
    """Best-effort group detection without UIA traversal (cache/override only)."""
    try:
        override = _chat_type_override(chat)
        if override is not None:
            return bool(override)
    except Exception:
        pass
    try:
        with group_cache_lock:
            cached = group_chat_cache.get(chat)
        if cached is not None:
            return bool(cached)
    except Exception:
        pass
    return False


def _brain_privacy(chat):
    return "group" if _brain_chat_is_group(chat) else "private"


def _brain_note_incoming(chat, text, *, ts=None):
    """Called from the listener thread as soon as a user message is queued.

    Updates the rolling global memory immediately and lets a running photo or
    Moments action notice cancellation/redirection within seconds.
    """
    try:
        result = global_brain_api.note_incoming_message(
            str(chat), str(text or ""), privacy=_brain_privacy(chat), ts=ts, path=GLOBAL_BRAIN_FILE
        )
        if result.get("canceled"):
            logger.info(
                f"全局大脑：收到对当前行动的调整（chat={chat}，重定向={result.get('redirect') or '无'}），将尽快中止当前行动。"
            )
        return result
    except Exception as e:
        logger.debug(f"全局大脑记录用户消息失败: {e}")
        return {}


def _brain_note_assistant(chat, text, *, ts=None):
    try:
        global_brain_api.record_assistant_message(
            str(chat), str(text or ""), privacy=_brain_privacy(chat), ts=ts, path=GLOBAL_BRAIN_FILE
        )
    except Exception as e:
        logger.debug(f"全局大脑记录助手消息失败: {e}")


def _brain_prompt_block(user_id):
    try:
        return global_brain_api.format_brain_block(
            chat=str(user_id or ""), is_group=_brain_chat_is_group(user_id), path=GLOBAL_BRAIN_FILE
        )
    except Exception:
        return ""


_CONTEXT_STAMP_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2})[^\]]*?\b(\d{2}:\d{2}:\d{2})\]\s*")


def _seed_global_brain_from_contexts():
    """Seed the rolling working memory from existing chat_contexts on first run."""
    try:
        if global_brain_api.load_brain(GLOBAL_BRAIN_FILE).get("recent_messages"):
            return
        try:
            load_chat_contexts()
            contexts = {str(k): list(v) for k, v in chat_contexts.items() if isinstance(v, list)}
        except Exception:
            contexts = {}
        if not contexts:
            return
        now_dt = datetime.now()
        added = 0
        for chat, entries in contexts.items():
            for idx, entry in enumerate(entries[-8:]):
                if not isinstance(entry, dict):
                    continue
                role = str(entry.get("role") or "")
                raw = str(entry.get("content") or "")
                if not raw.strip() or "触发主动发消息" in raw:
                    continue
                stamp = now_dt.timestamp() - (len(entries) - idx) * 60
                m = _CONTEXT_STAMP_RE.match(raw)
                if m:
                    try:
                        stamp = datetime.strptime(m.group(1) + " " + m.group(2), "%Y-%m-%d %H:%M:%S").timestamp()
                    except Exception:
                        pass
                    raw = _CONTEXT_STAMP_RE.sub("", raw, count=1)
                if role == "user":
                    _brain_note_incoming(chat, raw, ts=stamp)
                elif role == "assistant":
                    _brain_note_assistant(chat, raw, ts=stamp)
                added += 1
        if added:
            logger.info(f"全局大脑已从现有聊天上下文初始化（{added} 条最近消息）。")
    except Exception as e:
        logger.warning(f"初始化全局大脑失败（已忽略）: {e}")


def _refresh_global_brain_if_due(now=None):
    """Background summary every ~75s when new messages exist."""
    try:
        brain = global_brain_api.load_brain(GLOBAL_BRAIN_FILE)
        now_epoch = time.time() if now is None else float(now)
        if not global_brain_api.has_news_since_summary(
            brain, min_interval=GLOBAL_BRAIN_SUMMARY_MIN_INTERVAL, now=now_epoch
        ):
            return False
        facts_text = ''
        try:
            facts_text = global_memory_api.format_global_memory_for_prompt(
                GLOBAL_MEMORY_FILE, max_facts=20, max_chars=1200
            ) or ''
        except Exception:
            pass
        messages = global_brain_api.build_brain_update_messages(
            brain, brain.get("recent_messages") or [], facts_text=facts_text, path=GLOBAL_BRAIN_FILE
        )
        reply = generate_text_with_deepseek(messages, tag='全局大脑', max_tokens=800, max_retries=0, timeout=45)
        summary = global_brain_api.parse_brain_summary(reply)
        if not summary:
            logger.warning("全局大脑摘要解析失败（保留旧摘要）")
            return False
        global_brain_api.apply_summary(summary, path=GLOBAL_BRAIN_FILE, ts=now_epoch)
        logger.info(
            f"全局大脑已更新：话题={summary.get('topics') or []}；计划={summary.get('plans') or []}；"
            f"未完成={summary.get('open_loops') or []}；重点={(summary.get('current_focus') or '')[:80]}"
        )
        return True
    except Exception as e:
        logger.warning(f"全局大脑摘要更新失败（继续使用启发式事件）: {e}")
        return False


def _cleanup_obsolete_global_facts():
    try:
        removed = global_memory_api.drop_obsolete_facts(GLOBAL_MEMORY_FILE)
        if removed:
            logger.info(
                "全局记忆已清理过时事实 %d 条：" % len(removed)
                + "；".join(str(f.get("text") or "")[:60] for f in removed[:5])
            )
    except Exception as e:
        logger.warning(f"清理过时全局事实失败（已忽略）: {e}")


# --------------------------------------------------------------------------- 全局记忆定期提取

def _global_memory_state_default():
    return {
        "version": 1,
        "chats": {},
        "last_extract_at": 0.0,
        "last_error": "",
        "last_error_at": 0.0,
    }


def _normalize_global_memory_state(data):
    state = _global_memory_state_default()
    if not isinstance(data, dict):
        return state
    try:
        state["version"] = int(data.get("version") or 1)
    except (TypeError, ValueError):
        state["version"] = 1
    chats = {}
    raw_chats = data.get("chats")
    if isinstance(raw_chats, dict):
        for chat, info in raw_chats.items():
            if not isinstance(info, dict):
                continue
            try:
                count = max(0, int(info.get("count") or 0))
            except (TypeError, ValueError):
                count = 0
            chats[str(chat)] = {
                "count": count,
                "last_hash": str(info.get("last_hash") or ""),
            }
    state["chats"] = chats
    for key in ("last_extract_at", "last_error_at"):
        try:
            state[key] = float(data.get(key) or 0)
        except (TypeError, ValueError):
            state[key] = 0.0
    state["last_error"] = str(data.get("last_error") or "")
    return state


def _load_global_memory_state():
    target = GLOBAL_MEMORY_STATE_FILE
    try:
        with _file_lock(target + ".lock", timeout=5):
            if os.path.exists(target):
                with open(target, "r", encoding="utf-8") as handle:
                    return _normalize_global_memory_state(json.load(handle))
    except Exception as e:
        logger.debug(f"读取全局记忆水位失败: {e}")
    return _global_memory_state_default()


def _save_global_memory_state(state):
    target = GLOBAL_MEMORY_STATE_FILE
    with _file_lock(target + ".lock", timeout=5):
        _atomic_write_json_file(target, _normalize_global_memory_state(state))


def _context_entry_hash(entry):
    try:
        payload = json.dumps(entry, ensure_ascii=False, sort_keys=True)
    except Exception:
        payload = str(entry)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _extract_context_items(chat, entry):
    if not isinstance(entry, dict):
        return []
    content = entry.get("content")
    if content is None:
        return []
    content = str(content).strip()
    if not content:
        return []
    role = str(entry.get("role") or "")
    items = []
    if role == "assistant":
        items.append({"chat": str(chat), "sender": "助手", "time": "", "text": content[:1200]})
        return items
    parsed = []
    for line in content.splitlines() or [content]:
        match = re.match(r"^\[([^\]]+)\]\s*(.*)$", line.strip())
        if match:
            parsed.append([match.group(1).strip(), match.group(2).strip()])
        elif parsed:
            parsed[-1][1] = (parsed[-1][1] + "\n" + line.strip()).strip()
        else:
            parsed.append(["", line.strip()])
    for stamp, text in parsed:
        if not text:
            continue
        if text.startswith("触发主动发消息"):
            continue
        items.append({"chat": str(chat), "sender": "用户", "time": stamp, "text": text[:1200]})
    return items


def _build_global_memory_items(contexts, chats_state):
    """按每会话水位收集新消息，返回 (items, new_chats_state, skipped, had_new_entries)。

    * 优先按上次记录的 entry hash 定位；上下文被裁剪/找不到时从当前上下文开头重扫；
    * 最多送最近 80 条 / 6000 字给模型（按时间靠后的优先）；
    * 水位推进到当前上下文末尾（超出上限的更早消息不会补送）。
    """
    if not isinstance(contexts, dict):
        contexts = {}
    if not isinstance(chats_state, dict):
        chats_state = {}
    new_chats = {
        str(chat): dict(info) for chat, info in chats_state.items() if isinstance(info, dict)
    }
    all_items = []
    had_new = False
    for chat, entries in contexts.items():
        if not isinstance(entries, list) or not entries:
            continue
        chat = str(chat)
        prev = chats_state.get(chat)
        start = 0
        if isinstance(prev, dict):
            last_hash = str(prev.get("last_hash") or "")
            if last_hash:
                for idx in range(len(entries) - 1, -1, -1):
                    if _context_entry_hash(entries[idx]) == last_hash:
                        start = idx + 1
                        break
                else:
                    start = 0
            else:
                try:
                    start = max(0, min(int(prev.get("count") or 0), len(entries)))
                except (TypeError, ValueError):
                    start = 0
        for entry in entries[start:]:
            had_new = True
            all_items.extend(_extract_context_items(chat, entry))
        new_chats[chat] = {
            "count": len(entries),
            "last_hash": _context_entry_hash(entries[-1]),
        }
    selected_rev = []
    char_total = 0
    for item in reversed(all_items):
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        remaining = GLOBAL_MEMORY_MAX_CHARS - char_total
        if remaining <= 0:
            break
        if len(text) > remaining:
            text = text[:remaining]
        selected_rev.append({**item, "text": text})
        char_total += len(text)
        if len(selected_rev) >= GLOBAL_MEMORY_MAX_ITEMS:
            break
    items = list(reversed(selected_rev))
    return items, new_chats, max(0, len(all_items) - len(items)), had_new


def _looks_like_no_new_facts(text):
    value = re.sub(r"\s+", "", str(text or "")).strip("。.!！?？,，;；")
    if not value:
        return True
    if value.lower() in ("无", "没有", "暂无", "none", "null", "[]"):
        return True
    prefixes = (
        "没有新事实", "没有新的事实", "没有值得", "无新事实", "暂无新事实",
        "没有可提取", "无新增事实", "无需记录", "没有需要记录", "未发现新事实", "没有提取到",
    )
    return len(value) <= 60 and any(value.startswith(prefix) or prefix in value for prefix in prefixes)


def _maybe_extract_global_memory(now=None, force=False):
    """有新消息且距上次提取 >= 3 分钟时，调用 DeepSeek 归纳并写入 global_memory.json。

    * 水位存于 global_memory_state.json；失败不推进水位，指数退避（60s 起，最多 600s）；
    * 无 Key / API 失败只记录并稍后重试，不抛出；禁用 ENABLE_GLOBAL_MEMORY 时完全不调用；
    * 测试可传 force=True 跳过冷却，便于验证流程。
    """
    global _global_memory_next_attempt, _global_memory_failures
    try:
        if not _dynamic_bool('ENABLE_GLOBAL_MEMORY', True):
            return False
    except Exception:
        return False
    now_dt = _coerce_local_datetime(now)
    now_epoch = now_dt.timestamp()
    with _global_memory_extract_lock:
        state = _load_global_memory_state()
        if not force:
            if now_epoch < _global_memory_next_attempt:
                return False
            try:
                last_extract = float(state.get("last_extract_at") or 0)
            except (TypeError, ValueError):
                last_extract = 0.0
            if last_extract > 0 and (now_epoch - last_extract) < GLOBAL_MEMORY_MIN_INTERVAL_SECONDS:
                return False
        try:
            with queue_lock:
                contexts = {
                    str(chat): [dict(item) for item in entries if isinstance(item, dict)]
                    for chat, entries in chat_contexts.items()
                    if isinstance(entries, list)
                }
            items, new_chats, skipped, had_new = _build_global_memory_items(
                contexts, state.get("chats") or {}
            )
            if not items:
                if had_new:
                    state["chats"] = new_chats
                    _save_global_memory_state(state)
                return False
            if skipped:
                logger.info(
                    f"全局记忆：本次新消息较多，仅提取最近 {len(items)} 条（更早 {skipped} 条未送入，水位推进到最新）。"
                )
            existing = global_memory_api.load_global_memory(GLOBAL_MEMORY_FILE)
            messages = global_memory_api.build_extraction_messages(
                existing, items, max_new=5
            )
            reply = generate_text_with_deepseek(
                messages, tag='全局记忆', max_tokens=900, max_retries=0, timeout=45
            )
            facts = global_memory_api.parse_extracted_facts(reply)
            facts = [fact for fact in facts if not _looks_like_no_new_facts(fact.get("text"))]
            added = []
            if facts:
                added = global_memory_api.add_facts(
                    facts, source="chat-extract", path=GLOBAL_MEMORY_FILE
                )
            state["chats"] = new_chats
            state["last_extract_at"] = now_epoch
            state["last_error"] = ""
            state["last_error_at"] = 0.0
            _save_global_memory_state(state)
            _global_memory_failures = 0
            _global_memory_next_attempt = 0.0
            logger.info(
                f"全局记忆提取完成：处理 {len(items)} 条新消息，新增 {len(added)} 条事实"
            )
            if added:
                preview = "；".join(str(fact.get("text") or "")[:80] for fact in added[:5])
                logger.info(f"新增全局事实：{preview}")
            return True
        except Exception as e:
            _global_memory_failures += 1
            delay = min(600, 60 * (2 ** min(_global_memory_failures - 1, 3)))
            _global_memory_next_attempt = now_epoch + delay
            try:
                err_state = _load_global_memory_state()
                err_state["last_error"] = str(e)[:500]
                err_state["last_error_at"] = now_epoch
                _save_global_memory_state(err_state)
            except Exception:
                pass
            logger.warning(
                f"全局记忆提取失败（第 {_global_memory_failures} 次），{delay}s 后重试: {e}"
            )
            return False


def life_global_manager():
    """生活状态刷新 + 全局记忆提取后台线程：每 60 秒检查一次。"""
    logger.info("生活状态/全局记忆后台线程已启动（每 60 秒检查；生活每 5 分钟/跨天刷新）。")
    while not _life_global_stop_event.is_set():
        try:
            _refresh_life_state_if_due()
        except Exception as e:
            logger.error(f"刷新生活状态异常（线程继续）: {e}", exc_info=True)
        try:
            _maybe_extract_global_memory()
        except Exception as e:
            logger.error(f"全局记忆提取异常（线程继续）: {e}", exc_info=True)
        try:
            _refresh_global_brain_if_due()
        except Exception as e:
            logger.error(f"全局大脑摘要异常（线程继续）: {e}", exc_info=True)
        if _life_global_stop_event.wait(60):
            break


# --------------------------------------------------------------------------- 自动通过好友申请

def _friend_accept_config():
    return {
        "enabled": _dynamic_bool('ENABLE_AUTO_ACCEPT_FRIEND', False),
        "max_per_day": _dynamic_int_config('FRIEND_ACCEPT_MAX_PER_DAY', 5, 1, 50),
        "poll_minutes": _dynamic_int_config('FRIEND_ACCEPT_POLL_MINUTES', 2, 1, 60),
    }


def _friend_accept_today():
    return datetime.now().strftime('%Y-%m-%d')


def _load_friend_accept_state(today=None):
    today = today or _friend_accept_today()
    target = FRIEND_ACCEPT_STATE_FILE
    data = None
    try:
        with _file_lock(target + ".lock", timeout=5):
            if os.path.exists(target):
                with open(target, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
    except Exception as e:
        logger.debug(f"读取自动通过好友申请状态失败: {e}")
        data = None
    if not isinstance(data, dict) or str(data.get("date") or "") != today:
        return {"date": today, "accepted": 0, "names": []}
    accepted_raw = data.get("accepted")
    if isinstance(accepted_raw, bool):
        accepted = 0
    elif isinstance(accepted_raw, int):
        accepted = max(0, accepted_raw)
    elif isinstance(accepted_raw, list):
        accepted = len(accepted_raw)
    else:
        accepted = 0
    names_raw = data.get("names") if isinstance(data.get("names"), list) else []
    names = [str(name) for name in names_raw if str(name).strip()]
    return {"date": today, "accepted": accepted, "names": names}


def _save_friend_accept_state(state):
    target = FRIEND_ACCEPT_STATE_FILE
    with _file_lock(target + ".lock", timeout=5):
        _atomic_write_json_file(target, state)


def _friend_accept_response_data(resp):
    try:
        data = resp.get('data') if hasattr(resp, 'get') else getattr(resp, 'data', None)
    except Exception:
        data = None
    return data if isinstance(data, dict) else {}


def _friend_accept_once():
    """执行一次自动通过好友申请（受开关/安静时段/每日上限/后端限制）。"""
    global _friend_accept_backend_warned, _friend_accept_cap_logged_date, _friend_accept_last_error
    cfg = _friend_accept_config()
    if not cfg['enabled']:
        return False
    if is_quiet_time():
        return False
    if not (bool(IS_WXBOT) and callable(getattr(wx, 'AcceptFriendRequests', None))):
        if not _friend_accept_backend_warned:
            _friend_accept_backend_warned = True
            if not IS_WXBOT:
                logger.warning("自动通过好友申请仅支持 wxbot/wechatauto 后端；当前后端不是 wxbot，已跳过。")
            else:
                logger.warning("当前 wxbot 后端没有 wx.AcceptFriendRequests 方法，无法自动通过好友申请，已跳过。")
        return False
    _friend_accept_backend_warned = False

    today = _friend_accept_today()
    max_per_day = cfg['max_per_day']
    with _friend_accept_lock:
        state = _load_friend_accept_state(today)
        remaining = max_per_day - int(state['accepted'])
        if remaining <= 0:
            if _friend_accept_cap_logged_date != today:
                _friend_accept_cap_logged_date = today
                logger.info(
                    f"自动通过好友申请今日已达上限 {state['accepted']}/{max_per_day}，不再处理。"
                )
            return False
        try:
            resp = wx.AcceptFriendRequests(max_accept=remaining, dry_run=False)
        except Exception as e:
            _friend_accept_last_error = f"{type(e).__name__}: {e}"
            logger.warning(f"自动通过好友申请调用异常（下轮重试）: {_friend_accept_last_error}")
            return False

        data = _friend_accept_response_data(resp)
        accepted_rows = data.get('accepted') if isinstance(data.get('accepted'), list) else []
        count_raw = data.get('accepted_count')
        if count_raw is None:
            count = len(accepted_rows)
        else:
            try:
                count = int(count_raw)
            except (TypeError, ValueError):
                count = len(accepted_rows)
        count = max(0, min(count, remaining))
        status = ''
        message = ''
        try:
            status = str(resp.get('status') or '') if hasattr(resp, 'get') else ''
            message = str(resp.get('message') or '') if hasattr(resp, 'get') else ''
        except Exception:
            pass
        if count <= 0:
            failure = status and status not in ('成功', 'success', 'ok', 'OK')
            if failure and message and message != _friend_accept_last_error:
                _friend_accept_last_error = message
                logger.warning(f"自动通过好友申请未成功: {message}")
            elif message and message != _friend_accept_last_error:
                _friend_accept_last_error = message
                logger.debug(f"自动通过好友申请检查: {message}")
            return False

        names = []
        for row in accepted_rows[:count]:
            if isinstance(row, dict):
                name = str(row.get('name') or '').strip()
                user_name = str(row.get('user_name') or '').strip()
                leave_message = str(row.get('message') or '').strip()
            else:
                name = user_name = str(row)
                leave_message = ''
            display = name or user_name or '未知好友'
            names.append(display)
            logger.info(
                f"自动通过好友申请: {display}（{user_name or '未知账号'}）留言: {leave_message[:120]}"
            )
        state['accepted'] = min(max_per_day, int(state['accepted']) + count)
        state['names'] = (list(state.get('names') or []) + names)[:100]
        _save_friend_accept_state(state)
        _friend_accept_last_error = ''
        if state['accepted'] >= max_per_day and _friend_accept_cap_logged_date != today:
            _friend_accept_cap_logged_date = today
            logger.info(
                f"自动通过好友申请今日已达上限 {state['accepted']}/{max_per_day}。"
            )
        logger.info(
            f"自动通过好友申请本轮完成: 接受 {count} 个（今日 {state['accepted']}/{max_per_day}）"
        )
        return True


def friend_accept_manager():
    """自动通过好友申请守护线程：按配置间隔检查；默认关闭。"""
    logger.info("自动通过好友申请线程已启动（默认关闭；启用后按 FRIEND_ACCEPT_POLL_MINUTES 检查）。")
    while not _friend_accept_stop_event.is_set():
        poll_seconds = 120
        try:
            cfg = _friend_accept_config()
            poll_seconds = cfg['poll_minutes'] * 60
            if cfg['enabled']:
                _friend_accept_once()
        except Exception as e:
            logger.error(f"自动通过好友申请线程异常（线程继续）: {e}", exc_info=True)
        if _friend_accept_stop_event.wait(max(1, poll_seconds)):
            break


# ===========================================================================
# 自动发朋友圈（4.6.0，仅 wxbot/wechatauto 后端）
# ===========================================================================
_moments_lock = threading.RLock()
_moments_stop_event = threading.Event()
_moments_backend_warned = False
_moments_slot_attempts = {}       # 槽位 -> 本进程尝试次数（最多 2）
_moments_slot_next_try = {}       # 槽位 -> 可重试失败后的冷却截止 epoch
_moments_trigger_attempts = {}    # 手动触发 id -> 本进程尝试次数（最多 2）
_moments_bad_times_sig = None
_moments_last_cap_log = None


def _moments_parse_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ('1', 'true', 'yes', 'on', '是'):
        return True
    if text in ('0', 'false', 'no', 'off', '否', ''):
        return False
    return bool(default)


def _moments_int_config(key, default, minimum, maximum):
    try:
        raw = get_dynamic_config(key, default)
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    except Exception:
        value = int(default)
    return max(int(minimum), min(int(maximum), value))


def _moments_read_config():
    """读取动态配置（字段缺失时使用默认值）。每次调度循环都会重新读取。"""
    raw_times = get_dynamic_config('MOMENTS_DAILY_TIMES', moments_api.DEFAULT_DAILY_TIMES)
    try:
        times = moments_api.parse_daily_times(raw_times)
    except Exception:
        times = []
    prompt = str(get_dynamic_config('MOMENTS_PROMPT', moments_api.DEFAULT_MOMENTS_PROMPT) or '').strip()
    if not prompt:
        prompt = moments_api.DEFAULT_MOMENTS_PROMPT
    return {
        'enabled': _moments_parse_bool(get_dynamic_config('ENABLE_AUTO_MOMENTS', False), False),
        'raw_times': raw_times,
        'times': times,
        'max_per_day': _moments_int_config('MOMENTS_MAX_PER_DAY', moments_api.DEFAULT_MAX_PER_DAY, 1, 5),
        'privacy': moments_api.normalize_privacy(get_dynamic_config('MOMENTS_PRIVACY', moments_api.DEFAULT_PRIVACY)),
        'prompt': prompt,
        'use_image': _moments_parse_bool(get_dynamic_config('MOMENTS_USE_IMAGE', False), False),
        'catch_up_minutes': _moments_int_config(
            'MOMENTS_CATCH_UP_MINUTES', moments_api.DEFAULT_CATCH_UP_MINUTES, 5, 180
        ),
    }


def _generate_text_with_deepseek(messages, *, tag='朋友圈', max_tokens=600, max_retries=1, timeout=None):
    """可复用的无工具/无上下文 DeepSeek 文本生成（task-22 也可复用）。

    与主对话共用 DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / MODEL 及 client；不发送
    server tools、不流式、强制 thinking disabled（由 deepseek_extra 处理）。
    ``timeout`` 可给本次请求单独设置较短超时（不影响主对话客户端）。
    失败时抛出异常，由调用方决定重试/跳过；不会输出 API Key。
    """
    if not _MAIN_API_KEY:
        raise RuntimeError('未配置 DeepSeek API Key')
    if client is None:
        raise RuntimeError('DeepSeek 主对话客户端未初始化')
    call_client = client
    if timeout is not None and hasattr(call_client, 'with_options'):
        try:
            call_client = call_client.with_options(timeout=float(timeout))
        except Exception:
            call_client = client
    return call_chat_api_with_retry(
        messages,
        user_id=tag,
        max_retries=max_retries,
        max_tokens=max_tokens,
        client=call_client,
        model=_CHAT_MODEL,
        base_url=_MAIN_BASE_URL,
        tools=None,
    )


# 公共别名：task-22 等后续功能可复用同一个无工具 DeepSeek 文本 helper
generate_text_with_deepseek = _generate_text_with_deepseek


def _moments_life_context(now_dt, draft_text=''):
    """返回“当前生活状态”文本（task-22 接入共享生活模拟）。"""
    try:
        return _life_prompt_block(now=now_dt)
    except Exception as e:
        logger.debug(f"朋友圈生活状态注入失败: {e}")
        return ''


def _moments_global_memory_context(limit=5):
    """返回朋友圈可用的全局记忆（带“不泄露隐私”说明）。"""
    try:
        return _global_memory_moments_block(limit=limit)
    except Exception as e:
        logger.debug(f"朋友圈全局记忆注入失败: {e}")
        return ''


def _moments_generate_text(configured_prompt, recent_texts, now_dt, request_text=''):
    """生成并清洗一条朋友圈文案；失败抛异常（调用方记录并重试/标记）。"""
    life_text = ''
    global_memory = ''
    try:
        life_text = _moments_life_context(now_dt) or ''
    except Exception as life_err:
        logger.warning(f"读取朋友圈生活状态扩展失败（忽略）: {life_err}")
    try:
        global_memory = _moments_global_memory_context(5) or ''
    except Exception as memory_err:
        logger.warning(f"读取朋友圈全局记忆扩展失败（忽略）: {memory_err}")
    extras = []
    if global_memory:
        extras.append(global_memory)
    try:
        brain_state = global_brain_api.format_state_for_moments(path=GLOBAL_BRAIN_FILE)
        if brain_state:
            extras.append(brain_state)
    except Exception as brain_err:
        logger.debug(f"读取朋友圈全局大脑失败: {brain_err}")
    request_clean = str(request_text or '').strip()
    if request_clean:
        extras.append("【这次发朋友圈的由头（对方刚说的）】\n" + request_clean[:600])
    combined_memory = "\n\n".join(extras)
    messages = moments_api.build_moment_prompt(
        configured_prompt,
        now_dt,
        recent_texts,
        life_context=life_text,
        global_memory=combined_memory,
    )
    t0 = time.time()
    reply = _generate_text_with_deepseek(messages, tag='朋友圈', max_tokens=600, max_retries=1)
    text = moments_api.clean_moment_text(reply)
    if not text:
        raise RuntimeError('AI 生成的朋友圈文案为空')
    logger.info(f"朋友圈文案生成成功（{len(text)} 字，耗时 {time.time() - t0:.2f}s）")
    return text


def _moments_generate_image(text):
    """可选 ComfyUI 配图；任何失败都返回 None（调用方回退纯文字）。"""
    if not text:
        return None
    try:
        if not imagegen.image_generation_enabled():
            logger.info("朋友圈配图已开启，但图像生成总开关关闭；本次仅发文字。")
            return None
    except Exception as e:
        logger.warning(f"读取图像生成开关失败，朋友圈仅发文字: {e}")
        return None
    try:
        os.makedirs(MOMENTS_WORKSPACE_DIR, exist_ok=True)
        prompt = f'为这条朋友圈配一张自然生活化照片，不要文字/拼图：{text}'
        t0 = time.time()
        result = imagegen.generate_image(
            prompt=prompt,
            workspace=MOMENTS_WORKSPACE_DIR,
            orientation='landscape',
            context_messages=None,
            request_text=text,
        )
        if isinstance(result, dict):
            path = str(result.get('path') or '').strip()
            if path:
                logger.info(f"朋友圈配图生成成功（耗时 {time.time() - t0:.2f}s）: {path}")
                return path
        logger.warning("朋友圈配图生成结果没有有效图片路径，回退纯文字。")
    except imagegen.ImageGenError as e:
        logger.warning(f"朋友圈配图生成失败（ImageGenError），回退纯文字: {e}")
    except Exception as e:
        logger.warning(f"朋友圈配图生成异常，回退纯文字: {type(e).__name__}: {e}")
    return None


def _moments_response_field(resp, key, default=None):
    try:
        if hasattr(resp, 'get'):
            return resp.get(key, default)
        return getattr(resp, key, default)
    except Exception:
        return default


def _moments_coerce_bool(value, default=True):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ('false', '0', 'no', 'off', '否'):
        return False
    if text in ('true', '1', 'yes', 'on', '是'):
        return True
    return bool(default)


def _moments_publish(text, image_path=None, privacy="公开", image_paths=None):
    """调用 wx.PublishMoment，返回 (ok, retryable, error_message)。

    契约：bool 假值/status=失败 表示失败；data.retryable=False 表示已点击/结果
    不确定，绝不能重试；retryable True/缺失表示发布前失败可重试。调用接口直接
    抛异常时结果同样不确定，按不可重试处理，避免重复发布。
    4.8.0：image_paths 可传多张图（九宫格）；旧调用 image_path 单图兼容。
    """
    publisher = getattr(wx, 'PublishMoment', None)
    if not callable(publisher):
        return False, True, '当前微信后端不支持发朋友圈'
    paths = []
    if image_paths:
        try:
            paths = [str(p) for p in image_paths if str(p or '').strip()]
        except TypeError:
            paths = [str(image_paths)]
    try:
        if len(paths) > 1:
            try:
                resp = publisher(text, image_paths=paths, privacy=privacy)
            except TypeError as sig_err:
                if "image_paths" not in str(sig_err):
                    raise
                logger.warning("当前 wx.PublishMoment 不支持多图，回退为单图发布（九宫格未生效）。")
                resp = publisher(text, image_path=paths[0], privacy=privacy)
        elif len(paths) == 1:
            resp = publisher(text, image_path=paths[0], privacy=privacy)
        else:
            resp = publisher(text, image_path=image_path, privacy=privacy)
    except Exception as e:
        logger.error(f"朋友圈发布接口异常（结果不确定，不重试）: {type(e).__name__}: {e}", exc_info=True)
        return False, False, f'发布结果不确定（不重试）: {type(e).__name__}: {e}'

    status = str(_moments_response_field(resp, 'status', '') or '').strip()
    message = str(_moments_response_field(resp, 'message', '') or '').strip()
    data = _moments_response_field(resp, 'data', None)
    if not isinstance(data, dict):
        data = {}

    try:
        truthy = bool(resp)
    except Exception:
        truthy = False
    ok = (status in ('成功', 'success', 'ok', 'OK')) if status else truthy
    if ok:
        return True, False, ''

    retryable = True
    if 'retryable' in data:
        retryable = _moments_coerce_bool(data.get('retryable'), True)
    if not message:
        message = str(data.get('error') or data.get('message') or status or '朋友圈发布失败')
    logger.warning(
        f"朋友圈发布失败（status={status or '空'}，retryable={retryable}）: {message}"
    )
    return False, retryable, message


def _moments_mark_slot_done(state, slot):
    slots = list(state.get('slots_done') or [])
    if slot not in slots:
        slots.append(slot)
    state['slots_done'] = sorted(set(str(item) for item in slots))


def _moments_record_success(state, *, slot, text, privacy, image, source, now_epoch):
    posts = list(state.get('recent_posts') or [])
    posts.append(
        {
            'time': float(now_epoch),
            'slot': str(slot),
            'text': str(text),
            'privacy': moments_api.normalize_privacy(privacy),
            'image': str(image or ''),
            'source': 'trigger' if source == 'trigger' else ('chat' if source == 'chat' else 'auto'),
        }
    )
    state['recent_posts'] = posts[-20:]
    state['last_post_at'] = float(now_epoch)
    state['last_post_text'] = str(text)
    state['last_error'] = ''
    state['last_error_at'] = 0.0


def _moments_record_error(state, error, now_epoch):
    state['last_error'] = str(error or '朋友圈发布失败')[:1000]
    state['last_error_at'] = float(now_epoch)


def _moments_process_trigger(state, trigger, now_dt):
    """处理一个新鲜的手动触发（优先于自动槽位；私有模式强制仅自己可见）。"""
    global _moments_trigger_attempts
    trigger_id = trigger['id']
    mode = trigger['mode']
    now_epoch = now_dt.timestamp()

    if moments_api.is_trigger_processed(state, trigger_id):
        moments_api.clear_trigger(MOMENTS_TRIGGER_FILE, expected_id=trigger_id)
        logger.info(f"手动朋友圈触发 {trigger_id} 已处理过，跳过以避免重复发布。")
        return

    attempts = int(_moments_trigger_attempts.get(trigger_id, 0))
    if attempts >= 2:
        moments_api.mark_trigger_processed(state, trigger_id)
        moments_api.clear_trigger(MOMENTS_TRIGGER_FILE, expected_id=trigger_id)
        state['trigger_in_progress'] = None
        _moments_trigger_attempts.pop(trigger_id, None)
        moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)
        logger.warning(f"手动朋友圈触发 {trigger_id} 已达最大尝试次数，标记处理完成并清理。")
        return

    state['trigger_in_progress'] = {'id': trigger_id, 'mode': mode, 'started_at': now_epoch}
    moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)
    logger.info(f"开始处理手动朋友圈触发: id={trigger_id}, mode={mode}")

    try:
        cfg = _moments_read_config()
        privacy = moments_api.PRIVACY_PRIVATE if mode == 'private' else cfg['privacy']
        text = _moments_generate_text(cfg['prompt'], moments_api.recent_post_texts(state, 5), now_dt)
    except Exception as e:
        _moments_trigger_failure(state, trigger, now_dt, True, f'文案生成失败: {e}')
        return

    image_path = _moments_generate_image(text) if cfg['use_image'] else None
    t0 = time.time()
    ok, retryable, err = _moments_publish(text, image_path, privacy)
    elapsed = time.time() - t0
    if ok:
        _moments_record_success(
            state, slot=trigger_id, text=text, privacy=privacy, image=image_path,
            source='trigger', now_epoch=now_epoch,
        )
        moments_api.mark_trigger_processed(state, trigger_id)
        state['trigger_in_progress'] = None
        _moments_trigger_attempts.pop(trigger_id, None)
        moments_api.clear_trigger(MOMENTS_TRIGGER_FILE, expected_id=trigger_id)
        moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)
        logger.info(
            f"手动朋友圈发布成功: id={trigger_id}, 隐私={privacy}, 配图={'有' if image_path else '无'}, "
            f"耗时={elapsed:.2f}s"
        )
    else:
        _moments_trigger_failure(state, trigger, now_dt, retryable, err)


def _moments_trigger_failure(state, trigger, now_dt, retryable, error):
    global _moments_trigger_attempts
    trigger_id = trigger['id']
    now_epoch = now_dt.timestamp()
    _moments_record_error(state, error, now_epoch)
    state['trigger_in_progress'] = None
    attempts = int(_moments_trigger_attempts.get(trigger_id, 0)) + 1
    _moments_trigger_attempts[trigger_id] = attempts
    if (not retryable) or attempts >= 2:
        moments_api.mark_trigger_processed(state, trigger_id)
        moments_api.clear_trigger(MOMENTS_TRIGGER_FILE, expected_id=trigger_id)
        _moments_trigger_attempts.pop(trigger_id, None)
        reason = '发布结果不确定/不可重试' if not retryable else f'已达最大尝试次数 {attempts}'
        logger.error(f"手动朋友圈触发失败: id={trigger_id}, {reason}, 已标记处理且不会重发: {error}")
    else:
        logger.warning(
            f"手动朋友圈触发失败（可重试，第 {attempts}/2 次）: id={trigger_id}, "
            f"保留触发器等待下一轮重试: {error}"
        )
    moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)


def _moments_auto_failure(state, slot, now_dt, retryable, error):
    now_epoch = now_dt.timestamp()
    _moments_record_error(state, error, now_epoch)
    attempts = int(_moments_slot_attempts.get(slot, 1))
    if (not retryable) or attempts >= 2:
        _moments_mark_slot_done(state, slot)
        _moments_slot_attempts.pop(slot, None)
        _moments_slot_next_try.pop(slot, None)
        reason = '发布结果不确定/不可重试' if not retryable else f'已达最大尝试次数 {attempts}'
        logger.error(f"自动发朋友圈失败: 槽位={slot}, {reason}, 已标记槽位完成以避免重复: {error}")
    else:
        _moments_slot_next_try[slot] = now_epoch + 120.0
        logger.warning(
            f"自动发朋友圈失败（可重试，第 {attempts}/2 次）: 槽位={slot}, "
            f"120s 冷却后在补发窗口内重试: {error}"
        )
    moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)


def _moments_scheduler_tick_locked(now_dt, now_epoch):
    global _moments_backend_warned, _moments_bad_times_sig, _moments_last_cap_log
    state = moments_api.load_state(MOMENTS_STATE_FILE, now=now_dt)
    state_changed = False

    # 0) 上次中断的手动触发：结果不确定，按不可重试处理，避免进程重启后重复发布
    recovered_id = moments_api.recover_trigger_in_progress(state)
    if recovered_id:
        logger.warning(
            f"检测到上次中断的手动朋友圈触发 {recovered_id}（可能已点击发布），已标记处理且不会重发。"
        )
        state_changed = True

    # 1) 读取并校验手动触发文件（过期/无效立即清理）
    trigger = None
    trigger_exists = os.path.exists(MOMENTS_TRIGGER_FILE)
    if trigger_exists:
        trigger = moments_api.read_trigger(MOMENTS_TRIGGER_FILE, now=now_dt)
        if trigger is None:
            if moments_api.clear_trigger(MOMENTS_TRIGGER_FILE):
                logger.info("发现过期或格式无效的手动朋友圈触发文件，已清理。")
    if state_changed:
        moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)

    # 2) 后端/接口能力检查（不支持只告警一次，不影响其它功能）
    if not (bool(IS_WXBOT) and callable(getattr(wx, 'PublishMoment', None))):
        if not _moments_backend_warned:
            _moments_backend_warned = True
            if not IS_WXBOT:
                logger.warning("自动发朋友圈仅支持 wxbot/wechatauto 后端；当前后端不是 wxbot，已跳过。")
            else:
                logger.warning("当前 wxbot 后端没有 wx.PublishMoment 方法，无法发布朋友圈，已跳过。")
        return

    # 3) 手动触发优先（即使 ENABLE_AUTO_MOMENTS 关闭）；本轮不再发自动槽位
    if trigger is not None:
        _moments_process_trigger(state, trigger, now_dt)
        return

    # 4) 自动定时槽位
    cfg = _moments_read_config()
    if not cfg['enabled']:
        return
    if not cfg['times']:
        if _moments_bad_times_sig != str(cfg['raw_times']):
            _moments_bad_times_sig = str(cfg['raw_times'])
            logger.warning(
                f"自动发朋友圈已启用，但 MOMENTS_DAILY_TIMES 没有有效时间点: {cfg['raw_times']!r}；"
                "格式应为 HH:MM，逗号分隔，最多 8 个。"
            )
        return
    _moments_bad_times_sig = None

    auto_today = moments_api.count_auto_posts_today(state, now_dt)
    plan = moments_api.plan_due_slots(
        now_dt,
        cfg['times'],
        cfg['catch_up_minutes'],
        state.get('slots_done'),
        cfg['max_per_day'],
        auto_today,
    )
    if plan['limit_reached']:
        cap_key = (now_dt.date().isoformat(), int(cfg['max_per_day']))
        if _moments_last_cap_log != cap_key and plan.get('due'):
            _moments_last_cap_log = cap_key
            logger.info(
                f"自动发朋友圈今日已达上限 {auto_today}/{cfg['max_per_day']}，"
                f"跳过到期槽位 {plan['due']}。"
            )
        return
    _moments_last_cap_log = None

    slot = plan.get('chosen')
    if not slot:
        return

    # 多个到期槽位只补发最新一个，更早的标记为跳过，避免集中补发
    skipped = plan.get('skipped') or []
    if skipped:
        for old_slot in skipped:
            if old_slot not in (state.get('slots_done') or []):
                _moments_mark_slot_done(state, old_slot)
                logger.info(
                    f"自动发朋友圈跳过更早的槽位 {old_slot}（只补发最新到期槽位，避免集中发布）。"
                )
            _moments_slot_attempts.pop(old_slot, None)
            _moments_slot_next_try.pop(old_slot, None)
        moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)

    attempts = int(_moments_slot_attempts.get(slot, 0))
    if attempts >= 2:
        _moments_mark_slot_done(state, slot)
        _moments_slot_attempts.pop(slot, None)
        _moments_slot_next_try.pop(slot, None)
        moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)
        return
    next_try = float(_moments_slot_next_try.get(slot, 0) or 0)
    if now_epoch < next_try:
        return

    _moments_slot_attempts[slot] = attempts + 1
    logger.info(
        f"自动发朋友圈开始处理槽位 {slot}（第 {attempts + 1} 次尝试，"
        f"隐私={cfg['privacy']}，配图={'开启' if cfg['use_image'] else '关闭'}）"
    )
    try:
        text = _moments_generate_text(cfg['prompt'], moments_api.recent_post_texts(state, 5), now_dt)
    except Exception as e:
        _moments_auto_failure(state, slot, now_dt, True, f'文案生成失败: {e}')
        return

    image_path = _moments_generate_image(text) if cfg['use_image'] else None
    t0 = time.time()
    ok, retryable, err = _moments_publish(text, image_path, cfg['privacy'])
    elapsed = time.time() - t0
    if ok:
        _moments_record_success(
            state, slot=slot, text=text, privacy=cfg['privacy'], image=image_path,
            source='auto', now_epoch=now_epoch,
        )
        _moments_mark_slot_done(state, slot)
        _moments_slot_attempts.pop(slot, None)
        _moments_slot_next_try.pop(slot, None)
        moments_api.save_state(MOMENTS_STATE_FILE, state, now=now_dt)
        logger.info(
            f"自动发朋友圈发布成功: 槽位={slot}, 隐私={cfg['privacy']}, "
            f"配图={'有' if image_path else '无'}, 发布耗时={elapsed:.2f}s"
        )
    else:
        _moments_auto_failure(state, slot, now_dt, retryable, err)


def _moments_scheduler_tick(now=None):
    """执行一轮调度（测试可传入固定 now）。捕获所有异常，绝不让异常逃出。"""
    try:
        if isinstance(now, datetime):
            now_dt = now
        elif now is None:
            now_dt = datetime.now()
        else:
            now_dt = datetime.fromtimestamp(float(now))
        now_epoch = now_dt.timestamp()
        with _moments_lock:
            _moments_scheduler_tick_locked(now_dt, now_epoch)
    except Exception as e:
        try:
            logger.error(f"自动发朋友圈调度异常（已捕获，线程继续）: {type(e).__name__}: {e}", exc_info=True)
        except Exception:
            pass


def moments_scheduler():
    """自动发朋友圈守护线程：约每 10 秒检查一轮；手动触发不受功能开关影响。"""
    logger.info("自动发朋友圈调度线程已启动，每 10 秒检查一次。")
    while not _moments_stop_event.is_set():
        try:
            _moments_scheduler_tick()
        except Exception as e:  # 双重保险：tick 内已捕获
            try:
                logger.error(f"自动发朋友圈调度循环异常（线程继续）: {e}", exc_info=True)
            except Exception:
                pass
        if _moments_stop_event.wait(10):
            break


def _install_signal_handlers():
    """尽量优雅处理 SIGTERM/SIGBREAK。

    注意：Windows 上 BotRunner 的 proc.terminate() 是硬停止（TerminateProcess），无法拦截；
    但 Ctrl+Break / SIGTERM 可以走清理流程。"""
    def _handle_stop(signum, frame):
        try:
            _stop_requested.set()
        except Exception:
            pass
        raise KeyboardInterrupt(f"收到停止信号 {signum}")

    for sig_name in ('SIGTERM', 'SIGBREAK'):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _handle_stop)
        except Exception:
            pass


def _cleanup_on_exit():
    """退出清理：保存数据、取消定时器、关闭监听与日志。任一步失败都不影响其余步骤。"""
    logger.info("程序准备退出，执行清理操作...")

    # 1) 聊天上下文（每次回复已保存，这里仅在成功加载过时兜底保存，避免启动失败时覆盖磁盘数据）
    try:
        if _chat_contexts_loaded:
            with queue_lock:
                save_chat_contexts()
            logger.info("退出前：聊天上下文已保存。")
        else:
            logger.info("退出前：聊天上下文未成功加载，跳过保存。")
    except Exception as e:
        logger.error(f"退出前保存聊天上下文失败: {e}", exc_info=True)

    # 2) 用户计时器（不依赖 ENABLE_AUTO_MESSAGE 当前开关，便于下次启动恢复）
    try:
        if _user_timers_loaded:
            logger.info("退出前：保存用户计时器状态...")
            save_user_timers()
        else:
            logger.info("退出前：用户计时器未加载，跳过保存。")
    except Exception as e:
        logger.error(f"退出前保存用户计时器状态失败: {e}", exc_info=True)

    # 3) 提醒列表（先读取桌面端最新内容再保存，避免覆盖）
    try:
        if ENABLE_REMINDERS:
            logger.info("退出前：保存提醒列表...")
            load_recurring_reminders(log_invalid=False)
            if _reminders_loaded:
                with recurring_reminder_lock:
                    save_recurring_reminders()
            else:
                logger.warning("退出前：提醒文件未能成功加载，跳过保存。")
    except Exception as e:
        logger.error(f"退出前保存提醒列表失败: {e}", exc_info=True)

    # 4) 取消活动的短期一次性提醒定时器
    try:
        with timer_lock:
            if active_timers:
                logger.info(f"正在取消 {len(active_timers)} 个活动的短期一次性提醒定时器...")
                cancelled_count = 0
                for timer_key, timer in list(active_timers.items()):
                    try:
                        timer.cancel()
                        cancelled_count += 1
                    except Exception as cancel_err:
                        logger.warning(f"取消短期定时器 {timer_key} 时出错: {cancel_err}")
                active_timers.clear()
                logger.info(f"已取消 {cancelled_count} 个短期一次性定时器。")
            else:
                logger.info("没有活动的短期一次性提醒定时器需要取消。")
    except Exception as e:
        logger.error(f"取消短期定时器时出错: {e}")

    # 5) 关闭微信监听子窗口（仅优雅退出时；被强杀时由系统/COM 回收）
    try:
        global _listeners_added
        listen = getattr(wx, 'listen', None)
        if isinstance(listen, dict) and listen:
            for user in list(listen.keys()):
                try:
                    wx.RemoveListenChat(user)
                except Exception as remove_err:
                    logger.warning(f"关闭监听窗口 '{user}' 时出错: {remove_err}")
            _listeners_added = False
            logger.info("已关闭微信监听窗口。")
        elif _listeners_added:
            # wxbot/wechatauto 的 KeepRunning 收到 Ctrl+Break 时已先 StopListening 清空监听表；
            # 无需再 RemoveListenChat，仍记录清理完成日志便于验收。
            _listeners_added = False
            logger.info("已关闭微信监听窗口（监听已由 wxbot/StopListening 停止）。")
    except Exception as e:
        logger.debug(f"关闭监听窗口失败: {e}")

    # 5.5) 停止自动发朋友圈调度线程（生成中不强行中断；守护线程随进程退出）
    try:
        _moments_stop_event.set()
        logger.info("已通知自动发朋友圈调度线程停止。")
    except Exception as moments_stop_err:
        logger.warning(f"通知自动发朋友圈调度线程停止失败: {moments_stop_err}")

    # 5.6) 停止生活状态/全局记忆/自动通过好友申请线程
    try:
        _life_global_stop_event.set()
        _friend_accept_stop_event.set()
        logger.info("已通知生活状态/全局记忆与自动通过好友申请线程停止。")
    except Exception as task22_stop_err:
        logger.warning(f"通知生活状态/全局记忆/好友申请线程停止失败: {task22_stop_err}")

    # 6) 刷新并关闭异步 HTTP 日志处理器
    try:
        if 'async_http_handler' in globals() and isinstance(async_http_handler, AsyncHTTPHandler):
            logger.info("正在关闭异步HTTP日志处理器...")
            async_http_handler.close(drain_timeout=3.0)
            logger.info("异步HTTP日志处理器已关闭。")
    except Exception as log_close_err:
        logger.error(f"关闭异步日志处理器时出错: {log_close_err}")

    # 7) 恢复系统休眠设置
    try:
        ES_CONTINUOUS = 0x80000000
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        logger.info("已恢复系统休眠设置。")
    except Exception as e:
        logger.warning(f"恢复系统休眠设置失败: {e}")

    # 8) 清理临时下载/截图目录
    try:
        logger.info("执行最终临时文件清理...")
        clean_up_temp_files()
    except Exception as e:
        logger.warning(f"清理临时文件失败: {e}")
    logger.info("程序退出。")


def main():
    _install_signal_handlers()
    try:
        # --- 启动前检查 ---
        logger.info("\033[32m进行启动前检查...\033[0m")
        logger.info(f"数据目录: {root_dir}；配置文件: {CONFIG_FILE}（存在: {os.path.exists(CONFIG_FILE)}）")
        # 启动诊断：所有 AI 功能均使用 DeepSeek 官方 API；打印模型/端点/Key 状态（不泄露 Key）
        _log_deepseek_config()
        if not os.path.exists(CONFIG_FILE):
            logger.warning(f"数据目录中未找到 config.py：{CONFIG_FILE}，将使用已加载配置模块中的值。")

        # 预检查所有用户prompt文件
        missing_prompts = []
        for user in list(user_names):
            prompt_file = prompt_mapping.get(user, user)
            prompt_path = os.path.join(PROMPTS_DIR, f'{prompt_file}.md')
            if not os.path.exists(prompt_path):
                missing_prompts.append(f"{user} -> {prompt_file}.md")
        if missing_prompts:
            raise FileNotFoundError(
                f"以下用户对应的prompt文件不存在（目录: {PROMPTS_DIR}）: {', '.join(missing_prompts)}"
            )

        # 确保临时目录/核心记忆/日志目录存在
        os.makedirs(MEMORY_TEMP_DIR_PATH, exist_ok=True)
        os.makedirs(CORE_MEMORY_DIR_PATH, exist_ok=True)
        os.makedirs(os.path.join(root_dir, 'logs'), exist_ok=True)

        # 加载聊天上下文
        logger.info("正在加载聊天上下文...")
        load_chat_contexts() # 调用加载函数

        if ENABLE_REMINDERS:
            logger.info("提醒功能已启用。")
            # 加载已保存的提醒 (包括重复和长期一次性)
            load_recurring_reminders()
            if not isinstance(ALLOW_REMINDERS_IN_QUIET_TIME, bool):
                logger.warning("配置项 ALLOW_REMINDERS_IN_QUIET_TIME 的值不是布尔类型 (True/False)，可能导致意外行为。")
        else:
            logger.info("提醒功能已禁用 (所有类型提醒将无法使用)。")

        # 响应速度相关配置诊断（快速模式 / 队列等待 / 联网快速过滤）
        try:
            _human_delay_now = _dynamic_bool('ENABLE_HUMAN_DELAY', False)
            _queue_wait_now = _dynamic_float('QUEUE_WAITING_TIME', 2.0)
            _online_filter_now = _dynamic_bool('ENABLE_ONLINE_FAST_FILTER', False)
            logger.info(
                f"响应速度配置: 拟人延迟={'开启' if _human_delay_now else '关闭(快速模式)'} | "
                f"队列等待={_queue_wait_now:g}s | 联网快速过滤={'开启' if _online_filter_now else '关闭'}"
            )
        except Exception as e:
            logger.warning(f"读取响应速度配置失败: {e}")

        # 从 CHAT_TYPE_OVERRIDES 预置私聊/群聊缓存（避免启动 UIA 探测；动态覆盖仍优先）
        seed_group_chat_cache_from_overrides()
        # 4.8.0：清理过时全局事实 + 从现有聊天初始化全局大脑
        _cleanup_obsolete_global_facts()
        _seed_global_brain_from_contexts()

        # --- 初始化 ---
        logger.info("\033[32m初始化微信接口和清理临时文件...\033[0m")
        clean_up_temp_files()

        # 逐个添加监听；单个失败会重试（wxautox4 偶发 UIA/COM 瞬时错误），仍失败则清晰报错并以退出码 1 退出
        for user_name in list(user_names):
            if user_name == ROBOT_WX_NAME:
                logger.critical("您填写的用户列表中包含自己登录的微信昵称，请删除后再试！")
                sys.exit(1)
            listened = _add_listen_chat(user_name)
            if listened:
                logger.info(f"成功添加监听用户: {user_name}")
                continue
            logger.error(
                f"添加监听用户 '{user_name}' 失败，请确认昵称/备注与微信中完全一致、"
                "不要包含表情符号和特殊符号，且不是自己登录的微信昵称！"
            )
            logger.critical(f"监听初始化失败，Bot 将退出（退出码 1）。失败用户: {user_name}")
            sys.exit(1)
        _listen_state = getattr(wx, 'listen', None)
        _listen_keys = sorted(_listen_state.keys()) if isinstance(_listen_state, dict) else []
        logger.info(f"监听用户添加完成，当前监听列表: {_listen_keys}")

        # 初始化所有用户的自动消息计时器 - 总是初始化，以便功能开启时立即可用
        logger.info("正在加载用户自动消息计时器状态...")
        load_user_timers()  # 替换原来的初始化代码
        logger.info("用户自动消息计时器状态加载完成。")

        # 初始化群聊类型缓存
        if IGNORE_GROUP_CHAT_FOR_AUTO_MESSAGE:
            logger.info("主动消息群聊忽略功能已启用，正在初始化群聊类型缓存...")
            update_group_chat_cache()
            logger.info("群聊类型缓存初始化完成。")
        else:
            logger.info("主动消息群聊忽略功能已禁用。")

        # --- 启动窗口保活线程 ---
        logger.info("\033[32m启动窗口保活线程...\033[0m")
        listener_thread = threading.Thread(target=keep_alive, name="keep_alive")
        listener_thread.daemon = True
        listener_thread.start()
        logger.info("消息窗口保活已启动。")

        checker_thread = threading.Thread(target=check_inactive_users, name="InactiveUserChecker")
        checker_thread.daemon = True
        checker_thread.start()
        logger.info("非活跃用户检查与消息处理线程已启动。")

        # 启动定时重启检查线程 (如果启用)
        global program_start_time, last_received_message_timestamp
        program_start_time = time.time()
        last_received_message_timestamp = time.time()
        if ENABLE_SCHEDULED_RESTART:
            restart_checker_thread = threading.Thread(target=scheduled_restart_checker, name="ScheduledRestartChecker")
            restart_checker_thread.daemon = True # 设置为守护线程，主程序退出时它也会退出
            restart_checker_thread.start()
            logger.info("定时重启检查线程已启动。")

        if ENABLE_MEMORY:
            memory_thread = threading.Thread(target=memory_manager, name="MemoryManager")
            memory_thread.daemon = True
            memory_thread.start()
            logger.info("记忆管理线程已启动。")
        else:
            logger.info("记忆功能已禁用。")

        # 检查重复和长期一次性提醒
        if ENABLE_REMINDERS:
            reminder_checker_thread = threading.Thread(target=recurring_reminder_checker, name="ReminderChecker")
            reminder_checker_thread.daemon = True
            reminder_checker_thread.start()
            logger.info("提醒检查线程（重复和长期一次性）已启动。")

        # 自动消息 - 线程总是启动，但根据动态配置决定是否工作
        auto_message_thread = threading.Thread(target=check_user_timeouts, name="AutoMessageChecker")
        auto_message_thread.daemon = True
        auto_message_thread.start()
        current_auto_msg_status = get_dynamic_config('ENABLE_AUTO_MESSAGE', ENABLE_AUTO_MESSAGE)
        logger.info(f"主动消息检查线程已启动 (当前状态: {'启用' if current_auto_msg_status else '禁用'})。")

        # 自动发朋友圈调度线程（始终启动：手动触发不受 ENABLE_AUTO_MOMENTS 影响）
        try:
            _moments_stop_event.clear()
            moments_thread = threading.Thread(target=moments_scheduler, name="MomentsScheduler", daemon=True)
            moments_thread.start()
            _moments_cfg_startup = _moments_read_config()
            logger.info(
                "自动发朋友圈调度线程已启动（当前状态: %s；时间: %s；每日上限: %s；隐私: %s；配图: %s）"
                % (
                    '启用' if _moments_cfg_startup['enabled'] else '禁用',
                    _moments_cfg_startup['raw_times'],
                    _moments_cfg_startup['max_per_day'],
                    _moments_cfg_startup['privacy'],
                    '开启' if _moments_cfg_startup['use_image'] else '关闭',
                )
            )
        except Exception as e:
            logger.warning(f"启动自动发朋友圈调度线程失败（其它功能不受影响）: {e}")

        # 生活状态 / 全局记忆后台线程（始终启动；开关与配置动态读取）
        try:
            _life_global_stop_event.clear()
            threading.Thread(target=life_global_manager, name="LifeGlobalMemory", daemon=True).start()
            logger.info(
                "生活状态/全局记忆线程已启动（生活模拟: %s；全局记忆: %s）"
                % (
                    '开启' if _dynamic_bool('ENABLE_LIFE_SIMULATION', True) else '禁用',
                    '开启' if _dynamic_bool('ENABLE_GLOBAL_MEMORY', True) else '禁用',
                )
            )
        except Exception as e:
            logger.warning(f"启动生活状态/全局记忆线程失败（其它功能不受影响）: {e}")

        # 自动通过好友申请线程（默认关闭；启用后才调用微信接口）
        try:
            _friend_accept_stop_event.clear()
            threading.Thread(target=friend_accept_manager, name="FriendAccept", daemon=True).start()
            _friend_cfg_startup = _friend_accept_config()
            logger.info(
                "自动通过好友申请线程已启动（当前: %s；每日上限: %s；间隔: %s 分钟）"
                % (
                    '启用' if _friend_cfg_startup['enabled'] else '禁用',
                    _friend_cfg_startup['max_per_day'],
                    _friend_cfg_startup['poll_minutes'],
                )
            )
        except Exception as e:
            logger.warning(f"启动自动通过好友申请线程失败（其它功能不受影响）: {e}")

        # Breeze TTS 语音（4.9.0）：语音电话接听线程 + 预热本地 Breeze 服务（开关动态读取配置）
        try:
            _voice_svc = voice_api.start_call_service(_voice_call_reply, logger=logger)
            _vcfg = voice_api.get_voice_settings()
            if _voice_svc is not None:
                logger.info(
                    "语音功能线程已启动（TTS: %s；语音自动回复: %s；自动接听电话: %s；Breeze: %s）"
                    % (
                        '开启' if _vcfg.get('ENABLE_VOICE_TTS') else '禁用',
                        _vcfg.get('VOICE_REPLY_MODE'),
                        '开启' if _vcfg.get('ENABLE_VOICE_CALL_ANSWER') else '关闭',
                        _vcfg.get('BREEZE_SERVER_URL'),
                    )
                )
            if _vcfg.get('ENABLE_VOICE_TTS', True) and _vcfg.get('BREEZE_AUTO_START', True):
                _breeze_url = str(_vcfg.get('BREEZE_SERVER_URL') or '')
                threading.Thread(
                    target=lambda: voice_api.BreezeServer(_breeze_url).ensure_running(timeout=300.0),
                    name="BreezeWarmup", daemon=True,
                ).start()
        except Exception as e:
            logger.warning(f"启动语音功能线程失败（其它功能不受影响）: {e}")

        # 启动心跳线程
        heartbeat_th = threading.Thread(target=heartbeat_thread_func, name="BotHeartbeatThread", daemon=True)
        heartbeat_th.start()

        logger.info("\033[32mBOT已成功启动并运行中...\033[0m")

        # 启动内存使用监控线程
        monitor_memory_usage_thread = threading.Thread(target=monitor_memory_usage, name="MemoryUsageMonitor")
        monitor_memory_usage_thread.daemon = True
        monitor_memory_usage_thread.start()
        logger.info("内存使用监控线程已启动。")

        # 防止系统休眠
        try:
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            logger.info("已设置防止系统休眠。")
        except Exception as e:
            logger.warning(f"设置防止系统休眠失败: {e}")

        wx.KeepRunning()
        # wxbot/wechatauto 的 KeepRunning 会在内部捕获首次 KeyboardInterrupt 并 StopListening 后正常返回；
        # 检测到停止信号时直接结束 main()，让 finally 执行 _cleanup_on_exit（保存数据、RemoveListenChat、关闭日志）。
        if _stop_requested.is_set():
            logger.info("检测到停止信号，wx.KeepRunning() 已退出，结束程序并执行清理。")
            return
        logger.warning("wx.KeepRunning() 已返回，进入保活循环。")
        while True:
            time.sleep(60)

    except FileNotFoundError as e:
        logger.critical(f"初始化失败: 缺少必要的文件或目录 - {str(e)}")
        logger.error(f"\033[31m错误：{str(e)}\033[0m")
        raise SystemExit(1)
    except Exception as e:
        logger.critical(f"主程序发生严重错误: {str(e)}", exc_info=True)
        raise SystemExit(1)
    finally:
        try:
            _cleanup_on_exit()
        except Exception as cleanup_err:
            try:
                logger.error(f"退出清理过程出错: {cleanup_err}", exc_info=True)
            except Exception:
                pass

if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        logger.info("接收到用户中断信号 (Ctrl+C)，程序将退出。")
    except SystemExit:
        raise
    except Exception as e:
        logger.error(f"程序启动或运行期间发生未捕获的顶层异常: {str(e)}", exc_info=True)
        print(f"FALLBACK LOG: {datetime.now()} - CRITICAL ERROR - {str(e)}")
        sys.exit(1)
