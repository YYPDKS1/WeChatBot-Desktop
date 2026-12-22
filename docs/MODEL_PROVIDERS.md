# 模型接入：多服务商 · 自定义 API · 自动获取模型列表 · 测试连接（4.10.0）

v4.10.0 起，「设置 → 模型」里的每张模型卡片（对话 / 辅助 / 视觉 / 联网 / 论坛）都不再限定 DeepSeek 官方：
所有卡片底层都走标准的 OpenAI 兼容接口（`OpenAI(base_url=..., api_key=...)`），只要服务商提供
`/chat/completions`（以及可选的 `/models`），就可以在「服务商」下拉里选中并接入；其他任何兼容接口
选「自定义 API（高级）」即可。

## 1. 服务商预设（`app/model_providers.py` → `PROVIDERS`）

| # | id | 界面名称 | 默认 API 地址 | 说明 |
| --- | --- | --- | --- | --- |
| 1 | `deepseek` | DeepSeek 官方（推荐） | `https://api.deepseek.com` | 默认；支持 thinking、`deepseek_web_search` / `deepseek_read_url` 服务端工具与图片理解 |
| 2 | `openai` | OpenAI | `https://api.openai.com/v1` | gpt-4o / gpt-4o-mini / gpt-4.1 / gpt-4.1-mini / o4-mini |
| 3 | `moonshot` | 月之暗面 Kimi（Moonshot） | `https://api.moonshot.cn/v1` | kimi-latest / moonshot-v1-* |
| 4 | `zhipu` | 智谱 GLM（BigModel） | `https://open.bigmodel.cn/api/paas/v4` | glm-4-plus / glm-4-air / glm-4-flash / glm-4v-plus |
| 5 | `dashscope` | 阿里云百炼 · 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | qwen-plus / qwen-max / qwen-turbo / qwen-vl-* |
| 6 | `siliconflow` | 硅基流动 SiliconFlow | `https://api.siliconflow.cn/v1` | deepseek-ai/DeepSeek-V3、Qwen/* 等 |
| 7 | `openrouter` | OpenRouter | `https://openrouter.ai/api/v1` | deepseek/deepseek-chat、openai/gpt-4o、anthropic/claude-3.5-sonnet、google/gemini-* |
| 8 | `volcengine` | 火山方舟 · 豆包（Ark） | `https://ark.cn-beijing.volces.com/api/v3` | 也可填推理接入点 ID（`ep-...`）当模型名 |
| 9 | `qianfan` | 百度千帆（文心 ERNIE） | `https://qianfan.baidubce.com/v2` | ernie-4.0-8k / ernie-3.5-8k / ernie-speed-128k |
| 10 | `hunyuan` | 腾讯混元 | `https://api.hunyuan.cloud.tencent.com/v1` | hunyuan-turbos-latest / hunyuan-large / hunyuan-standard |
| 11 | `minimax` | MiniMax | `https://api.minimax.chat/v1` | MiniMax-Text-01 / abab6.5s-chat |
| 12 | `stepfun` | 阶跃星辰 StepFun | `https://api.stepfun.com/v1` | step-2-16k / step-1-32k / step-1-8k |
| 13 | `groq` | Groq | `https://api.groq.com/openai/v1` | llama-3.3-70b-versatile / llama-3.1-8b-instant |
| 14 | `together` | Together AI | `https://api.together.xyz/v1` | meta-llama/Llama-3.3-70B-Instruct-Turbo 等 |
| 15 | `fireworks` | Fireworks AI | `https://api.fireworks.ai/inference/v1` | accounts/fireworks/models/... |
| 16 | `xai` | xAI Grok | `https://api.x.ai/v1` | grok-3 / grok-2-latest / grok-beta |
| 17 | `gemini` | Google Gemini（OpenAI 兼容） | `https://generativelanguage.googleapis.com/v1beta/openai` | gemini-2.0-flash / gemini-1.5-pro / gemini-1.5-flash |
| 18 | `ollama` | Ollama 本地（OpenAI 兼容） | `http://127.0.0.1:11434/v1` | `key_optional`：本地模型无需 API Key，模型名填本机已拉取的（如 `qwen2.5:7b`） |
| 19 | `lmstudio` | LM Studio 本地 | `http://127.0.0.1:1234/v1` | `key_optional`：先在 LM Studio 加载模型并启动本地服务 |
| 20 | `vllm` | vLLM / 本地部署（OpenAI 兼容） | `http://127.0.0.1:8000/v1` | `key_optional`：vLLM、SGLang、Xinference 等自建服务 |
| 21 | `custom` | 自定义 API（高级） | （空，自行填写） | 任意 OpenAI 兼容接口：代理、中转站、自建网关 |

- 预设字段：`id` / `label` / `base_url` / `models`（没联网获取列表时的候选模型）/ 可选 `note`（界面提示）/ `key_optional`。
- `PROVIDERS` 同时从 `app/config_schema.py` 导出（`from app.config_schema import PROVIDERS`），旧代码与测试仍可用。
- 辅助函数：
  - `provider_by_id(id)`（返回副本）、`provider_models(id)`（候选模型，去重保序）、`provider_is_key_optional(id)`；
  - `normalize_base_url(url)`（去空白与末尾 `/`）；
  - `detect_provider(base_url)`：`*.deepseek.com` → `deepseek`；与某预设地址相同（容忍少写/多写 `/v1`）→ 该预设；其余 → `custom`；空地址 → `custom`；
  - `provider_label_for_base(base_url)`：「测试连接」等提示里的简短服务商名（`DeepSeek` / `OpenAI` / `月之暗面 Kimi` / `Ollama 本地` / `自定义 API`）；
  - `is_local_base(url)` / `is_key_optional_base(url)`：本地格式部署（Ollama 11434 / LM Studio 1234 / vLLM 8000 端口，或对应预设）允许空 API Key。

## 2. 自动获取模型列表（`fetch_models`）

```python
from app import model_providers
models = model_providers.fetch_models("https://api.openai.com/v1", "sk-...")
# → ['gpt-4o', 'gpt-4o-mini', ...]（排序、去重）
```

- 请求 `GET {base_url}/models`（OpenAI SDK `client.models.list()`，超时 20 秒、不自动重试）。
- 只有域名的地址（例如自定义 API 填了 `https://my-gateway.example.com`）在 `/models` 返回 404 时会自动回退再试
  `/models` → `/v1/models`（`candidate_bases(url)` / `models_endpoint(url)`）。
- 空 Key 的本地服务（Ollama / LM Studio / vLLM 等）用占位 Key `sk-no-key-required` 请求。
- 失败抛 `ModelListError`，消息是可直接展示的中文原因（`friendly_fetch_error`）：

| 情况 | 提示 |
| --- | --- |
| 空地址 | 请先填写 API 地址（或选择服务商），再获取模型列表。 |
| HTTP 401 | API Key 无效或没有权限（HTTP 401），请检查 API Key 是否正确。 |
| HTTP 403 | 该 API Key 没有权限访问模型列表（HTTP 403），请检查账号权限。 |
| HTTP 404（无回退可用） | 该服务商不支持自动获取模型列表（/models 返回 404），请手动填写模型名称。 |
| HTTP 429 | 请求过于频繁或额度不足（HTTP 429），请稍后再试。 |
| 超时 / 连接失败 | 获取模型列表超时… / 无法连接到 {地址}，请检查网络与 API 地址是否正确。 |
| 其他 HTTP 错误 | 获取模型列表失败（HTTP xxx）：… |

## 3. 设置页交互（`ui/pages/settings_page.py`）

- **服务商下拉**（`self._provider_combos[group_id]`）：列出全部 21 个预设；切换时 `_on_preset_changed` 自动填入该服务商的
  API 地址（`_base_edits[group_id]`）、把「模型」下拉换成新服务商的候选模型（DeepSeek 官方仍按卡片限制：
  视觉 / 联网只用 `deepseek-flash`；本地部署预设暂无候选时先清空，等「获取模型列表」或手动输入），并提示该服务商的 `note`。
- **获取模型列表按钮**（`self._fetch_buttons[group_id]`，位于服务商下拉下方，每个模型卡片一个）：
  - 用当前表单里的 API 地址与 API Key（`_effective_base` / `_effective_key`，与「测试连接」一致）在后台线程调用
    `model_providers.fetch_models`；运行中按钮变「获取中…」并显示旋转图标；
  - 成功：`_finish_fetch_models(group_id, base, models)` 缓存 `_fetched_models[group_id] = (规范化地址, [模型…])`，
    刷新「模型」下拉（当前模型在新列表里就保留，否则自动选中第一个可用模型），并在按钮旁提示
    「已获取 N 个模型，已填入「模型」下拉框，可展开选择或直接输入。」；
  - 失败：卡片内显示中文原因（如「请先填写 API Key，再获取模型列表（本地部署的 Ollama / LM Studio 等可留空）。」）；
  - 改了 API 地址或切换服务商后，旧的获取结果自动作废（按地址缓存，不会把 A 服务的模型套到 B 服务）。
- **测试连接按钮**（已有，4.10.0 增强）：先自动保存当前修改，再调用 `ai.test_connection(group)`；成功提示按 API 地址显示服务商名，
  如 `DeepSeek 连接成功 · deepseek-flash · 回复：…`、`Ollama 本地 连接成功 · qwen2.5:7b · 回复：…`、
  `自定义 API 连接成功 · …`；缺 Key 时（非本地部署）提示对应服务商需要填写 API Key。
- 「服务商」下拉与「获取模型列表」属于**普通 / 专家**模式可见（小白模式仍只保留对话模型的 Key 与模型）；
  `app/settings_modes.py` 里 `EXTRA_WIDGET_MIN_MODE["model_preset"] = "普通"`，设置页注册 `model_preset:{group_id}` 的层级为「普通」。

## 4. 运行时（免 Key 本地服务商）

- `app/ai.py::_client`：API 地址为空先报「还没有配置 API Key…」/「还没有配置 API 地址…」；地址是本机部署（`is_key_optional_base`）时
  允许空 Key，用 `sk-no-key-required` 占位；远程服务商仍要求填写 Key。
- `app/wechat_agent.py` / `app/workspace_agent.py` / `app/forum.py`：同样允许本地部署服务商空 Key；缺 Key 报错文案带服务商提示
  （仍包含 “DeepSeek API Key” 便于旧文案兼容）。
- `app/deepseek.py::uses_deepseek_features`：只对 DeepSeek 官方地址或“官方风格”模型名（`deepseek-flash` 等、不含 `/`）启用
  `thinking` / 服务端工具字段；第三方网关的命名空间模型（`deepseek-ai/DeepSeek-V3`、`deepseek/deepseek-chat`）不再发送这些字段，
  避免网关返回 400。
- `bot.py` 的客户端构造本来就允许空 Key（占位 `sk-not-configured`），因此本地 Ollama 等直接可用。

## 5. 测试

`tests/test_model_providers.py`（23 项，本地 `http.server` / `MockDeepSeekServer`，不联网）：

- 预设表：id 唯一、顺序（DeepSeek 第一、自定义最后）、21 个预设、每家都有 label 与 http(s) 地址、本地部署 `key_optional`、`provider_by_id` 返回副本、`provider_models`；
- `detect_provider`（含 `/v1` 容忍、`*.deepseek.com`、本地端口、未知地址 → 自定义）、`provider_label_for_base`、`is_key_optional_base`；
- `uses_deepseek_features` 不再把第三方命名空间模型当官方；
- `models_endpoint` / `candidate_bases`；
- `fetch_models`：MockDeepSeekServer 成功、发送 `Authorization: Bearer`、排序去重、404 回退 `/v1/models`、空 Key 占位 Key、
  401 / 403 / 500 中文原因、空列表、空地址、连接被拒；404 无回退；
- `ai._client` 远程要求 Key / 本地免 Key、`ai.chat_once` 零 Key 调本地（11434 端口）、`ai.test_connection` 在 Ollama 地址下成功并显示
  `Ollama 本地 连接成功`；
- 设置页（offscreen Qt）：下拉列出全部预设、切换服务商改地址与候选模型、切到 Ollama 清空模型并可保存、
  「获取模型列表」校验（无 Key / 无地址）、后台获取成功回填下拉与状态、`model_preset` 在普通模式可见 / 小白模式隐藏。

## 6. 历史

- 4.10.0：新增多服务商预设、自定义 API、自动获取模型列表与按服务商名提示的连接测试；本地部署免 API Key。
- 4.10.1：对话模型卡片新增「推理等级」（`REASONING_EFFORT`：自动 / 关闭 / 低 / 中 / 高，默认自动，普通 / 专家模式可见）。DeepSeek 官方 / DeepSeek 模型映射为 `thinking` 开启或关闭；其他 OpenAI 兼容服务商发送 `reasoning_effort`（`low` / `medium` / `high`，关闭为 `none`，自动不发送）；主对话、全局 Agent、工作区 Agent 与测试连接均已透传。