# -*- coding: utf-8 -*-
"""论坛 NPC 人设配置与 NPC 评论生成（原生桌面端后端）。

从旧版 ``config_editor.py`` 的 NPC 相关函数移植而来：

* 配置文件：``<data>/forum_data/npc_config.json``，结构为
  ``{"selected_npcs": [...], "npc_settings": {name: {language_style,
  relationship, example_output, other_settings}}}``（兼容旧版字段，保存时会
  清理不再使用的 ``model_type``）。
* AI 调用统一走 :func:`app.forum._chat_completion`（本模块的
  :func:`_chat_completion` 是薄封装，测试也可直接 patch 这里）。
* 每个被选中的 NPC 独立以 60% 概率回复（可用 ``reply_probability`` 覆盖），
  AI 失败时使用旧版内置的备用回复模板，保证帖子仍能生成评论。
* 评论时间戳为“当前时间 + 2~120 分钟”的随机延迟（旧版行为）。
"""
from __future__ import annotations

import logging
import random
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping

from app import forum, paths

logger = logging.getLogger(__name__)

DEFAULT_NPC_SETTINGS: dict[str, str] = {
    "language_style": "casual",
    "relationship": "friend",
    "example_output": "",
    "other_settings": "",
}

LANGUAGE_STYLES = ("formal", "casual", "friendly", "professional", "humorous", "serious")
RELATIONSHIPS = ("friend", "colleague", "family", "stranger", "mentor", "student")

STYLE_DESCRIPTIONS = {
    "formal": "正式、礼貌、得体",
    "casual": "随意、轻松、日常",
    "friendly": "友好、温暖、亲切",
    "professional": "专业、严谨、有见地",
    "humorous": "幽默、有趣、轻松",
    "serious": "严肃、认真、深思熟虑",
}

RELATIONSHIP_DESCRIPTIONS = {
    "friend": "朋友关系，可以开玩笑、分享感受",
    "colleague": "同事关系，保持专业但友好",
    "family": "家人关系，关心、温暖、支持",
    "stranger": "陌生人关系，礼貌、适度",
    "mentor": "导师关系，给予指导、鼓励和建议",
    "student": "学生关系，学习、请教、尊重",
}

MAX_NPCS = 20
MAX_NPC_NAME_LENGTH = 40
MAX_NPC_TEXT_LENGTH = 2000
DEFAULT_REPLY_PROBABILITY = 0.6

_NPC_LOCK = threading.RLock()


def npc_config_path() -> Path:
    """返回 ``<data>/forum_data/npc_config.json`` 的路径（不创建文件）。"""
    return paths.forum_data_dir() / "npc_config.json"


# ---------------------------------------------------------------------------
# 配置读写
# ---------------------------------------------------------------------------
def _validate_npc_name(name: Any, *, label: str = "NPC 名称") -> str:
    if not isinstance(name, str):
        raise ValueError(f"{label}必须是文本")
    text = name.strip()
    if not text:
        raise ValueError(f"{label}不能为空")
    if len(text) > MAX_NPC_NAME_LENGTH:
        raise ValueError(f"{label}不能超过 {MAX_NPC_NAME_LENGTH} 个字符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError(f"{label}不能包含控制字符")
    return text


def normalize_npc_settings(settings: Any) -> dict[str, Any]:
    """容错规范化单个 NPC 的设置（用于读取旧数据/直接调用）。

    缺失或非法的 ``language_style`` / ``relationship`` 回退到默认值；未知字段
    原样保留；``model_type`` 被移除。保存时请走 :func:`save_npc_config`，
    那里会严格校验并抛出中文 ``ValueError``。
    """
    result: dict[str, Any] = dict(DEFAULT_NPC_SETTINGS)
    if isinstance(settings, Mapping):
        result.update(settings)
    result.pop("model_type", None)
    style = result.get("language_style")
    result["language_style"] = style if isinstance(style, str) and style in LANGUAGE_STYLES else "casual"
    relationship = result.get("relationship")
    result["relationship"] = (
        relationship if isinstance(relationship, str) and relationship in RELATIONSHIPS else "friend"
    )
    for key in ("example_output", "other_settings"):
        value = result.get(key)
        result[key] = "" if value is None else str(value).strip()
    return result


def _clean_npc_settings_for_save(name: str, settings: Any) -> dict[str, Any]:
    if not isinstance(settings, Mapping):
        raise ValueError(f"NPC「{name}」的设置格式错误，应为对象")
    cleaned: dict[str, Any] = dict(settings)
    cleaned.pop("model_type", None)

    style = cleaned.get("language_style", "casual")
    if not isinstance(style, str) or style not in LANGUAGE_STYLES:
        raise ValueError(
            f"NPC「{name}」的语言风格无效，可选值：" + "、".join(LANGUAGE_STYLES)
        )
    relationship = cleaned.get("relationship", "friend")
    if not isinstance(relationship, str) or relationship not in RELATIONSHIPS:
        raise ValueError(
            f"NPC「{name}」的关系类型无效，可选值：" + "、".join(RELATIONSHIPS)
        )
    cleaned["language_style"] = style
    cleaned["relationship"] = relationship

    for key, label in (("example_output", "示例输出"), ("other_settings", "其他设置")):
        value = cleaned.get(key, "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise ValueError(f"NPC「{name}」的{label}必须是文本")
        value = value.strip()
        if len(value) > MAX_NPC_TEXT_LENGTH:
            raise ValueError(f"NPC「{name}」的{label}不能超过 {MAX_NPC_TEXT_LENGTH} 字")
        cleaned[key] = value
    return cleaned


def _normalize_npc_config(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    source: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    selected: list[str] = []
    raw_selected = source.get("selected_npcs")
    if isinstance(raw_selected, (list, tuple)):
        seen: set[str] = set()
        for item in raw_selected:
            if not isinstance(item, str):
                continue
            name = item.strip()
            if not name or name in seen:
                continue
            seen.add(name)
            selected.append(name)

    settings_out: dict[str, Any] = {}
    raw_settings = source.get("npc_settings")
    if isinstance(raw_settings, Mapping):
        for key, value in raw_settings.items():
            if not isinstance(key, str):
                continue
            name = key.strip()
            if not name:
                continue
            settings_out[name] = normalize_npc_settings(value)
    for name in selected:
        settings_out.setdefault(name, dict(DEFAULT_NPC_SETTINGS))

    result: dict[str, Any] = dict(source)
    result["selected_npcs"] = selected
    result["npc_settings"] = settings_out
    return result


def get_npc_settings() -> dict[str, Any]:
    """读取 NPC 配置并保证结构完整。

    总是返回 ``{'selected_npcs': [...], 'npc_settings': {...}}``（保留额外顶层
    字段）。文件不存在返回空配置；文件损坏时备份为 ``npc_config.json.corrupt-*``
    后返回空配置。为每个选中的 NPC 补齐默认设置，并清理 ``model_type``。
    """
    path = npc_config_path()
    with _NPC_LOCK:
        raw = forum._read_json_dict(path)
    if raw is None:
        return {"selected_npcs": [], "npc_settings": {}}
    return _normalize_npc_config(raw)


def load_npc_config() -> dict[str, Any]:
    """旧函数名兼容；等价于 :func:`get_npc_settings`（不会返回 None）。"""
    return get_npc_settings()


def save_npc_config(data: Mapping[str, Any]) -> dict[str, Any]:
    """校验并保存 NPC 配置（与现有配置合并），返回保存后的完整配置。

    ``data`` 可只包含 ``selected_npcs`` 或 ``npc_settings`` 之一（旧版合并语义）：

    * ``selected_npcs``：NPC 名称列表，自动去空白、去重校验、最多 20 个；
    * ``npc_settings``：``{NPC 名称: {language_style, relationship,
      example_output, other_settings, ...}}``；非法风格/关系会抛 ``ValueError``；
    * 选中的 NPC 若没有设置，会自动补默认设置；未选中的 NPC 设置会保留；
    * 空 dict 或缺少两个键的数据视为无效输入。
    """
    if not isinstance(data, Mapping):
        raise ValueError("NPC 配置数据格式错误，应为对象")
    if "selected_npcs" not in data and "npc_settings" not in data:
        raise ValueError("NPC 配置数据缺少 selected_npcs 或 npc_settings")

    with _NPC_LOCK:
        existing = get_npc_settings()
        selected = list(existing["selected_npcs"])
        settings_map: dict[str, Any] = {
            name: dict(value) for name, value in existing["npc_settings"].items()
        }

        if "selected_npcs" in data:
            raw_selected = data["selected_npcs"]
            if not isinstance(raw_selected, (list, tuple)):
                raise ValueError("selected_npcs 必须是 NPC 名称列表")
            if len(raw_selected) > MAX_NPCS:
                raise ValueError(f"最多只能配置 {MAX_NPCS} 个 NPC")
            selected = []
            seen: set[str] = set()
            for item in raw_selected:
                name = _validate_npc_name(item)
                if name in seen:
                    raise ValueError(f"NPC 名称重复：{name}")
                seen.add(name)
                selected.append(name)

        if "npc_settings" in data:
            raw_settings = data["npc_settings"]
            if not isinstance(raw_settings, Mapping):
                raise ValueError("npc_settings 必须是对象（NPC 名称 -> 设置）")
            for key, value in raw_settings.items():
                name = _validate_npc_name(key)
                settings_map[name] = _clean_npc_settings_for_save(name, value)

        if len(selected) > MAX_NPCS:
            raise ValueError(f"最多只能配置 {MAX_NPCS} 个 NPC")
        for name in selected:
            settings_map.setdefault(name, dict(DEFAULT_NPC_SETTINGS))

        result: dict[str, Any] = dict(existing)
        result["selected_npcs"] = selected
        result["npc_settings"] = settings_map
        forum._atomic_write_json(npc_config_path(), result)
        return result


def save_npc_settings(data: Mapping[str, Any]) -> dict[str, Any]:
    """旧接口名兼容，等价于 :func:`save_npc_config`。"""
    return save_npc_config(data)


# ---------------------------------------------------------------------------
# AI 回复生成
# ---------------------------------------------------------------------------
def _chat_completion(prompt: str, **kwargs: Any) -> str:
    """AI 调用接缝：委托给 :func:`app.forum._chat_completion`。

    因此 patch ``app.forum._chat_completion`` 或 ``app.npc._chat_completion``
    都能拦截 NPC 的 AI 调用。
    """
    return forum._chat_completion(prompt, **kwargs)


def _clean_npc_reply(raw: str) -> str:
    text = ("" if raw is None else str(raw)).strip()
    text = re.sub(r"^(?:NPC\s*回复|回复)\s*[:：]\s*", "", text, flags=re.IGNORECASE)
    text = text.replace("\\", "\n")
    text = text.strip().strip('"\'“”‘’')
    text = text.strip()
    if len(text) > 200:
        text = text[:200].strip()
    return text


def _build_npc_prompt(
    npc_name: str, npc_settings: Mapping[str, Any], post_content: str, character_name: str
) -> str:
    language_style = str(npc_settings.get("language_style", "casual"))
    relationship = str(npc_settings.get("relationship", "friend"))
    example_output = str(npc_settings.get("example_output", "") or "")
    other_settings = str(npc_settings.get("other_settings", "") or "")
    style_text = STYLE_DESCRIPTIONS.get(language_style, "随意、轻松、日常")
    relationship_text = RELATIONSHIP_DESCRIPTIONS.get(relationship, "朋友关系，可以开玩笑、分享感受")
    return f"""
你是一个名为"{npc_name}"的NPC，正在回复"{character_name}"的社交动态。

NPC设定：
- 语言风格：{style_text}
- 与{character_name}的关系：{relationship_text}
- 示例回复风格：{example_output if example_output else '根据语言风格和关系自然回复'}
- 其他要求：{other_settings if other_settings else '无特殊要求'}

{character_name}的动态内容：
{post_content}

请根据你的NPC设定，生成一条符合你性格和关系的回复。要求：
1. 回复要自然、真实，符合你的语言风格
2. 体现你与{character_name}的关系
3. 回复长度适中,20字以内
4. 可以表达共鸣、关心、建议等情感
5. 不要过于复杂或冗长
6. 此次输出按一句或者一段话，正常标点符号，不需要加反斜线
7. 如果人物比较活泼，可以适当根据氛围加入emoji如😥🤣👂👍👎👊👏👌

直接输出回复内容，不需要引号或其他格式。
"""


_FALLBACK_TEMPLATES: dict[str, dict[str, list[str]]] = {
    "formal": {
        "friend": ["确实如此", "我理解你的感受", "说得很有道理"],
        "colleague": ["这个观点不错", "值得思考", "有见地"],
        "family": ["我支持你", "相信你能行", "为你感到骄傲"],
        "stranger": ["很有意思", "谢谢分享", "学到了"],
        "mentor": ["很好的想法", "继续努力", "保持这种状态"],
        "student": ["学到了", "谢谢指导", "我会努力的"],
    },
    "casual": {
        "friend": ["哈哈哈哈哈", "这个我懂", "真实", "好可爱wwww"],
        "colleague": ["赞同", "同感+1", "确实如此", "支持"],
        "family": ["加油鸭", "支持！", "理解理解", "这就是你"],
        "stranger": ["有意思", "谢谢分享", "学到了", "不错"],
        "mentor": ["很好", "继续", "保持", "不错"],
        "student": ["谢谢", "学到了", "好的", "明白"],
    },
    "friendly": {
        "friend": ["好可爱wwww", "理解理解", "加油鸭", "支持！"],
        "colleague": ["赞同", "同感+1", "确实如此", "支持"],
        "family": ["我支持你", "相信你能行", "为你感到骄傲"],
        "stranger": ["很有意思", "谢谢分享", "学到了"],
        "mentor": ["很好的想法", "继续努力", "保持这种状态"],
        "student": ["学到了", "谢谢指导", "我会努力的"],
    },
}


def generate_fallback_reply(
    npc_name: str,
    language_style: str,
    relationship: str,
    *,
    rng: random.Random | None = None,
) -> str:
    """当 AI 不可用/失败时使用的备用回复（沿用旧版模板）。"""
    random_source = rng if rng is not None else random
    try:
        templates = _FALLBACK_TEMPLATES.get(language_style, _FALLBACK_TEMPLATES["casual"])
        choices = templates.get(relationship) or templates.get("friend") or ["赞同"]
        return random_source.choice(choices)
    except Exception as exc:  # pragma: no cover - 防御
        logger.warning("生成备用 NPC 回复失败: %s", exc)
        return "赞同"


def generate_smart_npc_reply(
    npc_name: str,
    npc_settings: Mapping[str, Any],
    post_content: str,
    character_name: str,
    *,
    rng: random.Random | None = None,
) -> str:
    """根据 NPC 设定与动态内容，调用 AI 生成一条 NPC 回复。

    AI 不可用、调用失败或返回内容过短（≤3 字）时回退到
    :func:`generate_fallback_reply`；不会因 AI 错误抛出异常。
    参数不合法（空 NPC 名/空动态内容）时抛 ``ValueError``。
    """
    npc = _validate_npc_name(npc_name)
    character = forum.validate_character_name(character_name)
    if not isinstance(post_content, str) or not post_content.strip():
        raise ValueError("动态内容不能为空")
    content = post_content.strip()
    settings = normalize_npc_settings(npc_settings)
    language_style = settings["language_style"]
    relationship = settings["relationship"]
    prompt = _build_npc_prompt(npc, settings, content, character)

    try:
        forum_settings = forum.active_forum_settings()
        max_tokens = min(
            forum._to_nonneg_int(forum_settings.get("max_tokens"), 2000) or 2000, 120
        )
        raw = _chat_completion(
            prompt,
            settings=forum_settings,
            timeout=30,
            max_tokens=max_tokens,
            thinking=False,
        )
    except forum.AIUnavailableError as exc:
        logger.info("NPC 回复未调用 AI（%s），使用备用回复", exc)
        return generate_fallback_reply(npc, language_style, relationship, rng=rng)
    except Exception as exc:
        logger.warning("生成智能 NPC 回复失败，使用备用回复: %s", exc)
        return generate_fallback_reply(npc, language_style, relationship, rng=rng)

    reply = _clean_npc_reply(raw)
    if len(reply) > 3:
        return reply
    return generate_fallback_reply(npc, language_style, relationship, rng=rng)


def _validate_probability(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("回复概率必须在 0 到 1 之间")
    try:
        probability = float(value)
    except (TypeError, ValueError):
        raise ValueError("回复概率必须在 0 到 1 之间")
    if probability != probability or probability < 0 or probability > 1:
        raise ValueError("回复概率必须在 0 到 1 之间")
    return probability


def generate_configured_npc_comments(
    configured_npcs: list[dict[str, Any]],
    post_content: str,
    character_name: str,
    *,
    reply_probability: float = DEFAULT_REPLY_PROBABILITY,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """为给定 NPC 列表逐个生成评论（串行；每个 NPC 独立概率判定）。

    ``configured_npcs`` 形如 ``[{'name': '小明', 'settings': {...}}, ...]``。
    每条评论包含 ``{id, npc_name, content, timestamp, author: 'npc'}``；
    ``timestamp`` 为当前时间 + 2~120 分钟随机延迟（旧版行为），
    ``id`` 在本次生成批次内唯一（写入帖子时由论坛层再去重）。
    """
    if not isinstance(configured_npcs, (list, tuple)):
        raise ValueError("NPC 列表格式错误")
    probability = _validate_probability(reply_probability)
    character = forum.validate_character_name(character_name)
    if not isinstance(post_content, str) or not post_content.strip():
        raise ValueError("动态内容不能为空")
    content = post_content.strip()
    random_source = rng if rng is not None else random

    comments: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    for index, npc in enumerate(configured_npcs):
        if not isinstance(npc, Mapping):
            continue
        npc_name = _validate_npc_name(npc.get("name"))
        npc_settings = normalize_npc_settings(npc.get("settings"))
        if random_source.random() >= probability:
            continue
        text = generate_smart_npc_reply(
            npc_name, npc_settings, content, character, rng=random_source
        )
        if not text:
            continue
        delay_minutes = random_source.randint(2, 120)
        comment_time = datetime.now() + timedelta(minutes=delay_minutes)
        base_id = f"comment_{int(time.time() * 1000)}_{index}"
        comment_id = forum._unique_id(base_id, used_ids)
        used_ids.add(comment_id)
        comments.append(
            {
                "id": comment_id,
                "npc_name": npc_name,
                "content": text,
                "timestamp": comment_time.strftime("%Y-%m-%d %H:%M:%S"),
                "author": "npc",
            }
        )
    return comments


def generate_npc_comments(
    character_name: str,
    post_content: str,
    *,
    reply_probability: float | None = None,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """按当前 NPC 配置为一条动态生成 NPC 评论（旧版 ``generate_npc_comments``）。

    * 未配置任何 NPC 时返回 ``[]``；
    * 每个选中的 NPC 独立按 60% 概率回复（``reply_probability`` 可覆盖，测试可传 1.0）；
    * 不要求角色 prompt 存在（旧版也未使用角色设定生成 NPC 评论）；
    * 角色名/动态内容不合法时抛 ``ValueError``。
    """
    name = forum.validate_character_name(character_name)
    if not isinstance(post_content, str) or not post_content.strip():
        raise ValueError("动态内容不能为空")
    probability = (
        DEFAULT_REPLY_PROBABILITY
        if reply_probability is None
        else _validate_probability(reply_probability)
    )
    config = get_npc_settings()
    compiled: list[dict[str, Any]] = []
    for npc_name in config["selected_npcs"]:
        compiled.append(
            {
                "name": npc_name,
                "settings": config["npc_settings"].get(npc_name, dict(DEFAULT_NPC_SETTINGS)),
            }
        )
    if not compiled:
        return []
    return generate_configured_npc_comments(
        compiled,
        post_content,
        name,
        reply_probability=probability,
        rng=rng,
    )


__all__ = [
    "DEFAULT_NPC_SETTINGS",
    "LANGUAGE_STYLES",
    "RELATIONSHIPS",
    "STYLE_DESCRIPTIONS",
    "RELATIONSHIP_DESCRIPTIONS",
    "MAX_NPCS",
    "MAX_NPC_NAME_LENGTH",
    "MAX_NPC_TEXT_LENGTH",
    "DEFAULT_REPLY_PROBABILITY",
    "npc_config_path",
    "normalize_npc_settings",
    "get_npc_settings",
    "load_npc_config",
    "save_npc_config",
    "save_npc_settings",
    "generate_fallback_reply",
    "generate_smart_npc_reply",
    "generate_configured_npc_comments",
    "generate_npc_comments",
]
