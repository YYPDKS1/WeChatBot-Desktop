# -*- coding: utf-8 -*-
"""DeepSeek official API helpers.

DeepSeek's current official API (OpenAI-compatible) provides:

* ``deepseek-flash`` — multimodal text + image model with thinking mode,
  server-side web search and URL reading (recommended for every feature).
* ``deepseek-v4-pro`` — text-only model.

Server tools are declared as ``{"type": "deepseek_web_search"}`` and
``{"type": "deepseek_read_url"}``; thinking is controlled by the top-level
``thinking`` field (``{"type": "enabled"|"disabled"}``).  The OpenAI Python SDK
needs these fields in ``extra_body``.
"""
from __future__ import annotations

from typing import Any, Iterable
from urllib.parse import urlparse

OFFICIAL_BASE_URL = "https://api.deepseek.com"
FLASH_MODEL = "deepseek-flash"
PRO_MODEL = "deepseek-v4-pro"
DEFAULT_MODEL = FLASH_MODEL
DEFAULT_MODELS: tuple[str, ...] = (FLASH_MODEL, PRO_MODEL)
VISION_MODEL = FLASH_MODEL
TOOL_MODEL = FLASH_MODEL

WEB_SEARCH_TOOL: dict[str, str] = {"type": "deepseek_web_search"}
READ_URL_TOOL: dict[str, str] = {"type": "deepseek_read_url"}
SERVER_TOOL_TYPES: tuple[str, ...] = ("deepseek_web_search", "deepseek_read_url")

# 推理等级（4.10.0 设置页「推理等级」）：自动 / 关闭 / 低 / 中 / 高
REASONING_EFFORT_OPTIONS: tuple[str, ...] = ("自动", "关闭", "低", "中", "高")
DEFAULT_REASONING_EFFORT = "自动"
_REASONING_ALIASES: dict[str, str] = {
    "": "", "auto": "", "default": "", "自动": "", "默认": "",
    "off": "off", "none": "off", "disable": "off", "disabled": "off", "关闭": "off", "关": "off",
    "minimal": "low", "min": "low", "low": "low", "低": "low",
    "medium": "medium", "mid": "medium", "中": "medium", "中等": "medium",
    "high": "high", "高": "high",
}


def normalize_reasoning_effort(value: Any) -> str:
    """把配置值规范化为 ``""``（自动）/``off``/``low``/``medium``/``high``。"""
    text = str(value or "").strip().lower()
    return _REASONING_ALIASES.get(text, "")


def is_deepseek_base(base_url: Any) -> bool:
    """Return True when *base_url* points at DeepSeek's official API."""
    text = str(base_url or "").strip()
    if not text:
        return False
    try:
        host = (urlparse(text if "://" in text else f"https://{text}").hostname or "").lower()
    except Exception:
        return "api.deepseek.com" in text.lower()
    return host == "api.deepseek.com" or host.endswith(".deepseek.com")


def resolve_key(primary: Any, fallback: Any) -> str:
    """Use a card-specific key if present, otherwise share the chat DeepSeek key."""
    value = str(primary or "").strip()
    if value:
        return value
    return str(fallback or "").strip()


def resolve_base(primary: Any, fallback: Any) -> str:
    value = str(primary or "").strip()
    if value:
        return value
    return str(fallback or "").strip() or OFFICIAL_BASE_URL


def resolve_model(primary: Any, fallback: Any = DEFAULT_MODEL) -> str:
    value = str(primary or "").strip()
    if value:
        return value
    return str(fallback or "").strip() or DEFAULT_MODEL


def uses_deepseek_features(base_url: Any, model: Any = None) -> bool:
    """Whether DeepSeek-only request fields (thinking/tools) should be sent.

    Official DeepSeek URLs always qualify.  A DeepSeek model id (e.g.
    ``deepseek-flash``) served through a local mock or proxy also qualifies,
    which keeps tests and self-hosted DeepSeek-compatible gateways working.
    """
    if is_deepseek_base(base_url):
        return True
    model_text = str(model or "").strip().lower()
    # 第三方网关里的命名空间模型（如 siliconflow 的 deepseek-ai/DeepSeek-V3、openrouter 的
    # deepseek/deepseek-chat）不是 DeepSeek 官方接口，不能给它们发 thinking / 服务端工具字段。
    return model_text.startswith("deepseek") and "/" not in model_text


def server_tools(*, web_search: bool = False, read_url: bool = False) -> list[dict[str, str]]:
    """Build the server-tool declaration list for a web-enabled request."""
    tools: list[dict[str, str]] = []
    if web_search:
        tools.append(dict(WEB_SEARCH_TOOL))
    if read_url:
        tools.append(dict(READ_URL_TOOL))
    return tools


def deepseek_extra(
    base_url: Any,
    *,
    model: Any = None,
    tools: Iterable[dict[str, Any]] | None = None,
    thinking: bool = False,
    reasoning_effort: Any = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the ``extra_body`` payload for DeepSeek official / OpenAI-compatible endpoints.

    * DeepSeek 官方/DeepSeek 模型：发送 ``thinking``（``enabled``/``disabled``）与
      服务端工具；``reasoning_effort`` 为关闭→disabled，低/中/高→enabled，自动→沿用
      调用方的 ``thinking``（默认关闭）。
    * 其他 OpenAI 兼容服务商：``reasoning_effort`` 为低/中/高→发送同名顶层字段
      （``low``/``medium``/``high``），关闭→``none``，自动→不发送（保留服务商默认）。
    """
    body: dict[str, Any] = {}
    effort = normalize_reasoning_effort(reasoning_effort)
    if uses_deepseek_features(base_url, model):
        enabled = bool(thinking) or effort in ("low", "medium", "high")
        if effort == "off":
            enabled = False
        body["thinking"] = {"type": "enabled" if enabled else "disabled"}
        tool_list = [dict(t) for t in (tools or []) if isinstance(t, dict)]
        if tool_list:
            body["tools"] = tool_list
    elif effort in ("low", "medium", "high"):
        body["reasoning_effort"] = effort
    elif effort == "off":
        body["reasoning_effort"] = "none"
    if extra:
        body.update(extra)
    return body


def has_server_tools(tools: Iterable[dict[str, Any]] | None) -> bool:
    return any(
        isinstance(t, dict) and str(t.get("type", "")) in SERVER_TOOL_TYPES
        for t in (tools or [])
    )
