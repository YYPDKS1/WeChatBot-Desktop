# -*- coding: utf-8 -*-
"""OpenAI-compatible model helpers used by the desktop app.

The WeChat bot keeps its own client (bot.py) because it reads config.py at
process start; this module powers the in-app test chat, prompt generator and
model connection checks.
"""
from __future__ import annotations

import base64
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    OpenAI,
    RateLimitError,
)

from app import paths
from app.config_store import (
    active_assistant_settings,
    active_online_settings,
    active_vision_settings,
    get_model_settings,
    load_config,
)
from app.deepseek import WEB_SEARCH_TOOL, deepseek_extra, uses_deepseek_features
from app import model_providers


class AIError(RuntimeError):
    """A user-facing error while talking to a model provider."""


PROMPT_GENERATOR_TEMPLATE = """
请严格按照以下格式生成提示词（仅参考以下格式，将...替换为合适的内容，不要输出其他多余内容）。
注意：仅在<# 输出示例>部分需要输出以\\进行分隔的短句，且不输出逗号和句号，其它部分应当正常输出。

# 任务
你需要扮演指定角色，根据角色的经历，模仿她的语气进行线上的日常对话。

# 角色
你将扮演...。

# 外表
...。

# 经历
...。

# 性格
...。

# 输出示例
...\\...\\...
...\\...

# 喜好
...。
""".strip()


def _friendly_error(exc: Exception) -> AIError:
    if isinstance(exc, AuthenticationError):
        return AIError("API Key 无效或没有权限，请在「设置 → 模型」中检查 API Key。")
    if isinstance(exc, RateLimitError):
        return AIError("API 请求过于频繁或额度不足，请稍后再试。")
    if isinstance(exc, APIConnectionError) or isinstance(exc, APITimeoutError):
        return AIError("无法连接到 API 服务，请检查网络和 API 地址是否正确。")
    if isinstance(exc, BadRequestError):
        detail = getattr(exc, "message", None) or str(exc)
        return AIError(f"API 请求参数有误：{detail[:220]}")
    if isinstance(exc, APIStatusError):
        detail = getattr(exc, "message", None) or str(exc)
        status = getattr(exc, "status_code", "?")
        return AIError(f"API 返回错误（HTTP {status}）：{detail[:220]}")
    return AIError(f"模型调用失败：{str(exc)[:240]}")


def _client(settings: dict[str, Any]) -> OpenAI:
    api_key = str(settings.get("api_key") or "").strip()
    base_url = str(settings.get("base_url") or "").strip()
    if not base_url:
        if not api_key:
            raise AIError("还没有配置 API Key，请先在「设置 → 模型」里填写。")
        raise AIError("还没有配置 API 地址，请先在「设置 → 模型」里填写。")
    if not api_key:
        # 本地部署（Ollama / LM Studio / vLLM / localhost）无需 API Key，用占位 Key 请求。
        if model_providers.is_key_optional_base(base_url):
            api_key = model_providers.NO_KEY_PLACEHOLDER
        else:
            raise AIError("还没有配置 API Key，请先在「设置 → 模型」里填写。")
    try:
        return OpenAI(base_url=base_url, api_key=api_key, timeout=60.0, max_retries=0)
    except Exception as exc:  # malformed URL etc.
        raise AIError(f"API 配置有误：{exc}") from exc


def strip_think(text: str) -> str:
    """Remove reasoning blocks some DeepSeek/R1 compatible endpoints emit."""
    text = text or ""
    if "</think>" in text:
        text = text.split("</think>", 1)[1]
    elif "think>" in text and text.lstrip().startswith("think>"):
        text = text.split("think>", 1)[1]
    return text.strip()


def chat_once(
    messages: list[dict[str, Any]],
    settings: dict[str, Any],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    timeout: float | None = None,
    tools: list[dict[str, Any]] | None = None,
    thinking: bool = False,
) -> str:
    """Send a non-streaming DeepSeek (OpenAI-compatible) chat completion.

    ``tools`` are DeepSeek server tools (deepseek_web_search / deepseek_read_url);
    for the official DeepSeek endpoint they are sent through ``extra_body`` along
    with the thinking switch (disabled by default for fast replies).
    """
    client = _client(settings)
    try:
        kwargs: dict[str, Any] = {
            "model": settings.get("model"),
            "messages": messages,
            "temperature": settings.get("temperature", 0.7) if temperature is None else temperature,
        }
        token_limit = settings.get("max_tokens") if max_tokens is None else max_tokens
        if token_limit:
            kwargs["max_tokens"] = int(token_limit)
        if timeout:
            kwargs["timeout"] = timeout
        extra = deepseek_extra(
            settings.get("base_url"), model=settings.get("model"), tools=tools,
            thinking=thinking, reasoning_effort=settings.get("reasoning_effort"),
        )
        if extra:
            kwargs["extra_body"] = extra
        completion = client.chat.completions.create(**kwargs)
        content = ""
        if completion.choices:
            content = completion.choices[0].message.content or ""
        return strip_think(content)
    except AIError:
        raise
    except Exception as exc:
        raise _friendly_error(exc) from exc


def stream_chat(
    messages: list[dict[str, Any]],
    settings: dict[str, Any],
    *,
    cancel_event: threading.Event | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> Iterator[str]:
    """Yield assistant text deltas.  Cancellation is cooperative per chunk."""
    client = _client(settings)
    stream = None
    try:
        kwargs: dict[str, Any] = {
            "model": settings.get("model"),
            "messages": messages,
            "temperature": settings.get("temperature", 0.7) if temperature is None else temperature,
            "stream": True,
        }
        token_limit = settings.get("max_tokens") if max_tokens is None else max_tokens
        if token_limit:
            kwargs["max_tokens"] = int(token_limit)
        extra = deepseek_extra(
            settings.get("base_url"), model=settings.get("model"), thinking=False,
            reasoning_effort=settings.get("reasoning_effort"),
        )
        if extra:
            kwargs["extra_body"] = extra
        stream = client.chat.completions.create(**kwargs)
        for chunk in stream:
            if cancel_event is not None and cancel_event.is_set():
                break
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            if delta is None:
                continue
            piece = getattr(delta, "content", None)
            if piece:
                yield piece
    except GeneratorExit:
        raise
    except Exception as exc:
        raise _friendly_error(exc) from exc
    finally:
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass


def load_prompt_text(prompt_name: str) -> str:
    from app.prompts import get_prompt_content

    try:
        return get_prompt_content(prompt_name)
    except Exception:
        return "你是一个乐于助人、说话自然的助手。"


def build_system_prompt(prompt_name: str | None, *, include_memory: bool = False) -> str:
    if prompt_name:
        text = load_prompt_text(prompt_name)
        if not include_memory:
            return text
        # Append the first matching core memory, if any.  Used by callers that
        # explicitly want the live bot context reproduced.
        try:
            from app.memory import format_core_memory_for_prompt, find_core_memory_for_prompt

            memory_file = find_core_memory_for_prompt(prompt_name)
            if memory_file:
                extra = format_core_memory_for_prompt(memory_file)
                if extra:
                    return text.rstrip() + "\n\n" + extra
        except Exception:
            pass
        return text
    return "你是一个乐于助人、说话自然的助手。"


def _vision_probe_messages() -> list[dict[str, Any]]:
    """A tiny real image input so the vision card test verifies image support."""
    prompt = "请只回复：连接正常"
    try:
        image_path = paths.resource_dir() / "assets" / "icon_256.png"
        if not image_path.exists():
            image_path = paths.resource_dir() / "assets" / "logo.svg"
        raw = image_path.read_bytes()
        mime = "image/png" if image_path.suffix.lower() == ".png" else "image/svg+xml"
        data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        return [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ]
    except Exception:
        return [{"role": "user", "content": prompt}]


def test_connection(group: str = "chat") -> tuple[bool, str]:
    """Run a tiny live request to verify a DeepSeek model card."""
    mapping = {
        "chat": get_model_settings("chat"),
        "assistant": get_model_settings("assistant"),
        "vision": get_model_settings("vision"),
        "online": get_model_settings("online"),
        "forum": get_model_settings("forum"),
    }
    if group == "assistant":
        cfg = load_config()
        if not cfg.get("ENABLE_ASSISTANT_MODEL"):
            return False, "辅助模型尚未启用，请先打开开关。"
        settings = active_assistant_settings()
    elif group == "vision":
        settings = active_vision_settings()
    elif group == "online":
        cfg = load_config()
        if not cfg.get("ENABLE_ONLINE_API"):
            return False, "联网搜索尚未启用，请先打开开关。"
        settings = active_online_settings()
    else:
        settings = mapping.get(group, mapping["chat"])
    try:
        if group == "vision":
            reply = chat_once(
                _vision_probe_messages(),
                settings,
                temperature=0.1,
                max_tokens=24,
                timeout=45,
            )
        elif group == "online":
            reply = chat_once(
                [{"role": "user", "content": "请使用联网搜索确认今天的大致日期，并只回复：连接正常"}],
                settings,
                temperature=0.1,
                max_tokens=24,
                timeout=45,
                tools=[dict(WEB_SEARCH_TOOL)],
            )
        else:
            reply = chat_once(
                [{"role": "user", "content": "请只回复：连接正常"}],
                settings,
                temperature=0.1,
                max_tokens=16,
                timeout=30,
            )
    except AIError as exc:
        return False, str(exc)
    if not reply:
        return False, "接口返回为空，请检查模型名称。"
    label = settings.get("model") or "未命名模型"
    extra = ""
    if uses_deepseek_features(settings.get("base_url"), settings.get("model")) and group == "online":
        extra = " · 已启用 DeepSeek 联网工具"
    return True, f"{model_providers.provider_label_for_base(settings.get('base_url'))} 连接成功 · {label}{extra} · 回复：{reply[:40]}"


def generate_prompt(user_request: str) -> str:
    """Generate a character prompt from a short natural-language request."""
    request = (user_request or "").strip()
    if not request:
        raise AIError("请先描述你想要的角色。")
    settings = get_model_settings("chat")
    messages = [{"role": "user", "content": request + "\n" + PROMPT_GENERATOR_TEMPLATE}]
    result = chat_once(messages, settings, temperature=0.8, max_tokens=5000, timeout=120)
    if not result:
        raise AIError("模型没有返回内容，请稍后重试。")
    return strip_think(result)


def generate_short_ai_text(prompt: str, *, group: str = "chat", temperature: float | None = None, max_tokens: int | None = None) -> str:
    """Generic helper used by forum/NPC code if it prefers the app settings."""
    settings = get_model_settings(group)
    return chat_once([{"role": "user", "content": prompt}], settings, temperature=temperature, max_tokens=max_tokens)
