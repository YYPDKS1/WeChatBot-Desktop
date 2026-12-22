# 设置三模式：小白 / 普通 / 专家（4.10.0）

v4.10.0 起，设置页顶部新增「设置模式」切换条，按使用者的熟悉程度决定显示哪些设置项，避免不常用的技术参数把页面塞满。
切换模式**只改变显示**，不会改动已有配置；点击右上角「保存设置」后记住所选模式（配置键 `SETTINGS_MODE`，默认 `普通`）。

## 1. 三种模式

| 模式 | 说明 | 适合谁 |
| --- | --- | --- |
| **小白** | 只显示最常用的核心设置（API Key、模型、语音、朋友圈等），技术参数隐藏并保持默认即可 | 第一次使用、不想折腾的用户 |
| **普通**（默认） | 显示全部常规设置（沿用旧版布局），只隐藏服务地址、模型文件名、超时、温度等技术参数 | 大多数用户 |
| **专家** | 显示全部设置（含服务地址、模型文件、超时、温度等技术参数），并自动展开所有高级选项 | 熟悉本机部署的用户 |

## 2. 各模式显示什么

### 小白模式

- **模型**：只显示「对话模型（DeepSeek）」卡片里的 `MODEL`（模型）与 `DEEPSEEK_API_KEY`（API Key）；辅助模型、图片与表情识别、联网搜索、角色论坛卡片隐藏。
- **消息与群聊**：群聊触发（`ENABLE_GROUP_AT_REPLY`）、表情包（`ENABLE_EMOJI_SENDING`）、合并消息等待（`QUEUE_WAITING_TIME`）、主动消息（`ENABLE_AUTO_MESSAGE` / `QUIET_TIME_START` / `QUIET_TIME_END`）、自动发朋友圈（`ENABLE_AUTO_MOMENTS` / `MOMENTS_DAILY_TIMES` / `MOMENTS_PRIVACY`）、活人感与全局记忆（`ENABLE_LIFE_SIMULATION` / `ENABLE_GLOBAL_MEMORY`）、语音（`ENABLE_VOICE_TTS` / `VOICE_REPLY_MODE` / `BREEZE_VOICE_INSTRUCTION` + 音色风格预设 / `ENABLE_VOICE_CALL_ANSWER` / `VOICE_CALL_GREETING`）、自动通过好友申请（`ENABLE_AUTO_ACCEPT_FRIEND`）、网页链接读取（`ENABLE_URL_FETCHING`）。
- **记忆与提醒**：`ENABLE_MEMORY`、`UPLOAD_MEMORY_TO_AI`、`ENABLE_REMINDERS`。
- **关于 / 自动更新**：`ENABLE_AUTO_UPDATE`。
- **隐藏**：本地 ComfyUI 图像生成卡片、自定义音色（Breeze 音色库 / 声音克隆）面板、聊天工作区、备份与恢复、恢复默认设置、系统设置卡片、各模型卡片的「服务商」下拉与「获取模型列表」按钮。

### 普通模式

- 显示全部常规设置与常规卡片（对话/辅助/视觉/联网/论坛模型卡片、本地 ComfyUI 图像生成卡片、自定义音色面板、工作区、备份与恢复、系统设置卡片）。
- 隐藏专家级技术参数：自定义 API 地址（`DEEPSEEK_BASE_URL` 等）、`TEMPERATURE`、超时、模型文件名、`BREEZE_SERVER_URL`、回复节奏/概率数值、论坛独立模型参数等。
- 4.10.0 起，各模型卡片里的「服务商」下拉与「获取模型列表」按钮在普通模式也显示（方便直接换成 OpenAI / Kimi / 智谱 / 通义 / Ollama 等 OpenAI 兼容服务商，见 docs/MODEL_PROVIDERS.md）；自定义 API 的具体地址与 Key 仍按上面的技术参数处理。

### 专家模式

- **全部字段、全部卡片可见**（包括上面隐藏的所有技术参数）。
- 自动展开页面里的所有「高级选项」折叠区（`shows_advanced("专家") == True`）。
- 显示「恢复默认设置」卡片、`SETTINGS_MODE` 之外的隐藏项全部可见。

## 3. 实现（`app/settings_modes.py` + `ui/pages/settings_page.py`）

- `app/settings_modes.py` 是纯逻辑模块（不依赖 Qt）：
  - `MODES = ("小白", "普通", "专家")`、`DEFAULT_MODE = "普通"`、`MODE_RANK`、`MODE_LABELS`、`MODE_SHORT_HINTS`、`MODE_DESCRIPTIONS`；
  - `normalize_mode(value)`：支持中文模式名与别名（`basic/simple/beginner/easy/novice/lite` → 小白；`normal/standard/default/common` → 普通；`expert/pro/advanced` → 专家），未知值回退「普通」；
  - 层级判断：`mode_rank`、`mode_at_least(mode, min_mode)`；
  - 字段层级 `FIELD_MIN_MODE`：`_BASIC_FIELDS`（小白，三种模式都显示）、`_EXPERT_FIELDS`（专家，仅专家可见），其余字段默认「普通」；
  - 卡片层级：`MODEL_CARD_MIN_MODE`（chat=小白，assistant/vision/online/forum=普通）、`GROUP_CARD_MIN_MODE`（group/emoji/auto/moments/life/voice/friendaccept/fetch/memory/reminders/update=小白，system=普通）、`EXTRA_WIDGET_MIN_MODE`（imagegen_card=普通、voice_panel=普通、model_preset=普通（「服务商」下拉 + 「获取模型列表」）、workspace_card=普通、backup_card=普通、reset_card=专家、advanced=专家）；
  - 查询函数：`field_min_mode`、`field_visible`、`model_card_visible`、`group_card_visible`、`extra_visible`、`shows_advanced`、`visible_field_keys`、`mode_summary`、`check_consistency(fields)`。
- 设置页（`ui/pages/settings_page.py`）：
  - `_build_mode_bar()` 在标题栏下方构建「设置模式」卡片：三个互斥按钮（小白 / 普通 / 专家）+ 模式说明 + 保存提示，并注册 `SETTINGS_MODE` 绑定（`lambda: self._settings_mode` / `lambda value: self._apply_settings_mode(value)`）；
  - `_apply_settings_mode(mode)` 按模式对字段控件（`_field_widgets`）、模型卡片（`_model_card_widgets`）、分组卡片（`_group_card_widgets`）、其他面板（`_extra_mode_widgets`）调用 `setVisible`；专家模式自动勾选全部 `_advanced_toggles`；同步按钮选中状态与说明文案；
  - `_on_mode_clicked(mode)` 点击切换后调用 `_apply_settings_mode` 与 `_on_edited()`（标题栏出现「有未保存的修改」，保存后落盘 `SETTINGS_MODE`）；
  - 音色风格预设行（`_build_voice_preset_row` / `_apply_voice_preset`）与设置模式互相独立：小白模式也显示预设按钮。
- 配置：`app/config_schema.py` 新增 `SETTINGS_MODE`（`select`，选项 `小白 / 普通 / 专家`，默认 `普通`，`group="system"`）；`ensure_config_complete` 会为旧配置自动补上这个键（默认普通）。

## 4. 测试

`tests/test_settings_modes.py`（10 项）：

- 纯逻辑：`normalize_mode` / 别名 / 非法值回退、`mode_rank` / `mode_at_least`、`check_consistency(FIELDS) == []`、`SETTINGS_MODE` 字段与默认值、小白/普通/专家字段可见性与集合包含关系、卡片与面板可见性、`shows_advanced`；
- 音色预设：`VOICE_PRESETS` 校验（id 唯一、label/instruction 非空、`cfg_scale` 在 0.5–5、含「温柔御姐」等）、`voice_preset_by_id` 返回副本、`voice_preset_labels`；
- 配置：`SETTINGS_MODE` 保存/读取 round-trip、非法值抛 `ConfigError`、`ensure_config_complete` 自动补键；
- 界面（offscreen，无窗口也可跑）：默认普通模式可见性、点「小白」→ 字段/卡片/面板隐藏且出现未保存修改 → 保存后写入 `config.py`、点「专家」全部可见、点音色预设按钮后 `BREEZE_VOICE_INSTRUCTION` 与 `BREEZE_CFG_SCALE` 被填入预设值。

## 5. 历史

- 4.10.0：新增设置三模式（小白 / 普通 / 专家）与声音模块音色风格预设；「服务商」下拉与「获取模型列表」归入普通 / 专家模式。

- 4.10.0：模型接入支持多服务商 / 自定义 API / 自动获取模型列表 / 测试连接（见 docs/MODEL_PROVIDERS.md）。
