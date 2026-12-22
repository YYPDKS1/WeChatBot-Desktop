# 语音功能（Breeze TTS / 语音消息 / 语音电话）

v4.9.0 起，WeChatBot 接入本地 **Breeze TTS**（合成）与 **SenseVoice**（识别），
让微信机器人可以发送语音消息、自动接听语音电话并用合成语音说话。
v4.10.0 起声音模块新增 **7 个音色风格预设**（设置页「语音」卡片内「音色风格预设」一键套用，详见下文 2.1）；v4.9.4 起改为 **由接入的模型自己判断是否发语音**（默认 `VOICE_REPLY_MODE=模型判断`，AI 回复带 `[语音]` 标记就用语音消息发送）；v4.9.3 起支持 **Breeze TTS 2 运行环境一键下载并部署**（设置页「语音」卡片顶部实时进度，自动下载运行程序与模型，断点续传 + SHA-256 校验）；v4.9.2 起修复「撤销修改」等确认弹窗点不动的问题；v4.9.1 起支持 **自定义音色**（Breeze 音色库 `voices\*.breeze`，声音克隆：参考音频 + 逐字稿）。

## 1. 需要准备的本机资源

| 资源 | 位置 | 说明 |
| --- | --- | --- |
| Breeze TTS 服务 | `%LOCALAPPDATA%\WeChatBot\breeze\breeze-server.exe` | 含 `libbreeze.dll`、`models\breeze-tts-2-q8_0.gguf`、`voices\`；没有运行时会自动拉起（`BREEZE_AUTO_START`，冷启动约 1-2 分钟） |
| SenseVoice 识别模型 | `%LOCALAPPDATA%\WeChatBot\models\sense-voice\` | 需要 `model.int8.onnx` 与 `tokens.txt`（sherpa-onnx 格式） |
| VB-Audio Virtual Cable | 系统级虚拟声卡驱动 | 提供录音端 `CABLE Output` 与播放端 `CABLE Input`；发送语音时把系统默认麦克风临时切到 `CABLE Output`，TTS 音频播到 `CABLE Input`，微信就能“听到”合成语音 |
| Python 依赖 | `requirements-desktop.txt` | `numpy`、`sounddevice`、`SoundCard`、`sherpa-onnx` |

> 资源目录可用环境变量覆盖：`WECHATBOT_BREEZE_DIR`、`WECHATBOT_SENSEVOICE_DIR`、`WECHATBOT_BREEZE_URL`。

Breeze 服务手动启动示例（通常不需要，程序会自动拉起）：

```
breeze-server.exe models\breeze-tts-2-q8_0.gguf --host 127.0.0.1 --port 8797 --ws-port -1 --voices-dir voices --split-chars 300
```

### 一键下载并部署（4.9.3 起）

设置 →「消息与群聊」→「语音（Breeze TTS / 语音消息 / 语音电话）」卡片顶部的「Breeze TTS 2 运行环境（本地语音合成）」面板会自动检测本地是否已有 `breeze-server.exe`、`libbreeze.dll` 与模型 `breeze-tts-2-q8_0.gguf`，角标显示「已就绪 / 未安装」；未安装时列出缺失项、预计下载体积与部署位置。

点「一键下载并部署」即可自动完成（不用手动放文件，也不用开浏览器）：

| 阶段 | 内容 | 下载源（自动回退） | 校验 |
| --- | --- | --- | --- |
| 运行程序 | `breeze-tts-2-v0.1.7-windows-x64-vulkan.zip`（约 70 MB），去顶层目录解压出 `breeze-server.exe`、`libbreeze.dll` 等 | `gh-proxy.org` → `v6.gh-proxy.com` → GitHub 直连 → `ghproxy.net` | SHA-256 |
| 模型 | `breeze-tts-2-q8_0.gguf`（3.32 GB）→ `breeze\models\` | 魔搭 ModelScope 镜像（国内高速）→ hf-mirror → HuggingFace | SHA-256 |

- **实时进度**：面板内置进度条（运行程序 + 模型整体进度）与状态文案，每 150 ms 刷新一次，显示百分比、已下载/总量、速度、预计剩余时间与当前下载源；校验、解压阶段也有对应提示。
- **取消与断点续传**：下载中点「取消下载」会保留已下载的 `.part` 文件（`breeze\.download\`、`models\*.part`），下次按钮变为「继续下载并部署」，从断点继续（HTTP Range）。
- **失败自动重试与回退**：每个源最多重试 3 次；连续失败或 SHA-256 校验不通过会删掉半成品并换下一个源；全部源都失败才报错。
- **磁盘空间检查**：真正的下载开始前会先检查磁盘剩余空间（运行程序 + 模型 + 解压余量），不足时直接提示清理磁盘，不会白下。
- 部署完成后音色库、试听、语音消息与语音电话立即可用（Breeze 服务未运行会自动拉起，首次冷启动约 1–2 分钟）；本机已装过 Breeze 时面板直接显示「已就绪」并隐藏下载按钮。
- 相关实现：`app/breeze_setup.py`（`breeze_install_status()`、`install_breeze_tts()`、`DownloadSpec`）、`ui/pages/settings_page.py` 的「Breeze TTS 2 运行环境」面板；单元测试 `tests/test_breeze_setup.py`（14 项，本地 HTTP mock，不联网）。

## 2. 设置项（设置页 →「语音（Breeze TTS / 语音消息 / 语音电话）」）

| 配置键 | 默认 | 说明 |
| --- | --- | --- |
| `ENABLE_VOICE_TTS` | `True` | 语音总开关 |
| `VOICE_REPLY_MODE` | `模型判断` | 自动语音回复：`模型判断`（默认，AI 回复带 `[语音]` 标记才发语音）/ `收到语音消息时`（对方发语音就语音回，AI 标记也生效）/ `总是` / `关闭` |
| `VOICE_MAX_SECONDS` | `60` | 单条语音消息最长时长（微信上限 60 秒，超出截断并淡出） |
| `BREEZE_SERVER_URL` | `http://127.0.0.1:8797` | 本地 Breeze 服务地址 |
| `BREEZE_AUTO_START` | `True` | 服务未运行时自动拉起 |
| `BREEZE_VOICE_ID` | 空 | 4.9.1：Breeze 音色库里的自定义音色名（字母/数字/`-`/`_`，≤64 字符）；留空 = 按 `BREEZE_VOICE_INSTRUCTION` 做语音设计。设置页用下拉框选择（面板内管理） |
| `BREEZE_VOICE_INSTRUCTION` | 温柔亲和年轻女性文案 | 传给 Breeze TTS 的音色/语气描述；选用音色库音色时作为语气/风格指导 |
| `BREEZE_CFG_SCALE` | `2.5` | 描述贴合度（0.5–5） |
| `ENABLE_VOICE_ASR` | `True` | 用本机 SenseVoice 识别收到的语音消息 / 电话里对方说的话 |
| `ENABLE_VOICE_CALL_ANSWER` | `True` | 自动接听语音电话 |
| `VOICE_CALL_GREETING` | `喂？知夏在呢，怎么啦～` | 接通后的开场白 |
| `VOICE_CALL_MAX_SECONDS` | `300` | 单次通话最长秒数，超过自动挂断 |

### 由模型自己判断是否发语音（4.9.4）

不再只靠固定模式——默认 `VOICE_REPLY_MODE=模型判断`，由接入的模型（DeepSeek）自己决定每条回复要不要用语音发：

- **注入提示**：常规聊天（`get_deepseek_response(..., store_context=True)`，非摘要、非语音电话、非主动消息）会在本次请求的 system prompt 末尾临时追加 `voice.AI_VOICE_HINT`（只进本次请求，不写入 `prompts/*.md`、不写聊天上下文）；`ENABLE_VOICE_TTS=False` 或模式为 `关闭` 时不注入。
- **AI 标记**：模型想让这条回复用语音说时，在回复最前面写 `[语音]`（也认 `【语音】` / `[发语音]` / `[语音回复]` / `[voice]`，不匹配收到的 `[语音消息]` 前缀）。`voice.split_voice_marker(reply)` 解析并去掉标记（没有标记时原文原样返回）；标记不会被朗读，也不会留在聊天上下文（`_replace_last_assistant_context` 同步清理）。
- **决策** `voice.decide_voice_reply(mode, ai_marker=, got_voice_message=)`：`模型判断` = 有标记才语音；`收到语音消息时` = 对方发语音 或 有标记；`总是` = 全语音；`关闭` = 不自动语音（`/语音` 指令不受影响）。命中后走 `send_reply(..., voice_reply=True)`：Breeze TTS 合成 → 虚拟声卡注入 → 发送语音消息，失败自动回退为文字发送。
- **实测（2026-12-22，DeepSeek deepseek-flash + 角色1 prompt）**：发「试着发个语音给我」→ 模型回复 `[语音] 嗯，试一下。能听清吗？` → 去掉标记后经 `send_reply(voice_reply=True)` 真实发出 4.2 秒语音消息到「文件传输助手」；普通闲聊不产生标记、按文字发送。
- **其他路径防泄漏**：语音电话回复、提醒确认、错误回复等也会移除可能出现的 `[语音]` 标记；朗读前 `clean_voice_text()` 同样会去掉 `[语音]`，不会念出“语音”两个字。
- 提示词原文见 `app/voice.py` 的 `AI_VOICE_HINT`；纯逻辑函数 `split_voice_marker` / `decide_voice_reply` / `auto_voice_enabled` / `auto_voice_hint` 都有单测（`tests/test_voice.py::VoiceMarkerTests`）。

### 音色风格预设（4.10.0）

设置 →「消息与群聊 → 语音」卡片里，「音色 / 语气描述」上方新增「音色风格预设（点一下即可套用）」按钮行（`app/voice.py::VOICE_PRESETS`，7 个）：

| 预设 | id | 风格 | 写入「音色 / 语气描述」的描述 |
| --- | --- | --- | --- |
| 温柔御姐 | `yujie` | 成熟温柔、慵懒带笑 | 成熟温柔的御姐音，声音偏低沉柔和，带一点慵懒的笑意，语速略慢，句尾自然上扬，像在耳边轻声聊天。 |
| 清甜少女 | `tianmei` | 干净清澈的少女音 | 清甜明亮的少女音，声音干净清澈，语气活泼自然，带一点天真的笑意，语速轻快，口语化生活化。 |
| 元气活力 | `yuanqi` | 元气满满的活泼女声 | 元气满满的年轻女声，语调明亮上扬，充满活力与热情，语速稍快，像和好朋友开心地聊天。 |
| 知性女主播 | `zhixing` | 从容温润的电台女声 | 知性从容的电台女主播音色，吐字清晰，声音温润有质感，语速平稳，语气亲切大方。 |
| 清冷疏离 | `qingleng` | 清冷淡然的女声 | 清冷疏离的年轻女声，音色干净偏冷，语调平静克制，语速偏慢，带一点漫不经心的感觉。 |
| 温暖男声 | `wennan` | 沉稳有磁性的男声 | 温暖沉稳的年轻男声，音色低沉有磁性，语气温柔耐心，语速适中，像可靠的邻家哥哥。 |
| 清朗少年 | `qinglang` | 清爽阳光的少年音 | 清朗干净的少年音，声音清爽明亮，语气阳光自然，语速适中，带一点少年感。 |

- 点一下预设按钮：把对应描述填入「音色 / 语气描述」（`BREEZE_VOICE_INSTRUCTION`），同时把「描述贴合度」（`BREEZE_CFG_SCALE`）设为 `2.5`；状态栏提示「已套用「××」预设（点击「保存设置」生效，可继续手动修改）」，标题栏出现「有未保存的修改」。
- 预设只是快捷填充，不会锁定：套用后仍可继续修改文字或贴合度，也可以继续用下方的自定义音色（声音克隆）覆盖；点击「保存设置」后写入 `config.py` 生效。
- Python 接口：`voice.VOICE_PRESETS`（元组）、`voice.voice_preset_by_id(preset_id)`（返回副本，找不到为 `None`）、`voice.voice_preset_labels()`。
- 测试：`tests/test_settings_modes.py::VoicePresetTests`（校验 id 唯一、label / instruction 非空、`cfg_scale` 在 0.5–5、含温柔御姐等；`voice_preset_by_id` 返回副本）。

## 3. 自定义音色（声音克隆，4.9.1）

设置页「消息与群聊 → 语音」卡片底部有「自定义音色（Breeze 音色库 · 声音克隆）」面板：

- **音色下拉框**（绑定 `BREEZE_VOICE_ID`）：第一项「不使用音色库 · 按上方『音色 / 语气描述』设计音色」为空值；其余项来自 `GET /v1/voices`（显示 `音色名 · 参考时长 · 说明`）。选中后仍可保留 instruction 作为语气/风格指导，点右上角「保存设置」后语音消息、语音电话都用这个音色。
- **刷新音色库**：重新读取 `GET /v1/voices`（不会自动拉起 Breeze；服务没运行时提示「服务未运行」）。
- **试听所选音色**：不等保存，直接用当前下拉选项 + 表单里当前的「音色 / 语气描述」与 CFG 值调用 `POST /v1/audio/speech` 合成一句并本机扬声器播放（首次合成需要加载模型约 1~2 分钟；服务未运行时按 `BREEZE_AUTO_START` 自动拉起）。
- **新建自定义音色**：参考音频（WAV，5~15 秒清晰人声最佳，上传前要求存在且扩展名 `.wav`）+ 参考音频逐字稿（`ref_text`，须与参考音频说的话一致）+ 音色名（只能字母/数字/`-`/`_`，≤64 字符，即音色 id，如 `zhixia`）+ 可选说明（≤4096 字节）→ `POST /v1/voices`（multipart：`ref_audio`、`ref_text`、`name`、`description`）。Breeze 在 `breeze\voices\` 保存 `<name>.breeze` 并立即生效；保存成功后界面自动选中该音色并标记为未保存修改，点「保存设置」写入 `config.py` 后生效。
- **删除所选音色**：确认后 `DELETE /v1/voices/<id>`（只从服务内存卸载）+ 删除 `breeze\voices\<id>.breeze` 文件（不可恢复），并把下拉框重置为「不使用音色库」。

`app/voice.py` 对应封装：

| 函数 | 请求 | 说明 |
| --- | --- | --- |
| `list_breeze_voices(base_url, timeout=5, auto_start=False)` | `GET /v1/voices` | 返回 `[{id, frames, seconds, encode_ms, saved, ref_text, description, metadata}]`，过滤非法项；服务不可用返回 `[]` |
| `save_breeze_voice(name, ref_audio_path, ref_text, description="", ...)` | `POST /v1/voices`（multipart） | 校验音色名 / 逐字稿 / WAV 文件后上传，成功返回服务端 JSON（含 `id`、`seconds` 等），失败抛 `VoiceError` |
| `remove_breeze_voice(voice_id, ...)` | `DELETE /v1/voices/<id>` + 删文件 | 返回 `{id, removed_from_server, file_deleted}`；服务没在跑也允许直接删 `.breeze` 文件 |

合成链路：`synthesize(..., voice_id=...)` 把 `voice_id` 作为 form 字段附加到 `POST /v1/audio/speech`；`synthesize_for_settings()` 从配置读取 `BREEZE_VOICE_ID` 透传（非法音色名会被 `get_voice_settings()` 清空，避免把坏值传给服务端；未知 id 服务端返回 404，不会静默回退）。

> 注意：音色名不能包含中文或空格（Breeze 服务端限制，`VOICE_ID_PATTERN = ^[A-Za-z0-9_-]{1,64}$`）；参考音频建议单人、无背景音乐；克隆效果取决于参考音频质量与逐字稿准确度。实测（2026-12-22 本机 Breeze 服务）：3.36 秒参考音频保存 0.5 秒完成 → 列表可见 → 带 `voice_id` 合成成功 → 未知音色 404 → 删除后 `voices\` 清理干净。

## 4. 聊天指令

- `/语音 你想说的话` —— 立即用 Breeze TTS 合成并发送一条语音消息（60 秒内）。
- `/语音回复 模型` / `/语音回复 开` / `/语音回复 总是` / `/语音回复 关` —— 设置 `VOICE_REPLY_MODE`（`模型`=由 AI 自己判断要不要发语音，默认；`开`=收到语音消息时用语音回）。
- `/接听电话 开` / `/接听电话 关` —— 开关自动接听语音电话。

## 5. 工作流程

### 发送语音消息（`app.voice.send_voice_text`）

1. `POST /v1/audio/speech` 合成（`text` / `instruction` / `cfg_scale`），返回 24kHz s16le 裸 PCM；长文本按句切分逐段合成并拼接，超过 `VOICE_MAX_SECONDS` 截断。
2. 在独立 COM STA 线程（`_ComWorker`）里用 IPolicyConfig 把系统默认录音设备切到 `CABLE Output`。
3. 新建 UIA 工作线程（`VoiceSendUI`，避免与 soundcard 的 MTA 冲突）：`wechatauto` 切到目标会话 → 前台校验 → 点击「发语音」→ 等语音条（取消 / 发送语音）出现；点击可能因焦点被抢被系统吃掉，会自动重试；检测「未能录制音频」类弹窗。
4. 独立播放线程用 `sounddevice` 把 PCM 重采样到设备采样率（48k）并播到 `CABLE Input`，微信从 `CABLE Output` 录到 TTS 声音。
5. 点击「发送语音」，等语音条消失即完成；结束后恢复原默认麦克风。

### 收到语音消息

- 微信未转出文字时，用 SenseVoice 识别（`app.voice.transcribe_audio`）填充 `[语音消息]: ...`。
- `VOICE_REPLY_MODE=模型判断`（默认）→ 由 AI 自己判断：回复里带 `[语音]` 标记就走 `send_reply(..., voice_reply=True)` 优先发语音消息，失败自动回退为文字；`收到语音消息时`：对方发语音就用语音回（AI 标记 `[语音]` 也生效）；`总是`：所有回复都用语音；`关闭`：只发文字。

### 语音电话（`VoiceCallService`）

后台守护线程 `VoiceCallWatcher` 每 1.2 秒轮询：

1. **主窗识别**：枚举所有 `Qt51514QWindowIcon` + 标题「微信」的顶层窗口，排除带 `WS_EX_TOPMOST(0x8) | WS_EX_TOOLWINDOW(0x80)` 的置顶/工具窗。⚠️ 来电托盘窗与主窗**同名同类**，`FindWindow("Qt51514QWindowIcon","微信")` 在来电时会先命中托盘窗，不能直接用。
2. **来电检测**：枚举微信进程（主窗 PID）的可见顶层窗口（排除主窗），在全新 UIA 线程里找 `ButtonControl` 名称含「接听」的窗口。实测微信 4.2.x 来电托盘窗：
   - Win32：类 `Qt51514QWindowIcon`、标题 `微信`、扩展样式 `0x188`，位于屏幕右下角（1920×1080 下 rect `(1610,926,1926,1040)`）；
   - UIA：`WindowControl ClassName='mmui::VOIPTrayWindow' AutomationId='VOIPTrayWindow'`，内部有 `TextControl(aid=voip_caller_name)` 来电者昵称、`TextControl 'xxx邀请你语音通话.'`、`ButtonControl '拒绝'` / `ButtonControl '接听'`（`mmui::XButton`，接听中心 `(1891,1005)`）。
3. 临时把默认麦克风切到 `CABLE Output`，鼠标点击「接听」（点击前 `bring_to_front` 并校验前台；`_click_call_control_impl` 优先找 `ButtonControl`，找不到时兜底找任意非容器控件）。
4. 接听后托盘窗关闭，微信弹出**通话窗**：Win32 类 `Qt51514QWindowIcon`、标题 `微信音视频通话 `（带尾随空格）、扩展样式 `0x100`，里面是头像/昵称/计时 + 「麦克风已开」「挂断」「扬声器已开」三个圆形按钮。`find_call_window()` 按标题关键字（音视频通话 / 语音通话 / 视频通话）找到它，之后的存活判断、对话循环、挂断都用它的句柄（实测点接听后 1 秒内出现）。
5. 播放开场白 `VOICE_CALL_GREETING`。
6. 用默认扬声器的 **WASAPI loopback** 采集“微信里对方的声音”→ 能量 VAD（100ms 帧，静音 0.7s 切句）→ SenseVoice 识别 → `_voice_call_reply`（DeepSeek 生成简短口语回复）→ Breeze TTS → 播到 `CABLE Input`（注入麦克风）。
7. 通话窗口消失（对方挂断）/ 超过 `VOICE_CALL_MAX_SECONDS`（在通话窗里点「挂断」）→ 结束并恢复默认麦克风。

## 6. 已知限制与排查

- 发送语音要求微信 4.2.x（`mmui::ChatInputView` 结构）与 VB-Cable；没有 `CABLE Output / CABLE Input` 会直接报错。
- 微信窗口被别的程序抢占前台时，点击会被“激活窗口”那一下吃掉：代码里每次点击前都会 `bring_to_front` 并校验 `GetForegroundWindow()`，失败会重试。若连续失败，切一下别的会话再切回即可恢复输入栏状态（`send_voice` 内置重试）。
- 发语音过程中**不要**把鼠标挪去点别的窗口或最小化微信（会中断录音）。
- 默认麦克风必须是 `CABLE Output` 才能让微信录到 TTS 声音（程序在发送/接听期间自动切换，结束后恢复）。原默认麦克风为不可用设备（如坏掉的蓝牙免提）时，微信点「发语音」会弹「未能录制音频，请稍后再试」。
- 语音电话链路已用真实来电验证（2026-12-22）：来电检测 → 接听 → 切换通话窗 → 开场白 → 对方说话 loopback 识别（SenseVoice 识别出 “Hello hello.”）→ 回声回复经虚拟麦克风播回。若微信改版导致窗口/按钮名变化，可调整 `_ACCEPT_LABELS` / `_HANGUP_LABELS` / `_CALL_WINDOW_TITLE_KEYWORDS`。
- 电话对话中 AI 播报期间如果对方插话可能被截断（当前未做打断/回声消除，仅靠 loopback 静音判断切句）。
- 若来电时默认麦克风原本就是 `CABLE Output`（比如声卡默认设备被系统改成了虚拟声卡），接听后仍能工作，但通话结束不会“恢复”成真实麦克风——建议把系统默认录音设备设成真实麦克风。
- 自定义音色：音色名只能用字母 / 数字 / `-` / `_`（不能用中文或空格）；删除音色会同时删掉 `voices\<id>.breeze` 文件，不可恢复；试听使用本机默认播放设备，合成期间需等待（首次会拉起 Breeze 加载模型）。
- 测试：`tests/test_voice.py`（67 项）覆盖文本清洗、`[语音]` 标记解析与 `decide_voice_reply` 决策矩阵、提示词注入开关、WAV/重采样、合成请求（mock）、voice_id 透传与音色库列表/保存/删除（mock）、发送流程与语音电话对话循环（fake 设备）；`tests/test_breeze_setup.py`（14 项）覆盖状态检测、下载解压部署、断点续传、多源回退、取消保留断点、路径穿越防护、磁盘空间检查；全量 460 项通过（2026-12-22，含 `tests/test_voice.py` 67 项、`tests/test_breeze_setup.py` 14 项、`tests/test_settings_modes.py` 10 项）。
- 4.10.0：声音模块新增 7 个音色风格预设（`app/voice.py::VOICE_PRESETS`：温柔御姐 / 清甜少女 / 元气活力 / 知性女主播 / 清冷疏离 / 温暖男声 / 清朗少年），设置页「语音」卡片内新增「音色风格预设（点一下即可套用）」按钮行，点击即写入 `BREEZE_VOICE_INSTRUCTION` 并把 `BREEZE_CFG_SCALE` 设为 2.5；`voice_preset_by_id()` / `voice_preset_labels()`；同一版本设置页推出小白 / 普通 / 专家三种设置模式（详见 [SETTINGS_MODES.md](SETTINGS_MODES.md)），并新增全局 Agent 的 `send_voice` 工具（见 [GLOBAL_AGENT.md](GLOBAL_AGENT.md)）。
- 4.9.4：由接入的模型自己判断是否发语音：`VOICE_REPLY_MODE` 新增默认值 `模型判断`（AI 回复带 `[语音]` 标记即用 Breeze TTS 合成语音消息发送，标记从正文与上下文移除，失败回退文字）；`收到语音消息时` 也支持 AI 主动标记 `[语音]`；`/语音回复 模型 | 开 | 总是 | 关`；修复文字让机器人「发条语音给我」时只回文字/口头假装发语音的问题。
- 4.9.3：新增「Breeze TTS 2 运行环境」面板与一键下载并部署（`app/breeze_setup.py`）：检测 `breeze-server.exe` / `libbreeze.dll` / 模型 `breeze-tts-2-q8_0.gguf`，缺失时一键下载部署并实时显示进度（进度条 + 百分比 + 已下载/总量 + 速度 + 剩余时间 + 下载源），支持取消（保留断点）、断点续传、多源自动回退与 SHA-256 校验；模型优先魔搭 ModelScope 镜像（实测 16.86 MB/s），运行程序走 GitHub 发布包镜像；部署完成后自动刷新音色库状态。
- 4.9.2：修复主窗口刷新标题栏时抢焦点导致模态弹窗（如设置页「撤销修改」确认框）点不动、关不掉的问题；修复「启用语音识别」开关误显示为文本框导致设置页一直提示「有未保存的修改」的问题。
