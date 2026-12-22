# WeChatBot 桌面版

> 原生 Windows 微信聊天机器人桌面版：把 DeepSeek、本地 ComfyUI、全局记忆、语音与自动朋友圈，装进一个有“活人感”的桌面 AI 伙伴里。

**官网**：https://yypdks1.github.io/WeChatBot-Desktop/ · **下载**：https://github.com/YYPDKS1/WeChatBot-Desktop/releases · **更新日志**：[CHANGELOG.md](CHANGELOG.md)

![WeChatBot](assets/banner.png)

![界面预览（4.10.2）](screenshots/overview.png)

## 最新版本 4.10.2

- **4.10.2 全局 Agent 放开限制 + 朋友圈交给 Agent + 推理等级 + 图像提示词由 Agent 自己写**：任意联系人或群都能发消息 / 语音 / 图片 / 打电话，不再限制监听列表，也不设发送次数、工具调用或轮数上限；发朋友圈纯文字、单图还是九宫格、要不要重新生成照片完全由模型按你的话决定（不要带图片就发纯文字、不要复用旧照片就全部重新生成）；模型卡片新增「推理等级」（自动 / 关闭 / 低 / 中 / 高）；图像生成的画面提示词不再套固定外貌/场景模板，改由接入的 Agent 结合角色设定与聊天上下文自己写（`/画图`、自拍/九宫格、朋友圈配图与全局 Agent `send_image` 全部生效）。
- **4.10.1 修复朋友圈「没有找到可见范围弹层」**：正文多行或多图时「谁可以看」被滚出可视区导致点击落空；现在先把可见范围滚进可视区再点，不再盲点坐标，并支持 OCR 可见文字兜底。9 图 + 长篇文案真实微信 dry-run 公开/仅自己可见均成功（草稿丢弃不发布）。
- **全局 Agent：像真人一样用微信**：DeepSeek function calling 驱动 12 个工具——跨会话说“转告 333 今晚晚点回 / 给 333 发条语音说生日快乐 / 看看谁找我 / 给 333 打个语音电话”；也能发图、发朋友圈、看聊天记录、通过好友申请、写入记忆。任意联系人或群都能发，没有发送次数 / 工具调用 / 轮数上限；发朋友圈纯文字、单图还是九宫格、是否重新生成照片由模型自己判断。
- **设置三模式**：小白 / 普通 / 专家。小白只看常用开关，普通看全部常规设置，专家显示服务地址、温度、超时等全部参数；切换只改显示，不改配置。
- **多服务商 · 自动获取模型列表**：内置 21 个 OpenAI 兼容预设（DeepSeek 官方、OpenAI、Kimi、智谱、通义千问、硅基流动、OpenRouter、Gemini、火山方舟、Ollama / LM Studio / vLLM 等）+ 自定义 API；点「获取模型列表」自动拉取并测试连接，本地服务免 Key。
- **音色风格预设**：7 种风格（温柔御姐 / 清甜少女 / 元气活力 / 知性女主播 / 清冷疏离 / 温暖男声 / 清朗少年）一键套用；另有自定义音色（声音克隆）。
- **语音**：4.9.4 起 AI 按需用 `[语音]` 标记发语音；Breeze TTS 2 可一键部署；自动接听语音电话已用真实来电联调。
- **全局大脑**：跨聊天记住约定与没做完的事，直接执行“发九宫格朋友圈 / 快发一个 / 别发了”。
- **设置页修复**：修复「撤销修改」等弹窗点不动/关不掉、设置页一直提示「有未保存的修改」。
- **朋友圈发布修复**：修复正文多行 / 九宫格时「谁可以看」被滚出编辑窗可视区，导致报「朋友圈可见范围设置失败：没有找到可见范围弹层」的问题；现在先滚动到可视区内再点（不再盲点坐标），UIA 找不到时只按 OCR 可见文字点击，追加图片前也会先滚到「添加图片」。

历史版本与技术细节见 [CHANGELOG.md](CHANGELOG.md) 与 [docs/](docs/)。

## 核心功能

- **原生桌面应用**：PySide6 / Qt 界面，工作台、对话、工作区、提示词、记忆、提醒、论坛、日志、设置全部整合；无需浏览器或单独启动后台。
- **DeepSeek 与多模型**：对话、图片理解、联网搜索、网页阅读、情绪判断、记忆总结、论坛与 NPC 统一走所选模型服务商；默认 DeepSeek 官方，可切 21 个预设或自定义网关。
- **本地 ComfyUI 2K 图像**：Z-Image-Turbo 生成 720P，SeedVR2 超分到 2K；支持自拍、风景、九宫格请求与自动配图。
- **全局大脑 + 全局 Agent**：既记得跨聊天的约定，也能跨会话替你转告、发语音/图片、发朋友圈、打语音电话。
- **语音消息与语音电话**：本机 Breeze TTS + SenseVoice，自定义音色与 7 种预设，自动接听并对话；依赖 VB-Audio Virtual Cable（Breeze 可一键部署）。
- **自动发朋友圈 / 自动通过好友**：按时间发朋友圈、自动接受好友申请；均**默认关闭**，开启前请评估真实发布与陌生人风险。
- **每聊天 Workspace**：每个会话独立工作区，可读写 Word / Excel / PPT / Markdown / ZIP，并自动把成果发回微信。
- **活人感与全局记忆**：每天生成生活状态与小事件，跨聊天汇总长期事实；主动消息接着最近话题，不再复读生活安排。
- **自动检测更新**：后台检查 GitHub Releases 并提示，不静默下载或安装。
- **最新微信兼容**：4.1.12+ / 4.2.x 自动使用 `wechatauto-replica` 后端；本机在微信 4.2.1.56 验证。

## 下载与安装

- 适用：Windows 10 / 11 x64；安装包不包含 Python 环境。
- 从 [GitHub Releases](https://github.com/YYPDKS1/WeChatBot-Desktop/releases) 下载最新 `WeChatBot_Setup_4.10.2.exe`（约 104 MB，SHA-256 见 Release 页面）。
- 首次启动写入示例配置（文件传输助手 / 角色1、空 API Key、自动朋友圈与自动通过好友默认关闭）；在「设置 → 模型」填好 API Key（或选本地 Ollama 等）后启动 Bot。
- 用户数据保存在 `%LOCALAPPDATA%\WeChatBot`；升级不覆盖已有配置、提示词、聊天记录、记忆与语音资源。
- 语音需要 VB-Audio Virtual Cable；Breeze TTS 2 与 SenseVoice 可在设置页一键部署 / 自行准备。详见 [docs/VOICE.md](docs/VOICE.md)。

## 文档

| 文档 | 内容 |
| --- | --- |
| [docs/GLOBAL_AGENT.md](docs/GLOBAL_AGENT.md) | 全局 Agent：12 个工具、触发方式、权限边界与安全限制 |
| [docs/SETTINGS_MODES.md](docs/SETTINGS_MODES.md) | 设置三模式：字段可见性、卡片与高级选项规则 |
| [docs/MODEL_PROVIDERS.md](docs/MODEL_PROVIDERS.md) | 21 个服务商预设、自定义 API、获取模型列表与测试连接 |
| [docs/VOICE.md](docs/VOICE.md) | Breeze TTS、语音消息/电话、自定义音色、音色预设与一键部署 |
| [docs/GLOBAL_BRAIN.md](docs/GLOBAL_BRAIN.md) | 全局大脑、对话行动、九宫格朋友圈与隐私边界 |
| [docs/AUTO_MOMENTS.md](docs/AUTO_MOMENTS.md) | 自动发朋友圈：设置、调度、去重、手动触发与限制 |
| [docs/PHOTO_REQUESTS.md](docs/PHOTO_REQUESTS.md) | 自拍 / 风景 / 九宫格请求的识别与生成 |
| [docs/LIFE_AND_MEMORY.md](docs/LIFE_AND_MEMORY.md) | 生活模拟与跨聊天全局记忆 |
| [docs/LATEST_WECHAT.md](docs/LATEST_WECHAT.md) | 最新微信 4.2.x 兼容与后端选择 |
| [使用说明.md](使用说明.md) | 完整使用手册 |
| [CHANGELOG.md](CHANGELOG.md) | 版本历史 |

## 支持开发者 / 联系开发者

如果这个项目对你有帮助，可以扫码**自愿支持开发者**；需要反馈、交流或合作，也可以扫码**添加开发者微信**（请简单说明来意）。

<p>
  <img src="assets/wechat-support-qr.jpg" alt="微信支持开发者" width="220">
  &nbsp;&nbsp;&nbsp;
  <img src="assets/wechat-contact-qr.jpg" alt="联系开发者（微信）" width="220">
</p>

- 支持完全自愿，不影响任何功能，也不代表购买服务或商业合作；开发者不会通过此渠道索要账号密码、验证码或 API Key。
- 两个二维码均为彩色显示（收款码为微信支付绿色原图；加好友码恢复彩色头像与绿色图标）。

## 源码与构建

- 开发源码即本项目；干净发布导出在 `github_export/WeChatBot-Desktop`，`release/` 下的安装包与截图不提交到仓库。
- 构建：`tools/build.ps1`（PyInstaller + Inno Setup 7）；测试：`python -m unittest discover -s tests -t . -q`（当前 502 项）。
- 更详细的开发与验证说明见 [docs/](docs/)；安全/合规信息见 [LICENSE_COMPLIANCE.md](LICENSE_COMPLIANCE.md)、[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)、[DEPENDENCIES.txt](DEPENDENCIES.txt)。

## 许可

本项目基于 [KouriChat](https://github.com/KouriChat/KouriChat) 重构，遵循 **GNU GPL-3.0**；与腾讯 / 微信官方无关，非官方产品。请在本人有权控制的账号与设备上合规使用，禁止批量营销、骚扰或违法用途。软件按“现状”提供，不提供任何明示或暗示的担保。
