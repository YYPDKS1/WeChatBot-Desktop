# -*- coding: utf-8 -*-
"""Breeze TTS 语音功能（4.9.0）。

提供四块能力，全部只依赖本机已部署的模型：
  1. Breeze TTS 本地服务管理 + 语音合成（POST /v1/audio/speech，24kHz 单声道 PCM）
  2. 微信语音消息发送（UIA 点击「发语音」→ 经 VB-Audio Virtual Cable 注入 TTS
     → 点「发送语音」；发送期间临时把系统默认麦克风切到 CABLE Output，结束后恢复）
  3. SenseVoice 本机语音识别（sherpa-onnx），转写收到的语音消息 / 电话对方语音
  4. 语音电话接听：监听来电窗口 → 接听 → 回环采集对方声音 → ASR → AI 回复 → TTS 回话

所有第三方依赖（numpy/soundcard/sounddevice/sherpa_onnx/comtypes/win32/wechatauto）
都在函数内部按需导入，未安装或不支持的机器上 import 本模块也不会报错。
"""
from __future__ import annotations

import contextlib
import io
import logging
import os
import queue
import re
import subprocess
import threading
import time
import urllib.parse
import wave
from pathlib import Path
from typing import Any, Callable, Optional

from app import paths

log = logging.getLogger("voice")

# --------------------------------------------------------------------------
# 常量
# --------------------------------------------------------------------------
TTS_SAMPLE_RATE = 24000
DEFAULT_BREEZE_URL = "http://127.0.0.1:8797"
DEFAULT_VOICE_INSTRUCTION = (
    "一位温柔亲和的年轻女性，声音软糯自然，带一点撒娇的亲昵感，语速自然，口语化生活化。"
)
DEFAULT_CALL_GREETING = "喂？知夏在呢，怎么啦～"
CALL_ASR_RATE = 16000

# 4.10.0：声音模块预设选项 —— 设置页「音色风格预设」一键套用（写入 BREEZE_VOICE_INSTRUCTION 与 BREEZE_CFG_SCALE，
# 之后仍可继续手动微调）。用于 Breeze TTS 的 instruction（语音设计）与音色库音色的语气/风格指导。
VOICE_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "yujie",
        "label": "温柔御姐",
        "desc": "成熟温柔、慵懒带笑",
        "instruction": "成熟温柔的御姐音，声音偏低沉柔和，带一点慵懒的笑意，语速略慢，句尾自然上扬，像在耳边轻声聊天。",
        "cfg_scale": 2.5,
    },
    {
        "id": "tianmei",
        "label": "清甜少女",
        "desc": "干净清澈的少女音",
        "instruction": "清甜明亮的少女音，声音干净清澈，语气活泼自然，带一点天真的笑意，语速轻快，口语化生活化。",
        "cfg_scale": 2.5,
    },
    {
        "id": "yuanqi",
        "label": "元气活力",
        "desc": "元气满满的活泼女声",
        "instruction": "元气满满的年轻女声，语调明亮上扬，充满活力与热情，语速稍快，像和好朋友开心地聊天。",
        "cfg_scale": 2.5,
    },
    {
        "id": "zhixing",
        "label": "知性女主播",
        "desc": "从容温润的电台女声",
        "instruction": "知性从容的电台女主播音色，吐字清晰，声音温润有质感，语速平稳，语气亲切大方。",
        "cfg_scale": 2.5,
    },
    {
        "id": "qingleng",
        "label": "清冷疏离",
        "desc": "清冷淡然的女声",
        "instruction": "清冷疏离的年轻女声，音色干净偏冷，语调平静克制，语速偏慢，带一点漫不经心的感觉。",
        "cfg_scale": 2.5,
    },
    {
        "id": "wennan",
        "label": "温暖男声",
        "desc": "沉稳有磁性的男声",
        "instruction": "温暖沉稳的年轻男声，音色低沉有磁性，语气温柔耐心，语速适中，像可靠的邻家哥哥。",
        "cfg_scale": 2.5,
    },
    {
        "id": "qinglang",
        "label": "清朗少年",
        "desc": "清爽阳光的少年音",
        "instruction": "清朗干净的少年音，声音清爽明亮，语气阳光自然，语速适中，带一点少年感。",
        "cfg_scale": 2.5,
    },
)


def voice_preset_by_id(preset_id: str) -> Optional[dict[str, Any]]:
    """按 id 取音色风格预设；找不到返回 None。"""
    key = str(preset_id or "").strip()
    for preset in VOICE_PRESETS:
        if preset.get("id") == key:
            return dict(preset)
    return None


def voice_preset_labels() -> list[str]:
    """预设的中文标签（按定义顺序）。"""
    return [str(p.get("label") or p.get("id") or "") for p in VOICE_PRESETS]


# 4.9.4：由接入的模型自己判断是否发语音 —— 追加到本次 system prompt 末尾的「发语音能力」说明
# （只进入本次请求，不写入 prompt 文件/聊天上下文）。AI 回复里带 [语音] 标记即用语音消息发送。
AI_VOICE_HINT = (
    "\n\n【发语音能力】系统可以把你的本条回复转成微信语音消息发给对方（本地 Breeze TTS 合成你的声音，经虚拟声卡送入微信麦克风，对方会听到你亲口说的声音）。"
    "是否发语音由你自己判断：当对方明确要你发语音 / 想听你的声音，或对方发来的是语音消息，"
    "或者此刻用声音说更自然（撒娇、哄睡、说晚安、安慰、亲口说一句想念）时，"
    "就在回复的最前面单独写一个标记 [语音]，然后把想说的话写在后面；"
    "标记只是通知系统把这条回复用语音发出，正文会被朗读，不要写“已经发语音了 / 你听到没有”之类的话去确认发送动作。"
    "普通文字聊天不要加 [语音] 标记。"
)


class VoiceError(RuntimeError):
    """语音功能通用异常。"""


class VoiceSendError(VoiceError):
    """发送微信语音消息失败。"""


# --------------------------------------------------------------------------
# 路径
# --------------------------------------------------------------------------
def _env_dir(name: str, default: Path) -> Path:
    value = os.environ.get(name, "").strip()
    return Path(value).expanduser() if value else default


def _shared_data_dir() -> Path:
    """打包版数据目录 %LOCALAPPDATA%\\WeChatBot。

    开发模式（未打包）下 paths.data_dir() 是项目根，但 Breeze / SenseVoice
    这类大体积本地资源一般放在打包版数据目录；本地数据目录里找不到时回退过去。
    """
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / paths.APP_NAME
    return Path.home() / f".{paths.APP_NAME.lower()}"


def breeze_dir() -> Path:
    override = os.environ.get("WECHATBOT_BREEZE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    primary = paths.data_dir() / "breeze"
    if (primary / "breeze-server.exe").is_file():
        return primary
    fallback = _shared_data_dir() / "breeze"
    if fallback != primary and (fallback / "breeze-server.exe").is_file():
        return fallback
    return primary


def breeze_exe_path() -> Path:
    return breeze_dir() / "breeze-server.exe"


def breeze_models_dir() -> Path:
    return breeze_dir() / "models"


def find_breeze_model() -> Optional[Path]:
    models = breeze_models_dir()
    if models.is_dir():
        for pattern in ("breeze-tts-2*.gguf", "*.gguf"):
            hits = sorted(models.glob(pattern))
            if hits:
                return hits[0]
    return None


def breeze_voices_dir() -> Path:
    d = breeze_dir() / "voices"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return d


def breeze_log_path() -> Path:
    try:
        paths.logs_dir().mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return paths.logs_dir() / "breeze-server.log"


def voice_temp_dir() -> Path:
    d = paths.data_dir() / "voice"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return d


def sense_voice_dir() -> Path:
    override = os.environ.get("WECHATBOT_SENSEVOICE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    primary = paths.data_dir() / "models" / "sense-voice"
    if (primary / "model.int8.onnx").is_file() or (primary / "tokens.txt").is_file():
        return primary
    fallback = _shared_data_dir() / "models" / "sense-voice"
    if fallback != primary and ((fallback / "model.int8.onnx").is_file() or (fallback / "tokens.txt").is_file()):
        return fallback
    return primary


# --------------------------------------------------------------------------
# 配置读取（动态读数据目录 config.py，带默认值）
# --------------------------------------------------------------------------
VOICE_REPLY_MODES = ("模型判断", "收到语音消息时", "总是", "关闭")

VOICE_DEFAULTS: dict[str, Any] = {
    "ENABLE_VOICE_TTS": True,
    "BREEZE_SERVER_URL": DEFAULT_BREEZE_URL,
    "BREEZE_AUTO_START": True,
    "BREEZE_VOICE_ID": "",
    "BREEZE_VOICE_INSTRUCTION": DEFAULT_VOICE_INSTRUCTION,
    "BREEZE_CFG_SCALE": 2.5,
    "VOICE_REPLY_MODE": "模型判断",
    "ENABLE_VOICE_ASR": True,
    "ENABLE_VOICE_CALL_ANSWER": True,
    "VOICE_CALL_GREETING": DEFAULT_CALL_GREETING,
    "VOICE_CALL_MAX_SECONDS": 300,
    "VOICE_MAX_SECONDS": 60,
}

# Breeze 保存的音色名（.breeze 文件名）：只允许字母、数字、- 和 _，最多 64 个字符
VOICE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def get_voice_settings() -> dict[str, Any]:
    """读取语音相关配置（任何读取失败都回退默认值）。"""
    merged = dict(VOICE_DEFAULTS)
    try:
        from app.config_store import load_config

        cfg = load_config()
        for key in VOICE_DEFAULTS:
            if key in cfg and cfg[key] is not None:
                merged[key] = cfg[key]
    except Exception:
        pass
    # 类型兜底
    merged["ENABLE_VOICE_TTS"] = bool(merged.get("ENABLE_VOICE_TTS"))
    merged["BREEZE_AUTO_START"] = bool(merged.get("BREEZE_AUTO_START"))
    merged["ENABLE_VOICE_ASR"] = bool(merged.get("ENABLE_VOICE_ASR"))
    merged["ENABLE_VOICE_CALL_ANSWER"] = bool(merged.get("ENABLE_VOICE_CALL_ANSWER"))
    try:
        merged["BREEZE_CFG_SCALE"] = float(merged.get("BREEZE_CFG_SCALE") or 2.5)
    except Exception:
        merged["BREEZE_CFG_SCALE"] = 2.5
    for key, lo, hi in (("VOICE_CALL_MAX_SECONDS", 30, 1800), ("VOICE_MAX_SECONDS", 5, 60)):
        try:
            v = int(float(merged.get(key)))
        except Exception:
            v = int(VOICE_DEFAULTS[key])
        merged[key] = max(lo, min(hi, v))
    merged["BREEZE_SERVER_URL"] = str(merged.get("BREEZE_SERVER_URL") or DEFAULT_BREEZE_URL).strip()
    if not merged["BREEZE_SERVER_URL"].startswith(("http://", "https://")):
        merged["BREEZE_SERVER_URL"] = DEFAULT_BREEZE_URL
    if not str(merged.get("BREEZE_VOICE_INSTRUCTION") or "").strip():
        merged["BREEZE_VOICE_INSTRUCTION"] = DEFAULT_VOICE_INSTRUCTION
    # 音色库音色：留空=按「语音描述」设计音色；非空必须是合法的音色名（否则当作未设置）
    vid = str(merged.get("BREEZE_VOICE_ID") or "").strip()
    merged["BREEZE_VOICE_ID"] = vid if vid and VOICE_ID_PATTERN.match(vid) else ""
    mode = str(merged.get("VOICE_REPLY_MODE") or "").strip()
    if mode not in VOICE_REPLY_MODES:
        mode = VOICE_REPLY_MODES[0]
    merged["VOICE_REPLY_MODE"] = mode
    if not str(merged.get("VOICE_CALL_GREETING") or "").strip():
        merged["VOICE_CALL_GREETING"] = DEFAULT_CALL_GREETING
    return merged


# --------------------------------------------------------------------------
# 4.9.4：由接入的模型自己判断是否发语音（[语音] 标记）
# --------------------------------------------------------------------------
def auto_voice_enabled(settings: Optional[dict[str, Any]] = None) -> bool:
    """自动语音回复（含 AI 自主标记 [语音]）是否可用：总开关开启且模式不是「关闭」。"""
    settings = settings or get_voice_settings()
    if not settings.get("ENABLE_VOICE_TTS", True):
        return False
    return str(settings.get("VOICE_REPLY_MODE") or VOICE_REPLY_MODES[0]).strip() != "关闭"


def auto_voice_hint(settings: Optional[dict[str, Any]] = None) -> str:
    """追加到本次 system prompt 末尾的「发语音能力」说明；未开启或模式为「关闭」时返回空串。"""
    return AI_VOICE_HINT if auto_voice_enabled(settings) else ""


def decide_voice_reply(mode: str, *, ai_marker: bool = False, got_voice_message: bool = False) -> bool:
    """决定这条回复是否用微信语音消息发送。

    - 模型判断（默认）：AI 回复里带 [语音] 标记才发语音（完全由接入的模型自己决定）；
    - 收到语音消息时：对方发来语音就用语音回；AI 主动标记 [语音] 时也发语音；
    - 总是：全部用语音；
    - 关闭：不自动发语音（手动 /语音 指令仍可用）。
    """
    mode = str(mode or "").strip()
    if mode == "关闭":
        return False
    if mode == "总是":
        return True
    if mode == "模型判断":
        return bool(ai_marker)
    return bool(ai_marker or got_voice_message)


# --------------------------------------------------------------------------
# WAV / PCM 工具（numpy 按需导入）
# --------------------------------------------------------------------------
def resample_pcm(pcm, sr_from: int, sr_to: int):
    """numpy.interp 线性重采样（单声道 float32）。"""
    import numpy as np

    arr = np.asarray(pcm, dtype=np.float32)
    if sr_from == sr_to or arr.size == 0:
        return arr
    n_out = max(1, int(round(len(arr) * float(sr_to) / float(sr_from))))
    x_old = np.linspace(0.0, 1.0, num=len(arr), endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
    return np.interp(x_new, x_old, arr).astype(np.float32)


def pcm16_bytes_to_float(data: bytes):
    """s16le 单声道 PCM bytes → float32 [-1, 1]。"""
    import numpy as np

    if len(data) % 2:
        data = data[:-1]
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


def float_to_pcm16_bytes(pcm) -> bytes:
    import numpy as np

    arr = np.clip(np.asarray(pcm, dtype=np.float32), -1.0, 1.0)
    return (arr * 32767.0).astype("<i2").tobytes()


def pcm_duration(pcm, sr: int) -> float:
    try:
        return float(len(pcm)) / float(sr) if sr else 0.0
    except Exception:
        return 0.0


def save_wav(path, pcm, sr: int) -> str:
    """把 float32 单声道 PCM 写成 16bit WAV，返回路径字符串。"""
    path = str(path)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(float_to_pcm16_bytes(pcm))
    return path


def read_wav(path) -> tuple[Any, int]:
    """读取 WAV → (float32 单声道, sample_rate)。"""
    import numpy as np

    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        width = w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise VoiceError(f"不支持的 WAV 位深: {width}")
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    return data.astype(np.float32), sr


def wav_bytes_to_pcm(blob: bytes) -> tuple[Any, int]:
    with wave.open(io.BytesIO(blob), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        raw = w.readframes(w.getnframes())
    import numpy as np

    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    return data.astype(np.float32), sr


# --------------------------------------------------------------------------
# Breeze TTS 本地服务管理
# --------------------------------------------------------------------------
class BreezeServer:
    """管理本地 breeze-server.exe：健康检查 + 按需拉起。"""

    _lock = threading.RLock()
    _proc: Optional[subprocess.Popen] = None
    _log_handle = None

    def __init__(self, base_url: Optional[str] = None):
        self.base_url = str(base_url or os.environ.get("WECHATBOT_BREEZE_URL") or DEFAULT_BREEZE_URL).rstrip("/")

    # -- 地址解析 --
    def _parsed(self):
        p = urllib.parse.urlparse(self.base_url)
        host = p.hostname or "127.0.0.1"
        port = p.port or (443 if p.scheme == "https" else 80)
        return host, int(port)

    # -- 健康检查 --
    def health(self, timeout: float = 1.5) -> bool:
        try:
            import requests

            r = requests.get(self.base_url + "/health", timeout=timeout)
            return r.status_code == 200
        except Exception:
            return False

    # -- 拉起服务 --
    def ensure_running(self, timeout: float = 240.0, auto_start: bool = True) -> bool:
        if self.health():
            return True
        if not auto_start:
            return False
        with BreezeServer._lock:
            if self.health():
                return True
            exe = breeze_exe_path()
            model = find_breeze_model()
            if not exe.is_file() or model is None:
                log.warning("未找到 Breeze TTS 运行文件或模型：%s / %s", exe, breeze_models_dir())
                return False
            host, port = self._parsed()
            args = [
                str(exe),
                str(model),
                "--host", host,
                "--port", str(port),
                "--ws-port", "-1",
                "--voices-dir", str(breeze_voices_dir()),
                "--split-chars", "300",
            ]
            creationflags = 0
            if os.name == "nt":
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            try:
                BreezeServer._log_handle = open(breeze_log_path(), "ab")
                BreezeServer._proc = subprocess.Popen(
                    args,
                    cwd=str(breeze_dir()),
                    stdout=BreezeServer._log_handle,
                    stderr=subprocess.STDOUT,
                    creationflags=creationflags,
                )
                log.info("已启动 Breeze TTS 服务 (pid=%s, %s:%s)", BreezeServer._proc.pid, host, port)
            except Exception as e:  # pragma: no cover - 依赖真实环境
                log.warning("启动 Breeze TTS 服务失败: %s", e)
                return False
            deadline = time.time() + max(5.0, timeout)
            while time.time() < deadline:
                if self.health(timeout=1.0):
                    log.info("Breeze TTS 服务已就绪: %s", self.base_url)
                    return True
                proc = BreezeServer._proc
                if proc is not None and proc.poll() is not None:
                    # 可能是别的实例已占用端口：再探一次健康
                    if self.health():
                        return True
                    log.warning("Breeze TTS 服务进程提前退出 (code=%s)", proc.returncode)
                    return False
                time.sleep(2.0)
            log.warning("等待 Breeze TTS 服务就绪超时 (%.0fs)", timeout)
            return False

    def stop(self) -> None:  # pragma: no cover - 运维辅助
        proc = BreezeServer._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        BreezeServer._proc = None


# --------------------------------------------------------------------------
# Breeze TTS 合成
# --------------------------------------------------------------------------
def synthesize(
    text: str,
    *,
    instruction: Optional[str] = None,
    cfg_scale: Optional[float] = None,
    seed: Optional[int] = None,
    voice_id: Optional[str] = None,
    base_url: Optional[str] = None,
    timeout: float = 240.0,
    server_timeout: float = 240.0,
    auto_start: bool = True,
) -> tuple[Any, int]:
    """调用 Breeze TTS 服务合成语音，返回 (float32 单声道 PCM, sample_rate)。

    voice_id：Breeze 音色库（voices/*.breeze）里的自定义音色名（声音克隆）；留空则按
    instruction 做「语音设计」（描述音色）。两者可同时给：音色库音色 + instruction 作为语气/风格指导。
    """
    import requests

    text = (text or "").strip()
    if not text:
        raise VoiceError("待合成的文本为空")
    settings = get_voice_settings()
    url = str(base_url or settings.get("BREEZE_SERVER_URL") or DEFAULT_BREEZE_URL).rstrip("/")
    server = BreezeServer(url)
    if not server.health() and auto_start:
        if not server.ensure_running(timeout=server_timeout, auto_start=True):
            raise VoiceError("Breeze TTS 服务未启动，且自动启动失败")
    form: dict[str, str] = {
        "text": text,
        "instruction": str(instruction if instruction is not None else (settings.get("BREEZE_VOICE_INSTRUCTION") or DEFAULT_VOICE_INSTRUCTION)),
        "cfg_scale": str(cfg_scale if cfg_scale is not None else settings.get("BREEZE_CFG_SCALE", 2.5)),
    }
    vid = str(voice_id if voice_id is not None else (settings.get("BREEZE_VOICE_ID") or "")).strip()
    if vid:
        if not VOICE_ID_PATTERN.match(vid):
            raise VoiceError(f"音色名不合法: {vid!r}（只能包含字母、数字、- 和 _）")
        form["voice_id"] = vid
    if seed is not None:
        form["seed"] = str(seed)
    try:
        resp = requests.post(url + "/v1/audio/speech", data=form, timeout=timeout)
    except Exception as e:
        raise VoiceError(f"请求 Breeze TTS 失败: {e}") from e
    if resp.status_code != 200:
        raise VoiceError(f"Breeze TTS 返回 {resp.status_code}: {resp.text[:200]}")
    body = resp.content or b""
    if body[:4] == b"RIFF":
        return wav_bytes_to_pcm(body)
    try:
        sr = int(resp.headers.get("X-Sample-Rate") or resp.headers.get("x-sample-rate") or TTS_SAMPLE_RATE)
    except Exception:
        sr = TTS_SAMPLE_RATE
    pcm = pcm16_bytes_to_float(body)
    if pcm.size == 0:
        raise VoiceError("Breeze TTS 返回了空音频")
    return pcm, sr


# --------------------------------------------------------------------------
# Breeze 音色库（自定义音色 / 声音克隆，HTTP /v1/voices）
# --------------------------------------------------------------------------
def list_breeze_voices(
    base_url: Optional[str] = None,
    timeout: float = 5.0,
    *,
    auto_start: bool = False,
) -> list[dict[str, Any]]:
    """GET /v1/voices：返回 Breeze 音色库里的音色列表。

    每项形如 {"id", "frames", "seconds", "saved", "ref_text", "description", ...}。
    服务未启动 / 出错时返回 []（设置页刷新列表时不弹错误）。
    """
    import requests

    url = str(base_url or get_voice_settings().get("BREEZE_SERVER_URL") or DEFAULT_BREEZE_URL).rstrip("/")
    if auto_start:
        server = BreezeServer(url)
        if not server.health():
            server.ensure_running(timeout=180.0, auto_start=True)
    try:
        resp = requests.get(url + "/v1/voices", timeout=timeout)
        if resp.status_code != 200:
            return []
        data = resp.json()
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [v for v in data if isinstance(v, dict) and str(v.get("id") or "").strip()]


def save_breeze_voice(
    name: str,
    ref_audio_path: str,
    ref_text: str,
    description: str = "",
    *,
    base_url: Optional[str] = None,
    timeout: float = 300.0,
    auto_start: bool = True,
) -> dict[str, Any]:
    """POST /v1/voices：上传参考音频 + 逐字稿，在 Breeze 音色库保存一个自定义音色（<name>.breeze）。

    参数：
      name           音色名（只能用字母/数字/-/_，≤64 字符，同时是音色 id）
      ref_audio_path 参考音频 WAV 文件（单声道/立体声均可）
      ref_text       参考音频里说的内容的逐字稿（越准确克隆越像）
      description    可选说明文字（≤4096 字节）
    成功返回服务端 JSON（至少含 id）；失败抛 VoiceError。
    """
    import requests

    vid = str(name or "").strip()
    if not VOICE_ID_PATTERN.match(vid):
        raise VoiceError("音色名只能包含字母、数字、- 和 _，长度 1~64")
    text = str(ref_text or "").strip()
    if not text:
        raise VoiceError("请填写参考音频对应的文字（逐字稿）")
    path = Path(str(ref_audio_path or "").strip())
    if not str(ref_audio_path or "").strip() or not path.is_file():
        raise VoiceError("找不到参考音频文件（需要 WAV 格式）")
    if path.suffix.lower() != ".wav":
        raise VoiceError("参考音频需要是 WAV 格式（.wav）")

    url = str(base_url or get_voice_settings().get("BREEZE_SERVER_URL") or DEFAULT_BREEZE_URL).rstrip("/")
    server = BreezeServer(url)
    if not server.health():
        if auto_start:
            if not server.ensure_running(timeout=180.0, auto_start=True):
                raise VoiceError("Breeze TTS 服务未启动，且自动启动失败")
        else:
            raise VoiceError("Breeze TTS 服务未启动")
    form: dict[str, str] = {"name": vid, "ref_text": text}
    desc = str(description or "").strip()
    if desc:
        if len(desc.encode("utf-8")) > 4096:
            raise VoiceError("音色说明太长（不超过 4096 字节）")
        form["description"] = desc
    try:
        with open(path, "rb") as fh:
            files = {"ref_audio": (path.name, fh, "audio/wav")}
            resp = requests.post(url + "/v1/voices", data=form, files=files, timeout=timeout)
    except Exception as e:
        raise VoiceError(f"上传音色失败: {e}") from e
    if resp.status_code not in (200, 201):
        raise VoiceError(f"Breeze 返回 {resp.status_code}: {resp.text[:200]}")
    try:
        data = resp.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("id", vid)
    log.info("[音色库] 已保存音色 %s（参考音频 %.1fs）", vid, _wav_seconds(path))
    return data


def _wav_seconds(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except Exception:
        return 0.0


def remove_breeze_voice(
    voice_id: str,
    *,
    base_url: Optional[str] = None,
    delete_file: bool = True,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """删除自定义音色：DELETE /v1/voices/<id>（只从服务内存卸载）+ 删除 voices/<id>.breeze 文件。

    返回 {"id", "removed_from_server", "file_deleted"}；音色名不合法抛 VoiceError。
    """
    import requests

    vid = str(voice_id or "").strip()
    if not VOICE_ID_PATTERN.match(vid):
        raise VoiceError("音色名不合法")
    url = str(base_url or get_voice_settings().get("BREEZE_SERVER_URL") or DEFAULT_BREEZE_URL).rstrip("/")
    out: dict[str, Any] = {"id": vid, "removed_from_server": False, "file_deleted": False}
    try:
        resp = requests.delete(url + "/v1/voices/" + urllib.parse.quote(vid), timeout=timeout)
        out["removed_from_server"] = resp.status_code == 200
    except Exception:
        pass  # 服务没在跑也允许直接删磁盘上的 .breeze 文件
    if delete_file:
        target = breeze_voices_dir() / f"{vid}.breeze"
        try:
            if target.is_file():
                target.unlink()
                out["file_deleted"] = True
        except OSError as e:
            raise VoiceError(f"删除音色文件失败: {e}") from e
    log.info("[音色库] 删除音色 %s: %s", vid, out)
    return out


# --------------------------------------------------------------------------
# Windows 音频设备：默认设备切换 + VB-Cable 路由 + 播放
# --------------------------------------------------------------------------
_POLICY_CONFIG = None
_POLICY_LOCK = threading.RLock()


class _ComWorker:
    """常驻的单个 COM STA 线程：所有 IPolicyConfig（切换默认音频设备）调用都在这一个线程里做。

    原因：soundcard 在导入它的线程里会把线程设成 MTA，之后该线程再 import comtypes / 初始化
     STA 都会抛 RPC_E_CHANGED_MODE；而且 COM 接口指针不能跨套间使用，因此固定一个干净线程。
    """

    def __init__(self):
        self._q: "queue.Queue" = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="AudioComWorker", daemon=True)
        self._thread.start()

    def _loop(self):
        try:
            import comtypes

            try:
                comtypes.CoInitializeEx()  # STA
            except Exception:
                pass
        except Exception:
            pass
        while True:
            fn, box, ev = self._q.get()
            try:
                box["v"] = fn()
            except Exception as e:
                box["e"] = e
            try:
                ev.set()
            except Exception:
                pass

    def call(self, fn: Callable[[], Any], timeout: float = 10.0) -> Any:
        box: dict[str, Any] = {}
        ev = threading.Event()
        self._q.put((fn, box, ev))
        if not ev.wait(timeout):
            raise VoiceError("音频设备控制线程响应超时")
        if "e" in box:
            raise box["e"]
        return box.get("v")


_com_worker: Optional[_ComWorker] = None
_com_worker_lock = threading.Lock()


def _get_com_worker() -> _ComWorker:
    global _com_worker
    if _com_worker is not None:
        return _com_worker
    with _com_worker_lock:
        if _com_worker is None:
            _com_worker = _ComWorker()
        return _com_worker


def _ensure_com() -> None:
    """确保当前线程初始化 COM。

    注意：soundcard 在「导入它的那个线程」里会调用 CoInitializeEx(MTA)；
    同一线程之后再初始化 STA 会报 RPC_E_CHANGED_MODE，所以 UIA 操作必须放在
    全新的线程里做（见 _uia_thread_call / send_voice_pcm）。
    """
    try:
        import comtypes
    except Exception:
        return
    try:
        comtypes.CoInitializeEx()  # 新线程：STA
    except Exception:
        try:
            comtypes.CoInitializeEx(0)  # 已是 MTA 的线程：同模式重复调用只是计数 +1
        except Exception:
            pass


def _uia_thread_call(fn: Callable[[], Any], timeout: float = 15.0) -> Any:
    """在一个全新的线程里执行 UIA 相关操作（每线程独立初始化 STA COM），返回 fn() 结果。"""
    box: dict[str, Any] = {}

    def _run():
        try:
            _ensure_com()
            box["value"] = fn()
        except Exception as e:  # pragma: no cover - 依赖真实环境
            box["error"] = e

    t = threading.Thread(target=_run, name="UIAWorker", daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return None
    return box.get("value")


def _policy_config():
    """懒加载 IPolicyConfig COM 对象（可即时切换系统默认播放/录音设备）。"""
    global _POLICY_CONFIG
    if _POLICY_CONFIG is not None:
        return _POLICY_CONFIG
    with _POLICY_LOCK:
        if _POLICY_CONFIG is not None:
            return _POLICY_CONFIG
        _ensure_com()
        import comtypes
        from ctypes import wintypes, c_int, c_void_p, POINTER, c_longlong
        from comtypes import GUID, COMMETHOD, HRESULT

        class IPolicyConfig(comtypes.IUnknown):
            _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetMixFormat", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["out"], POINTER(c_void_p), "ppFormat")),
                COMMETHOD([], HRESULT, "GetDeviceFormat", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], c_int, "bDefault"), (["out"], POINTER(c_void_p), "ppFormat")),
                COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], wintypes.LPCWSTR, "pszDeviceName")),
                COMMETHOD([], HRESULT, "SetDeviceFormat", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], c_void_p, "pEndpointFormat"), (["in"], c_void_p, "pMixFormat")),
                COMMETHOD([], HRESULT, "GetProcessingPeriod", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], c_int, "bDefault"), (["out"], POINTER(c_longlong), "pmftDefaultPeriod"), (["out"], POINTER(c_longlong), "pmftMinimumPeriod")),
                COMMETHOD([], HRESULT, "SetProcessingPeriod", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], c_void_p, "pmftPeriod")),
                COMMETHOD([], HRESULT, "GetShareMode", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["out"], POINTER(c_void_p), "pMode")),
                COMMETHOD([], HRESULT, "SetShareMode", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], c_void_p, "mode")),
                COMMETHOD([], HRESULT, "GetPropertyValue", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], c_void_p, "key"), (["out"], POINTER(c_void_p), "pv")),
                COMMETHOD([], HRESULT, "SetPropertyValue", (["in"], wintypes.LPCWSTR, "pszDeviceName"), (["in"], c_void_p, "key"), (["in"], c_void_p, "pv")),
                COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], wintypes.LPCWSTR, "wszDeviceId"), (["in"], c_int, "eRole")),
                COMMETHOD([], HRESULT, "SetEndpointVisibility", (["in"], wintypes.LPCWSTR, "wszDeviceId"), (["in"], c_int, "bVisible")),
            ]

        _POLICY_CONFIG = comtypes.CoCreateInstance(
            GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}"),
            interface=IPolicyConfig,
            clsctx=comtypes.CLSCTX_ALL,
        )
        return _POLICY_CONFIG


def set_default_endpoint(device_id: str, roles=(0, 1, 2)) -> bool:
    """用 IPolicyConfig 切换系统默认音频端点（0/1/2 三个角色都切，立即生效）。"""
    try:
        def _do() -> bool:
            pc = _policy_config()
            for role in roles:
                pc.SetDefaultEndpoint(str(device_id), int(role))
            return True

        return bool(_get_com_worker().call(_do, timeout=10.0))
    except Exception as e:
        log.debug("SetDefaultEndpoint 失败 (%s): %s", device_id, e)
        return False


def default_capture():
    """当前默认录音设备（soundcard 对象，带 .id/.name）。"""
    import soundcard as sc

    return sc.default_microphone()


def default_render():
    """当前默认播放设备。"""
    import soundcard as sc

    return sc.default_speaker()


@contextlib.contextmanager
def use_default_capture(device_id: str, settle: float = 0.35):
    """临时把系统默认录音设备切到 device_id，退出时恢复。"""
    prev_id = None
    try:
        prev = default_capture()
        prev_id = getattr(prev, "id", None)
    except Exception:
        prev_id = None
    if not device_id or device_id == prev_id:
        yield False
        return
    changed = set_default_endpoint(device_id)
    if settle:
        time.sleep(settle)
    try:
        yield changed
    finally:
        if prev_id:
            set_default_endpoint(prev_id)
            if settle:
                time.sleep(settle * 0.5)


def _sd_output_device_index(predicate) -> Optional[int]:
    import sounddevice as sd

    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:
        return None
    for idx, d in enumerate(devices):
        try:
            if int(d.get("max_output_channels") or 0) < 1:
                continue
            ha = hostapis[d["hostapi"]]["name"] if 0 <= d.get("hostapi", -1) < len(hostapis) else ""
            if predicate(str(d.get("name") or ""), str(ha)):
                return idx
        except Exception:
            continue
    return None


def find_cable_devices() -> dict[str, Any]:
    """定位 VB-Audio Virtual Cable 的采集端（CABLE Output）和播放端（CABLE Input）。"""
    import soundcard as sc

    result: dict[str, Any] = {}
    try:
        for m in sc.all_microphones(include_loopback=False):
            if str(m.name).startswith("CABLE Output"):
                result["capture_id"] = m.id
                result["capture_name"] = m.name
                break
    except Exception:
        pass
    idx = _sd_output_device_index(lambda name, ha: name.startswith("CABLE Input") and "WASAPI" in ha)
    if idx is None:
        idx = _sd_output_device_index(lambda name, ha: name.startswith("CABLE Input"))
    if idx is not None:
        import sounddevice as sd

        info = sd.query_devices(idx)
        result["render_sd_index"] = int(idx)
        result["render_name"] = str(info.get("name") or "")
        try:
            result["render_rate"] = int(info.get("default_samplerate") or 48000)
        except Exception:
            result["render_rate"] = 48000
        result["render_channels"] = max(1, min(2, int(info.get("max_output_channels") or 1)))
    return result


def play_pcm(pcm, sr: int, device_index: Optional[int] = None, volume: float = 1.0) -> None:
    """通过 sounddevice 播放 PCM（自动重采样到设备采样率、单声道→设备声道数）。"""
    import numpy as np
    import sounddevice as sd

    arr = np.asarray(pcm, dtype=np.float32)
    if arr.size == 0:
        return
    if device_index is None:
        dev_info = sd.query_devices(kind="output")
        device_index = sd.default.device[1] if isinstance(sd.default.device, (list, tuple)) else None
        target_rate = int(dev_info.get("default_samplerate") or sr)
        channels = max(1, min(2, int(dev_info.get("max_output_channels") or 1)))
    else:
        info = sd.query_devices(int(device_index))
        target_rate = int(info.get("default_samplerate") or sr)
        channels = max(1, min(2, int(info.get("max_output_channels") or 1)))
    if sr != target_rate:
        arr = resample_pcm(arr, sr, target_rate)
    if volume != 1.0:
        arr = arr * float(volume)
    if channels >= 2:
        arr = np.stack([arr, arr], axis=1)
    sd.play(np.ascontiguousarray(arr), samplerate=target_rate, device=device_index, blocking=True)
    try:
        sd.stop()
    except Exception:
        pass


# --------------------------------------------------------------------------
# SenseVoice 语音识别（sherpa-onnx）
# --------------------------------------------------------------------------
_asr_lock = threading.RLock()
_asr_instance = None
_asr_failed = False


class SenseVoiceAsr:
    """本机 SenseVoice 识别器（int8 onnx，sherpa-onnx CPU 推理）。"""

    def __init__(self, model_dir: Optional[Path] = None, num_threads: int = 4):
        import sherpa_onnx

        mdir = Path(model_dir) if model_dir else sense_voice_dir()
        model_path = mdir / "model.int8.onnx"
        tokens_path = mdir / "tokens.txt"
        if not model_path.is_file() or not tokens_path.is_file():
            raise VoiceError(f"SenseVoice 模型不存在: {mdir}")
        self._rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model_path),
            tokens=str(tokens_path),
            num_threads=int(num_threads),
            use_itn=True,
            language="",
            provider="cpu",
            debug=False,
        )

    def transcribe(self, pcm, sr: int) -> str:
        if pcm is None:
            return ""
        data = resample_pcm(pcm, int(sr or CALL_ASR_RATE), CALL_ASR_RATE)
        if data.size < int(CALL_ASR_RATE * 0.2):
            return ""
        try:
            stream = self._rec.create_stream()
            stream.accept_waveform(CALL_ASR_RATE, data)
            self._rec.decode_stream(stream)
            return str(stream.result.text or "").strip()
        except Exception as e:
            log.debug("SenseVoice 识别失败: %s", e)
            return ""


def get_asr() -> Optional[SenseVoiceAsr]:
    """单例获取 SenseVoice 识别器；不可用返回 None。"""
    global _asr_instance, _asr_failed
    if _asr_instance is not None:
        return _asr_instance
    if _asr_failed:
        return None
    with _asr_lock:
        if _asr_instance is not None:
            return _asr_instance
        if _asr_failed:
            return None
        try:
            _asr_instance = SenseVoiceAsr()
            return _asr_instance
        except Exception as e:
            _asr_failed = True
            log.warning("SenseVoice 语音识别不可用: %s", e)
            return None


def transcribe_audio(pcm, sr: int) -> str:
    """用本机 SenseVoice 转写一段音频（失败返回空字符串）。"""
    try:
        settings = get_voice_settings()
        if not settings.get("ENABLE_VOICE_ASR"):
            return ""
        asr = get_asr()
        if asr is None:
            return ""
        return asr.transcribe(pcm, sr)
    except Exception as e:
        log.debug("transcribe_audio 失败: %s", e)
        return ""


# --------------------------------------------------------------------------
# 文本清洗（给 TTS 读的文本别带表情/动作/链接）
# --------------------------------------------------------------------------
_MARKER_RE = re.compile(r"\[(tickle|tickle_self|recall|画图:[^\]]*)\]")
# AI 自主发语音标记：[语音] / 【语音】 / [发语音] / [语音回复] / [voice]（不匹配用户消息的 [语音消息] 前缀）
_VOICE_MARKER_RE = re.compile(r"[\[【]\s*(?:语音回复|发语音|语音|voice|send_voice)\s*[\]】]", re.I)


def split_voice_marker(text: str) -> tuple[str, bool]:
    """解析 AI 回复里的 [语音] 标记（4.9.4：由接入的模型自己判断是否发语音）。

    返回 (清理后的文本, 是否要求发语音)。没有标记时原文原样返回（不改动任何空白）。
    标记可单独占一行，也可写在回复开头或句中；去掉标记后多余的空白会被收拢。
    """
    raw = str(text or "")
    if not raw or not _VOICE_MARKER_RE.search(raw):
        return raw, False
    cleaned = _VOICE_MARKER_RE.sub("", raw)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n[ \t]*\n+", "\n", cleaned)
    cleaned = re.sub(r"^\s*\n+", "", cleaned)
    return cleaned.strip(), True
_PAREN_RE = re.compile(r"[（(][^（）()]{0,80}[）)]")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)
_EMOJI_RE = re.compile(
    "[" 
    "\U0001F1E0-\U0001F1FF"
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F900-\U0001F9FF"
    "\U0001FA70-\U0001FAFF"
    "\u2600-\u26FF"
    "\u2700-\u27BF"
    "]+",
    flags=re.UNICODE,
)


def clean_voice_text(text: str) -> str:
    """去掉不适合朗读的标记：表情、括号动作、链接、markdown 符号。"""
    s = str(text or "")
    s = _VOICE_MARKER_RE.sub("", s)
    s = _MARKER_RE.sub("", s)
    s = _URL_RE.sub("", s)
    s = _PAREN_RE.sub("", s)
    s = _EMOJI_RE.sub("", s)
    s = re.sub(r"[`*#_~>]+", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def split_voice_text(text: str, max_chars: int = 160) -> list[str]:
    """按句子切分给 TTS 的文本，每段不超过 max_chars 字。"""
    s = clean_voice_text(text)
    if not s:
        return []
    sentences = re.findall(r"[^。！？!?…\n]+[。！？!?…]*", s) or [s]
    chunks: list[str] = []
    cur = ""
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        if len(sent) > max_chars:
            if cur:
                chunks.append(cur)
                cur = ""
            for i in range(0, len(sent), max_chars):
                chunks.append(sent[i:i + max_chars])
            continue
        if len(cur) + len(sent) > max_chars and cur:
            chunks.append(cur)
            cur = sent
        else:
            cur += sent
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


# --------------------------------------------------------------------------
# 微信窗口操作（4.2.x）
# --------------------------------------------------------------------------
def find_wechat_main_window() -> Optional[int]:
    """查找微信主窗口。

    注意：微信收到语音/视频来电时会弹出置顶的「来电托盘窗」（UIA 类 mmui::VOIPTrayWindow），
    它的 Win32 类名和标题与主窗完全一样（Qt51514QWindowIcon / 微信），但带
    WS_EX_TOPMOST | WS_EX_TOOLWINDOW 扩展样式，FindWindow 会先命中它。
    这里枚举所有同 类名+标题 的顶层窗口，排除置顶/工具窗，优先非最小化、面积最大者。
    """
    try:
        import win32gui

        cands: list[int] = []

        def _cb(h, _arg):
            try:
                if win32gui.GetClassName(h) == "Qt51514QWindowIcon" and (win32gui.GetWindowText(h) or "") == "微信":
                    cands.append(int(h))
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_cb, None)
        normal: list[int] = []
        for h in cands:
            try:
                ex = int(win32gui.GetWindowLong(h, -20)) & 0xFFFFFFFF
            except Exception:
                ex = 0
            if ex & 0x88:  # WS_EX_TOPMOST(0x8) | WS_EX_TOOLWINDOW(0x80)
                continue
            normal.append(h)
        if normal:
            def _score(h: int):
                try:
                    r = win32gui.GetWindowRect(h)
                    area = max(0, r[2] - r[0]) * max(0, r[3] - r[1])
                except Exception:
                    area = 0
                try:
                    iconic = 1 if win32gui.IsIconic(h) else 0
                except Exception:
                    iconic = 0
                return (iconic, -area)

            normal.sort(key=_score)
            return normal[0]
        hwnd = win32gui.FindWindow("Qt51514QWindowIcon", "微信")
        return int(hwnd) if hwnd else None
    except Exception:
        return None


def bring_to_front(hwnd: int, tries: int = 6) -> bool:
    """把窗口置前并确认成为前台窗口（SetForegroundWindow + AttachThreadInput 技巧）。"""
    import ctypes

    import win32api
    import win32con
    import win32gui
    import win32process

    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    except Exception:
        pass

    def _force() -> None:
        cur_tid = win32api.GetCurrentThreadId()
        fg = win32gui.GetForegroundWindow()
        fg_tid = 0
        try:
            if fg:
                fg_tid, _ = win32process.GetWindowThreadProcessId(fg)
        except Exception:
            fg_tid = 0
        attached = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached = bool(ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, True))
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        finally:
            if attached:
                try:
                    ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, False)
                except Exception:
                    pass

    for _ in range(max(1, tries)):
        try:
            if win32gui.GetForegroundWindow() == hwnd:
                return True
        except Exception:
            pass
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            try:
                win32api.keybd_event(0x12, 0, 0, 0)
                win32api.keybd_event(0x12, 0, win32con.KEYEVENTF_KEYUP, 0)
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
        try:
            if win32gui.GetForegroundWindow() != hwnd:
                _force()
        except Exception:
            pass
        time.sleep(0.15)
    try:
        return win32gui.GetForegroundWindow() == hwnd
    except Exception:
        return False


def _mouse_click_at(x: int, y: int, render_hwnd: Optional[int] = None, hold: float = 0.06,
                    fg_hwnd: Optional[int] = None) -> None:
    """真实鼠标点击 (x, y)。点击前临时摘掉渲染子窗的 WS_EX_TRANSPARENT，点完还原。

    fg_hwnd 非空时：按下鼠标前再次确认目标窗口是前台窗口（被抢焦点就重新置前重试），
    否则点击可能被系统当作「激活窗口」的那一下吃掉。
    """
    import ctypes

    import win32api
    import win32con

    for _attempt in range(3):
        if fg_hwnd:
            try:
                if win32api.GetForegroundWindow() != fg_hwnd:
                    bring_to_front(int(fg_hwnd), tries=4)
            except Exception:
                pass
        old_style = None
        if render_hwnd:
            try:
                old_style = ctypes.windll.user32.GetWindowLongW(int(render_hwnd), -20)
                ctypes.windll.user32.SetWindowLongW(int(render_hwnd), -20, old_style & ~0x20)
            except Exception:
                old_style = None
        try:
            win32api.SetCursorPos((int(x), int(y)))
            time.sleep(0.10)
            if fg_hwnd:
                try:
                    if win32api.GetForegroundWindow() != fg_hwnd:
                        continue  # 焦点被抢：还原样式后重试
                except Exception:
                    pass
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            time.sleep(max(0.02, hold))
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            time.sleep(0.08)
            return
        finally:
            if old_style is not None and render_hwnd:
                try:
                    ctypes.windll.user32.SetWindowLongW(int(render_hwnd), -20, old_style)
                except Exception:
                    pass
    log.warning("[语音] 点击 (%s,%s) 未执行：微信窗口未能保持前台（被其他窗口抢占焦点）", x, y)


def _find_controls(root, predicate, max_depth: int = 26):
    """深度优先遍历 UIA 控件树。"""
    out = []
    stack = [(root, 0)]
    while stack:
        ctrl, depth = stack.pop()
        if ctrl is None or depth > max_depth:
            continue
        try:
            if predicate(ctrl):
                out.append(ctrl)
        except Exception:
            pass
        try:
            children = ctrl.GetChildren()
        except Exception:
            children = None
        if children:
            for child in reversed(list(children)):
                stack.append((child, depth + 1))
    return out


def _rect_center(rect) -> tuple[int, int]:
    left = int(getattr(rect, "left", 0))
    top = int(getattr(rect, "top", 0))
    right = int(getattr(rect, "right", left + 1))
    bottom = int(getattr(rect, "bottom", top + 1))
    return (left + right) // 2, (top + bottom) // 2


class WeChatVoiceUI:
    """封装微信 4.2.x 窗口「发语音 → 发送语音」的 UIA 操作。"""

    def __init__(self, hwnd: Optional[int] = None):
        import win32gui

        self.hwnd = int(hwnd or find_wechat_main_window() or 0)
        if not self.hwnd:
            raise VoiceSendError("未找到微信主窗口（Qt51514QWindowIcon / 微信）")
        try:
            from wechatauto.uia_driver import WeChatUIA

            self.uia = WeChatUIA(hwnd=self.hwnd)
            if not self.uia.ensure_window():
                raise VoiceSendError("无法激活微信窗口")
        except VoiceSendError:
            raise
        except Exception as e:
            raise VoiceSendError(f"初始化 wechatauto UIA 失败: {e}") from e
        self.win = self.uia._win
        try:
            self.main = int(self.win.NativeWindowHandle or self.hwnd)
        except Exception:
            self.main = self.hwnd
        self.render = win32gui.FindWindowEx(self.main, 0, "MMUIRenderSubWindowHW", None)

    # ---- 控件查询 ----
    def _input_views(self):
        return _find_controls(self.win, lambda c: (getattr(c, "ClassName", "") or "") == "mmui::ChatInputView")

    def _input_controls(self):
        out = []
        for iv in self._input_views():
            out.extend(_find_controls(iv, lambda c: True))
        if not out:
            out = _find_controls(self.win, lambda c: True)
        return out

    def _buttons_named(self, needle: str):
        """ChatInputView 里名字包含 needle 的控件（按钮/鼠标事件视图等任意控件类型）。"""
        res = []
        for c in self._input_controls():
            try:
                nm = (c.Name or "").strip()
            except Exception:
                nm = ""
            if needle in nm:
                res.append(c)
        return res

    def is_voice_bar(self) -> bool:
        return bool(self._buttons_named("发送语音")) or any(
            (getattr(c, "Name", "") or "").strip() == "取消" and getattr(c, "ControlTypeName", "") == "ButtonControl"
            for c in self._input_controls()
        )

    def has_voice_button(self) -> bool:
        return bool(self._buttons_named("发语音"))

    def current_chat(self) -> str:
        try:
            return str(self.uia.current_chat() or "")
        except Exception:
            return ""

    def _chat_matches(self, name: str) -> bool:
        cur = self.current_chat()
        if not cur or not name:
            return False
        if cur == name or name in cur:
            return True
        # 群聊名可能带人数：「AI聊天(3)」
        base = re.sub(r"[（(]\d+[)）]$", "", cur).strip()
        return base == name or name in base

    def ensure_chat(self, chat_name: str) -> None:
        """确保当前聊天是 chat_name（调用方已确认微信在前台）。"""
        if self._chat_matches(chat_name):
            return
        for attempt in range(3):
            try:
                self.uia.ensure_window()
                ok = bool(self.uia.open_chat(chat_name))
            except Exception as e:
                log.debug("open_chat(%s) 异常: %s", chat_name, e)
                ok = False
            time.sleep(0.45)
            if self._chat_matches(chat_name):
                return
            log.debug("open_chat(%s) 第 %d 次未命中当前聊天(%s)，重试", chat_name, attempt + 1, self.current_chat())
            time.sleep(0.3)
        raise VoiceSendError(f"无法切换到会话: {chat_name}")

    # ---- 弹窗 / 报错检测 ----
    def _visible_alert_text(self) -> str:
        """检查窗口树里是否出现「未能录制音频」类提示文本。"""
        try:
            texts = _find_controls(
                self.win,
                lambda c: getattr(c, "ControlTypeName", "") == "TextControl"
                and ("未能录制" in (c.Name or "") or "请稍后再试" in (c.Name or "")),
                max_depth=26,
            )
            if texts:
                return " ".join((t.Name or "").strip() for t in texts)
        except Exception:
            pass
        return ""

    def _dismiss_alert(self) -> None:
        try:
            btns = _find_controls(
                self.win,
                lambda c: getattr(c, "ControlTypeName", "") == "ButtonControl"
                and (c.Name or "").strip() in ("确定", "我知道了", "好的", "OK"),
                max_depth=26,
            )
            if btns:
                _mouse_click_at(*_rect_center(btns[0].BoundingRectangle), render_hwnd=self.render, fg_hwnd=self.main)
        except Exception:
            pass

    # ---- 主流程 ----
    def _click_voice_button(self) -> bool:
        """点一次「发语音」并等待语音条出现（约 1.6s）；成功返回 True。"""
        btns = [b for b in self._buttons_named("发语音") if getattr(b, "ClassName", "") == "mmui::XButton"]
        if not btns:
            btns = self._buttons_named("发语音")
        if not btns:
            raise VoiceSendError("当前会话没有「发语音」按钮（可能是该会话不支持语音消息，或微信版本过低）")
        btn = btns[0]
        x, y = _rect_center(btn.BoundingRectangle)
        if not bring_to_front(self.main):
            return False
        log.info("[语音] 点击「发语音」 @(%s,%s) name=%r class=%r rect=%s", x, y,
                 getattr(btn, "Name", ""), getattr(btn, "ClassName", ""), getattr(btn, "BoundingRectangle", None))
        _mouse_click_at(x, y, render_hwnd=self.render, fg_hwnd=self.main)
        deadline = time.time() + 1.6
        while time.time() < deadline:
            time.sleep(0.1)
            if self._buttons_named("发送语音"):
                return True
            alert = self._visible_alert_text()
            if alert:
                self._dismiss_alert()
                raise VoiceSendError(f"微信提示：{alert}")
        return False

    def send_voice(self, chat_name: str, pcm, sr: int, device_index: Optional[int] = None) -> float:
        """发一条语音消息：点「发语音」→ 播 PCM 到虚拟麦克风 → 点「发送语音」。返回时长（秒）。"""
        if not bring_to_front(self.main):
            raise VoiceSendError("微信窗口未能置前，无法操作语音按钮")
        self.ensure_chat(chat_name)
        if self.is_voice_bar():
            self._click_cancel_voice_bar()
            time.sleep(0.25)

        # 1) 点「发语音」进入录音（此时微信开始用默认麦克风录音）
        #    点击可能因焦点被抢而被系统吃掉 → 没进入语音条就重试几次
        voice_bar = False
        for attempt in range(3):
            if self._click_voice_button():
                voice_bar = True
                break
            log.info("[语音] 第 %d 次点击「发语音」后未进入语音条，重试", attempt + 1)
            time.sleep(0.25)
        if not voice_bar:
            raise VoiceSendError("点击「发语音」后未进入录音界面")
        log.info("[语音] 已进入语音条，开始播报 %.2fs 音频", pcm_duration(pcm, sr))

        # 3) 播放 TTS 到 CABLE Input（微信正在从 CABLE Output 录音）
        #    soundcard/sounddevice 只能在别的线程里用（当前线程要保持 COM STA 给 UIA）
        started = time.time()
        play_box: dict[str, Any] = {}

        def _play_job():
            try:
                play_pcm(pcm, sr, device_index=device_index)
            except Exception as e:  # pragma: no cover - 依赖真实环境
                play_box["error"] = e

        play_thread = threading.Thread(target=_play_job, name="VoicePlayback", daemon=True)
        play_thread.start()
        play_thread.join(timeout=pcm_duration(pcm, sr) + 15.0)
        log.info("[语音] 播放线程结束: %.2fs (音频 %.2fs, alive=%s, err=%s)",
                 time.time() - started, pcm_duration(pcm, sr), play_thread.is_alive(), play_box.get("error"))
        if play_thread.is_alive():
            self._click_cancel_voice_bar()
            raise VoiceSendError("播放语音到虚拟声卡超时")
        if play_box.get("error") is not None:
            self._click_cancel_voice_bar()
            raise VoiceSendError(f"播放语音到虚拟声卡失败: {play_box['error']}")
        # 播放线程提前结束时微信可能没录到完整音频（发出的语音会被丢弃），判为失败
        played = time.time() - started
        if played < pcm_duration(pcm, sr) - 0.15:
            self._click_cancel_voice_bar()
            raise VoiceSendError(f"播放语音到虚拟声卡提前结束（{played:.2f}s / 音频 {pcm_duration(pcm, sr):.2f}s）")
        # 尾部留一点余量让微信把最后一段收进去
        time.sleep(0.35)

        # 4) 点「发送语音」
        send_btns = self._buttons_named("发送语音")
        if not send_btns:
            self._click_cancel_voice_bar()
            raise VoiceSendError("录音已结束但找不到「发送语音」按钮（可能录音超时被取消）")
        sx, sy = _rect_center(send_btns[0].BoundingRectangle)
        if not bring_to_front(self.main):
            self._click_cancel_voice_bar()
            raise VoiceSendError("发送前微信窗口失去前台")
        log.info("[语音] 点击「发送语音」 @(%s,%s) name=%r class=%r rect=%s", sx, sy,
                 getattr(send_btns[0], "Name", ""), getattr(send_btns[0], "ClassName", ""),
                 getattr(send_btns[0], "BoundingRectangle", None))
        _mouse_click_at(sx, sy, render_hwnd=self.render, fg_hwnd=self.main)

        # 5) 等语音条消失
        deadline = time.time() + 5.0
        while time.time() < deadline:
            time.sleep(0.15)
            if not self._buttons_named("发送语音"):
                log.info("[语音] 语音条已消失（发送完成）")
                return max(0.5, time.time() - started)
        # 点击可能被吃掉：补点一次「发送语音」
        again = self._buttons_named("发送语音")
        if again:
            try:
                sx2, sy2 = _rect_center(again[0].BoundingRectangle)
                log.info("[语音] 语音条未消失，补点「发送语音」 @(%s,%s)", sx2, sy2)
                _mouse_click_at(sx2, sy2, render_hwnd=self.render, fg_hwnd=self.main)
                time.sleep(0.9)
                if not self._buttons_named("发送语音"):
                    log.info("[语音] 语音条已消失（补点后发送完成）")
                    return max(0.5, time.time() - started)
            except Exception:
                pass
        # 还卡在语音条：尝试取消，避免卡死状态
        self._click_cancel_voice_bar()
        raise VoiceSendError("点击「发送语音」后界面未恢复（可能发送失败）")

    def _click_cancel_voice_bar(self) -> None:
        try:
            for c in self._buttons_named("取消"):
                if (getattr(c, "Name", "") or "").strip() == "取消":
                    _mouse_click_at(*_rect_center(c.BoundingRectangle), render_hwnd=self.render, fg_hwnd=self.main)
                    return
        except Exception:
            pass


# --------------------------------------------------------------------------
# 对外：发送语音消息（合成 + 发送）
# --------------------------------------------------------------------------
def send_voice_pcm(chat_name: str, pcm, sr: int, *, ui: Optional[WeChatVoiceUI] = None, keep_wav: bool = True) -> dict[str, Any]:
    """把一段 PCM 作为微信语音消息发给 chat_name（自动切默认麦克风到 CABLE Output 并恢复）。

    UIA 操作放在全新线程里（该线程只做 UIA + 播放线程，保持 COM STA）；
    当前线程负责声卡枚举与默认录音设备切换（soundcard 会占用当前线程为 MTA，不能混用）。
    """
    info: dict[str, Any] = {"ok": False, "duration": round(pcm_duration(pcm, sr), 2), "error": "", "wav": ""}
    cable = find_cable_devices()
    if not cable.get("capture_id") or cable.get("render_sd_index") is None:
        info["error"] = "未找到 VB-Audio Virtual Cable（需要安装 VB-Cable 虚拟声卡）"
        return info
    try:
        if keep_wav:
            ts = time.strftime("%Y%m%d_%H%M%S")
            try:
                info["wav"] = save_wav(voice_temp_dir() / f"voice_{ts}.wav", pcm, sr)
            except Exception:
                info["wav"] = ""
    except Exception:
        pass

    prev_mic_id = None
    try:
        prev_mic_id = getattr(default_capture(), "id", None)
    except Exception:
        prev_mic_id = None

    box: dict[str, Any] = {}

    def _ui_job():
        try:
            _ensure_com()
            local_ui = ui or WeChatVoiceUI()
            box["duration"] = local_ui.send_voice(chat_name, pcm, sr, device_index=cable["render_sd_index"])
        except Exception as e:  # pragma: no cover - 依赖真实环境
            box["error"] = str(e)[:300]

    switched = False
    try:
        if cable["capture_id"] != prev_mic_id:
            switched = set_default_endpoint(cable["capture_id"])
            time.sleep(0.4)
            log.info("[语音] 默认麦克风暂切到 CABLE Output: switched=%s (prev=%s)", switched, prev_mic_id)
        t = threading.Thread(target=_ui_job, name="VoiceSendUI", daemon=True)
        t.start()
        t.join(timeout=pcm_duration(pcm, sr) + 70.0)
        if t.is_alive():
            box.setdefault("error", "发送语音超时（界面未按预期返回）")
        if box.get("error"):
            info["error"] = str(box["error"])
            log.warning("发送语音消息给 %s 失败: %s", chat_name, info["error"])
            return info
        info["ok"] = True
        info["duration"] = round(float(box.get("duration") or info["duration"]), 2)
        return info
    except Exception as e:
        info["error"] = str(e)[:300]
        log.warning("发送语音消息给 %s 失败: %s", chat_name, e)
        return info
    finally:
        if switched and prev_mic_id:
            try:
                set_default_endpoint(prev_mic_id)
                time.sleep(0.2)
            except Exception:
                pass


def synthesize_for_settings(text: str, settings: Optional[dict[str, Any]] = None) -> tuple[Any, int]:
    """按配置合成语音（含分句拼接 + 时长上限裁剪）。"""
    settings = settings or get_voice_settings()
    chunks = split_voice_text(text)
    if not chunks:
        raise VoiceError("没有可朗读的文本")
    import numpy as np

    parts = []
    sr_out = TTS_SAMPLE_RATE
    for chunk in chunks:
        pcm, sr = synthesize(
            chunk,
            instruction=settings.get("BREEZE_VOICE_INSTRUCTION"),
            cfg_scale=settings.get("BREEZE_CFG_SCALE"),
            voice_id=settings.get("BREEZE_VOICE_ID") or "",
            base_url=settings.get("BREEZE_SERVER_URL"),
            auto_start=bool(settings.get("BREEZE_AUTO_START", True)),
        )
        sr_out = sr
        parts.append(np.asarray(pcm, dtype=np.float32))
        # 段间留 0.18s 静音
        parts.append(np.zeros(int(sr * 0.18), dtype=np.float32))
    full = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
    max_sec = int(settings.get("VOICE_MAX_SECONDS") or 60)
    limit = max(3, max_sec - 1) * int(sr_out)
    if len(full) > limit:
        full = full[:limit]
        # 结尾淡出 30ms，避免爆音
        fade = min(len(full), int(sr_out * 0.03))
        if fade > 0:
            full[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
    return full.astype(np.float32), int(sr_out)


def send_voice_text(chat_name: str, text: str, *, settings: Optional[dict[str, Any]] = None, ui: Optional[WeChatVoiceUI] = None) -> dict[str, Any]:
    """合成 text 并作为微信语音消息发送给 chat_name。返回 {'ok', 'duration', 'error', 'wav'}。"""
    settings = settings or get_voice_settings()
    info: dict[str, Any] = {"ok": False, "duration": 0.0, "error": "", "wav": ""}
    if not settings.get("ENABLE_VOICE_TTS", True):
        info["error"] = "语音功能已关闭（ENABLE_VOICE_TTS=False）"
        return info
    if not clean_voice_text(text):
        info["error"] = "没有可朗读的文本"
        return info
    t0 = time.time()
    try:
        pcm, sr = synthesize_for_settings(text, settings)
    except Exception as e:
        info["error"] = f"语音合成失败: {e}"[:300]
        log.warning("语音合成失败: %s", e)
        return info
    info = send_voice_pcm(chat_name, pcm, sr, ui=ui)
    log.info("语音消息 -> %s: ok=%s duration=%.1fs total=%.1fs err=%s",
             chat_name, info.get("ok"), info.get("duration", 0), time.time() - t0, info.get("error") or "-")
    return info


# --------------------------------------------------------------------------
# 语音电话接听
# --------------------------------------------------------------------------
_ACCEPT_LABELS = ("接听", "接听并开启扬声器", "接受", "Accept", "接听语音通话")
_HANGUP_LABELS = ("挂断", "结束通话", "Hang up", "挂断电话")


def _weixin_pids() -> set[int]:
    pids: set[int] = set()
    try:
        import win32gui
        import win32process

        hwnd = find_wechat_main_window()
        if hwnd:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid:
                pids.add(int(pid))
    except Exception:
        pass
    return pids


def _enum_visible_top_windows(pids: set[int], exclude: set[int]):
    """枚举属于微信进程的可见顶层窗口 [(hwnd, title, class_name)]。"""
    import win32gui
    import win32process

    result = []

    def _cb(h, _arg):
        try:
            if not win32gui.IsWindowVisible(h):
                return True
            if h in exclude:
                return True
            _, pid = win32process.GetWindowThreadProcessId(h)
            if pids and int(pid) not in pids:
                return True
            title = win32gui.GetWindowText(h) or ""
            cls = win32gui.GetClassName(h) or ""
            result.append((int(h), title, cls))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    return result


def _uia_root(hwnd: int):
    try:
        import uiautomation as auto

        return auto.ControlFromHandle(int(hwnd))
    except Exception:
        try:
            import uiautomation as auto

            return auto.WindowControl(searchDepth=1, RegexName=".*", foundIndex=0) if hwnd is None else auto.ControlFromHandle(int(hwnd))
        except Exception:
            return None


def _find_incoming_call_window_impl(main_hwnd: int) -> Optional[dict[str, Any]]:
    """枚举微信进程的可见顶层窗口（排除主窗），找带「接听」按钮的来电窗口。

    实测微信 4.2.x：来电时弹出置顶托盘窗（hwnd 属主为微信主进程，Win32 类 Qt51514QWindowIcon、
    标题「微信」，UIA ClassName=mmui::VOIPTrayWindow / AutomationId=VOIPTrayWindow），
    树里有 TextControl(aid=voip_caller_name) 来电者昵称 和 ButtonControl「拒绝」「接听」。
    """
    pids = _weixin_pids()
    if not pids:
        return None
    wins = _enum_visible_top_windows(pids, {main_hwnd} if main_hwnd else set())
    for hwnd, title, cls in wins:
        root = _uia_root(hwnd)
        if root is None:
            continue
        try:
            hits = _find_controls(
                root,
                lambda c: getattr(c, "ControlTypeName", "") == "ButtonControl"
                and any(lbl in (getattr(c, "Name", "") or "") for lbl in _ACCEPT_LABELS),
                max_depth=14,
            )
        except Exception:
            hits = []
        if not hits:
            continue
        caller = ""
        try:
            names = _find_controls(
                root,
                lambda c: getattr(c, "ControlTypeName", "") == "TextControl"
                and (getattr(c, "AutomationId", "") or "") == "voip_caller_name",
                max_depth=14,
            )
            if names:
                caller = str(getattr(names[0], "Name", "") or "").strip()
        except Exception:
            caller = ""
        try:
            rect = hits[0].BoundingRectangle
            ax, ay = _rect_center(rect)
        except Exception:
            ax, ay = 0, 0
        try:
            uia_cls = str(getattr(root, "ClassName", "") or "")
        except Exception:
            uia_cls = ""
        log.info("[语音电话] 发现来电窗口 hwnd=%s caller=%r win32_class=%r uia_class=%r accept_xy=(%s,%s)",
                 hwnd, caller, cls, uia_cls, ax, ay)
        return {
            "hwnd": hwnd,
            "title": caller or title or "",
            "caller": caller,
            "window_title": title or "",
            "accept_xy": (ax, ay),
            "class_name": cls,
            "uia_class": uia_cls,
        }
    return None


def find_incoming_call_window(main_hwnd: Optional[int] = None) -> Optional[dict[str, Any]]:
    """查找微信来电弹窗。返回 {'hwnd', 'title', 'accept_xy'} 或 None。

    微信 PC 收到语音通话时会弹出一个独立窗口，里面带「接听」按钮：
    这里按「微信进程的可见顶层窗口（排除主窗）→ UIA 树里找 接听 控件」的方式探测。
    UIA 调用在全新线程中执行（避免与 soundcard 的 MTA 冲突）。
    """
    main_hwnd = int(main_hwnd or find_wechat_main_window() or 0)
    return _uia_thread_call(lambda: _find_incoming_call_window_impl(main_hwnd), timeout=10.0)


def _call_window_hwnds(main_hwnd: Optional[int] = None) -> list[tuple[int, str]]:
    main_hwnd = int(main_hwnd or find_wechat_main_window() or 0)
    pids = _weixin_pids()
    if not pids:
        return []
    return [(h, t) for h, t, _c in _enum_visible_top_windows(pids, {main_hwnd} if main_hwnd else set())]


# 接听后微信弹出的通话窗口标题（实测 4.2.x：'微信音视频通话 '，带尾随空格）
_CALL_WINDOW_TITLE_KEYWORDS = ("音视频通话", "语音通话", "视频通话")


def find_call_window(exclude: Optional[set[int]] = None) -> Optional[int]:
    """找正在进行的微信通话窗口（接听后出现的「微信音视频通话」独立窗口）。

    实测：点「接听」后，来电托盘窗（mmui::VOIPTrayWindow）立即关闭，
    同时弹出一个普通的 Qt 顶层窗口（class Qt51514QWindowIcon，title '微信音视频通话 '，
    exstyle 0x100），里面是头像/昵称/计时和「麦克风已开」「挂断」「扬声器已开」三个圆形按钮。
    """
    try:
        pids = _weixin_pids()
        if not pids:
            return None
        excl: set[int] = set()
        main_hwnd = find_wechat_main_window()
        if main_hwnd:
            excl.add(int(main_hwnd))
        if exclude:
            excl |= {int(x) for x in exclude}
        for hwnd, title, _cls in _enum_visible_top_windows(pids, excl):
            t = (title or "").strip()
            if t and any(k in t for k in _CALL_WINDOW_TITLE_KEYWORDS):
                return int(hwnd)
    except Exception:
        pass
    return None


def _find_render_hwnd(parent_hwnd: int) -> Optional[int]:
    try:
        import win32gui

        r = win32gui.FindWindowEx(int(parent_hwnd), 0, "MMUIRenderSubWindowHW", None)
        if r:
            return int(r)
        children = []

        def _cb(h, _):
            children.append(int(h))
            return True

        win32gui.EnumChildWindows(int(parent_hwnd), _cb, None)
        for h in children:
            try:
                if win32gui.GetClassName(h) == "MMUIRenderSubWindowHW":
                    return h
            except Exception:
                continue
    except Exception:
        pass
    return None


def _click_call_control_impl(hwnd: int, labels: tuple[str, ...]) -> bool:
    root = _uia_root(int(hwnd))
    if root is None:
        return False
    try:
        hits = _find_controls(
            root,
            lambda c: getattr(c, "ControlTypeName", "") == "ButtonControl"
            and any(lbl in (getattr(c, "Name", "") or "") for lbl in labels),
            max_depth=14,
        )
        if not hits:
            # 兜底：通话窗里「挂断」等按钮可能是自定义控件（Name 带文字但类型不是 ButtonControl）
            hits = _find_controls(
                root,
                lambda c: any(lbl in (getattr(c, "Name", "") or "") for lbl in labels)
                and getattr(c, "ControlTypeName", "") not in ("WindowControl", "PaneControl", "GroupControl"),
                max_depth=14,
            )
    except Exception:
        hits = []
    if not hits:
        return False
    try:
        x, y = _rect_center(hits[0].BoundingRectangle)
    except Exception:
        return False
    try:
        bring_to_front(int(hwnd))
        _mouse_click_at(x, y, render_hwnd=_find_render_hwnd(int(hwnd)), fg_hwnd=int(hwnd))
        return True
    except Exception:
        return False


def click_call_button(hwnd: int, labels: Optional[tuple[str, ...]] = None) -> bool:
    """在来电/通话窗口上找到并点击指定按钮（默认「接听」）。UIA 在全新线程中执行。"""
    use_labels = tuple(labels or _ACCEPT_LABELS)
    return bool(_uia_thread_call(lambda: _click_call_control_impl(int(hwnd), use_labels), timeout=10.0))


class VoiceCallService(threading.Thread):
    """后台线程：监听微信来电 → 接听 → 语音对话循环（SenseVoice→AI→Breeze TTS）。"""

    def __init__(self, reply_fn: Callable[[str, str], str], logger: Optional[logging.Logger] = None, poll: float = 1.2):
        super().__init__(name="VoiceCallWatcher", daemon=True)
        self.reply_fn = reply_fn
        self.log = logger or log
        self.poll = max(0.5, float(poll))
        self._stop_event = threading.Event()
        self._in_call = False
        self._main_hwnd = None

    def stop(self) -> None:
        self._stop_event.set()

    # ---- 主循环 ----
    def run(self) -> None:  # pragma: no cover - 依赖真实微信窗口
        self.log.info("语音电话接听线程已启动（自动接听开关: %s）", get_voice_settings().get("ENABLE_VOICE_CALL_ANSWER"))
        while not self._stop_event.is_set():
            try:
                settings = get_voice_settings()
                if settings.get("ENABLE_VOICE_TTS", True) and settings.get("ENABLE_VOICE_CALL_ANSWER", True) and not self._in_call:
                    self._main_hwnd = find_wechat_main_window()
                    if self._main_hwnd:
                        call = find_incoming_call_window(self._main_hwnd)
                        if call:
                            self._handle_call(call, settings)
            except Exception as e:
                self.log.warning("语音电话监听循环异常: %s", e)
            self._stop_event.wait(self.poll)

    # ---- 单次来电处理 ----
    def _handle_call(self, call: dict[str, Any], settings: dict[str, Any]) -> None:
        hwnd = int(call["hwnd"])
        title = str(call.get("title") or "").strip()
        caller = title or "语音通话"
        self.log.info("检测到微信来电窗口: hwnd=%s title=%r，准备接听", hwnd, title)
        cable = find_cable_devices()
        if not cable.get("capture_id") or cable.get("render_sd_index") is None:
            self.log.warning("未找到 VB-Audio Virtual Cable，无法接听语音电话（无法把 TTS 注入对方）")
            return
        self._in_call = True
        try:
            with use_default_capture(cable["capture_id"]):
                if not click_call_button(hwnd, _ACCEPT_LABELS):
                    self.log.warning("点击「接听」失败")
                    return
                self.log.info("已接听 %s 的语音电话", caller)
                # 接听后托盘来电窗会关闭，换成「微信音视频通话」通话窗口；等它出现
                call_hwnd = hwnd
                deadline = time.time() + 6.0
                while time.time() < deadline:
                    found = find_call_window(exclude={hwnd})
                    if found:
                        call_hwnd = int(found)
                        break
                    time.sleep(0.25)
                self.log.info("通话窗口: hwnd=%s%s", call_hwnd, "" if call_hwnd != hwnd else "（未找到通话窗口，沿用托盘窗）")
                time.sleep(1.0)
                self._greet(caller, settings, cable)
                self._conversation_loop(call_hwnd, caller, settings, cable)
        except Exception as e:
            self.log.warning("语音电话处理异常: %s", e)
        finally:
            self._in_call = False
            self.log.info("语音电话已结束: %s", caller)

    def _greet(self, caller: str, settings: dict[str, Any], cable: dict[str, Any]) -> None:
        greeting = str(settings.get("VOICE_CALL_GREETING") or DEFAULT_CALL_GREETING)
        try:
            pcm, sr = synthesize_for_settings(greeting, settings)
            play_pcm(pcm, sr, device_index=cable["render_sd_index"])
        except Exception as e:
            self.log.warning("播放通话开场白失败: %s", e)

    # ---- 通话对话循环 ----
    def _call_window_alive(self, hwnd: int) -> bool:
        try:
            import win32gui

            return bool(win32gui.IsWindow(hwnd)) and bool(win32gui.IsWindowVisible(hwnd))
        except Exception:
            return False

    def _conversation_loop(self, hwnd: int, caller: str, settings: dict[str, Any], cable: dict[str, Any]) -> None:
        max_seconds = int(settings.get("VOICE_CALL_MAX_SECONDS") or 300)
        started = time.time()
        try:
            import numpy as np
            import soundcard as sc
        except Exception as e:
            self.log.warning("缺少 soundcard/numpy，无法采集通话声音: %s", e)
            return
        # 采集「系统正在播放的声音」（对方从微信扬声器出来的声音）→ WASAPI loopback
        loop_mic = None
        try:
            spk = sc.default_speaker()
            loop_mic = sc.get_microphone(id=spk.id, include_loopback=True)
        except Exception as e:
            self.log.warning("获取扬声器回环采集设备失败: %s", e)
            return
        rate = CALL_ASR_RATE
        block = int(rate * 0.1)  # 100ms
        speech_thresh = 0.012
        speech_parts: list[Any] = []
        speech_len = 0
        silence_run = 0
        speaking = False
        next_check = 0.0
        try:
            with loop_mic.recorder(samplerate=rate, channels=1) as rec:
                while not self._stop_event.is_set():
                    now = time.time()
                    if now - started > max_seconds:
                        self.log.info("语音通话超过 %ss，挂断", max_seconds)
                        self._hangup(hwnd)
                        break
                    if now >= next_check:
                        next_check = now + 1.0
                        if not self._call_window_alive(hwnd):
                            self.log.info("通话窗口已关闭，结束语音通话")
                            break
                    try:
                        data = rec.record(numframes=block)
                    except Exception as e:
                        self.log.debug("回环录音失败: %s", e)
                        time.sleep(0.05)
                        continue
                    if data is None or len(data) == 0:
                        continue
                    mono = np.asarray(data, dtype=np.float32).reshape(-1)
                    if mono.ndim > 1:
                        mono = mono.mean(axis=1)
                    rms = float(np.sqrt(np.mean(np.square(mono)))) if mono.size else 0.0
                    if rms >= speech_thresh:
                        speaking = True
                        silence_run = 0
                    elif speaking:
                        silence_run += 1
                    if speaking:
                        speech_parts.append(mono.copy())
                        speech_len += len(mono)
                    # 连续 0.7s 静音且讲话 ≥0.4s → 一段说完
                    if speaking and silence_run >= 7 and speech_len >= int(rate * 0.4):
                        audio = np.concatenate(speech_parts) if speech_parts else None
                        speech_parts = []
                        speech_len = 0
                        silence_run = 0
                        speaking = False
                        if audio is None or audio.size == 0:
                            continue
                        text = transcribe_audio(audio, rate)
                        if not text:
                            continue
                        self.log.info("[语音电话 %s] 对方: %s", caller, text)
                        reply = ""
                        try:
                            reply = str(self.reply_fn(text, caller) or "").strip()
                        except Exception as e:
                            self.log.warning("语音电话 AI 回复失败: %s", e)
                        if not reply:
                            continue
                        self.log.info("[语音电话 %s] 回复: %s", caller, reply[:120])
                        try:
                            pcm, sr = synthesize_for_settings(reply, settings)
                            play_pcm(pcm, sr, device_index=cable["render_sd_index"])
                        except Exception as e:
                            self.log.warning("语音电话 TTS 失败: %s", e)
                        # 播报完后丢弃残留缓冲，避免把 AI 自己的声音当对方说完
                        try:
                            rec.flush()
                        except Exception:
                            pass
                    elif not speaking and speech_parts:
                        speech_parts = []
                        speech_len = 0
        except Exception as e:
            self.log.warning("语音通话采集循环异常: %s", e)

    def _hangup(self, hwnd: int) -> None:
        try:
            click_call_button(hwnd, _HANGUP_LABELS)
        except Exception:
            pass


_call_service: Optional[VoiceCallService] = None
_call_service_lock = threading.Lock()


def start_call_service(reply_fn: Callable[[str, str], str], logger: Optional[logging.Logger] = None) -> Optional[VoiceCallService]:
    """启动语音电话接听线程（幂等）。"""
    global _call_service
    with _call_service_lock:
        if _call_service is not None and _call_service.is_alive():
            return _call_service
        try:
            svc = VoiceCallService(reply_fn, logger=logger)
            svc.start()
            _call_service = svc
            return svc
        except Exception as e:
            log.warning("启动语音电话接听线程失败: %s", e)
            return None