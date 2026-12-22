# -*- coding: utf-8 -*-
"""多服务商预设 + 模型列表自动获取（4.10.0）。

所有模型卡片都走 OpenAI 兼容接口（``OpenAI(base_url=..., api_key=...)``），只要服务商
提供 OpenAI 兼容的 ``/chat/completions`` 就能接入：

* ``PROVIDERS``：已知服务商预设（``id`` / ``label`` / ``base_url`` / ``models``，可选
  ``key_optional`` / ``note``）。第一项是 DeepSeek 官方（默认），最后一项是
  「自定义 API（高级）」（自行填写地址、Key 与模型名）。
* ``detect_provider(base_url)``：按 API 地址识别服务商 id（任何 ``*.deepseek.com`` 都算
  DeepSeek 官方；其余按预设地址匹配，带不带 ``/v1`` 后缀都能认出来；都不匹配算自定义）。
* ``provider_by_id`` / ``provider_label_for_base``：读取预设与简短的展示名。
* ``fetch_models(base_url, api_key)``：调用服务商的 ``GET /models`` 自动获取模型列表
  （只有域名的自定义地址在 404 时回退 ``/v1/models``），失败抛 :class:`ModelListError`
  （中文原因）。

本模块不依赖 Qt；``openai`` 仅在真正联网获取模型列表时才导入。
"""
from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import urlparse

from app.deepseek import DEFAULT_MODELS, FLASH_MODEL, OFFICIAL_BASE_URL, PRO_MODEL

MODELS_TIMEOUT = 20.0
NO_KEY_PLACEHOLDER = "sk-no-key-required"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
# 常见本地部署默认端口：Ollama 11434 / LM Studio 1234 / vLLM 8000（换成这些端口的本机地址同样免 Key）
_LOCAL_PORTS = {11434, 1234, 8000}

# --------------------------------------------------------------------------- 服务商预设
# 说明：
# * base_url 一律填 OpenAI SDK 的 base_url（含 /v1 等版本前缀，与各服务商文档一致）；
# * models 是「没联网获取列表时的候选模型」，点「获取模型列表」会从 GET /models 拉最新列表；
# * key_optional=True 的本地部署（Ollama / LM Studio / vLLM）可以不填 API Key。
PROVIDERS: tuple[dict[str, Any], ...] = (
    {
        "id": "deepseek",
        "label": "DeepSeek 官方（推荐）",
        "base_url": OFFICIAL_BASE_URL,
        "models": tuple(DEFAULT_MODELS),
        "note": "支持 thinking、deepseek_web_search / deepseek_read_url 服务端工具与图片理解",
    },
    {
        "id": "openai",
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "models": ("gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini", "o4-mini"),
        "note": "OpenAI 官方接口（支持视觉与函数调用）",
    },
    {
        "id": "moonshot",
        "label": "月之暗面 Kimi（Moonshot）",
        "base_url": "https://api.moonshot.cn/v1",
        "models": ("kimi-latest", "moonshot-v1-8k", "moonshot-v1-32k", "moonshot-v1-128k"),
    },
    {
        "id": "zhipu",
        "label": "智谱 GLM（BigModel）",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ("glm-4-plus", "glm-4-air", "glm-4-flash", "glm-4v-plus"),
    },
    {
        "id": "dashscope",
        "label": "阿里云百炼 · 通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ("qwen-plus", "qwen-max", "qwen-turbo", "qwen-vl-plus", "qwen-vl-max"),
    },
    {
        "id": "siliconflow",
        "label": "硅基流动 SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "models": ("deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct", "THUDM/glm-4-9b-chat"),
    },
    {
        "id": "openrouter",
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "models": ("deepseek/deepseek-chat", "openai/gpt-4o", "anthropic/claude-3.5-sonnet", "google/gemini-2.0-flash-001"),
    },
    {
        "id": "volcengine",
        "label": "火山方舟 · 豆包（Ark）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "models": ("doubao-1-5-pro-32k-250115", "doubao-pro-32k", "doubao-lite-4k"),
        "note": "也可以填控制台创建的推理接入点 ID（ep-...）作为模型名",
    },
    {
        "id": "qianfan",
        "label": "百度千帆（文心 ERNIE）",
        "base_url": "https://qianfan.baidubce.com/v2",
        "models": ("ernie-4.0-8k", "ernie-3.5-8k", "ernie-speed-128k"),
    },
    {
        "id": "hunyuan",
        "label": "腾讯混元",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "models": ("hunyuan-turbos-latest", "hunyuan-large", "hunyuan-standard"),
    },
    {
        "id": "minimax",
        "label": "MiniMax",
        "base_url": "https://api.minimax.chat/v1",
        "models": ("MiniMax-Text-01", "abab6.5s-chat"),
    },
    {
        "id": "stepfun",
        "label": "阶跃星辰 StepFun",
        "base_url": "https://api.stepfun.com/v1",
        "models": ("step-2-16k", "step-1-32k", "step-1-8k"),
    },
    {
        "id": "groq",
        "label": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "models": ("llama-3.3-70b-versatile", "llama-3.1-8b-instant"),
    },
    {
        "id": "together",
        "label": "Together AI",
        "base_url": "https://api.together.xyz/v1",
        "models": ("meta-llama/Llama-3.3-70B-Instruct-Turbo", "Qwen/Qwen2.5-72B-Instruct-Turbo"),
    },
    {
        "id": "fireworks",
        "label": "Fireworks AI",
        "base_url": "https://api.fireworks.ai/inference/v1",
        "models": ("accounts/fireworks/models/llama-v3p1-70b-instruct",),
    },
    {
        "id": "xai",
        "label": "xAI Grok",
        "base_url": "https://api.x.ai/v1",
        "models": ("grok-3", "grok-2-latest", "grok-beta"),
    },
    {
        "id": "gemini",
        "label": "Google Gemini（OpenAI 兼容）",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "models": ("gemini-2.0-flash", "gemini-1.5-pro", "gemini-1.5-flash"),
    },
    {
        "id": "ollama",
        "label": "Ollama 本地（OpenAI 兼容）",
        "base_url": "http://127.0.0.1:11434/v1",
        "models": (),
        "key_optional": True,
        "note": "本地模型无需 API Key；模型名填本机已拉取的模型（如 qwen2.5:7b），点「获取模型列表」可自动读取",
    },
    {
        "id": "lmstudio",
        "label": "LM Studio 本地",
        "base_url": "http://127.0.0.1:1234/v1",
        "models": (),
        "key_optional": True,
        "note": "本地模型无需 API Key；先在 LM Studio 里加载模型并启动本地服务",
    },
    {
        "id": "vllm",
        "label": "vLLM / 本地部署（OpenAI 兼容）",
        "base_url": "http://127.0.0.1:8000/v1",
        "models": (),
        "key_optional": True,
        "note": "适用于 vLLM、SGLang、Xinference 等自建 OpenAI 兼容服务",
    },
    {
        "id": "custom",
        "label": "自定义 API（高级）",
        "base_url": "",
        "models": (),
        "note": "任何 OpenAI 兼容接口：自行填写 API 地址、API Key 与模型名",
    },
)

_PROVIDER_BY_ID: dict[str, dict[str, Any]] = {str(p.get("id")): p for p in PROVIDERS}


# --------------------------------------------------------------------------- 预设查询 / 识别
def provider_by_id(provider_id: Any) -> dict[str, Any] | None:
    """按 id 取服务商预设（返回副本）；找不到返回 None。"""
    key = str(provider_id or "").strip().lower()
    preset = _PROVIDER_BY_ID.get(key)
    return dict(preset) if preset is not None else None


def normalize_base_url(base_url: Any) -> str:
    """去掉首尾空白与末尾的 ``/``，其余原样保留。"""
    return str(base_url or "").strip().rstrip("/")


def _path_of(url: str) -> str:
    try:
        text = url if "://" in url else "https://" + url
        return (urlparse(text).path or "").strip("/")
    except Exception:
        return ""


def detect_provider(base_url: Any) -> str:
    """按 API 地址识别服务商 id。

    * 空地址或 ``api.deepseek.com`` → DeepSeek 官方（``deepseek``）；
    * 与某个预设的 ``base_url`` 相同（忽略大小写与末尾 ``/``；对带版本前缀的地址还容忍少写/多写 ``/v1``）→ 该预设 id；
    * 其余 → ``custom``。
    """
    from app.deepseek import is_deepseek_base

    text = normalize_base_url(base_url)
    if not text:
        return "custom"
    if is_deepseek_base(text):
        return "deepseek"
    lowered = text.lower()
    for preset in PROVIDERS:
        pid = str(preset.get("id") or "")
        if pid == "custom":
            continue
        pbase = normalize_base_url(preset.get("base_url")).lower()
        if pbase and pbase == lowered:
            return pid
    # 容忍版本前缀写法差异：如 https://api.moonshot.cn 与 https://api.moonshot.cn/v1
    for preset in PROVIDERS:
        pid = str(preset.get("id") or "")
        if pid in ("", "custom"):
            continue
        pbase = normalize_base_url(preset.get("base_url")).lower()
        if not pbase:
            continue
        stripped = pbase[:-3] if pbase.endswith("/v1") else ""
        if stripped and stripped == lowered:
            return pid
        if not pbase.endswith("/v1") and _path_of(pbase) == "" and pbase + "/v1" == lowered:
            return pid
    return "custom"


def provider_label_for_base(base_url: Any) -> str:
    """给「测试连接」等提示用的简短服务商名（如 DeepSeek / OpenAI / 自定义 API）。"""
    pid = detect_provider(base_url)
    if pid == "deepseek":
        return "DeepSeek"
    preset = provider_by_id(pid)
    if preset is None or pid == "custom":
        return "自定义 API"
    label = str(preset.get("label") or pid)
    for sep in ("（", "("):
        if sep in label:
            label = label.split(sep, 1)[0]
    return label.strip() or pid


def provider_models(provider_id: Any) -> list[str]:
    """预设里的候选模型（去重保序）。"""
    preset = provider_by_id(provider_id) or {}
    out: list[str] = []
    for model in preset.get("models") or ():
        text = str(model).strip()
        if text and text not in out:
            out.append(text)
    return out


def provider_is_key_optional(provider_id: Any) -> bool:
    preset = provider_by_id(provider_id) or {}
    return bool(preset.get("key_optional"))


def is_local_base(base_url: Any) -> bool:
    """API 地址是否指向本机常见本地部署端口（Ollama 11434 / LM Studio 1234 / vLLM 8000）。"""
    text = normalize_base_url(base_url)
    if not text:
        return False
    try:
        parsed = urlparse(text if "://" in text else "http://" + text)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except Exception:
        return False
    if port is None:
        port = 443 if text.lower().startswith("https://") else 80
    return host in _LOCAL_HOSTS and int(port) in _LOCAL_PORTS


def is_key_optional_base(base_url: Any) -> bool:
    """该 API 地址是否允许空 API Key（本地部署预设或任意本机地址）。"""
    return provider_is_key_optional(detect_provider(base_url)) or is_local_base(base_url)


# --------------------------------------------------------------------------- 自动获取模型列表
class ModelListError(RuntimeError):
    """获取模型列表失败（消息为可直接展示的中文原因）。"""


def candidate_bases(base_url: Any) -> list[str]:
    """``GET {base}/models`` 依次尝试的 base_url 列表。

    自定义地址只写了域名/端口（没有路径）时，部分网关把接口挂在 ``/v1`` 下，
    因此 404 时回退再试 ``{base}/v1``。
    """
    base = normalize_base_url(base_url)
    if not base:
        return []
    out = [base]
    if _path_of(base) == "":
        out.append(base + "/v1")
    return out


def models_endpoint(base_url: Any) -> str:
    """首选模型列表地址（``{base}/models``）。"""
    base = normalize_base_url(base_url)
    return f"{base}/models" if base else ""


def friendly_fetch_error(exc: Exception, base_url: Any = "") -> str:
    """把 SDK / 网络异常翻译成中文提示。"""
    name = type(exc).__name__
    status = getattr(exc, "status_code", None)
    detail = str(getattr(exc, "message", None) or exc or "").strip()
    if "AuthenticationError" in name or status == 401:
        return "API Key 无效或没有权限（HTTP 401），请检查 API Key 是否正确。"
    if "PermissionDenied" in name or status == 403:
        return "该 API Key 没有权限访问模型列表（HTTP 403），请检查账号权限。"
    if "NotFound" in name or status == 404:
        return "该服务商不支持自动获取模型列表（/models 返回 404），请手动填写模型名称。"
    if "RateLimit" in name or status == 429:
        return "请求过于频繁或额度不足（HTTP 429），请稍后再试。"
    if "Timeout" in name or isinstance(exc, TimeoutError):
        return "获取模型列表超时，请检查网络或 API 地址后重试。"
    if "Connection" in name or isinstance(exc, ConnectionError):
        host = str(base_url or "API 地址")
        return f"无法连接到 {host}，请检查网络与 API 地址是否正确。"
    if status:
        return f"获取模型列表失败（HTTP {status}）：{detail[:180]}"
    return f"获取模型列表失败：{detail[:200] or name}"


def fetch_models(
    base_url: Any,
    api_key: Any = "",
    *,
    timeout: float = MODELS_TIMEOUT,
    extra_headers: Mapping[str, str] | None = None,
) -> list[str]:
    """调用 ``GET {base_url}/models`` 自动获取模型 id 列表（排序、去重）。

    本地部署服务商（Ollama / LM Studio / vLLM 等）允许空 API Key（用占位 Key 请求）。
    失败时抛 :class:`ModelListError`。
    """
    candidate_list = candidate_bases(base_url)
    if not candidate_list:
        raise ModelListError("请先填写 API 地址（或选择服务商），再获取模型列表。")
    key = str(api_key or "").strip() or NO_KEY_PLACEHOLDER
    try:
        from openai import OpenAI
    except Exception as exc:  # pragma: no cover - openai is a hard dependency in this app
        raise ModelListError("缺少 openai 依赖，无法获取模型列表。") from exc
    headers = dict(extra_headers) if extra_headers else None
    last_exc: Exception | None = None
    base = normalize_base_url(base_url)
    for index, candidate in enumerate(candidate_list):
        try:
            client = OpenAI(base_url=candidate, api_key=key, timeout=timeout, max_retries=0, default_headers=headers)
            page = client.models.list()
            ids: list[str] = []
            seen: set[str] = set()
            for item in list(getattr(page, "data", None) or []):
                model_id = str(getattr(item, "id", "") or "").strip()
                if model_id and model_id not in seen:
                    seen.add(model_id)
                    ids.append(model_id)
            ids.sort(key=str.lower)
            return ids
        except Exception as exc:  # noqa: BLE001 - 统一转成中文原因
            last_exc = exc
            status = getattr(exc, "status_code", None)
            if status == 404 and index + 1 < len(candidate_list):
                continue
            raise ModelListError(friendly_fetch_error(exc, base)) from exc
    raise ModelListError(friendly_fetch_error(last_exc, base)) from last_exc  # pragma: no cover