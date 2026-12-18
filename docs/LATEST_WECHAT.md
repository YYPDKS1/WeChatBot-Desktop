# 最新版微信（4.2.x）兼容说明

4.5.0 起，WeChatBot 支持最新版微信（本机已验证 **4.2.1.56**，4.5.x 也验证过 4.2.1.53），不再要求把微信降级到 4.1.2。4.6.0 进一步支持在该版本上自动发朋友圈与自动通过好友申请，详见 [AUTO_MOMENTS.md](AUTO_MOMENTS.md)、[AUTO_FRIEND_ACCEPT.md](AUTO_FRIEND_ACCEPT.md)。

## 0. 4.5.1 发送稳定性修复（重要）

4.5.0 在部分情况下会出现“消息发不出去 / 实际发了但日志说失败 / 同一条重复发送”：

- **原因**：`wechatauto` 的 UIA 文本发送用 `e.SendKeys("{Enter}")` 回车；微信 4.2.x 在发送后重建输入框控件，
  回车可能已经投递但 SendKeys 仍抛异常，库只能返回“已尝试发送但结果未确认”。旧 Bot 又对失败自动重试 3 次，
  于是出现失败假象或重复消息（实测同一条被发 3 次）。
- **修复（4.5.1）**：
  1. 发送前刷新/热激活 UIA，检测微信主窗口是否已重建并自动重挂；把微信窗口置前；
  2. UIA 打开目标会话、粘贴并回读校验，再用 WinInput 投递回车（不用容易在控件重建时抛异常的 `e.SendKeys`）；
  3. 通过“输入框已清空”或“数据库回读新消息”确认发送成功；
  4. 若回车已投递但无法确认，返回不可重试失败；Bot 不再自动重试，避免重复；
  5. Bot 日志会记录底层失败原因。
- **打包修复**：4.5.0 安装版还有两个冻结依赖问题：缺少 `uiautomation/bin/UIAutomationClient_VC140_X64.dll`
  等原生 DLL（ctypes 动态加载，PyInstaller 默认不收集），以及排除了 `numpy`（`wechatauto.uia_driver` 导入的
  `accessibility.py` 在模块级 `import numpy`）。结果**冻结 EXE 内 UIA 引擎一导入就失败**，只能走 OCR，表现为发送很慢/
  失败。4.5.1 打包已 `collect_all("uiautomation")` 并保留 `numpy`；安装版与源码运行一样启用 UIA。
- **实测**：文本约 1.9–2.3 秒/条（首次约 6 秒）；文件传输助手数据库回读每条只出现 1 次；微信最小化/被遮挡、
  UIA 引擎未初始化、Bot 主动消息（启动即发）均通过；完整 E2E（监听→回复→图片/文件/表情）通过；
  冻结 EXE 的主动消息发送也通过。
- 如果仍遇到发送失败，请先查看「运行日志」中“发送文本消息失败…”后面的底层原因；必要时用
  `WECHATBOT_WX_BACKEND=wxbot` 强制新后端后重启 Bot。

## 1. 为什么之前不支持 4.2.x

- 旧版 `wxautox4_wechatbot 40.1.6` 基于旧 UI 控件树；微信 4.2.x 改了界面结构，初始化时找不到
  `right_v_view.user_info_center_view`（`LookupError: Find Control Timeout`）。
- 上游 `wxauto4 41.1.7`（免费版）只能作为应急兜底，监听能力有限，官方也只支持到 4.1.8.x。
- 因此 4.5.0 新增 **wechatauto-replica 后端**（通过 `wxbot.py` 兼容层接入）：
  - **消息接收**：本地 SQLCipher 数据库轮询（`xwechat_files/.../db_storage`），不依赖 UIA 控件树；
  - **消息发送**：UIA 优先 + 坐标/OCR 兜底（微信 4.x 自绘渲染下更稳）；
  - 支持 4.1.12+，已适配 4.2.0.x / 4.2.1.x；本机在 **4.2.1.53 / 4.2.1.56** 实测启动、监听、发送、收图、图片发送、朋友圈发布均正常。

## 2. 后端自动选择（默认无需配置）

Bot 启动时按微信版本自动排序并依次尝试：

| 顺序 | 后端 | 适用微信 | 说明 |
| --- | --- | --- | --- |
| 1 | `wxbot` + `wechatauto-replica 1.3.0.10` | **4.1.12+ / 4.2.x（最新）** | 数据库监听 + UIA/OCR 发送；检测到微信 ≥4.1.12 且 wxbot 可用时**优先**使用 |
| 2 | `wxautox4_wechatbot` 40.1.6（授权版） | 4.1.2.x 等旧版 | 原有 UIA 后端；4.1.2.x 优先使用；在 4.2.x 上可作回退 |
| 3 | `wxauto4 41.1.7` | 旧版兜底 | 仅当以上都不可用；监听能力有限 |

- 启动日志会明确打印实际使用的后端（例如 `微信接口初始化成功！（库: wxbot）`）及选择顺序/原因。
- 对 4.1.12+ / 4.2.x，即使先尝试 `wxbot` 失败，也会自动继续尝试 `wxautox4`（通常不兼容）与 `wxauto4`，不会直接退出。
- 想强制指定后端（排查问题用）：设置环境变量 `WECHATBOT_WX_BACKEND=auto|wxautox4|wxbot|wxauto4` 后启动 Bot；默认 `auto`，一般不需要改。
- 旧版微信 4.1.2.x 用户仍会命中 `wxautox4_wechatbot`，行为保持不变。
- 微信升级/降级后无需重装 WeChatBot；重启 Bot 会自动重新选择。

## 3. 本机实测（2026-12-17/18，Windows，微信 4.2.1.53 / 4.2.1.56）

> 2026-12-18 微信自动更新到 **4.2.1.56** 后复测：监听/发送、自动发朋友圈（真实公开图文发布，数据库确认）、自动通过好友申请 dry-run、文本稳定性均正常。

| 项目 | 结果 |
| --- | --- |
| 微信客户端 | `C:\Program Files\Tencent\Weixin\Weixin.exe` 4.2.1.56（4.5.x 时为 4.2.1.53），已登录 |
| 旧后端 `wxautox4_wechatbot` | 初始化失败：`LookupError: Find Control Timeout: {AutomationId: 'right_v_view.user_info_center_view', ControlType: GroupControl}` → 自动切换 |
| `wxbot` 初始化 | 首次约 4–11 秒（读取数据库密钥、校准界面布局），密钥/布局缓存后 <1 秒 |
| 会话/联系人 | `GetSession` 13 个会话；`GetMyInfo`、昵称正确 |
| 监听 | `AddListenChat` 成功并自动启动数据库监听（不需要再调用 `StartListening`）；自聊消息（文件传输助手）回调触发；`msg.download()` 可取得图片 |
| 发送文本 | 成功（发送到我自己的「文件传输助手」） |
| 发送图片 | `SendFiles` 发送 PNG 成功，微信显示为图片消息（不是文件卡片） |
| 监听→Bot 处理 | 通过自聊消息 + 入站模拟验证：Bot 处理消息并通过 wxbot 回复到文件传输助手（真实监听回调 → mock DeepSeek 回复 → wxbot 发送） |
| 图片/表情识别 | 真实 PNG 经 `download()` 下载并由 mock 视觉模型识别；真实 GIF 表情经 `capture()` 截取成功 |
| `/画图` 命令 | 真实 wxbot 下 ack/caption/PNG 发送链路成功（生成器使用 fake，验证 bot→wxbot 发送；真实 ComfyUI 生图在 4.4.0 已实测，4.5.0 本轮未启动 GPU） |
| `/发文件` | TXT 经 wxbot 作为文件消息发送成功；图片仍为内联图片 |

> 测试只向用户自己的「文件传输助手」发送，未向任何真实好友或群发送消息。

## 4. 数据与权限说明

- 4.5.0 修复了 `wechatauto.logger` 导入时清空 root logger 处理器的问题：Bot 的文件日志与桌面日志通道保持可用，wxbot 的启动/初始化日志不会再丢失。
- `wechatauto` 需要读取当前登录微信的本地数据库并解密（密钥来自微信进程内存）。要求：
  - 微信已登录并保持运行；
  - WeChatBot / Bot 与微信使用同一 Windows 用户、同一权限级别（不要一个用管理员、一个普通用户，否则读不到进程内存/数据库）。
- 数据库密钥缓存：`%LOCALAPPDATA%\wechatauto_keys\`；其他状态：`%USERPROFILE%\.wechatauto\`。
- 图片/表情下载缓存：默认 `文档\wechatauto_media\`；WeChatBot 工作区 `images/` 只保留最终生成的图片。
- 该后端只在本机读写，不联网上传；WeChatBot 自身的 DeepSeek/ComfyUI 调用仍按各自配置执行。
- 因为要读本地 DB，首次启动会比旧后端慢约 5–15 秒；消息监听为 1 秒轮询，通常有约 1–2 秒延迟。
- 发送走 UIA/OCR，请保持微信窗口可被自动化操作（不要最小化到托盘导致窗口不可用；被其它窗口遮挡时库会自动还原/调整，若失败请把微信窗口切到前台重试）。

## 5. 兼容性边界

- 支持：文本、图片、动画表情截图、文件、链接卡片、引用、合并转发、拍一拍（由兼容层尽力解析）；语音仍不支持转文字（微信本身未提供文字时显示占位）。
- 4.6.0 支持：自动发朋友圈（公开/仅自己可见、图文，4.6.0 自绘界面自动化）。不支持/不启用：视频号、小程序、红包/转账自动操作、多账号同时监听、语音转文字。聊天中发来的红包/转账等只作为普通卡片占位，不会被操作。
- 视频/大文件下载等依赖 ffmpeg 的功能未启用（WeChatBot 只对图片/表情做视觉识别，不处理视频）。
- 群聊发送者身份来自本地数据库（真实 wxid/群昵称）；群/私聊判定优先 `CHAT_TYPE_OVERRIDES`，其次 `sender_info()`，再回退缓存/历史识别。
- 如果后续微信大版本再次大幅修改 UI/数据库结构，可能需要等待 `wechatauto-replica` 更新；届时可先临时使用旧版微信 4.1.2.x（仍走原后端）。

## 6. 故障排查

1. 确认微信版本：`C:\Program Files\Tencent\Weixin\Weixin.exe` 属性 → 详细信息（本机 4.2.1.56）。
2. 重新安装 4.6.0（安装包已内置 `wechatauto-replica`、`wxbot.py` 及依赖）。
3. 登录微信并保持运行；在 WeChatBot 中停止/重新启动 Bot，查看「运行日志」中：
   - `微信接口初始化成功！（库: wxbot）` 表示最新后端生效；
   - `正在初始化微信接口（库: wxautox4_wechatbot）` 后若失败，会自动继续尝试 wxbot。
4. 仍失败时：重启微信后再启动 Bot；确认不是管理员/普通用户权限不一致；查看 `%LOCALAPPDATA%\WeChatBot\logs\bot.log` 的具体异常。
5. 高级排查：设置 `WECHATBOT_WX_BACKEND=wxbot` 强制新后端（或 `wxautox4` / `wxauto4`）再启动，以确认问题来自哪个后端。

## 7. 开源与来源

- `wxbot.py` 改编自 [fanyuantaier/wechatbot-new](https://github.com/fanyuantaier/wechatbot-new/blob/main/wxbot.py)（GPL-3.0-or-later）的兼容层，并按 WeChatBot Desktop 的需求补充了 `sender_info()`、`WxParam`、`IsOnline` 等接口；修改后的源代码随本项目一并提供。
- 底层 [wechatauto-replica](https://github.com/fanyuantaier/wechatauto-replica)（PyPI `wechatauto-replica`）使用 Apache-2.0 许可证。
- 本项目整体遵循 GPL-3.0-or-later；详见 `LICENSE`、`LICENSE_COMPLIANCE.md`、`DEPENDENCIES.txt`、`THIRD_PARTY_NOTICES.md`。
