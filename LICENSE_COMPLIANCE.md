# 许可证合规说明 / License Compliance Guide

## 项目许可证 / Project License

WeChatBot_WXAUTO_SE 遵循 **GNU GPL-3.0 或更高版本** 许可证。

## 依赖库许可证 / Dependencies License

### 核心依赖 (必需)
所有核心依赖库均使用与GPL-3.0兼容的许可证：
- Flask, SQLAlchemy, Requests, BeautifulSoup4 等使用 MIT/BSD/Apache 2.0 许可证

### 微信自动化库 (可选增强)
项目使用智能导入机制，按优先级尝试以下库：

1. **wxautox4_wechatbot** (旧版微信 4.1.2.x 优先)
   - 私有许可证，专门授权给本项目使用
   - 提供旧版微信的 UIA 控制能力

2. **wxbot.py + wechatauto-replica** (最新版微信 4.1.12+ / 4.2.x)
   - `wechatauto-replica`：Apache License 2.0（GPL-3.0 兼容）
   - `wxbot.py` 兼容层：改编自 fanyuantaier/wechatbot-new，GNU GPL-3.0-or-later；修改后的源码随本项目提供
   - 提供最新版微信的本地数据库监听与 UIA/OCR 发送
   - 详见 `THIRD_PARTY_NOTICES.md` 与 `docs/LATEST_WECHAT.md`

3. **wxauto4** (最后兜底)
   - Apache License 2.0
   - 完全开源，GPL-3.0兼容
   - 提供基础功能；监听能力有限

## 用户选择 / User Options

### 完全开源使用
如果您希望使用完全开源的版本：
1. 只安装 `wxauto` 库
2. 不安装私有许可证库
3. 项目将自动使用开源实现

### 增强功能使用
如果您有私有库的使用权限：
1. 运行 `Run.bat` 自动安装
2. 系统会自动选择最佳可用库
3. 享受增强的功能和性能

## GPL-3.0 合规性 / GPL-3.0 Compliance

1. **可选依赖**：私有库是可选增强，非必需组件
2. **开源备选**：始终提供GPL兼容的开源实现
3. **用户自由**：用户可以选择完全开源的使用方式
4. **源代码提供**：所有GPL覆盖的代码均提供源代码
5. **透明声明**：清楚说明所有依赖和许可证情况

## 分发说明 / Distribution Notes

- 分发本项目时，必须包含完整的源代码
- 用户有权选择使用开源版本或增强版本
- 必须保留所有许可证文件和声明
- 任何修改都必须遵循GPL-3.0条款

## 法律声明 / Legal Notice

本项目的GPL-3.0许可证不受可选私有依赖的影响。用户在任何情况下都享有GPL-3.0赋予的完整自由软件权利。

---
更新日期：2025年9月  
维护者：iwyxdxl
