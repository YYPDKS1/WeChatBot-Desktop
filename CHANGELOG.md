# 更新日志 / CHANGELOG

本文件记录了WeChatBot_WXAUTO_SE相对于原始KouriChat项目的主要修改历史。

## 重要说明
- 本项目基于KouriChat项目进行了大量修改和重构
- 由于修改范围广泛且深入，无法精确标注每处修改的具体日期
- 所有修改均在2025年期间完成，遵循GPL-3.0许可证

## v4.10.2 (2026年12月22日)
- **全局 Agent 全面放开，不再限制**：移除监听列表发送白名单（任意联系人或群都能发文字 / 语音 / 图片、打语音电话；`list_chats` 默认列出全部最近会话，`_resolve_target` 支持在整个微信通讯录与群聊里精确 / 模糊匹配）；移除 12 次发送、40 次工具调用、8 轮上限，`DEFAULT_MAX_ROUNDS=0` 由模型自己决定何时结束。请仅在本人有权控制的账号上使用，并在设置中谨慎开启自动接听/自动通过好友等高影响能力。
- **朋友圈完全交给 Agent 自己判断**：说「纯文本朋友圈 / 不要带图片」时不再被硬编码成「发九宫格」；`post_moment` 新增 `count=0`（纯文字）与 `fresh=true`（全部重新生成、不复用旧图），`_select_moments_assets(reuse_existing=False)` 忽略旧照片，不再自动把单图升级为九宫格；旧 `_handle_global_brain_action` 识别到朋友圈请求后转交全局 Agent。
- **模型「推理等级」**：`REASONING_EFFORT`（自动 / 关闭 / 低 / 中 / 高，默认自动，设置 → 模型 → 对话模型卡片可见）；DeepSeek 官方映射为 `thinking` 开关，其他 OpenAI 兼容服务商发送 `reasoning_effort`（low / medium / high；关闭为 none；自动不发送）；主对话、AI 助手、全局 Agent、工作区 Agent 均已带入。
- **图像提示词交给 Agent 自己写**：移除固定自拍外貌（`PHOTO_LOOK`）与 12 个预设场景模板、`AUTO_IMAGE_SYSTEM_PROMPT`；`AI_IMAGE_HINT` 要求接入模型结合角色设定、聊天上下文与之前照片自己写 `[画图: ...]` 提示词；新增 `author_photo_prompts()` 让对话模型按数量一次输出全部照片提示词（自拍竖版在前、风景横版在后），`build_photo_prompts(req, prompts)` 只做槽位组装不再生成固定模板；`/画图`、自然语言画图、AI `[画图]` 标记、照片/九宫格、朋友圈补拍与全局 Agent `send_image(prompt=...)` 全部使用 Agent 写出的提示词（后两者不再二次润色）；无 Key/失败时回退用户原话。设置文案更新为「由接入模型写画面提示词」。
- **4.10.1 修复保留**：朋友圈「没有找到可见范围弹层」——先滚动编辑窗把「谁可以看」滚进可视区再点，UIA 未命中时只按 OCR 可见文字点击；9 图 + 115 字长文案 dry-run 公开/仅自己可见均通过（草稿丢弃）。
- **测试**：新增/更新 `tests/test_photo_requests.py`（Agent 提示词槽位、动态撰写与回退、不套固定模板）与 `tests/test_wechat_agent.py`（`send_image` 提示词由模型自写）；全量 **503 项通过**；另验证任意联系人/群、无发送/工具/轮数上限、`count=0` 纯文字、`fresh=true` 全重新生成、推理等级请求透传。
- 4.10.0 的全局 Agent、设置三模式、多服务商 / 自动获取模型列表、音色预设全部保留；版本 4.10.2。

## v4.10.1 (2026年12月22日)
- **修复朋友圈「没有找到可见范围弹层」**：正文多行或多图时「谁可以看」被滚出编辑窗可视内容区，UIA 坐标为未裁剪逻辑坐标导致点击落空；`wxbot.py` 新增可视区矩形/中心校验、逐格滚轮与 `_moment_wait_privacy_layer`；先滚进可视区再点，UIA 未命中时只按 OCR 可见文字点击（不再盲点）；追加图片前也先滚动；弹层类名变化时接受含「私密」单选项的顶层弹层。
- 验证：`tests/test_moments_privacy.py` 13 项；真实微信 9 图 + 115 字长文案 dry-run；版本 4.10.1。

## v4.10.0 (2026年12月22日)
- **全局 Agent：像真人一样用微信**
  - 新增 `app/wechat_agent.py`：DeepSeek function calling 全局 Agent，12 个工具 `list_chats` / `get_chat_history` / `find_contact` / `send_message` / `send_voice` / `send_image` / `post_moment` / `get_moments` / `get_moment_interactions` / `start_voice_call` / `accept_friend_requests` / `remember_fact`；`WeChatGateway` 包装微信读写：任意联系人或群都能发送（不再有监听列表白名单，也没有发送次数 / 工具调用次数 / 轮数上限，`DEFAULT_MAX_ROUNDS=0` 由模型自己决定何时结束）；`post_moment` 支持 `count=0` 纯文字与 `fresh=true` 重新生成不复用旧图。
  - 两种触发入口：① 显式命令 `/全局`、`/全局任务`、`/全局助手`、`/agent`、`/wechat`、`/转告`、`/转达`、`/传话`（`parse_global_command`）与自然语言启发式 `is_global_request`（转告动词 / 监听名 + 目标动词 / 话题词；短纯数字名按边界匹配）；② 常规聊天的 system prompt 注入 `wechat_agent.global_agent_hint()`，模型在回复开头单独一行写 `[全局: 任务]`（兼容 `【全局：…】` / `[全局任务: …]` / `[转告: …]` / `[global: …]`）时由 `split_global_marker` 解析执行。
  - `bot.py` 集成：`_handle_wechat_agent_message`（在 `_handle_global_brain_action` 之前接住转告 / 全局请求）、`_run_wechat_agent_task`（执行 + 摘要回发 + 写上下文与全局大脑）、`_wechat_agent_gateway`（回调 `send_voice` → `voice.send_voice_text`、`generate_image` → `imagegen.generate_image`、`remember` → 全局记忆、`publish_moment` → `_wechat_agent_post_moment` 复用九宫格与朋友圈发布流程）；`process_user_messages` 解析 `[全局: …]` 标记（先发正文，再执行任务，并把摘要写回上下文）；记忆片段回复里的标记只清理不执行。
  - 图片是否发送、语音是否发送由模型自己决定（`send_image` 可传 `prompt` 生成新图、传 `image` 发工作区已有图片、都不传发最近一张图；`send_voice` 用当前音色与 Breeze 设置）。
- **声音模块：音色风格预设**
  - `app/voice.py` 新增 `VOICE_PRESETS`（7 个：温柔御姐 / 清甜少女 / 元气活力 / 知性女主播 / 清冷疏离 / 温暖男声 / 清朗少年，均含 `id` / `label` / `desc` / `instruction` / `cfg_scale=2.5`）与 `voice_preset_by_id()` / `voice_preset_labels()`。
  - `ui/pages/settings_page.py` 语音卡片内新增「音色风格预设（点一下即可套用）」按钮行：点击即填入 `BREEZE_VOICE_INSTRUCTION` 并把 `BREEZE_CFG_SCALE` 设为 2.5，状态栏提示已套用，可继续修改，点「保存设置」生效。
- **设置页：小白 / 普通 / 专家三种设置模式**
  - 新增纯逻辑模块 `app/settings_modes.py`：`MODES` / `DEFAULT_MODE='普通'` / `normalize_mode`（含别名）/ `mode_rank` / `mode_at_least` / `FIELD_MIN_MODE`（小白 24 个核心字段、专家 45 个技术参数，其余默认普通）/ `MODEL_CARD_MIN_MODE` / `GROUP_CARD_MIN_MODE` / `EXTRA_WIDGET_MIN_MODE` / `field_visible` / `model_card_visible` / `group_card_visible` / `extra_visible` / `shows_advanced` / `visible_field_keys` / `mode_summary` / `check_consistency`。
  - `app/config_schema.py` 新增 `SETTINGS_MODE`（`select`，选项 小白 / 普通 / 专家，默认 普通，`group='system'`）；设置页顶部新增「设置模式」切换条（三个互斥按钮 + 模式说明 + 保存提示），`_apply_settings_mode()` 按模式显隐字段、模型卡片、分组卡片与面板（生图卡片、自定义音色面板、工作区、备份恢复、恢复默认设置等；模型卡片的「服务商」下拉与「获取模型列表」属普通 / 专家模式）；专家模式自动展开全部「高级选项」；切换只改显示不改配置，保存后记住。
- **模型接入：多服务商 · 自定义 API · 自动获取模型列表 · 测试连接**
  - 新增 `app/model_providers.py`：`PROVIDERS` 21 个服务商预设——DeepSeek 官方（默认）、OpenAI、月之暗面 Kimi、智谱 GLM、阿里云百炼通义千问、硅基流动、OpenRouter、火山方舟豆包、百度千帆、腾讯混元、MiniMax、StepFun、Groq、Together、Fireworks、xAI Grok、Google Gemini（OpenAI 兼容），本机部署的 Ollama / LM Studio / vLLM（`key_optional=True`，免 API Key），以及最后的「自定义 API（高级）」（任意 OpenAI 兼容接口）；提供 `provider_by_id` / `provider_models` / `provider_is_key_optional` / `normalize_base_url` / `detect_provider`（`*.deepseek.com` → DeepSeek，预设地址容忍少写/多写 `/v1`，其余 → 自定义）/ `provider_label_for_base` / `is_key_optional_base`。
  - `fetch_models(base_url, api_key)`：调用 `{base_url}/models` 自动获取模型列表（去重 + 排序；只有域名的自定义地址 404 时自动回退 `/v1/models`；本地服务空 Key 用占位 Key），失败抛 `ModelListError`——401 / 403 / 404 / 429 / 超时 / 连接失败等都有中文原因（`friendly_fetch_error`）。
  - 设置 → 模型：每张卡片「服务商」下拉列出全部预设（普通 / 专家模式显示），切换即自动填好 API 地址并换上新服务商的候选模型（DeepSeek 官方仍按卡片限制：视觉 / 联网只用 `deepseek-flash`；本地部署预设暂无候选时先清空）；新增「获取模型列表」按钮（`_on_fetch_models_clicked` / `_finish_fetch_models`），后台线程请求 `/models`，成功后把模型填入「模型」下拉框（当前模型不在列表里就自动选第一个）并提示「已获取 N 个模型」；失败在卡片内显示中文原因；改地址 / 切服务商后旧结果自动作废。
  - 「测试连接」按 API 地址显示服务商名：`DeepSeek 连接成功 · …`、`Ollama 本地 连接成功 · …`、`自定义 API 连接成功 · …`；缺 Key 时提示对应服务商需填写 API Key。
  - `app/ai.py`、`app/wechat_agent.py`、`app/workspace_agent.py`、`app/forum.py`：本地部署服务商（Ollama 11434 / LM Studio 1234 / vLLM 8000 端口或对应预设）允许空 API Key，用占位 Key 请求；远程服务商仍需填写 Key。
  - `app/deepseek.py`：`uses_deepseek_features` 不再把第三方命名空间模型（`deepseek-ai/DeepSeek-V3`、`deepseek/deepseek-chat`）当作 DeepSeek 官方接口，避免向第三方网关发送 `thinking` / 服务端工具字段。
- **修复朋友圈发布「没有找到可见范围弹层」**：正文多行或多张图时，「谁可以看」会被滚出朋友圈编辑窗的可视内容区（`qt_scrollarea_viewport`），而 UIA 返回的 `BoundingRectangle` 仍是未裁剪的逻辑坐标——点击落空，且落点就贴着固定的「发表 / 取消」按钮（有误发风险）。`wxbot.py` 新增 `_moment_editor_viewport`（读取滚动内容区矩形）、`_moment_center_in_viewport`（校验落点是否在可视区内）、`_moment_wheel_editor`（逐格 `mouse_event(MOUSEEVENTF_WHEEL)` 滚轮；实测 `pyautogui.scroll` 在 Qt 自绘窗里 6 格只滚 5px）、`_moment_scroll_into_view`（把控件滚进可视区后再返回可点中心）与 `_moment_wait_privacy_layer`；`_moment_set_privacy` 改为先滚动把「谁可以看」带进可视区再点、UIA 未命中时只按 OCR 可见文字点击（删除原来的盲坐标补点），重试前重新定位；`_moment_add_image_in_editor` 追加图片前也先把「添加图片」滚进可视区；`_moment_find_privacy` 在弹层类名变化时也接受含「私密」单选项的顶层弹层。
- 测试：新增 `tests/test_wechat_agent.py`（命令 / 标记 / 启发式正负例、网关读写工具、任意联系人 / 群、纯文字与重新生成朋友圈、21 轮 42 次发送 / 工具调用无上限、无 Key 报错、`bot.py` 静态接线）、`tests/test_settings_modes.py`（10 项：三模式逻辑、字段 / 卡片 / 面板可见性、`VOICE_PRESETS` 校验、`SETTINGS_MODE` 存取与非法值校验、offscreen 界面切换与音色预设按钮）与 `tests/test_model_providers.py`（23 项：21 个服务商预设、`detect_provider` / `provider_label_for_base` / `is_key_optional_base`、`fetch_models` 成功 / 排序去重 / 404 回退 `/v1/models` / 401・403・500 / 空列表 / 连接失败 / 本地免 Key、`ai._client` 与 `ai.chat_once`・`ai.test_connection` 免 Key 本地服务商、offscreen 设置页服务商切换 / 获取模型列表校验 / 后台获取回填 / 模式可见性）与 `tests/test_moments_privacy.py`（13 项：可视区中心判定、滚动进可视区、可见范围点击 / 无弹层时不盲点 / OCR 兜底、弹层类名兜底、追加图片前滚进可视区）；全量 496 项通过（2026-12-22）。
- 文档：新增 `docs/GLOBAL_AGENT.md`、`docs/SETTINGS_MODES.md`、`docs/MODEL_PROVIDERS.md`；更新 `docs/VOICE.md`、`readme.md`、`使用说明.md`、`CHANGELOG.md`、官网 `website/` 及 `release\` 同名副本；版本 4.10.0。
## v4.9.4 (2026年12月22日)
- **由接入的模型自己判断是否发语音（`[语音]` 标记）**
  - 根因：4.9.0 的语音回复只看 `VOICE_REPLY_MODE`（默认 `收到语音消息时` 只认收到的 `[语音消息]`），用户在文字里说「试着发个语音给我」时 `voice_reply=False`，AI 只能回文字（甚至口头假装发了语音）。另外实测语音发送链路本身正常（`send_voice_text` → Breeze TTS → VB-Cable → 微信「发送语音」成功）。
  - `app/voice.py` 新增 `AI_VOICE_HINT`（「发语音能力」说明）与 `split_voice_marker()` / `decide_voice_reply()` / `auto_voice_enabled()` / `auto_voice_hint()`；`clean_voice_text()` 也会去掉 `[语音]` 标记，避免朗读出“语音”两个字。
  - `bot.py` 的 `get_deepseek_response()` 在常规聊天（非摘要 / 非语音电话 / 非主动消息）里把 `AI_VOICE_HINT` 临时追加到本次 system prompt（不写 prompt 文件、不写上下文）；`ENABLE_VOICE_TTS=False` 或模式 `关闭` 时不注入。
  - `process_user_messages()` 解析 AI 回复里的 `[语音]` / `【语音】` / `[发语音]` / `[语音回复]` / `[voice]` 标记：去掉标记并同步清理已存储的 assistant 上下文，命中后 `send_reply(..., voice_reply=True)` 走语音消息（失败自动回退文字）；只有标记没有正文时按普通回复原样发送。
  - `VOICE_REPLY_MODE` 新增选项并成为默认值 **`模型判断`**（AI 回复带 `[语音]` 标记才发语音，完全由模型决定）；`收到语音消息时` 语义扩展为「对方发语音 或 AI 主动标记 `[语音]`」；`总是` / `关闭` 不变。`/语音回复 模型 | 开 | 总是 | 关`（也认 `ai` / `智能` / `自动`）。
  - 语音电话回复、提醒确认、错误回复等路径也移除可能出现的 `[语音]` 标记，避免字面量泄漏；`defaults/config.py`、`app/config_schema.py`、`app/voice.py` 默认值同步为 `模型判断`。
  - 实测：DeepSeek（deepseek-flash + 角色1）收到「试着发个语音给我」输出 `[语音] 嗯，试一下。能听清吗？`，去掉标记后经 `send_reply(voice_reply=True)` 真实发出 4.2 秒语音消息到「文件传输助手」；普通闲聊不输出标记。
- 测试：`tests/test_voice.py` 新增 `VoiceMarkerTests`（7 项：标记各种写法/无标记原文保持不变/清洗不朗读标记/决策矩阵/提示注入开关/配置读取/默认模式）；全量 434 项通过。
- 文档：更新 `docs/VOICE.md`、`readme.md`、`使用说明.md`、`CHANGELOG.md` 及 `release\` 同名副本；版本 4.9.4。
## v4.9.3 (2026年12月22日)
- **Breeze TTS 2 一键下载并部署（实时进度）**
  - 新增 `app/breeze_setup.py`：`breeze_install_status()` 检测本地 `breeze-server.exe` / `libbreeze.dll` / 模型 `breeze-tts-2-q8_0.gguf` 是否齐全（只查文件，很快），并统计缺失项、已下载的 `.part` 断点、磁盘剩余空间是否足够；`install_breeze_tts(progress, cancel)` 顺序执行「下载运行程序 zip → SHA-256 校验 → 解压到 `breeze\`（去掉顶层目录、防路径穿越）→ 下载模型到 `breeze\models\` → 校验 → 完成」。
  - 多源自动回退：运行程序 `gh-proxy.org → v6.gh-proxy.com → GitHub 直连 → ghproxy.net`；模型 `魔搭 ModelScope（国内高速，实测 16.86 MB/s）→ hf-mirror → HuggingFace`。每个源最多重试 3 次，连续失败或校验不通过删掉 `.part` 换下一个源；支持 HTTP Range 断点续传，取消后保留 `.part` 下次续下。
  - 设置页「消息与群聊 → 语音」卡片顶部新增「Breeze TTS 2 运行环境（本地语音合成）」面板：角标「已就绪 / 未安装 / 准备中… / 检测失败」，列出缺失项、预计体积与部署位置；未安装时显示「一键下载并部署」（有断点时为「继续下载并部署」）。
  - **实时进度**：后台线程 + 150 ms 轮询刷新进度条（运行程序 + 模型整体进度）与状态文案，显示百分比、已下载/总量、速度、预计剩余时间、当前下载源；校验、解压、重试、取消、完成、失败均有对应提示；支持「取消下载」与「重新检测」。
  - 部署完成后自动提示音色面板并刷新音色库；语音面板在未安装 Breeze 且读取失败时提示先去点「一键下载并部署」。
  - 修复了后台线程结束后 Qt 销毁 `TaskThread` 导致再次点「继续下载并部署」抛 `RuntimeError` 的问题（统一 `_breeze_install_running()` 兜底）。
- 测试：新增 `tests/test_breeze_setup.py`（14 项，本地 `http.server` mock，不联网）：状态检测、完整下载解压部署、只缺模型时跳过运行程序、已有 `.part` 时 Range 续传、首源 404/校验失败回退次源、全源失败报错、取消保留 `.part`、路径穿越跳过、磁盘不足拦截、格式化函数；全量 427 项通过。
- 文档：更新 `docs/VOICE.md`、`readme.md`、`使用说明.md`、`CHANGELOG.md` 及 `release\` 同名副本；版本 4.9.3。
## v4.9.2 (2026年12月22日)
- **修复设置页「撤销修改」确认弹窗点不动 / 关不掉（也影响保存提示等其它弹窗）**
  - 根因：`ui/main_window.py` 的 `_apply_native_frame()` 用 `SetWindowPos(..., SWP_FRAMECHANGED)` 刷新标题栏配色时缺少 `SWP_NOACTIVATE`，每次主窗口被激活都会把焦点抢回主窗口；而 `changeEvent` 在每次 `WindowActivate` 时又会重新排队 `_apply_native_frame()`，于是打开模态弹窗（如「撤销修改」确认框）后主窗口与弹窗反复抢焦点（数百次/秒），对话框上的真实鼠标点击被 Qt 丢弃，按钮和关闭全部无效。
  - 修复：`SetWindowPos` 增加 `SWP_NOACTIVATE`（不再抢激活）；`changeEvent` 增加护栏——`QApplication.activeModalWidget()` 非空（有模态对话框打开）时不再排队刷新。
  - 验证：隔离数据目录 + 源码环境下，真实鼠标点击「继续编辑」6/6 次正常关闭（修复前 0/6），事件日志无激活乒乓。
- **修复设置页永远显示「● 有未保存的修改」**
  - 根因：`ui/pages/settings_page.py` 语音分组把布尔字段 `ENABLE_VOICE_ASR` 放进了 `pair` 行，`_build_control` 对 bool 无分支，退化成文本框显示 `True`（getter 返回字符串 `'True'` ≠ 已加载的 `True`），保存后仍为脏、撤销修改永远可用。
  - 修复：该字段改为 `("toggle", "ENABLE_VOICE_ASR")` 开关行；`_build_control` 增加 `kind == "bool"` 兜底分支（渲染为开关），以后 bool 字段误放进 pair/full 行也不会变成文本框。
- 测试：全量 413 项通过；重新打包 `dist\WeChatBot.exe` 与 `release\WeChatBot_Setup_4.9.2.exe`；版本 4.9.2。

## v4.9.1 (2026年12月22日)
- **自定义音色（Breeze 音色库 · 声音克隆）**
  - 配置新增 `BREEZE_VOICE_ID`（默认空 = 按 `BREEZE_VOICE_INSTRUCTION` 做语音设计；非空 = Breeze 音色库保存的音色名，只允许字母 / 数字 / `-` / `_`、≤64 字符，非法值自动忽略）；`CONFIG_SCHEMA_VERSION` 仍为 3，旧 config.py 自动补默认值。
  - `app/voice.py`：`synthesize()` 新增 `voice_id` 参数（`POST /v1/audio/speech` 增加 `voice_id` form 字段，可与 `instruction` 同时使用作为语气指导；未知音色服务端返回 404 不会静默回退）；`synthesize_for_settings()` 透传 `BREEZE_VOICE_ID`，语音消息与语音电话自动使用所选音色；新增 Breeze 音色库 API 封装：`list_breeze_voices()`（`GET /v1/voices`）、`save_breeze_voice()`（`POST /v1/voices` multipart：`ref_audio` + `ref_text` + `name` + 可选 `description`）、`remove_breeze_voice()`（`DELETE /v1/voices/<id>` 卸载服务音色 + 删除 `voices/<id>.breeze`）。
  - 设置页「语音」卡片底部新增「自定义音色（Breeze 音色库 · 声音克隆）」面板：下拉选择音色库音色（绑定 `BREEZE_VOICE_ID`）、刷新音色库、试听所选音色（按当前表单的「音色 / 语气描述」与 CFG 现场合成并本机播放，不写入配置）、新建音色（选择参考 WAV + 参考音频逐字稿 + 音色名 / 说明 → 保存到 Breeze 音色库并自动选中）、删除所选音色（确认后卸载并删除 `.breeze` 文件，不可恢复）。
  - 已用本机 Breeze 服务实测：`POST /v1/voices` 保存 3.36 秒参考音频 → `GET /v1/voices` 可见 → 带 `voice_id` 合成成功 → 未知音色 404 → `remove_breeze_voice` 后 `voices/` 清理干净；设置页面板在离屏模式下实测新建音色 / 校验 / 自动选中。
- **语音电话真实来电修复（2026-12-22）**
  - `find_wechat_main_window()`：按扩展样式排除来电托盘窗（`WS_EX_TOPMOST | WS_EX_TOOLWINDOW`），修复来电时 `FindWindow("Qt51514QWindowIcon", "微信")` 先命中同名托盘窗、导致找不到主窗与「接听」按钮的问题。
  - 来电窗口探测读取 `voip_caller_name` 作为来电者昵称；新增 `find_call_window()` 按标题关键字（音视频通话 / 语音通话 / 视频通话）定位接听后的通话窗，`_handle_call` 的开场白、对话循环、存活检测改用通话窗句柄；`_click_call_control_impl` 找不到 `ButtonControl` 时兜底任意同名非容器控件。
  - 真实来电联调已验证：检测来电 → 点「接听」→ 切换通话窗 → 播开场白 → 扬声器回环采集 → SenseVoice 识别（“Hello hello.”）→ DeepSeek 回复 → TTS 播回。
- 测试：`tests/test_voice.py` 新增 10 项（voice_id 配置/合成/透传、音色库列表/保存校验/上传/删除，共 60 项），全量 413 项通过；同步更新 `docs/VOICE.md`、`readme.md`、`使用说明.md`、`installer.iss`、`tools/version_info.txt`；重新打包 `dist\WeChatBot.exe` 与 `release\WeChatBot_Setup_4.9.1.exe`；版本 4.9.1。

## v4.9.0 (2026年12月21日)
- **Breeze TTS 语音功能（语音消息 / 自动接听语音电话）**
  - 新增 `app/voice.py`：本地 Breeze TTS 服务管理（`/health` 检查 + 按需拉起 `breeze-server.exe`）、`POST /v1/audio/speech` 合成（24kHz s16le PCM）、文本清洗与分句、时长裁剪（默认 ≤60 秒）、WAV 读写。
  - **发送微信语音消息**：UIA 定位 `ChatInputView` 的「发语音」→ 临时把系统默认麦克风切到 VB-Cable 采集端 `CABLE Output`（IPolicyConfig COM，独立 STA 线程执行）→ sounddevice 把 TTS PCM 播到 `CABLE Input` → 点「发送语音」→ 恢复原默认麦克风；带前台窗口校验/重试、弹窗（未能录制音频）检测、语音条状态校验。
  - **自动语音回复**：新增 `VOICE_REPLY_MODE`（关闭 / 收到语音消息时 / 总是），`send_reply(..., voice_reply=True)` 优先发语音消息，失败自动回退为文字发送。
  - **SenseVoice 本机语音识别**（sherpa-onnx）：收到的语音消息在微信未转出文字时用 SenseVoice 兜底转写。
  - **语音电话接听**：后台线程监听微信来电弹窗 → 点「接听」→ 播放开场白（`VOICE_CALL_GREETING`）→ 扬声器回环（WASAPI loopback）采集对方声音 → VAD 分段 → SenseVoice 识别 → DeepSeek 生成简短口语回复（`_voice_call_reply`）→ Breeze TTS 播报到虚拟麦克风；支持最长通话时长（`VOICE_CALL_MAX_SECONDS`）与挂断。
  - 新增聊天指令：`/语音 <文字>`（立即合成并发送语音消息）、`/语音回复 开|总是|关`、`/接听电话 开|关`。
  - 新增设置分组「语音（Breeze TTS / 语音消息 / 语音电话）」：`ENABLE_VOICE_TTS`、`VOICE_REPLY_MODE`、`VOICE_MAX_SECONDS`、`BREEZE_SERVER_URL`、`BREEZE_AUTO_START`、`BREEZE_VOICE_INSTRUCTION`、`BREEZE_CFG_SCALE`、`ENABLE_VOICE_ASR`、`ENABLE_VOICE_CALL_ANSWER`、`VOICE_CALL_GREETING`、`VOICE_CALL_MAX_SECONDS`（`CONFIG_SCHEMA_VERSION` 仍为 3，旧 config.py 自动补默认值）。
  - 运行资源（不随安装包分发）：VB-Audio Virtual Cable 虚拟声卡；`%LOCALAPPDATA%\WeChatBot\breeze\{breeze-server.exe, models\breeze-tts-2-q8_0.gguf, voices}`；`%LOCALAPPDATA%\WeChatBot\models\sense-voice\{model.int8.onnx, tokens.txt}`。
  - 打包/依赖：`requirements-desktop.txt` 增加 `numpy`、`sounddevice`、`SoundCard`、`sherpa-onnx`；`WeChatBot.spec` 增加 `app.voice` 及 `sounddevice/soundcard/cffi/sherpa_onnx` 的 collect_all 与元数据；`DEPENDENCIES.txt` 补充语音依赖许可说明。
  - 新增 `docs/VOICE.md`、`tests/test_voice.py`（47 项，全量 400 项通过）；开发模式（项目根数据目录）找不到 `breeze/`、`models/sense-voice/` 时自动回退到 `%LOCALAPPDATA%\WeChatBot`。
  - 发送语音附加保护：播放线程实际耗时明显短于音频时长时判失败并取消语音条（避免发出空语音）；点击因前台被抢未执行时写日志。
  - 同步更新 `readme.md`、`使用说明.md`、`installer.iss`、`tools/version_info.txt`；重新打包 `dist\WeChatBot.exe` 与 `release\WeChatBot_Setup_4.9.0.exe`；版本 4.9.0。

## v4.8.1 (2026年12月19日)
- **二维码恢复彩色**：官网「支持与联系」和桌面端「关于」页的收款码、加好友码不再做黑白处理。
  - 收款码（支持开发者）恢复微信支付原始绿色卡片。
  - 加好友码原图为黑白，现按微信原始样式恢复彩色头像与绿色微信图标（二维码点阵保持原样，未改动扫码数据；已对比点阵差异 0.007%，OpenCV 定位点一致）。
  - 网站整体仍为黑白 ChatGPT 风格；仅收款码/加好友码两张图片为彩色。
- 同步安装包、官网本地资源、README 与使用说明；版本 4.8.1。
- 主动消息/全局记忆防误报：主动消息不得声称未实际发生的发布/发送；全局大脑摘要与全局记忆提取不再把角色自己说的“已发九宫格/朋友圈/照片”当作事实；并清理了 12-18 18:04 一条误称“九宫格已发”的主动消息上下文与错误事实（实际没有发布；已备份）。
- 安装包修复：资源文件加 `overwritereadonly`，并移除二维码源文件的只读属性；修复 4.8.0 → 4.8.1 升级时因旧版只读 `wechat-support-qr.jpg` 导致安装中断（Inno 退出码 5、安装回滚）的问题。

## v4.8.0 (2026年12月18日)
- **全局大脑与对话行动**
  - 新增 `app/global_brain.py`：跨聊天工作记忆（最近 40 条消息、事件、话题、计划、承诺、未完成事项、当前行动）；listener 即时写入并识别取消/改道；后台约 75 秒用 DeepSeek 生成精简摘要；注入普通聊天、主动消息、朋友圈文案；群聊只注入群内事件/群消息，私聊摘要不进入群聊。
  - 新增对话行动路由：结合当前消息、当前聊天最近消息、全局大脑与全局记忆判断“发朋友圈 / 发九宫格 / 快发一个 / 你去发朋友圈”是发朋友圈还是发照片；“发九宫格给我/发我两张自拍”仍走照片发送。修复“发九宫格朋友圈被当成发 9 张照片给自己”的问题。
  - 聊天直接发朋友圈：`_handle_moments_chat_action` 先回应，再生成文案；九宫格优先复用工作区已有照片（竖图=自拍、横图=风景；优先 6 自拍 + 3 风景；当前示例可复用 6+3 张），不够才补拍；单图优先复用最近风景/自拍。通过 `wx.PublishMoment(..., image_paths=[...])` 发布 1–9 张；成功后回复、写上下文/全局大脑/`moments_state.json`，替换过时的“答应发九宫格/照片”全局事实。
  - `wxbot.PublishMoment` 扩展多图（`image_paths=`，兼容单图 `image_path=`）；支持 9 图九宫格与仅自己可见/公开隐私校验；真实微信 dry-run 验证 9 图（只编辑丢弃，不发布）。
  - 拍照/长耗时补拍可被叫停：`imagegen.generate_image(..., cancel_check=...)` 在 ComfyUI 轮询中每秒检查，抛出 `ImageGenCancelled`；“不用发给我/别发了/算了”数秒内停止剩余生成与发送；“发朋友圈过程中说不用发给我”不误取消，“别发了/取消/算了”才取消；“不用发给我，你去发朋友圈”会停止发照片并改发朋友圈。
  - 行为准则：听懂真实意图、能直接做就做、不反问已说清的事、不推脱；不逐条复述记忆/生活状态；被纠正时立刻调整；操作慢先说清并给结果。主动消息优先延续最近话题/约定，不再每次只汇报生活状态。
  - 全局记忆：新增 `replaces` 冲突替换；启动时清理“坚持自拍要自己拍/不愿用AI生成”等过时事实（备份 `global_memory.json.bak_cleanup_*`）；聊天发九宫格成功后替换旧的九宫格/照片约定。
  - 修复：旧全局事实诱发“不愿用 AI 生成自拍”；长耗时任务期间消息被完全阻塞；发九宫格无上下文误判；主动消息千篇一律。
  - 新增 `docs/GLOBAL_BRAIN.md`、`tests/test_global_brain.py`、`tests/test_global_memory_conflicts.py`、`tests/test_imagegen_cancel.py`、`tests/test_moments_multi.py`；版本 4.8.0。

## v4.7.0 (2026年12月18日)
- **自动检测更新**
  - 新增 `app/updater.py`：读取 `https://api.github.com/repos/YYPDKS1/WeChatBot-Desktop/releases/latest`，语义化版本比较、选择 `WeChatBot_Setup_*.exe` 安装包资源、超时/频率限制/异常友好处理；结果写入 `<数据目录>/update_state.json`（含忽略版本、上次检查、更新说明等），支持自动检查间隔与升级后重查。
  - 主窗口新增后台自动检查：启动约 3 秒后检查一次（可关闭），运行中每 15 分钟按「自动检查间隔」判断；仅 GUI 进程检查，`--bot` 不检查；支持环境变量 `WECHATBOT_UPDATE_API` 覆盖更新源与 `WECHATBOT_DISABLE_UPDATE_CHECK=1` 关闭自动检查。
  - 新增 `ui/update_dialog.py`「发现新版本」弹窗：当前→最新版本、发布名称/时间、更新说明；「下载更新」（打开浏览器下载页）、「查看发布页」、「忽略此版本」、「稍后」；不自动下载/不静默安装。
  - 「设置 → 关于」新增自动检测更新卡片（状态、上次检查、检查更新/下载更新/查看发布页/忽略/取消忽略）；「设置 → 程序与数据」新增自动检测更新配置：`ENABLE_AUTO_UPDATE`（默认开）、`UPDATE_CHECK_ON_STARTUP`（默认开）、`UPDATE_CHECK_INTERVAL_HOURS`（默认 24，1–168）；FIELDS 95→98。
  - 忽略的版本自动检查时不打扰；手动检查仍提示；可在关于页取消忽略。检查失败时自动检查静默、手动检查提示原因。
  - GitHub API 匿名频率限制（403）或不可用时自动回退读取公开的 `/releases/latest` 与 `expanded_assets` 页面，提取最新版本与安装包链接；回退模式更新说明提示前往发布页。
  - 新增 `docs/AUTO_UPDATE.md`、`tests/test_updater.py`；README/使用说明/CHANGELOG 更新；版本 4.7.0。
  - 新增 `website/` 公开官网（GitHub Pages：https://yypdks1.github.io/WeChatBot-Desktop/），展示功能、界面、下载、自动更新说明、支持/联系二维码与常见问题。
  - 官网视觉改为纯黑白 ChatGPT 网页风格：去掉绿色/暖色；界面截图与支持/联系二维码在官网资源中转为灰度；软件图标保持现有黑白图标。

## v4.6.2 (2026年12月18日)
- **支持开发者 / 联系开发者**
  - 「设置 → 关于」新增「支持开发者 / 联系开发者」卡片：展示微信支持二维码（自愿支持）与开发者微信二维码（反馈/交流/合作），可打开二维码大图；README 与使用说明同步展示。
  - 关于页「项目主页」指向本项目 GitHub 仓库；安装包与源码版本更新为 4.6.2。
  - 二维码图片随应用资源打包（`assets/wechat-support-qr.jpg`、`assets/wechat-contact-qr.jpg`），并随安装包安装，方便离线查看。
  - 注意：支持完全自愿、不影响功能；开发者不会索要账号密码、验证码或 API Key。

## v4.6.1 (2026年12月18日)
- **修复“要自拍/照片/风景照/九宫格时不肯发”**
  - `app/imagegen.py` 新增照片请求识别：`你的自拍呢`、`发我几张自拍`、`发我几张风景照`、`今天拍的照片记得发给我`、`我要九宫格，六张风景三张自拍`、`看看你长什么样` 等；支持中文数字/“几张”/九宫格计数，单次最多 9 张；不误判过去式提及、评价、看图、发朋友圈打算、`/画图` 命令。
  - `bot.py` 新增 `_handle_photo_request`：这类请求不再交给普通 AI（避免入戏拒绝/拖延/“再等等”），直接按数量用本地 ComfyUI 生成并逐张发送；自拍沿用之前发给 2 的外观（21 岁、黑色长直发、冷白肤色、米白针织开衫、胶片感）与 6 个场景，风景 6 个预设场景；先回一句、发完汇总并写入一轮上下文。
  - `AI_IMAGE_HINT` 强化：对方要自拍/照片/风景照/九宫格或让用 AI 生成时不要拒绝；普通 AI 回复仍支持最多 2 个 `[画图]` 标记；`/画图`/普通画图流程不变。
  - 清理全局记忆中“不发自拍/自拍不满意删除/再等等/是AI助手”等冲突事实（自动备份 `global_memory.json.bak_461_*`），照片发出后补记已完成事实。
  - 修复目标是让 Bot 在收到请求时自行生成发送；排查过程中曾直接发送部分图片，用户澄清后已停止，之后不再由人工代发（详见 `docs/RELEASE_4.6.1_VERIFICATION.md`）。
  - 新增 `docs/PHOTO_REQUESTS.md`、`tests/test_photo_requests.py`（7 项）；`scratch/test_image_bot.py` 增至 20 项（新增 4 项）；安装包/版本 4.6.1。

## v4.6.0 (2026年12月18日)
- **自动发朋友圈**
  - 每天按设定时间（最多 8 个）用 DeepSeek 生成自然文案，可选本地 ComfyUI 2K 配图；失败自动改发纯文字；默认关闭。
  - 支持公开/仅自己可见、每天上限、补发窗口、时间点去重、最近发布避免重复、发布结果不确定不重试。
  - 新增设置卡片：启用、时间、上限、可见范围、内容要求、自动配图、补发窗口；按钮「立即发布一条 / 仅自己可见测试 / 取消待执行 / 刷新状态」，状态显示今日发布数/最近发布/最近错误。
  - `wxbot.py` 新增 `PublishMoment()`：UIA 长按/短按「发表」打开自绘编辑窗、粘贴回读、可见范围核验、WinInput/鼠标发布、数据库回读；检测已有草稿/文件框会跳过；隐私无法确认会丢弃草稿；已点击发表但未确认标记不可重试。
  - 新增 `app/moments.py` 纯逻辑模块与后台调度线程；手动触发通过 `moments_trigger.json` 传递（10 分钟有效）。
- **自动通过好友申请**
  - 新增设置卡片（默认关闭）：每天最多通过、检查间隔；仅最新微信后端；安静时段跳过。
  - `wxbot.py` 新增 `AcceptFriendRequests()`：从 `general.db:FMessageTable` 判断 incoming 申请，再在「通讯录→新的朋友」/通知弹层点击「接受/同意/通过验证」；不直接写库，无申请不打开通讯录，10 分钟缓存无按钮状态。
  - 每日计数写入 `friend_accept_state.json`，日志记录接受结果。
- **活人感：模拟生活 + 全局记忆**
  - 新增 `app/life.py`：按人设生成每日生活计划（时段/活动/心情/地点）与几件小事，自动 fallback；按当前时间计算“此刻状态”；注入所有聊天、主动消息、自动朋友圈。
  - 新增 `app/global_memory.py`：跨聊天长期事实存储/去重/敏感信息过滤/格式化；后台线程每 60 秒检查，有新消息且距上次提取 ≥3 分钟时从所有聊天上下文提取新事实（最多 80 条/6000 字，失败指数退避），注入所有聊天与朋友圈（附隐私边界提示）。
  - 新增设置卡片「活人感与全局记忆」：生活模拟默认开、生活人设补充、全局记忆默认开。
  - 数据文件：`life_state.json`、`global_memory.json`、`global_memory_state.json`。
- **其它**：4.6.0 版本号；README/使用说明/新建三份功能文档；测试与验证记录更新。

## v4.5.1 (2026年12月17日)
- **修复最新版微信 4.2.x 文本消息发不出去 / 重复发送的问题**
  - 根因：`wechatauto` 的 UIA 发送使用 `e.SendKeys("{Enter}")` 回车；微信 4.2.x 发出消息后会重建输入框控件，导致回车已投递但 SendKeys 抛异常，库返回“已尝试发送但结果未确认”；旧版 Bot 又重试 3 次，实测同一条消息被发 3 次，或用户误以为没发出。
  - 修复：`wxbot.py` 新增稳定发送路径——发送前刷新/重活 UIA、必要时重挂已重建的微信主窗口，将微信置前，UIA 打开会话 + 粘贴并回读，再用 WinInput 投递回车；通过“输入框清空 / 数据库回读”确认结果。若已回车但无法确认，返回不可重试失败。
  - `bot.py` 不再对“已尝试发送 / 结果未确认”做自动重试，避免重复；日志会记录底层失败原因。
  - **打包修复**：PyInstaller 现在会收集 `uiautomation` 的 `bin/UIAutomationClient_VC140_X64.dll` 等原生 DLL，并**保留 numpy**（`wechatauto.uia_driver` 导入的 `accessibility.py` 在模块级 `import numpy`）。4.5.0 安装版两者都缺，冻结进程的 UIA 引擎一导入就失败，只能降级到缓慢且不稳定的 OCR 发送；4.5.1 已修复。
  - 实测：文本发送约 1.9–2.3 秒/条（首次约 6 秒），文件传输助手数据库回读每条仅 1 条；微信最小化/被遮挡、UIA 未初始化时也能发送；主动消息链路（Bot 启动自动发消息）通过；**冻结安装版**下 UIA 可用并成功发送。

## v4.5.0 (2026年12月17日)
- **支持最新版微信 4.2.x（本机实测 4.2.1.53）**：新增 `wxbot.py` 兼容层 + `wechatauto-replica 1.3.0.10` 后端（本地 SQLCipher 数据库轮询监听 + UIA/坐标-OCR 发送），不再需要把微信降级到 4.1.2
  - Bot 启动时自动选择后端：4.1.12+/4.2.x 检测到新微信时优先使用 `wxbot`（wechatauto），失败再回退 `wxautox4`/`wxauto4`；旧版 4.1.2.x 继续优先 `wxautox4_wechatbot`；无需手动配置；`wxauto4` 作为最后兜底
  - 支持环境变量 `WECHATBOT_WX_BACKEND=auto|wxautox4|wxbot|wxauto4` 强制后端（排查用）；启动日志打印实际后端
  - 适配桌面版自定义逻辑：群/私聊识别与群昵称、群聊发送者身份、图片/表情截图识别（`capture()`/`download()`）、文件/图片发送（PNG 仍为微信图片消息）、拍一拍/引用/合并转发/链接等；`sender_info()` 兼容层
  - 工作台/微信环境检测更新：识别 4.2.x 并显示 `wechatauto（最新版）`；旧版 4.1.2 仍显示旧后端；启动超时余量提升以覆盖首次数据库读取/界面校准
  - `app/bot_runner.py` preflight 接受 wechatauto/wxbot/wxautox4/wxauto4 任一后端；缺少最新版后端时给出明确提示
  - 打包新增 `wechatauto-replica`、`uiautomation`、`winrt`、`zstandard` 等依赖；排除未使用的 cv2/imageio-ffmpeg 以控制体积
  - 新增 `docs/LATEST_WECHAT.md`、`THIRD_PARTY_NOTICES.md`；更新 README/使用说明/设置页关于与许可说明
- 保持 4.4.0 的 DeepSeek 官方接口、每聊天 Workspace、本地 ComfyUI 生图与全部既有功能

## v4.4.0 (2026年12月16日)
- **本地图像生成（ComfyUI）**：聊天中需要图片时，调用本机 ComfyUI 的 **Z-Image-Turbo** 生成 720P 画面（1280×720，8 步），再用 **SeedVR2 7B** 超分到 2K（2560×1440），最终 PNG 保存到当前聊天工作区并发送给用户
  - 微信：`/画图 描述`、`/生图`、`/绘图`、`/image`、`/draw`；自然语言如“帮我画一张猫”“来张赛博朋克壁纸”“生成图片：夕阳下的海边”；生成的图片通过 `wx.SendFiles` 以**微信图片消息**发送（私聊/群聊）
  - 聊天中自动配图：正常聊天时 AI 判断需要图片，可在回复中用内部标记 `[画图: 画面描述]` 请求系统生成并发送；标记会从文字和上下文中移除，可在设置关闭
  - 本机测试对话：`/画图` 或自然语言触发生成，2K 图片**内联显示**在对话中（可打开原图/查看工作区），普通流式聊天与 `/工作` 工作区模式不受影响
  - 工作区 Agent 新增 `generate_image` 工具：`/工作 帮我画一张海报并发送给我` 等任务可生成并回传图片
  - 可选画幅：默认横版 1280×720→2560×1440；竖版/手机壁纸 720×1280→1440×2560；方图/头像/表情包 1024×1024→2048×2048
  - 可选 DeepSeek 润色画面描述（短描述/引用上下文时自动扩写；无 Key 自动跳过）；设置 → 模型 → 图像生成（本地 ComfyUI）可改地址/模型/超时，并有「测试 ComfyUI」检查连接与模型
  - 全部本地执行：不调用云端生图 API，不把画面提示上传到外部；图片保存在 `Workspaces/<聊天>/images/`，可 `/发文件 images/xxx.png` 重发
- 新增 `app/imagegen.py`、`tests/test_imagegen.py`、`tests/mock_comfyui.py`；工作区 Agent 与 Bot/测试对话/设置页完成图像链路集成

## v4.3.0 (2026年12月16日)
- **每个聊天独立 Workspace**：每个微信会话与每个测试对话都有专属工作区，位于当前用户目录 `%USERPROFILE%\WeChatBot\Workspaces\` 下（`<聊天名>_<短码>` / `test_<短码>`）；聊天页新增「工作区」按钮，侧栏新增工作区根目录入口
- **AI 电脑工作模式（DeepSeek 函数调用）**：在聊天里发送 `/工作 任务` 或自然语言（如“帮我做个表格发给我”“写一份周报发我”“把工作区资料整理成文档”）即可让 AI 在工作区里干活
  - 可列目录、读取/写入/修改/删除文件，读取 Word/Excel/PPT/CSV/JSON/文本/ZIP 列表
  - 可生成 Word（.docx）、Excel（.xlsx）、PowerPoint（.pptx）、Markdown/文本/CSV/JSON/HTML、ZIP 压缩包
  - 生成的文件自动回传当前微信（私聊/群聊）；`/发文件 文件名` 可手动发送，`/工作区` 查看工作区与文件
  - 应用内测试对话同样支持工作模式：生成的文件会出现在工作区弹窗中，可直接打开
  - 工作区弹窗支持打开文件夹、打开文件、**导入文件**（用户选择电脑上的文件复制进工作区供 AI 处理）
- **严格安全边界**：所有 AI 文件操作被强制限制在当前聊天的专属工作区内；拒绝绝对路径、盘符、UNC、`..`、保留设备名、符号链接/junction 等越界方式；不提供系统命令/程序执行；单文件发送上限 25MB；可执行/脚本类型禁止由 AI 写入或作为外部文件导入
- 新增依赖：python-docx、openpyxl、python-pptx、XlsxWriter（已打包进单文件 EXE）

## v4.2.0 (2026年12月16日)
- **全面切换到 DeepSeek 官方 API**：对话、测试对话、表情/图片理解、联网搜索、网页阅读、表情情绪判断、提醒解析、记忆总结、提示词生成、角色论坛与 NPC 全部由 DeepSeek 官方接口实现，不再使用第三方中转或 GPT 模型
- **单一 DeepSeek Key**：只需在「设置 → 模型 → 对话模型」填写一次 `DEEPSEEK_API_KEY`，辅助/视觉/联网/论坛卡片留空即自动共用；当前安装配置中的旧第三方 Key 已备份并清空（不会发往 DeepSeek）
- **DeepSeek 原生能力**：
  - 视觉：使用 `deepseek-flash` 的图像理解（`image_url` 图片块），表情/图片截图后直接交给 DeepSeek 识别
  - 联网：使用 DeepSeek 服务端工具 `deepseek_web_search`，取消单独的“联网检测”模型调用和独立联网模型
  - 网页阅读：使用服务端工具 `deepseek_read_url`，取消本地网页抓取
  - 思考模式：默认关闭（`thinking: disabled`）以保证响应速度；模型选择为 `deepseek-flash`（推荐，支持图片/联网工具）或 `deepseek-v4-pro`（仅文本）
- **模型配置迁移**：`CONFIG_SCHEMA_VERSION=3`；旧配置自动迁移到 `https://api.deepseek.com` 与 `deepseek-flash`，并按旧 Base URL 判断是否保留官方 Key；旧第三方 Key 清空并写入 `config.py.pre_deepseek.bak`
- 设置页、工作台与使用说明同步更新为 DeepSeek 语义；测试连接可直接验证 DeepSeek 图片输入与联网工具

## v4.0.1 (2026年12月16日)
- **表情/图片识别修复**：wxautox4 的 UIA 截图接口缺少原生 DLL，导致动画表情一直退化为 `[动画表情]`；改用 Win32 PrintWindow 抓取聊天窗口并按消息控件裁剪，动画表情和图片都能截图交给视觉模型识别；去掉 3 秒表情等待和发送阻塞
- **私聊 / 群聊彻底分开**：
  - Bot 用消息元数据 `sender_info().group_nickname` 实时判断群聊（不再依赖对群聊会误报 friend 的 ChatInfo 和慢速 UIA 遍历），群聊正确执行 @ / 关键词触发和回复概率，并写入 `[群聊消息-来自群'…'-发送者:…]` 前缀
  - 侧栏分为「测试对话 / 微信私聊 / 微信群聊」，聊天页显示私聊/群聊标识与群成员昵称
  - 「监听与用户」可对单个会话手动指定 自动/私聊/群聊（`CHAT_TYPE_OVERRIDES`，自动识别异常时使用）
  - 仪表盘显示监听会话的私聊/群聊数量
- **响应速度优化**：
  - 默认关闭拟人化延迟：去掉每段回复前固定 4-6 秒等待，快速模式下分段间隔约 0.15 秒（可在「设置 → 消息与群聊 → 表情包与回复节奏」重新开启拟人节奏）
  - 合并消息等待 7 秒 → 2 秒（可调）
  - 联网快速过滤：普通聊天不再先调用一次辅助模型判断是否联网，只有命中关键词/链接才进入联网判断
  - 联网回答最大 Token 16384 → 600、辅助判断输出上限收紧；OpenAI 客户端增加超时并关闭 SDK 隐式重试，避免长时间卡住
  - 升级旧配置时自动迁移以上速度默认值
- 新增配置项：`ENABLE_HUMAN_DELAY`、`PRE_SEND_DELAY_MIN`、`PRE_SEND_DELAY_MAX`、`MAX_SEGMENT_DELAY`、`ENABLE_ONLINE_FAST_FILTER`、`ONLINE_DETECTION_KEYWORDS`、`CHAT_TYPE_OVERRIDES`、`CONFIG_SCHEMA_VERSION`

## v4.0.0 桌面版 (2026年12月16日)
- **全新的原生 Windows 桌面应用**：PySide6/Qt 界面，黑白极简、ChatGPT 风格侧栏与对话页；不再使用浏览器/网页后台；所有功能整合在同一个 App 中
- **单文件 EXE + 安装包**：打包为单个 `WeChatBot.exe`，Inno Setup 安装包；数据位于 `%LOCALAPPDATA%\WeChatBot`，升级不覆盖
- **新功能**：本机「测试对话」（不发送到微信，流式回复、多会话）、微信会话上下文查看/编辑/清空、AI 提示词生成、核心/临时记忆管理、提醒管理、角色论坛（AI 发帖、点赞、回复、喜欢动态、NPC 设置、头像）、实时日志、设置中心（模型/消息/群聊/记忆/提醒/数据）、深浅色主题、系统托盘、开机自启、数据备份/恢复/旧版导入
- **Bot 可靠性重构**：修复群聊识别、群发送者、消息处理线程异常退出、上下文文件锁与原子写入、定时重启失联、提醒与 GUI 并发覆盖、记忆文件名、`eval` 动态配置、退出码、心跳/日志通道、wx 授权工作目录校验等问题；支持桌面端自动重启（退出码 75）
- **兼容性与打包**：wxautox4_wechatbot 为主、wxauto4 降级；打包内置授权校验所需项目文件；完整的界面与运行日志
- 修复旧版上下文保存条件写反、群聊检测失效、删除/修改 Prompt 导致监听映射失效等一批历史 Bug

## v3.24 (2025年9月13日)
- Bot学会了识别拍一拍，并可以在回复中使用[tickle]和[tickle_self]来拍一拍用户和机器人自己
- 学会了使用撤回功能，可以在回复中使用[recall]来撤回机器人上一条发送的消息
- 增加核心记忆功能，记忆片段可以自行选择保存在Prompt当中或核心记忆文件当中
- 趣味论坛功能的头像设置修改为从本地上传图片作为头像
- 新增/总结（或/ms）指令，可以立即进行一次临时记忆总结成记忆片段
- 新增选择旧版本文件夹并一键完整导入prompts、emojis等数据功能
- 完善ext报错处理
- 修复其它bug并优化使用体验

## v3.23 (2025年8月20日)
- 新增趣味实验室-角色论坛功能（可以让你喜欢的角色发布论坛帖子！欢迎尝鲜！）
- 新增指令功能：可控制重启、主动消息、语音通话和清除记忆
- 完善记忆整理功能，避免'utf-8' codec can't decode byte...问题
- 修复给群聊设置备注后会识别成私聊的问题
- 完善更新器使其支持国内更新源
- 针对NoneType object has no attribute 'strip问题进行优化
- 修复其它bug并优化使用体验

## v3.22.1 (2025年7月12日)
- 新增一键排查程序问题功能
- 为图片识别和表情包识别增加重试机制，提高识别成功率
- 为文本消息和表情包发送增加重试机制，提高发送成功率
- 修复程序启动时微信主界面没打开导致消息发送失败
- 修复手机端打开配置编辑器出现显示异常问题
- 隐藏了网页端Api Key避免泄露
- 优化使用体验

## v3.21.1 (2025年6月23日)
- 修复3.21群聊问题
- 修复了引用消息无法识别的问题
- 新增对合并转发消息的识别功能，并且支持识别合并消息中的图片
- 支持了遇到敏感词检测时自动清除上下文功能，避免反复报错问题
- 修复了表情包识别的裁切问题
- 修复部分用户会出现图片保存失败的问题
- 修复小概率出现not supported between instances of 'int' and 'str'问题
- 优化微信版本检测体验
- 修复其它已知问题

## v3.20 (2025年6月14日)
- 新增辅助模型功能，可以使用辅助模型进行表情包、联网、定时提醒判断以减小消耗
- 主动消息支持屏蔽群聊
- 现在支持全后台微信操作并大幅度优化微信自动控制的性能
- 语音通话和表情包识别不再需要弹出微信界面
- 现在微信语音设置为非简体中文也能正常使用程序
- 配置编辑器新增恢复默认设置按钮
- 支持了微信版本检测
- 优化聊天效果修复一些聊天时的小bug

## v3.19 (2025年5月25日)
- 程序自动重启后主动消息时间不再重新计时
- 修复换行符会被移除的问题
- 新增强制移除括号及其中内容功能
- 修复3.18版本在python3.8-3.9无法运行的问题
- WeAPIs新增Claude4

## v3.18 (2025年5月17日)
- 修复程序自动重启后配置编辑器显示程序未启动的问题
- 修复重复启动Bot导致一条消息回复两次（甚至多次）
- 优化定时提醒识别逻辑，现在使用claude模型也能正常设置定时提醒
- 修复其它已知问题

## v3.17 (2025年5月15日)
- 配置编辑器全新升级，更加直观易用，针对手机端优化显示效果
- 配置编辑器支持删除用户的上下文临时记忆
- 新增快速上手页面方便新用户快速完成配置
- 群聊支持设置触发回复关键词和回复概率
- 新增定时重启功能以解决程序长时间运行后回复速度变慢问题
- 增加了配置文件校验避免缺项导致程序无法运行
- 接收语音消息时增加了延迟提高识别成功率
- 修复时间戳清理不干净导致回复带']'的问题
- 修复其它已知问题

## v3.16 (2025年5月7日)
- 修改图片保存逻辑，避免保存失败导致图片无法识别
- 支持设置用户与AI的对话上下文轮数
- 重启程序不再损失上下文记忆
- 新增内存监控，当内存超过阈值时自动清理避免拖慢程序运行
- 兼容Gemini新思考模型回复，避免输出思考过程
- 修复无strip报错:未知错误：'NoneType' object has no attribute 'strip'
- 新增获取回复失败时自动重试功能
- 修复其它已知问题

## v3.15 (2025年4月24日)
- 新增读取链接和卡片链接内容功能
- 修复识图功能可能导致微信崩溃的问题
- 允许自行决定是否以换行符分隔消息
- WeAPIs新增Gemini 2.5 Pro支持
- 修改flask配置以便开放端口
- 去除消息队列的五条消息限制
- 修复其它已知问题和优化使用体验

## v3.14 (2025年4月16日)
- 新增定时提醒功能并支持拨打语音通话提醒
- 新增联网搜索功能
- 新增从历史版本的config.py文件导入配置功能
- 改善图片识别功能，提高识别成功率
- 现在可选是否允许AI读取Prompt当中的记忆片段
- 现在允许自定义识图模型
- 修复监听列表有多个人时主动消息无法正常使用的问题
- 增加使用文档链接
- 更新器增加备份重要文件功能
- 修复其它已知问题

## v3.13 (2025年4月7日)
- 优化logging和取消.venv环境以避免拖慢bot运行速度

## v3.12 (2025年4月6日)
- WeAPIs新增豆包模型支持
- 现在可以在网页端查看日志信息
- 修复wxauto文件被占用导致程序停止运行的问题
- 修复无法获取新记忆片段时间的问题
- 不再保存自己发送的图片或表情包
- 不再输出查询Bot状态消息
- 修复更新器无法下载更新的问题
- 修复其它已知问题

## v3.11 (2025年4月3日)
- 现在支持接收语音消息（需要在微信 设置-通用设置-打开'聊天中的语音消息自动转文字'）
- 实现了后台收发消息，修复滑动微信窗口会重复接收消息的问题
- 为时间轴增加了显示当前星期几的功能
- 改进了记忆功能当中ai与用户的称呼（现在使用prompt文件名作为ai对自己的称呼，用用户微信名作为ai对用户的称呼）
- 优化了提示词生成功能，避免默认人设对提示词生成造成影响
- 优化了部分页面的显示，为prompt编辑页面增加字数显示
- 修复了其它一些bug

## v3.10 (2025年3月16日)
- 新增自定义表情包分类功能
- 新增密码登录功能并支持修改网页端口
- 修复主动消息未带时间戳的问题
- 完善法律信息
- 优化配置编辑器页面
- 修复其它已知问题

## v3.9 (2025年3月6日)
- 修复主动消息时间无法配置为小数的问题
- 新增WeAPIs接口:支持GPT、Grok、Claude、Gemini、Deepseek R1联网版等多种全新模型
- 修复了一些已知的问题

## v3.8 (2025年3月3日)
- 修复了配置未保存但仍然显示保存成功的问题
- 修复等待时间无法设置为小数的问题
- 新版本的更新器更新时可以保留config.py的内容

## v3.7 (2025年3月2日)
- 修复config.py可能被清空的问题
- 修复emojis/False不存在
- 修复输出可能带时间的问题
- 修复了记忆重要度功能和淘汰功能
- 优化文本

## v3.6 (2025年2月27日)
- 现在可以为微信用户自由分配Prompt
- 增加依赖包
- 完善Run.bat
- 修复bugs
- 增加错误提示

## v3.5 (2025年2月25日)
- 增加自动更新功能

## v3.4 (2025年2月25日)
- 新增提示词生成器

## v3.3 (2025年2月23日)
- 新增群聊功能
- 增加自定义API提供商功能

## v3.2 (2025年2月19日)
- 替换lf换行为crlf解决使用Run.bat无法正常启动程序的问题

## v3.1 (2025年2月19日)
- 完善readme.md和文本

## v3.0 (2025年2月19日)
- 新增记忆功能
- 新增识别情绪回复表情包功能

## v2.2 (2025年2月19日)
- 新增网页prompt编辑器
- 新增网页端启动Bot

## v2.1 (2025年2月18日)
- 新增功能开关
- 优化启动程序

## v2.0 (2025年2月18日)
- 新增Web UI

## v1.2 (2025年2月13日)
- 优化使用体验
- 优化聊天体验

## v1.1 (2025年2月13日)
- 增加Run.bat

## v1.0 (2025年2月12日)
- 优化多用户聊天体验
- 支持为每个用户分配单独的Prompt
- 增加识图功能
- 智能消息队列，自动调整消息间隔
- 支持时间感知
- 自动发送表情包

## 许可证合规声明
- 本项目保持与原项目相同的GPL-3.0许可证
- 保留了原项目的版权信息和归属
- 所有修改均公开透明，遵循自由软件原则
- 用户享有与原项目相同的自由软件权利
