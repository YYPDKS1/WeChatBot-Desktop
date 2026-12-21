# 语音功能（Breeze TTS / 语音消息 / 语音电话）

v4.9.0 起，WeChatBot 接入本地 **Breeze TTS**（合成）与 **SenseVoice**（识别），
让微信机器人可以发送语音消息、自动接听语音电话并用合成语音说话。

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

## 2. 设置项（设置页 →「语音（Breeze TTS / 语音消息 / 语音电话）」）

| 配置键 | 默认 | 说明 |
| --- | --- | --- |
| `ENABLE_VOICE_TTS` | `True` | 语音总开关 |
| `VOICE_REPLY_MODE` | `收到语音消息时` | 自动语音回复：`关闭` / `收到语音消息时` / `总是` |
| `VOICE_MAX_SECONDS` | `60` | 单条语音消息最长时长（微信上限 60 秒，超出截断并淡出） |
| `BREEZE_SERVER_URL` | `http://127.0.0.1:8797` | 本地 Breeze 服务地址 |
| `BREEZE_AUTO_START` | `True` | 服务未运行时自动拉起 |
| `BREEZE_VOICE_INSTRUCTION` | 温柔亲和年轻女性文案 | 传给 Breeze TTS 的音色/语气描述 |
| `BREEZE_CFG_SCALE` | `2.5` | 描述贴合度（0.5–5） |
| `ENABLE_VOICE_ASR` | `True` | 用本机 SenseVoice 识别收到的语音消息 / 电话里对方说的话 |
| `ENABLE_VOICE_CALL_ANSWER` | `True` | 自动接听语音电话 |
| `VOICE_CALL_GREETING` | `喂？知夏在呢，怎么啦～` | 接通后的开场白 |
| `VOICE_CALL_MAX_SECONDS` | `300` | 单次通话最长秒数，超过自动挂断 |

## 3. 聊天指令

- `/语音 你想说的话` —— 立即用 Breeze TTS 合成并发送一条语音消息（60 秒内）。
- `/语音回复 开` / `/语音回复 总是` / `/语音回复 关` —— 设置 `VOICE_REPLY_MODE`（“开”=收到语音消息时用语音回）。
- `/接听电话 开` / `/接听电话 关` —— 开关自动接听语音电话。

## 4. 工作流程

### 发送语音消息（`app.voice.send_voice_text`）

1. `POST /v1/audio/speech` 合成（`text` / `instruction` / `cfg_scale`），返回 24kHz s16le 裸 PCM；长文本按句切分逐段合成并拼接，超过 `VOICE_MAX_SECONDS` 截断。
2. 在独立 COM STA 线程（`_ComWorker`）里用 IPolicyConfig 把系统默认录音设备切到 `CABLE Output`。
3. 新建 UIA 工作线程（`VoiceSendUI`，避免与 soundcard 的 MTA 冲突）：`wechatauto` 切到目标会话 → 前台校验 → 点击「发语音」→ 等语音条（取消 / 发送语音）出现；点击可能因焦点被抢被系统吃掉，会自动重试；检测「未能录制音频」类弹窗。
4. 独立播放线程用 `sounddevice` 把 PCM 重采样到设备采样率（48k）并播到 `CABLE Input`，微信从 `CABLE Output` 录到 TTS 声音。
5. 点击「发送语音」，等语音条消失即完成；结束后恢复原默认麦克风。

### 收到语音消息

- 微信未转出文字时，用 SenseVoice 识别（`app.voice.transcribe_audio`）填充 `[语音消息]: ...`。
- `VOICE_REPLY_MODE=收到语音消息时` → 回复走 `send_reply(..., voice_reply=True)`：优先发语音消息，失败自动回退为文字。

### 语音电话（`VoiceCallService`）

后台守护线程 `VoiceCallWatcher` 每 1.2 秒轮询：

1. 枚举微信进程的可见顶层窗口（排除主窗 `Qt51514QWindowIcon/微信`），在全新 UIA 线程里找名字含「接听」的按钮 → 存在即视为来电弹窗。
2. 临时把默认麦克风切到 `CABLE Output`，鼠标点击「接听」。
3. 播放开场白 `VOICE_CALL_GREETING`。
4. 用默认扬声器的 **WASAPI loopback** 采集“微信里对方的声音”→ 能量 VAD（100ms 帧，静音 0.7s 切句）→ SenseVoice 识别 → `_voice_call_reply`（DeepSeek 生成简短口语回复）→ Breeze TTS → 播到 `CABLE Input`（注入麦克风）。
5. 通话窗口消失 / 超过 `VOICE_CALL_MAX_SECONDS`（点「挂断」）→ 结束并恢复默认麦克风。

## 5. 已知限制与排查

- 发送语音要求微信 4.2.x（`mmui::ChatInputView` 结构）与 VB-Cable；没有 `CABLE Output / CABLE Input` 会直接报错。
- 微信窗口被别的程序抢占前台时，点击会被“激活窗口”那一下吃掉：代码里每次点击前都会 `bring_to_front` 并校验 `GetForegroundWindow()`，失败会重试。若连续失败，切一下别的会话再切回即可恢复输入栏状态（`send_voice` 内置重试）。
- 发语音过程中**不要**把鼠标挪去点别的窗口或最小化微信（会中断录音）。
- 默认麦克风必须是 `CABLE Output` 才能让微信录到 TTS 声音（程序在发送期间自动切换，结束后恢复）。原默认麦克风为不可用设备（如坏掉的蓝牙免提）时，微信点「发语音」会弹「未能录制音频，请稍后再试」。
- 语音电话的来电窗口 UI 未能在开发机上用真实来电验证，探测逻辑是通用的“找名字含 接听 的按钮”；若微信改版导致窗口/按钮名变化，可能接不到，需要按新 UI 调整 `_ACCEPT_LABELS` / `_HANGUP_LABELS`。
- 电话对话中 AI 播报期间如果对方插话可能被截断（当前未做打断/回声消除，仅靠 loopback 静音判断切句）。
- 测试：`tests/test_voice.py` 覆盖文本清洗、WAV/重采样、合成请求（mock）、发送流程与语音电话对话循环（fake 设备）。