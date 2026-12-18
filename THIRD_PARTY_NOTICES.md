# 第三方组件与许可声明 / Third-Party Notices

本项目整体遵循 **GNU GPL-3.0-or-later**（见 `LICENSE`）。以下为与“最新版微信支持”相关的第三方组件及许可说明。

## 1. wechatauto-replica（wechatauto）

- 项目：https://github.com/fanyuantaier/wechatauto-replica
- PyPI：`wechatauto-replica`（本项目使用 `1.3.0.10`）
- 许可证：**Apache License 2.0**
- 用途：微信 4.x Windows 客户端自动化库（本地 SQLCipher 数据库解密读取、UIA/坐标-OCR 发送、图片/表情下载与截取等），用于最新版微信（4.1.12+ / 4.2.x）后端。
- 本项目仅以未修改的 PyPI 包形式使用；其许可证与版权归原作者所有。Apache-2.0 全文见 https://www.apache.org/licenses/LICENSE-2.0 。

## 2. wxbot.py 兼容层

- 来源：https://github.com/fanyuantaier/wechatbot-new/blob/main/wxbot.py
- 上游项目：WeChatBot_WXAUTO_SE 的兼容性重构分支（`fanyuantaier/wechatbot-new`）
- 许可证：**GNU GPL-3.0-or-later**（与本项目一致）
- 修改：本仓库根目录 `wxbot.py` 在上游兼容层基础上做了面向 WeChatBot Desktop 的少量适配：
  - 为 `WxMessage` 增加 `sender_info()`（群聊带 `group_nickname`，私聊不带）；
  - 导出 `WxParam`，补充 `IsOnline()`、`GetMyInfo()` 兼容方法；
  - 4.5.1：文本发送改为 UIA 打开会话/粘贴回读 + WinInput 回车 + 输入框清空/数据库回读确认；
    发送前刷新失效 UIA、重挂重建的微信主窗口并置前；回车无法确认时返回不可重试失败，避免重复发送；
  - 调整注释与集成说明；其余监听、发送、媒体处理逻辑保持上游实现。
- 修改后的 `wxbot.py` 源代码随本项目一并提供（GPL-3.0）。

## 3. wxautox4_wechatbot（旧版微信后端）

- 组件：`wxautox4_wechatbot 40.1.6`（WeChatBot_WXAUTO_SE 专用授权版）
- 用途：旧版微信 4.1.2.x 的 UIA 控制后端。
- 其授权范围限于本项目使用；详见 `DEPENDENCIES.txt`、`LICENSE_COMPLIANCE.md`。

## 4. wxauto4（兜底）

- 项目：https://github.com/SiverKing/wxauto4
- 许可证：Apache License 2.0
- 用途：当上述后端均不可用时的最后降级方案。

## 5. 其他

- DeepSeek 官方 API、OpenAI SDK、PySide6、python-docx、openpyxl、python-pptx、ComfyUI（本地独立软件，不随本应用分发）等组件的许可信息见 `DEPENDENCIES.txt` / `LICENSE_COMPLIANCE.md`。
- 本项目与腾讯、微信官方无关联；请遵守微信使用规范与当地法律法规，仅用于本人有权控制的设备、账号和会话。
