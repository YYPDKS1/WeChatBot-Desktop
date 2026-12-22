# WeChatBot 桌面版

> 原生 Windows 微信聊天机器人桌面版：把 DeepSeek、本地 ComfyUI、全局记忆、语音与自动朋友圈，装进一个有“活人感”的桌面 AI 伙伴里。

**官网**：https://yypdks1.github.io/WeChatBot-Desktop/ · **下载**：https://github.com/YYPDKS1/WeChatBot-Desktop/releases · **更新日志**：[CHANGELOG.md](CHANGELOG.md)

![WeChatBot](assets/banner.png)

![界面预览（4.9.4）](screenshots/overview.png)

## 最新版本 4.9.4

- **AI 自己决定是否发语音**：文字里说“发个语音给我”时，模型按需输出 `[语音]` 标记，程序去掉标记并发送真实语音消息；默认 `VOICE_REPLY_MODE=模型判断`，也支持“收到语音消息时 / 总是 / 关闭”。发送失败自动回退文字。
- **自定义音色（声音克隆）**：设置 → 语音底部上传 5–15 秒参考 WAV + 逐字稿建立音色，可试听、选择、删除；语音消息与语音电话共用。
- **Breeze TTS 2 一键部署**：设置页自动检测运行环境；未安装时一键下载运行程序（约 70 MB）+ 模型（约 3.32 GB），带 SHA-256 校验、多源回退、断点续传与实时进度。
- **语音电话**：自动接听来电、播开场白、SenseVoice 识别 → DeepSeek → Breeze TTS 对讲；已用真实来电联调。
- **设置页修复**：修复「撤销修改」等确认弹窗点不动/关不掉、设置页一直提示「有未保存的修改」。
- **全局大脑**：跨聊天记住约定与没做完的事，能直接执行“发九宫格朋友圈 / 快发一个 / 别发了”。

历史版本与技术细节见 [CHANGELOG.md](CHANGELOG.md) 与 [docs/](docs/)。

## 核心功能

- **原生桌面应用**：PySide6 / Qt 界面，工作台、对话、工作区、提示词、记忆、提醒、论坛、日志、设置全部整合；无需浏览器或单独启动后台。
- **DeepSeek 全链路**：对话、图片理解、联网搜索、网页阅读、情绪判断、记忆总结、论坛与 NPC 统一使用 DeepSeek 官方 API（`deepseek-flash`，可选 `deepseek-v4-pro`）。
- **本地 ComfyUI 2K 图像**：Z-Image-Turbo 生成 720P，SeedVR2 超分到 2K；支持自拍、风景、九宫格请求与 `/画图`、自动配图。
- **全局大脑与对话行动**：跨聊天工作记忆 + 行为准则 + 真实执行“发朋友圈/发九宫格”，优先复用已有照片；长耗时拍照可被“别发了/不用发给我/你去发朋友圈”叫停或改道。
- **语音消息与语音电话**：本机 Breeze TTS + SenseVoice，支持自定义音色与自动接听；依赖 VB-Audio Virtual Cable（安装包不附带 Breeze/SenseVoice 模型与虚拟声卡）。
- **自动发朋友圈 / 自动通过好友**：按时间发朋友圈、自动接受好友申请；均**默认关闭**，开启前请评估真实发布与陌生人风险。
- **每聊天 Workspace**：每个会话独立工作区，可读写 Word / Excel / PPT / Markdown / ZIP，并自动把成果发回微信；文件操作限制在工作区内。
- **活人感与全局记忆**：每天生成生活状态与小事件，跨聊天汇总长期事实；主动消息会接着最近的话题，不再每次复读生活安排。
- **自动检测更新**：后台检查 GitHub Releases 并提示，不静默下载或安装；可在「设置 → 关于 / 程序与数据」调整。
- **最新微信兼容**：4.1.12+ / 4.2.x 自动使用 `wechatauto-replica` 后端；本机在微信 4.2.1.56 验证。

## 下载与安装

- 适用：Windows 10 / 11 x64；安装包不包含 Python 环境。
- 从 [GitHub Releases](https://github.com/YYPDKS1/WeChatBot-Desktop/releases) 下载最新 `WeChatBot_Setup_4.9.4.exe`（约 103.9 MB，SHA-256 见 Release 页面）。
- 首次启动写入示例配置（文件传输助手 / 角色1、空 API Key、自动朋友圈与自动通过好友默认关闭）；在「设置 → 模型」填入自己的 DeepSeek 官方 API Key 后启动 Bot。
- 用户数据保存在 `%LOCALAPPDATA%\WeChatBot`；升级不覆盖已有配置、提示词、聊天记录、记忆与语音资源。
- 语音需要 VB-Audio Virtual Cable；Breeze TTS 2 与 SenseVoice 可在设置页一键部署 / 自行准备。详见 [docs/VOICE.md](docs/VOICE.md)。

## 文档

| 文档 | 内容 |
| --- | --- |
| [docs/VOICE.md](docs/VOICE.md) | Breeze TTS 语音消息、语音电话、自定义音色、一键部署与排查 |
| [docs/GLOBAL_BRAIN.md](docs/GLOBAL_BRAIN.md) | 全局大脑、对话行动、九宫格朋友圈、取消/改口与隐私边界 |
| [docs/AUTO_MOMENTS.md](docs/AUTO_MOMENTS.md) | 自动发朋友圈：设置、调度、去重、手动触发与限制 |
| [docs/PHOTO_REQUESTS.md](docs/PHOTO_REQUESTS.md) | 自拍 / 风景 / 九宫格请求的识别与生成 |
| [docs/LIFE_AND_MEMORY.md](docs/LIFE_AND_MEMORY.md) | 生活模拟与跨聊天全局记忆 |
| [docs/AUTO_UPDATE.md](docs/AUTO_UPDATE.md) | 自动检测更新的字段、流程与回退 |
| [docs/AUTO_FRIEND_ACCEPT.md](docs/AUTO_FRIEND_ACCEPT.md) | 自动通过好友申请与风险提示 |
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
- 构建：`tools/build.ps1`（PyInstaller + Inno Setup 7）；测试：`python -m unittest discover -s tests -t . -q`（当前 434 项）。
- 更详细的开发与验证说明见 [docs/](docs/)；安全/合规信息见 [LICENSE_COMPLIANCE.md](LICENSE_COMPLIANCE.md)、[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)、[DEPENDENCIES.txt](DEPENDENCIES.txt)。

## 许可

本项目基于 [KouriChat](https://github.com/KouriChat/KouriChat) 重构，遵循 **GNU GPL-3.0**；与腾讯 / 微信官方无关，非官方产品。请在本人有权控制的账号与设备上合规使用，禁止批量营销、骚扰或违法用途。软件按“现状”提供，不提供任何明示或暗示的担保。
