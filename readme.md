# WeChatBot 桌面版

> 一个原生 Windows 桌面应用：黑白极简、ChatGPT 风格的界面，把微信自动回复、角色提示词、记忆、提醒、角色论坛、日志和设置全部整合在**同一个 App** 里。不是网页版，不需要浏览器，也不需要分别启动后台和 Bot。

> **在线官网**：https://yypdks1.github.io/WeChatBot-Desktop/　｜　**下载**：https://github.com/YYPDKS1/WeChatBot-Desktop/releases


![WeChatBot](assets/banner.png)

![界面预览（4.9.4）](screenshots/overview.png)

## 亮点

- **原生桌面体验**：PySide6 / Qt 原生窗口，浅色与深色两套黑白主题，系统托盘后台运行。
- **ChatGPT 风格布局**：左侧工作区与最近对话、右侧沉浸式对话页；既可以在本机「测试对话」里试聊角色（不发送到微信），也可以查看真实微信会话上下文。
- **私聊 / 群聊分开**：侧栏分为「测试对话 / 微信私聊 / 微信群聊」，聊天页标出会话类型并显示群成员昵称；Bot 依据群成员元数据识别群聊，群聊严格走 @ / 关键词触发，也可在「监听与用户」手动指定类型。
- **全部由 DeepSeek 官方 API 驱动**：对话、测试对话、表情/图片理解、联网搜索、网页阅读、情绪判断、提醒解析、记忆总结、提示词生成、角色论坛与 NPC 全部使用 DeepSeek 官方接口；只需填写一次 DeepSeek API Key（`deepseek-flash`，可选 `deepseek-v4-pro`）。图片理解使用 DeepSeek Flash 原生图像输入，联网搜索与网页阅读使用 `deepseek_web_search` / `deepseek_read_url` 服务端工具。
- **支持最新版微信（4.2.x）**：4.5.0 起自动选择微信控制后端——旧版 4.1.2.x 继续用 `wxautox4_wechatbot`，**4.1.12+ / 最新 4.2.x 自动切换到 `wechatauto-replica`**（本地数据库轮询监听 + UIA/坐标-OCR 发送，无需降级微信）；本机已在微信 **4.2.1.56** 实测启动、监听、收发文本/图片、表情截图/识别、朋友圈发布、`/画图` 图片发送链路与安装版 Bot 启动。详见 [最新版微信兼容说明](docs/LATEST_WECHAT.md)。
- **4.5.1 发送稳定性修复**：修复最新版微信下 UIA 回车异常导致文本消息“显示失败但实际已发出/重复发送”的问题——改为 UIA 打开/粘贴 + WinInput 回车 + 输入框清空/数据库回读确认；无法确认时禁止上层自动重试，避免重复消息。同时把 `uiautomation` 的原生 DLL 和其依赖的 `numpy` 打进安装包，修复冻结版 UIA 不可用、只能降级 OCR 导致发送很慢/失败的问题。
- **4.9.0 语音功能（Breeze TTS）**：接入本机 Breeze TTS（合成）与 SenseVoice（识别）。微信里发 `/语音 文字` 即可发语音消息；「语音回复模式」设为“收到语音消息时 / 总是”时回复自动发成语音（失败回退文字）；收到的语音消息微信没转出文字时用 SenseVoice 本机识别；后台自动接听语音电话：点接听 → 播开场白 → 扬声器回环听对方说话 → DeepSeek 简短口语回复 → 合成语音经 VB-Cable 注入麦克风对讲。需要本机安装 VB-Audio Virtual Cable 与 Breeze/SenseVoice 资源，详见 [语音功能](docs/VOICE.md)。
- **4.9.4 由接入的模型自己判断是否发语音**：不再只靠固定模式——`VOICE_REPLY_MODE` 新增并默认 `模型判断`：常规聊天会在本次请求里临时给 AI 注入「发语音能力」说明（只进本次请求，不改 prompt 文件），AI 觉得该用声音说时（你让它发语音 / 想听它的声音、收到语音消息、撒娇哄睡等）会在回复开头带 `[语音]` 标记，程序去掉标记后用 Breeze TTS 合成语音消息发给对方（失败自动回退为文字）；普通文字聊天不加标记，标记也不进正文、不留上下文；`收到语音消息时` 模式同样支持 AI 主动标记 `[语音]`；聊天指令 `/语音回复 模型 | 开 | 总是 | 关`。
- **4.9.3 Breeze TTS 2 一键下载并部署（实时进度）**：设置 →「语音」卡片顶部新增「Breeze TTS 2 运行环境（本地语音合成）」面板，自动检测本地是否已有 `breeze-server.exe`、`libbreeze.dll` 与模型 `breeze-tts-2-q8_0.gguf`，缺失时点「一键下载并部署」即可自动下载运行程序（v0.1.7 Windows x64 Vulkan，约 70 MB，GitHub 发布包镜像自动回退）和模型（3.32 GB，魔搭 ModelScope 高速镜像优先、断点续传、SHA-256 校验）；**实时显示进度条、百分比、已下载/总量、速度、剩余时间与下载源**，支持取消（保留断点，下次点「继续下载并部署」接着下）；部署完成后音色库、试听、语音消息与语音电话直接可用，不用再手动放文件。
- **4.9.2 修复设置页弹窗点不动 / 关不掉 + 永远提示「有未保存的修改」**：修复主窗口每次被激活都用 `SetWindowPos` 刷新标题栏配色、把焦点从模态弹窗（如设置页「撤销修改」确认框）抢回主窗口，导致主窗口与弹窗反复抢焦点、弹窗的「继续编辑 / 撤销修改 / 关闭」全部点不动的问题（刷新时带 `SWP_NOACTIVATE`，存在模态弹窗时不再重复刷新）；修复「启用语音识别（`ENABLE_VOICE_ASR`）」开关被误显示成文本框、设置页一直显示「● 有未保存的修改」且保存/撤销都清不掉的问题（同时为布尔字段加兜底渲染，以后误放也不会退化成文本框）。- **4.9.1 自定义音色（声音克隆）+ 语音电话实测修复**：语音设置卡片底部新增「自定义音色（Breeze 音色库）」面板——下拉选择 Breeze 音色库里保存的音色（`BREEZE_VOICE_ID`，留空仍按「语音描述」设计音色）、试听所选音色、用参考音频 WAV + 逐字稿新建克隆音色（`POST /v1/voices`，保存即生效并自动选中）、删除所选音色（确认后卸载并删除 `.breeze` 文件），语音消息与语音电话都会用所选音色；同时修复真实来电时来电托盘窗与主窗同名导致找不到「接听」、接听后未切换到通话窗的问题（实测真实来电接听 → 开场白 → 听对方说话 → 语音回复）。详见 [语音功能](docs/VOICE.md)。
- **4.8.1 二维码恢复彩色**：官网与「关于」页的微信收款码（支持开发者）和加好友码均改为彩色显示，不再做黑白处理；收款码使用微信支付原始绿色卡片，加好友码恢复了彩色头像与微信绿色图标。其余网站/应用界面仍保持黑白 ChatGPT 风格。
- **4.8.0 全局大脑与对话行动**：Bot 现在有一份跨聊天的实时“共同经历”（最近对话、计划、未完成约定、正在进行的行动），会真正听懂“发朋友圈 / 发九宫格 / 快发一个 / 你去发朋友圈”：直接复用已有自拍/风景发九宫格朋友圈；长耗时拍照可被“不用发给我 / 别发了 / 你去发朋友圈”在数秒内叫停或改道；“发九宫格给我”仍按发照片处理。清理了“不愿用 AI 生成自拍”等过时记忆冲突，并加入更自然的行为准则与主动消息续聊。详见 [全局大脑](docs/GLOBAL_BRAIN.md)。
- **4.7.0 自动检测更新**：启动时及后台定时检查 GitHub Releases；发现新版本时弹窗展示版本/更新说明，可打开下载页、查看发布页、忽略此版本（可在「关于」取消忽略）。只提示，不自动下载或静默安装。详见 [自动检测更新](docs/AUTO_UPDATE.md)。
- **4.6.2 支持开发者 / 联系开发者**：关于页新增微信二维码卡片（自愿支持 / 添加开发者微信）；README 与使用说明同步；项目主页指向本项目 GitHub 仓库。
- **4.6.1 修复“要照片不肯发”**：当对方说“你的自拍呢 / 发我几张自拍 / 发我几张风景照 / 我要九宫格，六张风景三张自拍”等，不再交给 AI 自由发挥（之前它会入戏说“拍不好、删了、再等等”或拒绝用 AI 生成），改为直接按数量用本地 ComfyUI 生成并逐张发送：自拍沿用之前照片的外观（黑色长直发、米白针织衫、胶片感）、风景用预设生活场景；单次最多 9 张，先回一句再一张张发，最后汇总。普通聊天仍可用最多 2 个 `[画图]` 标记。详见 [照片请求说明](docs/PHOTO_REQUESTS.md)。
- **自动发朋友圈 (4.6.0)**：按每天设定时间用 DeepSeek 生成自然文案，可选调用本机 ComfyUI 生成 2K 配图，再由最新微信后端自动发布；支持公开/仅自己可见、每天上限、补发窗口、避免重复、手动「立即发布一条 / 仅自己可见测试 / 取消待执行」与状态查看。**默认关闭**，在「设置 → 消息与群聊 → 自动发朋友圈」开启；详见 [自动发朋友圈说明](docs/AUTO_MOMENTS.md)。
- **自动通过好友申请 (4.6.0)**：开启后定期检查「新的朋友」并点击接受（每日上限、检查间隔、安静时段；仅最新微信后端支持）。**默认关闭**，会自动通过陌生人/营销号，请确认风险后再在设置中开启；详见 [自动通过好友申请](docs/AUTO_FRIEND_ACCEPT.md)。
- **活人感：生活模拟 + 全局记忆 (4.6.0)**：每天生成一套生活安排（在做什么、在哪、心情、小事），并让所有私聊/群聊、主动消息和朋友圈共用同一份当前状态；同时把各聊天里重要的长期事实汇总成跨聊天全局记忆，注入所有聊天与朋友圈。默认开启，可在「设置 → 消息与群聊 → 活人感与全局记忆」关闭；详见 [生活模拟与全局记忆](docs/LIFE_AND_MEMORY.md)。
- **表情与图片识别**：通过截图微信聊天控件并交给 DeepSeek Flash 做图像理解，动画表情不再是 `[动画表情]` 占位；识别结果会连同群/发送者信息进入上下文。
- **快速响应模式**：默认关闭固定 4–6 秒拟人等待与思考模式（`thinking: disabled`），合并消息等待 2 秒，普通聊天只调用一次 DeepSeek，不再有额外联网检测调用；可在设置里重新开启拟人节奏。
- **每个聊天专属 Workspace + AI 干活**：每个微信会话/测试对话都有独立工作区（`%USERPROFILE%\WeChatBot\Workspaces\`），在聊天里发 `/工作` 或“帮我做个表格发给我/写一份周报发我”即可让 AI 读写文件、生成 Word/Excel/PPT/Markdown/ZIP，并自动把成果发回微信或在工作区打开。所有文件操作严格限制在该聊天工作区内，不执行系统命令，不能访问工作区外的文件。
- **本地图像生成（ComfyUI）**：聊天中需要图片时，调用本机 ComfyUI 的 **Z-Image-Turbo** 生成 720P 画面，再用 **SeedVR2 7B** 超分到 2K，作为图片消息发给用户（私聊/群聊）；支持 `/画图 描述`、自然语言（“帮我画一张猫/来张竖版手机壁纸”）和 AI 自动配图（`[画图: …]`）。测试对话内联展示 2K 图片；工作区 Agent 也可用 `generate_image` 生成海报/插画等；全程只使用本地 ComfyUI，不调用云端生图 API。
- **单文件应用**：打包为单个 `WeChatBot.exe`；安装包装好后桌面只有一个 WeChatBot 快捷方式。
- **完整功能**：多好友/群聊监听、群聊触发规则、角色提示词与 AI 生成、图片/表情识别、联网搜索、网页链接读取、主动消息、临时/核心记忆、定时提醒、角色论坛与 NPC、定时重启、文字指令。
- **可靠性修复**：修复了原版中上下文编辑条件写反、聊天处理线程异常退出、路径依赖当前目录、群聊类型识别、管理接口越权路径、定时重启失联、微信控制库授权校验、日志重复/丢失等一批问题；Bot 由桌面端托管，异常退出可在日志中定位。
- **数据本地化与迁移**：配置、提示词、聊天记录和记忆都在本机 `%LOCALAPPDATA%\WeChatBot`；支持一键备份/恢复、从旧版项目目录导入。

## 安装

直接运行发布目录里的安装包：

```
release\WeChatBot_Setup_4.9.4.exe
```

默认安装到 `%LOCALAPPDATA%\Programs\WeChatBot`（无需管理员权限）。首次启动会把安装包内附带的数据快照复制到 `%LOCALAPPDATA%\WeChatBot`，之后升级不覆盖数据。

运行前提：Windows 10/11 x64，微信电脑版 **4.2.x（最新版）或 4.1.12+** 已登录（旧版 4.1.2.x 仍兼容）；在「设置 → 模型」中填写你的 DeepSeek 官方 API Key（其余模型卡片留空即共用）。

完整操作说明见 [使用说明.md](使用说明.md)。

## 开发

```powershell
# 安装运行依赖（源码运行时）
python -m pip install -r requirements-desktop.txt

# 直接运行桌面端（开发模式）
python desktop_entry.py

# 生成图标资源、默认数据快照并构建单文件 EXE + 安装包
powershell -ExecutionPolicy Bypass -File tools\build.ps1
```

构建产物：

- `dist\WeChatBot.exe`：单文件桌面应用（含全部依赖与数据快照）。
- `release\WeChatBot_Setup_4.9.4.exe`：安装包（Inno Setup 7）。

开发模式下数据仍沿用项目目录（`config.py`、`prompts/`、`CoreMemory/` 等）；语音资源（`breeze/`、`models/sense-voice/`）开发模式优先找项目根，找不到时回退 `%LOCALAPPDATA%\WeChatBot`（也可用 `WECHATBOT_BREEZE_DIR` / `WECHATBOT_SENSEVOICE_DIR` 指定）；打包运行时数据位于 `%LOCALAPPDATA%\WeChatBot`。可用环境变量 `WECHATBOT_DATA_DIR` 指定其他数据目录，`WECHATBOT_PORTABLE=1` 或可执行文件旁放置 `portable.flag` 启用便携模式（数据放在可执行文件同级的 `data/`）。

4.6.0 新增的数据文件同样位于数据目录：`life_state.json`（当天生活状态）、`global_memory.json`（跨聊天全局记忆）、`global_memory_state.json`（提取水位）、`moments_state.json`（自动朋友圈状态/最近发布）、`moments_trigger.json`（立即发布请求）、`friend_accept_state.json`（每日通过好友计数）。它们只保存在本机，升级不覆盖。

### 目录结构

| 路径 | 说明 |
| --- | --- |
| `desktop_entry.py` | 桌面端入口（GUI / `--bot` 工作进程） |
| `app/` | 桌面应用的核心服务：配置、提示词、上下文、记忆、提醒、模型、论坛、DeepSeek 封装（`deepseek.py`）、本地图像生成（`imagegen.py`，ComfyUI Z-Image-Turbo + SeedVR2）、安全工作区（`workspaces.py` / `workspace_agent.py`）、Bot 托管与内网控制通道 |
| `ui/` | 原生 Qt 界面：主题、组件、页面、主窗口与工作区弹窗（`workspace_dialog.py`） |
| `bot.py` | 微信机器人运行逻辑（桌面端以子进程方式托管）；自动选择最新/旧版微信后端 |
| `wxbot.py` | 最新版微信兼容层（改编自 fanyuantaier/wechatbot-new，GPL-3.0）；基于 wechatauto-replica 做数据库监听与 UIA/OCR 发送 |
| `assets/` | 图标、安装包美术、内置 SVG 图标 |
| `defaults/` | 首次启动时复制的数据快照（由 `tools/prepare_defaults.py` 生成） |
| `tools/` | 构建、图标与默认数据脚本 |
| `tests/` | 后端单元测试（论坛/NPC、DeepSeek 配置与 API、工作区安全与 Agent、本地图像生成/ComfyUI mock、最新微信后端兼容、本地 DeepSeek mock server） |
| `docs/LATEST_WECHAT.md` | 最新版微信（4.2.x）兼容说明：后端自动选择、实测、数据/权限、排查 |
| `docs/AUTO_MOMENTS.md` | 自动发朋友圈：字段、调度/去重、手动触发、隐私与限制 |
| `docs/AUTO_UPDATE.md` | 自动检测更新：字段、检查流程、更新弹窗、忽略版本、发布页回退与限制 |
| `docs/VOICE.md` | 4.9.0 语音功能：Breeze TTS 语音消息、SenseVoice 识别、自动接听语音电话、4.9.1 自定义音色（Breeze 音色库声音克隆）、依赖资源与排查 |
| `docs/GLOBAL_BRAIN.md` | 4.8.0 全局大脑：跨聊天工作记忆、对话行动路由、九宫格朋友圈、取消/改口与隐私边界 |
| `docs/LIFE_AND_MEMORY.md` | 活人感：生活模拟、跨聊天全局记忆的字段与数据文件 |
| `docs/AUTO_FRIEND_ACCEPT.md` | 自动通过好友申请：字段、风险提示、实现与限制 |
| `docs/PHOTO_REQUESTS.md` | 4.6.1 自拍/照片/风景照/九宫格请求：原因、识别规则、外观一致、实际发送与限制 |
| `docs/` | 开发文档（Bot 修复清单、论坛后端接口说明、各版本验证记录） |
| `legacy/` | 旧版 Web 配置器与批处理脚本归档（`templates/`、`Run.bat`、旧更新器、依赖 wheel 等），新版 App 不再使用 |
| `config_editor.py`、`diagnostic_standalone/` | 旧版 Web 配置器与诊断工具；其中 `config_editor.py` 与诊断脚本同时是 `wxautox4_wechatbot` 授权校验所需的项目标记文件，保留在根目录 |
| [GitHub Releases](https://github.com/YYPDKS1/WeChatBot-Desktop/releases) | 最终安装包下载（当前 v4.9.4）；`screenshots/` 为界面截图，[使用说明](使用说明.md) 为使用手册 |

## 支持开发者 / 联系开发者

如果这个项目对你有帮助，可以通过微信扫码**自愿支持开发者**；需要反馈、交流或合作，也可以扫码**添加开发者微信**（请简单说明来意）。

<p>
  <img src="assets/wechat-support-qr.jpg" alt="微信支持开发者" width="240">
  &nbsp;&nbsp;&nbsp;
  <img src="assets/wechat-contact-qr.jpg" alt="联系开发者（微信）" width="240">
</p>

- 支持完全自愿，不影响任何功能，也不代表购买服务或商业合作。
- 联系请说明来意（Bug 反馈 / 使用交流 / 合作等）。
- 开发者不会通过此渠道索要账号密码、验证码或 API Key。
- 4.8.1 起两个二维码均为**彩色**显示（收款码为微信支付绿色原图；加好友码恢复彩色头像和微信绿色图标），不再做黑白处理。

## 许可与致谢

- 本项目基于 [KouriChat](https://github.com/KouriChat/KouriChat)（原 My-Dream-Moments 项目）修改，原项目版权：umaru (2025)；修改版本版权：iwyxdxl (2025)。
- 本修改版本遵循 **GNU GPL-3.0 或更高版本** 许可证，详见 [LICENSE](LICENSE)、[LICENSE_COMPLIANCE.md](LICENSE_COMPLIANCE.md)、[DEPENDENCIES.txt](DEPENDENCIES.txt)。
- 微信自动化：旧版微信使用 `wxautox4_wechatbot`（授权范围限于本项目使用）；最新版微信（4.1.12+ / 4.2.x）使用 `wxbot.py` 兼容层 + `wechatauto-replica`（Apache-2.0；`wxbot.py` 改编自 fanyuantaier/wechatbot-new，GPL-3.0）。请仅在本人有权控制的设备、账号和会话中使用，遵守微信使用规范，禁止批量营销、骚扰或违法用途。
- 本软件按“现状”提供，不提供任何明示或暗示的担保。
