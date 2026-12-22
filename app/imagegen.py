# -*- coding: utf-8 -*-
"""Local image generation through ComfyUI (Z-Image-Turbo + SeedVR2 7B).

Pipeline
--------
1. Z-Image-Turbo (diffusion_models) generates a 720P image at 8 steps.
2. SeedVR2 7B upscales it to 2K using the built-in SeedVR2 nodes.

The resulting PNG is saved into the current chat's workspace
(``<workspace>/images/``) so it can be delivered through the normal workspace
file-sending path (WeChat sends PNGs as inline image messages) and opened from
the app's workspace dialog.  All network calls go to the user's local ComfyUI
instance only; no cloud image service is used.

This module also contains the chat-side intent helpers (commands like
``/画图``, natural requests such as "帮我画一张猫", and the ``[画图: ...]``
marker that lets DeepSeek ask the system to attach a picture during a normal
chat reply).
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

import requests

from app import workspaces
from app.config_store import get_model_settings, load_config

logger = logging.getLogger("WeChatBot.imagegen")

DEFAULT_COMFY_URL = "http://127.0.0.1:8188"
DEFAULT_ZIMAGE_MODEL = "z_image_turbo_bf16.safetensors"
DEFAULT_SEEDVR2_MODEL = "seedvr2_7b_int8_convrot.safetensors"
ZIMAGE_CLIP = "qwen_3_4b.safetensors"
ZIMAGE_VAE = "ae.safetensors"
SEEDVR2_VAE = "seedvr2_ema_vae_fp16.safetensors"

ORIENTATIONS: dict[str, tuple[int, int]] = {
    "landscape": (1280, 720),   # 720P -> 2560x1440 (2K)
    "portrait": (720, 1280),    # 720P -> 1440x2560 (2K)
    "square": (1024, 1024),     # square -> 2048x2048 (2K)
}
UPSCALE_FACTOR = 2.0
ZIMAGE_STEPS = 8
SEEDVR2_SEED = 959948902156062
MAX_PROMPT_CHARS = 1200
MAX_MARKERS = 2

IMAGE_CMD_USAGE = (
    "用法：/画图 <画面描述>（也可用 /生图、/绘图、/image、/draw）。"
    "例如：/画图 一只橘猫在洒满阳光的窗台上睡觉，旁边有一杯拿铁和翻开的书。"
    "默认生成 720P 横图并由 SeedVR2 7B 超分到 2K（2560×1440）；"
    "需要竖图可加“竖版/手机壁纸”，方图可加“方图/头像”。"
)

# Injected into the normal WeChat chat system prompt when AI-side picture
# attachment is enabled.  The reply is stripped of the marker before sending /
# storing, then the image is generated and delivered.
AI_IMAGE_HINT = (
    "\n\n【发送图片能力】系统可以在你的回复发送后自动生成并发送图片（本地 Z-Image-Turbo 生成 720P，"
    "SeedVR2 7B 超分到 2K）。当对方要你的自拍、照片、风景照、九宫格，或让你用 AI 生成照片时，"
    "不要拒绝、不要用“拍不好/删了/再等等/我自己的样子不想让别人生成”拖延；直接按对方要求自己写好画面提示词并发过去。"
    "在回复末尾单独一行写：[画图: 具体画面描述]（一次最多两行，每行一个描述）。"
    "画面提示词必须由你自己写，不要套固定模板：结合你的角色设定、你们的聊天和之前发过的照片保持一致，"
    "写清主体、外貌/穿搭、动作、场景、构图、光线、风格；不要要求文字、水印、logo。"
    "如果对方一次要很多张（例如九宫格），你只需自然回应（如“好，等我拍好发你”），系统会按数量处理，不要拒绝或解释限制；"
    "普通聊天不要添加标记。系统会自动把图片发给用户，你不需要声称已经发送。"
)

# 只约束输出格式，不包含任何固定的画面/人物描述；画面内容由 Agent 结合角色与上下文自己写。
PROMPT_WRITER_RULES = (
    "你现在要调用本地图像生成功能。请由你自己写出这次要交给文生图模型的画面提示词，不要套固定模板或照搬套话；"
    "结合你的角色设定、最近聊天、用户这次的要求和之前发过的照片来写。"
    "每张图都要具体描述主体、外貌/穿搭、动作、场景、构图、光线、风格；多张时每张场景/构图/动作不同但角色外观保持一致。"
    "不要要求在画面中出现文字、字幕、水印或 logo。"
    "只输出一个 JSON 字符串数组（不要解释、不要 Markdown），数组长度必须等于要求张数，每项是一条完整提示词。"
)


class ImageGenError(RuntimeError):
    """User-facing image generation failure."""


class ImageGenCancelled(ImageGenError):
    """Generation was cancelled by the caller (e.g. global-brain active action)."""


def _check_cancel(cancel_check: Callable[[], bool] | None) -> None:
    """Raise :class:`ImageGenCancelled` when ``cancel_check()`` is truthy.

    A callback error is treated as "not cancelled" so a buggy cancel probe can
    never make generation fail.  ``None`` keeps the old behavior (no checks).
    """
    if cancel_check is None:
        return
    try:
        cancelled = bool(cancel_check())
    except Exception as exc:
        logger.debug("imagegen cancel_check failed (ignored): %s", exc)
        return
    if cancelled:
        raise ImageGenCancelled("已取消")


# --------------------------------------------------------------------------- config
def _cfg() -> dict[str, Any]:
    try:
        return load_config()
    except Exception:
        return {}


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off", "否", "关")
    return bool(value)


def image_generation_enabled(cfg: dict[str, Any] | None = None) -> bool:
    cfg = cfg if cfg is not None else _cfg()
    return _as_bool(cfg.get("ENABLE_IMAGE_GENERATION"), True)


def auto_image_enabled(cfg: dict[str, Any] | None = None) -> bool:
    cfg = cfg if cfg is not None else _cfg()
    return image_generation_enabled(cfg) and _as_bool(cfg.get("IMAGE_GEN_AUTO"), True)


def enhance_prompt_enabled(cfg: dict[str, Any] | None = None) -> bool:
    cfg = cfg if cfg is not None else _cfg()
    return image_generation_enabled(cfg) and _as_bool(cfg.get("IMAGE_GEN_ENHANCE_PROMPT"), True)


def _auto_image_hint(cfg: dict[str, Any] | None = None) -> str:
    return AI_IMAGE_HINT if auto_image_enabled(cfg) else ""


def auto_image_hint() -> str:
    """Instruction appended to WeChat chat system prompts when enabled."""
    return _auto_image_hint()


def comfy_base_url(cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg if cfg is not None else _cfg()
    raw = str(cfg.get("COMFYUI_BASE_URL") or DEFAULT_COMFY_URL).strip()
    if not re.match(r"^https?://", raw, re.I):
        raw = "http://" + raw
    return raw.rstrip("/")


def _model_names(cfg: dict[str, Any] | None = None) -> tuple[str, str]:
    cfg = cfg if cfg is not None else _cfg()
    z = str(cfg.get("IMAGE_GEN_MODEL") or DEFAULT_ZIMAGE_MODEL).strip() or DEFAULT_ZIMAGE_MODEL
    s = str(cfg.get("IMAGE_GEN_UPSCALE_MODEL") or DEFAULT_SEEDVR2_MODEL).strip() or DEFAULT_SEEDVR2_MODEL
    return z, s


def _stage_timeout(cfg: dict[str, Any] | None = None) -> int:
    cfg = cfg if cfg is not None else _cfg()
    try:
        value = int(cfg.get("IMAGE_GEN_TIMEOUT") or 600)
    except Exception:
        value = 600
    return max(60, min(value, 1800))


def _http_session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False  # local ComfyUI must not go through system proxies
    return s


# --------------------------------------------------------------------------- intent
_TIMESTAMP_PREFIX_RE = re.compile(r"^\s*\[\d{4}-\d{2}-\d{2}[^\]]*\]\s*")
_GROUP_PREFIX_RE = re.compile(r"^\s*\[群聊消息-(?:来自群'([^']*)'-)?(?:发送者:([^\]]*))?\]:\s*")
_IMAGE_CMD_RE = re.compile(r"^\s*/(?:画图|生图|绘图|画|image|draw|img)(?:\s+|[:：]|$)", re.I)

_IMG_UNIT = r"(?:一张|一幅|一个|张|幅|个|只|位|条|朵|棵|座|栋|杯|盘|辆|架|艘|片|束|把|台|部|本|件|套|双|群|对|种|些)"
_IMG_NOUN = (
    r"(?:图片|图像|图画|画作|插画|插图|海报|壁纸|头像|照片|写实照|表情包|封面|配图|"
    r"概念图|场景图|视觉图|漫画|油画|水彩画|素描|logo|标志|图标)"
)
_REQUEST_PREFIX = r"(?:帮我|给我|替我|为我|请|麻烦|能不能|可以|能|我想看看?|想看看?|我想|我要|想要|再|来|要)"

_DOC_LIKE = (
    r"(?:表格|表单|报表|图表|文档|文件|报告|周报|月报|日报|PPT|演示文稿|幻灯片|简历|清单|"
    r"方案|计划|计划书|代码|脚本|数据表|发票|合同|文案|段落|总结|邮件|Excel|Word|PDF|CSV|"
    r"Markdown|压缩包|目录|文件夹|思维导图|流程图|新功能|功能|模块|接口|页面|数据|分析|列表)"
)

_CAPABILITY_RE = re.compile(
    r"^(?:你|机器人|ai|助手|这个?软件|wechatbot)?\s*(?:会|能|可以|支持|能不能|可不可以)\s*"
    r"(?:画图|画画|生图|绘图|生成图片|生成图像|画一张|画图吗|画一张图)(?:吗|么|嘛)?[？?]?$",
    re.I,
)
_HOWTO_RE = re.compile(
    r"(?:怎么|如何|怎样|教我|想学|学).{0,12}(?:画|绘制|生成|做|制作|设计)"
    r"|(?:怎么|如何|怎样|为什么|为啥|什么|哪个|哪些|教程|学|教我).{0,18}"
    r"(?:画图|生图|绘图|图片生成|文生图|画风|画面|画质|图片|图像|画出来)"
    r"|(?:画图|生图|绘图|图片生成|文生图|生成图片|生成图像).{0,15}"
    r"(?:软件|工具|教程|api|接口|模型|网站|应用|服务|插件|代码|是什么|怎么|如何|哪个|什么)",
    re.I,
)
_DEMONSTRATIVE_IMG_RE = re.compile(
    r"(?:这|那|该|上|下|前面|刚才|之前)(?:张|幅|个)?(?:图片|图|照片|画)",
)


def strip_chat_envelope(text: str) -> str:
    """Remove stored-context timestamp / group-message prefixes from a message."""
    s = str(text or "").strip()
    for _ in range(4):
        before = s
        s = _TIMESTAMP_PREFIX_RE.sub("", s, count=1)
        s = _GROUP_PREFIX_RE.sub("", s, count=1)
        if s == before:
            break
    return s.strip()


def is_image_command(text: str) -> bool:
    return bool(_IMAGE_CMD_RE.match(strip_chat_envelope(text)))


def image_command_usage() -> str:
    return IMAGE_CMD_USAGE


def command_prompt(text: str) -> str:
    s = strip_chat_envelope(text)
    return _IMAGE_CMD_RE.sub("", s, count=1).strip()


def detect_orientation(text: str) -> str:
    """Pick landscape / portrait / square from the request wording."""
    s = str(text or "").lower()
    if re.search(r"竖屏|竖版|竖图|竖构图|手机壁纸|手机屏幕|9\s*[:：]\s*16|portrait|vertical", s):
        return "portrait"
    if re.search(r"方图|方形|正方形|头像|表情包|logo|标志|图标|1\s*[:：]\s*1|square", s):
        return "square"
    if re.search(r"横屏|横版|横图|横构图|电脑壁纸|桌面壁纸|16\s*[:：]\s*9|landscape|wide", s):
        return "landscape"
    return "landscape"


def _is_capability_or_howto(text: str) -> bool:
    s = text.strip()
    # Requests with concrete content ("能不能画一张猫") do not match the
    # capability patterns because content follows the verb.
    if _CAPABILITY_RE.match(s):
        return True
    if _HOWTO_RE.search(s):
        return True
    return False


def is_image_request(text: str) -> bool:
    """Heuristic: does this chat message ask the bot to generate a picture?"""
    s = strip_chat_envelope(text)
    if not s:
        return False
    if is_image_command(s):
        return True
    if _is_capability_or_howto(s):
        return False
    # 4.6.1: requests for her selfies / photos / landscapes / 九宫格 are image requests.
    if is_photo_request(s):
        return True
    # Don't re-generate / "process" an existing image unless the user clearly
    # asks for a new one (drawing verb or explicit command).
    if _DEMONSTRATIVE_IMG_RE.search(s) and not re.search(
        r"/?(?:画图|生图|绘图|image|draw|img)|(?:画|绘制|生成|做|来|整|搞|创作)\s*(?:一张|一幅|一个|张|幅|个)?\s*[^，。！？?]*"
        r"(?:图片|图像|插画|插图|海报|壁纸|头像|照片|表情包|封面|配图|漫画|logo|标志|图标)",
        s,
        re.I,
    ):
        return False

    # 1. Explicit request prefix + draw verb: 帮我画 / 给我画 / 能不能画 / 请绘制...
    if re.search(rf"(?:帮我|给我|替我|为我|请|麻烦|能不能|可以|能|我想|我要|想要|想看看?|再)\s*(?:画|绘制)", s):
        return True

    # 2. Draw verb + unit: 画一张猫 / 画个表情包 / 绘制一幅风景 / 画只猫
    if re.search(rf"(?:^|[，,。！!？?\s])(?:画|绘制)\s*{_IMG_UNIT}", s):
        return True

    # 3. "画图/绘制图/画个图" style without a leading prefix
    if re.match(r"^(?:画图|绘制图|画个图|画张图|画一幅图|画一张图)", s):
        return True

    # 4. Generate / make verbs with an image noun: 生成一张图片 / 做海报 / 来张壁纸
    if re.search(
        rf"(?:{_REQUEST_PREFIX})?\s*(?:生成|做|来|整|搞|创作|出)(?!的|完|了|过|出来)\s*{_IMG_UNIT}?\s*"
        rf"[^，。！？?]{{0,40}}?{_IMG_NOUN}",
        s,
        re.I,
    ):
        return True

    # 5. "想要一张猫的图片" / "来张壁纸" (desire + image noun)
    if re.search(
        rf"(?:我想要|我想|我要|想要|想看看?|来|要)\s*{_IMG_UNIT}?\s*[^，。！？?]{{0,40}}?{_IMG_NOUN}",
        s,
        re.I,
    ):
        return True

    # 6. 配图 / 配一张图 / 加个插图
    if re.search(rf"(?:配|加|附带)\s*{_IMG_UNIT}?\s*(?:图|图片|插图|配图)", s):
        return True

    # 7. 画成 / 画出来 + image noun
    if re.search(rf"(?:画|绘制)(?:成|出来|一下|下)[^，。！？?]{{0,30}}?{_IMG_NOUN}", s):
        return True

    # 8. 生成/创作/做/来 + 一张/一幅 + non-document subject: 生成一张猫, 做一张贺卡
    if re.search(
        rf"(?:{_REQUEST_PREFIX})?\s*(?:生成|创作|做|来|整|搞|绘制)\s*(?:一张|一幅|张|幅)\s*(?!(?:{_DOC_LIKE}))[^，。！？?]{{1,40}}",
        s,
        re.I,
    ):
        return True

    # 9. "画<subject>" at the start with a concrete subject (画猫, 画雪山)
    if re.match(r"^画(?!(?:风|面|质|笔|家|廊|展|饼|线|框|架|布|板|纸|图软件|图工具|图api|图接口|图模型|的|得|了|着|过|好|得|完|师|室|册|报|卷|轴|作|法|风|画))[\u4e00-\u9fffA-Za-z]", s):
        if not re.search(r"(?:很|真|太|挺|不|好|得|了|的|吗|么|呢|啊|吧)$", s):
            return True

    return False


# --------------------------------------------------------------------------- photo / selfie requests (4.6.1)
_PHOTO_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
                 "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_PHOTO_CNT_RE = r"(?:\d+|[一二两三四五六七八九十]|几)"
PHOTO_MAX_TOTAL = 9

# 4.6.1 photo / selfie request recognition. 画面提示词不再使用固定人物外貌或
# 预设场景模板，统一由 Agent（接入的对话模型）结合角色设定与聊天上下文自己写。


def _photo_count_before(s: str, nouns: str) -> int:
    m = re.search(
        rf"({_PHOTO_CNT_RE})\s*(?:张|幅|个|套)?\s*(?:你的|你拍的|你|自己)?\s*(?:{nouns})",
        s,
    )
    if not m:
        return 0
    tok = m.group(1)
    if tok == "几":
        return 3
    if tok.isdigit():
        return int(tok)
    return int(_PHOTO_CN_NUM.get(tok, 0))


def extract_photo_request(text: str) -> dict[str, Any] | None:
    """Parse "send me your selfie / photos / landscapes / 九宫格" requests.

    Returns {kind: selfie|landscape|mixed, selfie_count, landscape_count, total,
    grid, raw} or None. Does NOT treat image analysis, past references, opinions
    or /画图 commands as photo requests.
    """
    s = strip_chat_envelope(text)
    if not s or is_image_command(s) or _is_capability_or_howto(s):
        return None
    if re.search(r"(?:怎么|如何|怎样|为什么|为啥|什么|哪个|教程|教我|学).{0,16}(?:自拍|拍照|照片|风景|写真)", s):
        return None
    if re.match(r"^(?:你|ai|机器人)?\s*(?:会|能|可以|擅长)\s*(?:拍|画|生成)\s*(?:自拍|照片|风景)(?:吗|么)?[？?]?$", s, re.I):
        return None
    if re.search(r"(?:不要|不想|不喜欢|不爱|不许|别|不用|没让|谁让).{0,8}(?:发|拍|给|看|传).{0,10}(?:自拍|照片|风景)", s):
        return None

    selfie_presence = bool(re.search(
        r"(?:自拍|你的照片|你的自拍|你的样子|写真|长什么样|长啥样|看看你|想看看你|你长)", s))
    landscape_presence = bool(re.search(
        r"(?:风景照|风景|海边|日落|晚霞|街景|老街|校园|天台|城市|你拍的|拍的照片)", s))
    grid = "九宫格" in s
    if not (selfie_presence or landscape_presence or grid):
        # bare "照片" without a request cue is not a request (e.g. "照片", "这是谁的照片")
        if not ("照片" in s and re.search(r"(?:发|给|来|要|想|看|拍|补|传|几张)", s)):
            return None

    fresh = bool(re.search(
        r"(?:再发|再给我|重新|补发|现在发|今天|这次|还没拍好|怎么还没|拍好了吗|拍好了没|拍好没|"
        r"给我发(?!过)|发给我(?!过)|发我(?!过)|来几张|来张|再来|要九宫格|帮我拍|拍几张|你拍的照片)", s))
    if not fresh:
        if re.search(r"(?:之前|以前|上次|刚才|刚刚|前天|昨天|发过|发给你过|你说过).{0,20}(?:自拍|照片|风景|拍的照片)", s):
            return None
        if re.search(r"(?:这张|那张|这照片|那照片|这幅|那幅|这个照片)", s):
            return None
        if re.search(r"(?:识别|分析|评价|看看这张|看看那张|帮我看|修一下|p一下|处理一下|好看吗|怎么样|拍得|发朋友圈|要发|想发)", s, re.I):
            return None
        if re.search(r"(?:真好看|好看|漂亮|不错|真美|好美|绝了|拍得好|拍得不错|谁的|是谁|谁拍的|哪来的|什么时候拍的|哪里拍的)", s):
            return None

    # A photo noun alone is not a request: require a sending/asking cue.
    if not re.search(
        r"(?:发|给|来|要|想|(?<!好)看|整|传|补|有没有|几张|九宫格|呢|吧|呗|吗|啊|呀|还没|怎么|"
        r"帮我拍|拍一张|拍几张|拍个|拍点|拍好)", s):
        return None

    sc = _photo_count_before(s, r"自拍|照片|样子|写真")
    lc = _photo_count_before(s, r"风景照|风景|海边|日落|晚霞|城市|街景|老街|校园|天台|梧桐|拍的照片")
    if sc == 0 and lc == 0:
        generic = _photo_count_before(s, r"照片")
        if generic:
            sc = generic
    few = bool(re.search(r"几张|一些|发点|来点|来些|多来", s))
    if sc == 0 and lc == 0:
        if grid:
            sc, lc = 3, 6
        elif selfie_presence and landscape_presence:
            sc, lc = (3, 3) if few else (1, 1)
        elif selfie_presence:
            sc = 3 if few else 1
        elif landscape_presence:
            lc = 3 if few else 1
        elif "照片" in s:
            sc = 3 if few else 1
        else:
            return None
    if grid:
        if sc and not lc:
            lc = max(0, 9 - sc)
        elif lc and not sc:
            sc = max(0, 9 - lc)
    if sc + lc > PHOTO_MAX_TOTAL:
        if sc >= PHOTO_MAX_TOTAL:
            sc, lc = PHOTO_MAX_TOTAL, 0
        else:
            lc = max(0, PHOTO_MAX_TOTAL - sc)
    total = sc + lc
    if total <= 0:
        return None
    kind = "mixed" if (sc and lc) else ("selfie" if sc else "landscape")
    return {"kind": kind, "selfie_count": sc, "landscape_count": lc, "total": total,
            "grid": grid, "raw": s}


def is_photo_request(text: str) -> bool:
    """True when the message asks for her selfies / photos / landscapes."""
    return extract_photo_request(text) is not None


def build_photo_prompts(req: dict[str, Any] | None, prompts: Iterable[Any] | None = None) -> list[dict[str, Any]]:
    """Assemble photo slots from Agent-written prompts (selfies first).

    ``prompts`` 必须是 Agent 自己写的提示词（字符串或含 ``prompt`` 的 dict）。
    本函数不再内置任何固定外貌或场景模板；未提供时 ``prompt`` 为空，由调用方
    通过 :func:`author_photo_prompts` 让 Agent 现写。
    """
    if not isinstance(req, dict):
        return []
    items = list(prompts or [])
    idx = 0
    out: list[dict[str, Any]] = []
    sc = max(0, int(req.get("selfie_count") or 0))
    lc = max(0, int(req.get("landscape_count") or 0))

    def _next_prompt() -> str:
        nonlocal idx
        if idx >= len(items):
            return ""
        item = items[idx]
        idx += 1
        if isinstance(item, dict):
            text = str(item.get("prompt") or item.get("text") or "").strip()
        else:
            text = str(item or "").strip()
        return text[:MAX_PROMPT_CHARS].rstrip(" ，,。；;")

    for i in range(sc):
        out.append({"kind": "selfie", "label": f"自拍{i + 1}", "orientation": "portrait",
                    "prompt": _next_prompt()})
    for i in range(lc):
        out.append({"kind": "landscape", "label": f"风景{i + 1}", "orientation": "landscape",
                    "prompt": _next_prompt()})
    return out


def extract_image_prompt(text: str) -> str:
    """Turn a chat request into a usable image prompt (best effort)."""
    s = strip_chat_envelope(text)
    if is_image_command(s):
        s = _IMAGE_CMD_RE.sub("", s, count=1).strip()

    # Remove delivery clauses first: "…发给我" / "…然后发我" / "…吧".
    # The lookbehind prevents "给我画一张猫" (request prefix) from being eaten
    # while still stripping "画一张猫给我" / "画一张猫，发给我".
    s = re.sub(
        r"(?<=[\u4e00-\u9fffA-Za-z0-9）)】])\s*[，,；;]?\s*(?:然后|再|并|最后)?\s*"
        r"(?:发给我|发我|发送给我|发送到微信|发过来|传给我|传我|给我发|给我|好吗|可以吗|行吗|谢谢|吧)[^。！？?]*$",
        "",
        s,
        flags=re.I,
    ).strip(" ，,。；;")

    # "把……画成漫画" -> "……，漫画风格" (before measure-word stripping eats 把)
    m = re.match(r"^把(.{1,50}?)(?:画|绘制|生成)成(.{1,12})$", s)
    if m:
        s = f"{m.group(1).strip(' ，,。')}，{m.group(2).strip(' ，,。')}风格"

    # Leading request scaffolding, repeated a few times.
    for _ in range(4):
        before = s
        s = re.sub(rf"^{_REQUEST_PREFIX}\s*", "", s)
        s = re.sub(rf"^(?:画|绘制|生成|配|加|做|来|整|搞|创作|出)\s*{_IMG_UNIT}?\s*", "", s)
        s = re.sub(r"^(?:一张|一幅|一个|张|幅|个|只|位|条|朵|棵|座|栋|杯|盘|辆|架|艘|片|束|把|台|部|本|件|套|双|群|对|种|些)\s*", "", s)
        s = s.strip(" ，,。；;:：")
        if s == before:
            break

    # "图片：夕阳下的海边" -> "夕阳下的海边"
    s = re.sub(rf"^(?P<noun>{_IMG_NOUN})\s*[:：]\s*(?=\S)", "", s, flags=re.I).strip()
    # Orientation / wrapper words at the start, then a leading image noun such
    # as "海报，内容是……".  Repeat a couple of times for stacked wrappers.
    for _ in range(3):
        before = s
        s = re.sub(
            r"^(?:竖版|横版|竖屏|横屏|竖构图|横构图|竖图|横图|方图|方形|正方形|手机壁纸|电脑壁纸|桌面壁纸)\s*[，,、:：\s]*",
            "",
            s,
        )
        s = re.sub(rf"^(?:{_IMG_NOUN})\s*[:：，,]\s*(?=\S)", "", s, flags=re.I)
        s = s.strip(" ，,。；;:：")
        if s == before:
            break
    s = re.sub(r"^内容是?\s*[:：]?\s*", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ，,。；;:：\"'“”")
    s = re.sub(r"[吗呢呀啊吧嘛~～]+$", "", s).strip(" ，,。；;:：")
    if len(s) > MAX_PROMPT_CHARS:
        s = s[:MAX_PROMPT_CHARS].rstrip(" ，,。；;")
    if s.lower() in ("图", "图片", "图像", "画", "画面", "壁纸", "插画", "海报", "头像", "照片", "表情包", "logo"):
        return ""
    return s


def extract_image_request(text: str) -> dict[str, Any]:
    """Parse an image request into {prompt, orientation, raw, is_command}."""
    s = strip_chat_envelope(text)
    cmd = is_image_command(s)
    prompt = extract_image_prompt(s)
    orientation = detect_orientation(s)
    return {"prompt": prompt, "orientation": orientation, "raw": s, "is_command": cmd}


# --------------------------------------------------------------------------- markers
_IMAGE_MARKER_RE = re.compile(
    r"[\[【]\s*(?:画图|生成图片|配图|image|draw)\s*[:：]\s*([^\]】\n]{2,600}?)\s*[\]】]",
    re.I,
)


def split_image_markers(text: str) -> tuple[str, list[str]]:
    """Extract ``[画图: ...]`` markers from an AI reply.

    Returns ``(clean_text, markers)`` where clean_text has markers removed and
    markers is a list of unique descriptions (max ``MAX_MARKERS``).
    """
    raw = str(text or "")
    markers: list[str] = []

    def _collect(match: re.Match) -> str:
        desc = str(match.group(1) or "").strip().strip("“”\"'")
        if desc and desc not in markers and len(markers) < MAX_MARKERS:
            markers.append(desc)
        return ""

    clean = _IMAGE_MARKER_RE.sub(_collect, raw)
    clean = re.sub(r"[ \t]+\n", "\n", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean)
    clean = re.sub(r"[（(]\s*[）)]", "", clean)
    clean = clean.strip()
    return clean, markers


def marker_hint_for_system_prompt() -> str:
    return _auto_image_hint()


# --------------------------------------------------------------------------- ComfyUI
def _friendly_conn_error(base: str, exc: Exception) -> ImageGenError:
    return ImageGenError(
        f"无法连接本地 ComfyUI（{base}）：{exc}。请先打开 ComfyUI Desktop 并确认服务已启动、地址正确。"
    )


def check_comfy(timeout: float = 5.0, config_override: dict[str, Any] | None = None) -> dict[str, Any]:
    """Check ComfyUI connectivity and required local models (no generation).

    ``config_override`` lets the settings page test unsaved form values
    (COMFYUI_BASE_URL / IMAGE_GEN_MODEL / IMAGE_GEN_UPSCALE_MODEL).
    """
    cfg = _cfg()
    if config_override:
        cfg = {**cfg, **{k: v for k, v in config_override.items() if v is not None}}
    base = comfy_base_url(cfg)
    z_model, s_model = _model_names(cfg)
    result: dict[str, Any] = {
        "ok": False,
        "url": base,
        "version": "",
        "device": "",
        "vram_free_gb": None,
        "models": {},
        "missing": [],
        "error": "",
        "elapsed": 0.0,
    }
    t0 = time.monotonic()
    session = _http_session()
    try:
        try:
            resp = session.get(base + "/system_stats", timeout=timeout)
            resp.raise_for_status()
            stats = resp.json()
        except Exception as exc:
            result["error"] = str(_friendly_conn_error(base, exc))
            return result
        sysinfo = stats.get("system") or {}
        result["version"] = str(sysinfo.get("comfyui_version") or "")
        devices = stats.get("devices") or []
        if devices:
            dev = devices[0]
            result["device"] = str(dev.get("name") or "")
            try:
                result["vram_free_gb"] = round(float(dev.get("vram_free") or 0) / (1024 ** 3), 2)
            except Exception:
                pass
        available: dict[str, list[str]] = {}
        fetch_errors: list[str] = []
        for node, field in (("UNETLoader", "unet_name"), ("CLIPLoader", "clip_name"), ("VAELoader", "vae_name")):
            try:
                r = session.get(f"{base}/object_info/{node}", timeout=timeout)
                r.raise_for_status()
                spec = r.json().get(node) or {}
                field_spec = ((spec.get("input") or {}).get("required") or {}).get(field) or []
                values = field_spec[0] if field_spec and isinstance(field_spec[0], list) else []
                available[node] = [str(v) for v in values]
            except Exception as exc:
                fetch_errors.append(f"{node}: {exc}")
        if fetch_errors:
            result["error"] = "无法读取 ComfyUI 节点/模型列表：" + "；".join(fetch_errors[:2])
            return result
        checks = [
            ("Z-Image Turbo 模型", z_model, available.get("UNETLoader", [])),
            ("Z-Image 文本编码器", ZIMAGE_CLIP, available.get("CLIPLoader", [])),
            ("Z-Image VAE", ZIMAGE_VAE, available.get("VAELoader", [])),
            ("SeedVR2 7B 模型", s_model, available.get("UNETLoader", [])),
            ("SeedVR2 VAE", SEEDVR2_VAE, available.get("VAELoader", [])),
        ]
        for label, name, values in checks:
            result["models"][label] = {"name": name, "available": name in values}
            if name not in values:
                result["missing"].append(f"{label}（{name}）")
        result["ok"] = not result["missing"]
        if result["missing"]:
            result["error"] = (
                "ComfyUI 缺少图像生成模型："
                + "、".join(result["missing"])
                + "。请确认模型位于 ComfyUI 的 diffusion_models / text_encoders / vae 目录，并在设置中核对文件名。"
            )
        return result
    except Exception as exc:
        result["error"] = str(_friendly_conn_error(base, exc))
        return result
    finally:
        result["elapsed"] = round(time.monotonic() - t0, 2)
        try:
            session.close()
        except Exception:
            pass


def _post_json(base: str, path: str, payload: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    session = _http_session()
    try:
        resp = session.post(base + path, json=payload, timeout=timeout)
        text = resp.text
        if resp.status_code >= 400:
            detail = text[:400]
            try:
                data = resp.json()
                detail = str(data.get("error") or data.get("message") or data)[:500]
                node_errors = data.get("node_errors")
                if node_errors:
                    detail += " | node_errors=" + json.dumps(node_errors, ensure_ascii=False)[:500]
            except Exception:
                pass
            raise ImageGenError(f"ComfyUI 拒绝了生成请求（HTTP {resp.status_code}）：{detail}")
        try:
            return resp.json()
        except Exception as exc:
            raise ImageGenError(f"ComfyUI 返回了无法解析的响应：{text[:200]}") from exc
    finally:
        try:
            session.close()
        except Exception:
            pass


def _error_from_history(entry: dict[str, Any]) -> str:
    messages = ((entry.get("status") or {}).get("messages") or [])
    for item in messages:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        kind, data = item[0], item[1]
        if kind == "execution_error" and isinstance(data, dict):
            node = data.get("node_type") or data.get("node_id") or "?"
            msg = str(data.get("exception_message") or data.get("exception_type") or "").strip()
            if msg:
                return f"ComfyUI 执行出错（{node}）：{msg[:300]}"
        if kind == "execution_interrupted":
            return "ComfyUI 生成被中断"
    status = entry.get("status") or {}
    return f"ComfyUI 生成失败（{status.get('status_str') or 'unknown'}）"


def _remove_pending_prompt(base: str, prompt_id: str) -> bool:
    """Best-effort removal of one *pending* prompt from ComfyUI's queue.

    Never deletes a running prompt or any other prompt.  Failures are ignored.
    """
    if not prompt_id:
        return False
    session = None
    try:
        session = _http_session()
        q_resp = session.get(base + "/queue", timeout=5)
        q = q_resp.json() if getattr(q_resp, "status_code", 200) == 200 else {}
        pending = q.get("queue_pending") if isinstance(q, dict) else None
        pending_ids = []
        for item in pending or []:
            if isinstance(item, (list, tuple)) and len(item) > 1:
                pending_ids.append(str(item[1]))
        if prompt_id not in pending_ids:
            return False
        session.post(base + "/queue", json={"delete": [prompt_id]}, timeout=5)
        logger.info("已从 ComfyUI 队列移除待执行任务: %s", prompt_id)
        return True
    except Exception as exc:
        logger.debug("移除 ComfyUI 待执行任务失败（忽略）: %s", exc)
        return False
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass


def _submit_and_wait(
    base: str,
    workflow: dict[str, Any],
    *,
    timeout: float,
    label: str,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    _check_cancel(cancel_check)
    payload = {"prompt": workflow, "client_id": f"wechatbot-{uuid.uuid4().hex[:10]}"}
    prompt_id = ""
    t0 = time.monotonic()
    deadline = t0 + timeout
    session = None
    last_note = 0.0
    try:
        resp = _post_json(base, "/prompt", payload)
        prompt_id = str(resp.get("prompt_id") or "")
        node_errors = resp.get("node_errors") or {}
        if node_errors:
            raise ImageGenError(f"{label} 工作流校验失败：{json.dumps(node_errors, ensure_ascii=False)[:400]}")
        if not prompt_id:
            raise ImageGenError(f"{label} 未返回任务 ID：{str(resp)[:200]}")
        _check_cancel(cancel_check)
        session = _http_session()
        while time.monotonic() < deadline:
            _check_cancel(cancel_check)
            time.sleep(1.0)
            _check_cancel(cancel_check)
            try:
                r = session.get(f"{base}/history/{prompt_id}", timeout=15)
                if r.status_code == 200:
                    history = r.json()
                    if isinstance(history, dict) and prompt_id in history:
                        entry = history[prompt_id] or {}
                        status = entry.get("status") or {}
                        if status.get("status_str") == "error":
                            raise ImageGenError(f"{label} 失败：{_error_from_history(entry)}")
                        if status.get("completed") or entry.get("outputs"):
                            return entry
            except ImageGenError:
                raise
            except Exception as exc:
                logger.debug("ComfyUI history poll failed: %s", exc)
            now = time.monotonic()
            if now - last_note >= 15:
                last_note = now
                try:
                    q = session.get(base + "/queue", timeout=10).json()
                    running = len(q.get("queue_running") or [])
                    pending = len(q.get("queue_pending") or [])
                    logger.info("%s 进行中：%.0fs（ComfyUI 运行 %d / 排队 %d）", label, now - t0, running, pending)
                except Exception:
                    pass
        raise ImageGenError(
            f"{label} 超时（{int(timeout)} 秒）。ComfyUI 可能仍在处理或显存不足；请查看 ComfyUI 窗口后重试，"
            "或在设置中增大图像生成超时。"
        )
    except ImageGenCancelled:
        if prompt_id:
            try:
                _remove_pending_prompt(base, prompt_id)
            except Exception:
                pass
        raise
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass


def _download_image(base: str, image_info: dict[str, Any]) -> bytes:
    params: dict[str, Any] = {
        "filename": image_info.get("filename") or "",
        "subfolder": image_info.get("subfolder") or "",
        "type": image_info.get("type") or "output",
    }
    if not params["filename"]:
        raise ImageGenError("ComfyUI 未返回图片文件名")
    session = _http_session()
    try:
        r = session.get(base + "/view", params=params, timeout=120)
        r.raise_for_status()
        data = r.content
        if not data:
            raise ImageGenError("ComfyUI 返回了空图片")
        return data
    finally:
        try:
            session.close()
        except Exception:
            pass


def _save_png(target: Path, data: bytes) -> tuple[int, int]:
    """Validate image bytes (PNG/JPEG), write atomically, return dimensions."""
    from io import BytesIO
    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as im:
            im.load()
            width, height = im.size
            fmt = str(im.format or "").upper()
    except Exception as exc:
        raise ImageGenError(f"ComfyUI 输出的图片无法解析：{exc}") from exc
    if fmt not in ("PNG", "JPEG", "WEBP"):
        raise ImageGenError(f"ComfyUI 输出了不支持的图片格式：{fmt}")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wbimg_", suffix=".part", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass
    return width, height


def _upload_image(base: str, path: Path, *, timeout: float = 120.0) -> str:
    """Upload the 720P source to ComfyUI's input folder; returns input name."""
    session = _http_session()
    try:
        with path.open("rb") as fh:
            r = session.post(
                base + "/upload/image",
                files={"image": (path.name, fh, "image/png")},
                data={"overwrite": "true", "type": "input"},
                timeout=timeout,
            )
        if r.status_code >= 400:
            raise ImageGenError(f"上传 720P 源图到 ComfyUI 失败（HTTP {r.status_code}）：{r.text[:200]}")
        data = r.json()
        name = str(data.get("name") or "")
        sub = str(data.get("subfolder") or "").strip()
        if not name:
            raise ImageGenError("ComfyUI 上传源图未返回文件名")
        return f"{sub}/{name}" if sub else name
    finally:
        try:
            session.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- workflows
def _zimage_workflow(prompt: str, width: int, height: int, seed: int, model: str) -> dict[str, Any]:
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": model, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": ZIMAGE_CLIP, "type": "lumina2", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": ZIMAGE_VAE}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "EmptySD3LatentImage", "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
        "7": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "8": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["7", 0],
                "positive": ["4", 0],
                "negative": ["5", 0],
                "latent_image": ["6", 0],
                "seed": int(seed),
                "steps": ZIMAGE_STEPS,
                "cfg": 1.0,
                "sampler_name": "res_multistep",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": "WeChatBot/zimage"}},
    }


def _seedvr2_workflow(input_name: str, multiplier: float, model: str) -> dict[str, Any]:
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": input_name}},
        "2": {
            "class_type": "ResizeImageMaskNode",
            "inputs": {
                "input": ["1", 0],
                "resize_type": "scale by multiplier",
                "resize_type.multiplier": float(multiplier),
                "scale_method": "lanczos",
            },
        },
        "3": {"class_type": "SeedVR2Preprocess", "inputs": {"resized_images": ["2", 0]}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": SEEDVR2_VAE}},
        "5": {
            "class_type": "VAEEncodeTiled",
            "inputs": {
                "pixels": ["3", 0],
                "vae": ["4", 0],
                "tile_size": 512,
                "overlap": 128,
                "temporal_size": 4096,
                "temporal_overlap": 8,
            },
        },
        "6": {"class_type": "UNETLoader", "inputs": {"unet_name": model, "weight_dtype": "default"}},
        "7": {"class_type": "SeedVR2Conditioning", "inputs": {"model": ["6", 0], "vae_conditioning": ["5", 0]}},
        "8": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["6", 0],
                "positive": ["7", 0],
                "negative": ["7", 1],
                "latent_image": ["5", 0],
                "seed": SEEDVR2_SEED,
                "steps": 1,
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "9": {
            "class_type": "VAEDecodeTiled",
            "inputs": {
                "samples": ["8", 0],
                "vae": ["4", 0],
                "tile_size": 512,
                "overlap": 128,
                "temporal_size": 4096,
                "temporal_overlap": 8,
            },
        },
        "10": {
            "class_type": "SeedVR2PostProcessing",
            "inputs": {"images": ["9", 0], "original_resized_images": ["2", 0], "color_correction_method": "none"},
        },
        "11": {"class_type": "SaveImage", "inputs": {"images": ["10", 0], "filename_prefix": "WeChatBot/seedvr2"}},
    }


# --------------------------------------------------------------------------- prompt polish
def _chat_context_text(context_messages: Iterable[dict[str, Any]] | None) -> str:
    rows: list[str] = []
    for item in list(context_messages or [])[-6:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "")
        content = str(item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            rows.append(f"{'用户' if role == 'user' else '助手'}：{content[:500]}")
    return "\n".join(rows)[-2500:]


def _clean_prompt_text(value: Any) -> str:
    text = str(value or "").strip()
    text = re.sub(r"^```(?:text|json)?\s*|\s*```$", "", text, flags=re.I).strip()
    text = re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", text).strip()
    text = re.sub(r"^(?:提示词|prompt|画面描述)\s*[:：]\s*", "", text, flags=re.I).strip().strip('"“”\'')
    text = re.sub(r"\s+", " ", text).strip(" ，,。；;")
    if len(text) > MAX_PROMPT_CHARS:
        text = text[:MAX_PROMPT_CHARS].rstrip(" ，,。；;")
    return text


def _parse_prompt_array(raw: Any, count: int) -> list[str]:
    """Parse Agent output (JSON array or plain lines) into clean prompts."""
    text = str(raw or "").strip()
    if not text:
        return []
    try:
        fenced = re.sub(r"^```(?:text|json)?\s*|\s*```$", "", text, flags=re.I).strip()
        data = json.loads(fenced)
        if isinstance(data, dict):
            data = data.get("prompts") or data.get("prompt") or data.get("items") or []
        if isinstance(data, list):
            out = []
            for item in data:
                if isinstance(item, dict):
                    val = item.get("prompt") or item.get("text") or item.get("description") or ""
                else:
                    val = item
                cleaned = _clean_prompt_text(val)
                if cleaned:
                    out.append(cleaned)
            if out:
                return out[:max(1, int(count))]
    except Exception:
        pass
    # 非 JSON：按行拆；单条纯文本回复保留整段
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) == 1 and int(count) <= 1:
        cleaned = _clean_prompt_text(lines[0])
        return [cleaned] if cleaned else []
    out = []
    for ln in lines:
        cleaned = _clean_prompt_text(ln)
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out[:max(1, int(count))]


def _ask_agent_for_prompts(
    user_content: str,
    *,
    count: int,
    role_prompt: str = "",
    timeout: float = 25.0,
    max_tokens: int = 900,
) -> list[str]:
    """Ask the configured chat Agent to write image prompts itself."""
    try:
        settings = get_model_settings("chat")
    except Exception:
        return []
    if not str(settings.get("api_key") or "").strip():
        return []
    from app import ai  # lazy import to avoid import cycles

    role = str(role_prompt or "").strip()
    system = ((role[:4000] + "\n\n") if role else "") + PROMPT_WRITER_RULES
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": str(user_content or "").strip()},
    ]
    try:
        reply = ai.chat_once(messages, settings, temperature=0.85, max_tokens=max_tokens, timeout=timeout, thinking=False)
    except Exception as exc:
        logger.warning("Agent 撰写图像提示词失败：%s", exc)
        return []
    return _parse_prompt_array(reply, count)


def enhance_prompt(
    request: str,
    context_messages: Iterable[dict[str, Any]] | None = None,
    *,
    orientation: str = "landscape",
    timeout: float = 25.0,
    role_prompt: str = "",
) -> tuple[str, bool]:
    """Let the chat Agent write a visual prompt from the request + context.

    Returns ``(prompt, enhanced)``.  Never raises: falls back to the cleaned
    request when no key is configured or the API fails.
    """
    request = str(request or "").strip()
    if not request or not enhance_prompt_enabled():
        return request, False
    context = _chat_context_text(context_messages)
    aspect = {"landscape": "横版 16:9", "portrait": "竖版 9:16", "square": "方形 1:1"}.get(orientation, "横版 16:9")
    user_lines = [
        f"用户请求：{request}",
        f"画幅：{aspect}",
        "只需要 1 张图，请输出恰好 1 条提示词。",
    ]
    if context:
        user_lines.append("最近对话（作为角色、外观、场景和氛围参考）：\n" + context)
    prompts = _ask_agent_for_prompts(
        "\n\n".join(user_lines), count=1, role_prompt=role_prompt, timeout=timeout, max_tokens=360,
    )
    if not prompts:
        return request, False
    cleaned = prompts[0]
    if len(cleaned) < 6:
        return request, False
    return cleaned, True


def author_photo_prompts(
    req: dict[str, Any] | None,
    *,
    request_text: str = "",
    context_messages: Iterable[dict[str, Any]] | None = None,
    role_prompt: str = "",
    timeout: float = 25.0,
) -> list[dict[str, Any]]:
    """Have the Agent write all photo prompts for a selfie/landscape request.

    No fixed persona look or preset scene list is used; if the model is not
    configured/unavailable, falls back to the user's own request text.
    """
    if not isinstance(req, dict):
        return []
    sc = max(0, int(req.get("selfie_count") or 0))
    lc = max(0, int(req.get("landscape_count") or 0))
    total = sc + lc
    if total <= 0:
        return []
    request_text = str(request_text or "").strip()
    context = _chat_context_text(context_messages)
    parts = sc and lc
    count_desc = []
    if sc:
        count_desc.append(f"{sc} 张自拍（竖版 9:16）")
    if lc:
        count_desc.append(f"{lc} 张风景（横版 16:9）")
    user_lines = [
        f"用户这次的消息/要求：{request_text or '按最近聊天里的要求发照片'}",
        "需要生成 " + "、".join(count_desc) + f"，共 {total} 张；按先自拍后风景的顺序输出恰好 {total} 条提示词。",
    ]
    if parts:
        user_lines.append("自拍和风景都要由你根据角色与场景分别写，保持人物外观前后一致。")
    if context:
        user_lines.append("最近对话（作为角色、外观、场景和氛围参考）：\n" + context)
    prompts = _ask_agent_for_prompts(
        "\n\n".join(user_lines), count=total, role_prompt=role_prompt, timeout=timeout, max_tokens=160 * total,
    )
    if not prompts:
        fallback = request_text or "根据角色设定和当前聊天场景自然地拍一张照片"
        prompts = [fallback] * total
    while len(prompts) < total:
        prompts.append(prompts[len(prompts) % max(1, len(prompts))])
    return build_photo_prompts(req, prompts[:total])


def should_enhance_prompt(prompt: str, raw_request: str = "") -> bool:
    if not enhance_prompt_enabled():
        return False
    combined = f"{prompt} {raw_request}"
    if len(prompt) < 80:
        return True
    if re.search(r"刚才|刚刚|现在|我们|这个|那个|上面|前面|聊的|场景|氛围|感觉", combined):
        return True
    return False


# --------------------------------------------------------------------------- generation
def _images_dir(workspace: Path) -> tuple[Path, Path]:
    ws = workspaces._require_workspace(workspace)
    images = workspaces.resolve_in_workspace(ws, "images")
    if images.exists() and not images.is_dir():
        raise ImageGenError("工作区中的 images 路径被同名文件占用")
    images.mkdir(parents=True, exist_ok=True)
    return ws, images


def _next_output_name(images_dir: Path, seed: int) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"画图_{stamp}_{int(seed) % 10000:04d}"
    candidate = images_dir / f"{base}.png"
    n = 2
    while candidate.exists():
        candidate = images_dir / f"{base}_{n}.png"
        n += 1
    return candidate


def generate_image(
    prompt: str,
    workspace: Path | str,
    *,
    orientation: str | None = None,
    seed: int | None = None,
    enhance: bool | None = None,
    context_messages: Iterable[dict[str, Any]] | None = None,
    request_text: str = "",
    role_prompt: str = "",
    on_stage: Callable[[str], None] | None = None,
    keep_source: bool = False,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Generate a 720P image and SeedVR2-upscale it to 2K in *workspace*.

    Returns a result dict with the saved PNG path (``path`` / ``rel_path``),
    dimensions, prompt, seed and timing.  Raises :class:`ImageGenError`.

    ``cancel_check`` is optional.  When it returns truthy the pipeline raises
    :class:`ImageGenCancelled` ("已取消") at the next safe point (before/after
    each stage and inside the polling loop) and stops waiting/downloading/
    upscaling.  Existing callers that omit it keep the exact old behavior.
    """
    _check_cancel(cancel_check)
    cfg = _cfg()
    if not image_generation_enabled(cfg):
        raise ImageGenError("图像生成已在设置中关闭。可在「设置 → 模型 → 图像生成」中开启。")
    raw_prompt = str(prompt or "").strip()
    if not raw_prompt:
        raise ImageGenError("想画什么？请告诉我画面描述，例如：/画图 一只橘猫在洒满阳光的窗台上睡觉。")
    request_text = str(request_text or raw_prompt)
    orientation = str(orientation or detect_orientation(request_text)).lower()
    if orientation not in ORIENTATIONS:
        orientation = "landscape"
    base_w, base_h = ORIENTATIONS[orientation]
    target_w, target_h = int(round(base_w * UPSCALE_FACTOR)), int(round(base_h * UPSCALE_FACTOR))
    base_url = comfy_base_url(cfg)
    z_model, s_model = _model_names(cfg)
    timeout = _stage_timeout(cfg)
    t_all = time.monotonic()
    stages: dict[str, float] = {}

    def stage(message: str) -> None:
        logger.info("imagegen stage: %s", message)
        if on_stage is not None:
            try:
                on_stage(message)
            except Exception:
                pass

    _check_cancel(cancel_check)
    # Fast local preflight (connectivity + models) before doing any work.
    pre = check_comfy(timeout=5.0)
    if not pre.get("ok"):
        raise ImageGenError(str(pre.get("error") or "本地 ComfyUI 不可用"))
    _check_cancel(cancel_check)

    # Optional DeepSeek polish of the visual prompt; fall back to raw text.
    final_prompt = raw_prompt
    if enhance is None:
        enhance = should_enhance_prompt(raw_prompt, request_text)
    enhanced = False
    if enhance:
        _check_cancel(cancel_check)
        stage("正在润色画面描述…")
        final_prompt, enhanced = enhance_prompt(
            raw_prompt,
            context_messages,
            orientation=orientation,
            role_prompt=role_prompt,
        )
        _check_cancel(cancel_check)

    # Ensure output location inside this chat's workspace.
    try:
        ws, images_dir = _images_dir(Path(workspace))
    except workspaces.WorkspaceError as exc:
        raise ImageGenError(str(exc)) from exc

    if seed is None:
        seed = random.randint(1, 2_000_000_000)
    try:
        seed = int(seed) % (2 ** 31)
    except Exception:
        seed = random.randint(1, 2_000_000_000)

    target = _next_output_name(images_dir, seed)
    if target.exists():
        raise ImageGenError("目标图片文件名冲突，请重试")
    rel_path = f"images/{target.name}"

    with tempfile.TemporaryDirectory(prefix="wechatbot_img_") as tmp:
        tmp_dir = Path(tmp)
        try:
            # --- stage 1: Z-Image-Turbo 720P ---
            _check_cancel(cancel_check)
            stage(f"正在用 Z-Image-Turbo 生成 {base_w}×{base_h}（720P）画面…")
            t0 = time.monotonic()
            z_wf = _zimage_workflow(final_prompt, base_w, base_h, seed, z_model)
            entry = _submit_and_wait(
                base_url, z_wf, timeout=timeout, label="Z-Image-Turbo 720P 生成",
                cancel_check=cancel_check,
            )
            _check_cancel(cancel_check)
            images = ((entry.get("outputs") or {}).get("10") or {}).get("images") or []
            if not images:
                raise ImageGenError("Z-Image-Turbo 没有返回图片输出")
            _check_cancel(cancel_check)
            src_bytes = _download_image(base_url, images[0])
            _check_cancel(cancel_check)
            src_path = tmp_dir / "source_720p.png"
            src_path.write_bytes(src_bytes)
            src_w, src_h = _save_png(tmp_dir / "source_check.png", src_bytes)
            stages["generate"] = round(time.monotonic() - t0, 2)
            logger.info("Z-Image 720P done: %sx%s %.1fs", src_w, src_h, stages["generate"])

            # --- stage 2: SeedVR2 7B -> 2K ---
            _check_cancel(cancel_check)
            stage(f"720P 已生成，正在用 SeedVR2 7B 超分到 {target_w}×{target_h}（2K）…")
            t1 = time.monotonic()
            input_name = _upload_image(base_url, src_path)
            _check_cancel(cancel_check)
            multiplier = UPSCALE_FACTOR
            s_wf = _seedvr2_workflow(input_name, multiplier, s_model)
            s_entry = _submit_and_wait(
                base_url, s_wf, timeout=timeout, label="SeedVR2 7B 2K 超分",
                cancel_check=cancel_check,
            )
            _check_cancel(cancel_check)
            s_images = ((s_entry.get("outputs") or {}).get("11") or {}).get("images") or []
            if not s_images:
                raise ImageGenError("SeedVR2 7B 没有返回超分图片")
            _check_cancel(cancel_check)
            out_bytes = _download_image(base_url, s_images[0])
            _check_cancel(cancel_check)
            out_w, out_h = _save_png(target, out_bytes)
            stages["upscale"] = round(time.monotonic() - t1, 2)
            logger.info("SeedVR2 2K done: %sx%s %.1fs -> %s", out_w, out_h, stages["upscale"], target)
            if keep_source:
                try:
                    source_dest = images_dir / f"{target.stem}_720p.png"
                    _save_png(source_dest, src_bytes)
                except Exception:
                    pass
        except ImageGenError:
            raise
        except Exception as exc:
            raise ImageGenError(f"图像生成失败：{exc}") from exc

    total = round(time.monotonic() - t_all, 2)
    stage("2K 图片已保存到工作区")
    return {
        "ok": True,
        "path": str(target),
        "rel_path": rel_path,
        "name": target.name,
        "size": target.stat().st_size,
        "width": out_w,
        "height": out_h,
        "source_width": src_w,
        "source_height": src_h,
        "orientation": orientation,
        "seed": seed,
        "prompt": final_prompt,
        "request": request_text,
        "enhanced": enhanced,
        "model": z_model,
        "upscaler": s_model,
        "elapsed": total,
        "stage_seconds": stages,
        "workspace": str(ws),
    }


def describe_result(result: dict[str, Any], *, caption: str = "") -> str:
    """Short chat caption for a generated image (no paths/backslashes)."""
    width = int(result.get("width") or 0)
    height = int(result.get("height") or 0)
    size = f"{width}×{height}" if width and height else "2K"
    text = caption.strip() if caption else "画好了，2K 图片发给你。"
    if size not in text:
        text = f"{text}（{size}）" if "2K" not in text else f"{text}（{size}）"
    return text
