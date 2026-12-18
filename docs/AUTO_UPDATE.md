# 自动检测更新（4.7.0）

4.7.0 起，WeChatBot Desktop 可以在启动时及后台定时检查公开仓库的 GitHub Releases，发现新版本时提示你下载。**只做检测和提示，不会自动下载、静默安装或自动替换正在运行的程序。**

- 更新来源：`https://github.com/YYPDKS1/WeChatBot-Desktop/releases`（GitHub API：`/repos/YYPDKS1/WeChatBot-Desktop/releases/latest`）
- 版本比较：语义化数字版本（例如 `4.7.0` > `4.6.2`）；忽略 `v` 前缀和预发布后缀
- 不发送任何账号、API Key、聊天/记忆数据；只发起一次普通 HTTPS GET 请求（`api.github.com`）

## 配置项（设置 → 程序与数据 → 自动检测更新）

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| 自动检测更新 | 开启 | 总开关；关闭后不自动检查，但仍可在「关于」手动检查 |
| 启动时检查更新 | 开启 | 应用启动约 3 秒后在后台检查（不会阻塞启动） |
| 自动检查间隔（小时） | `24` | 1–168 小时；自动检查的最小间隔；手动检查不受限制 |

运行中每 15 分钟判断一次是否已到检查间隔；检查完成后记录到 `<数据目录>/update_state.json`，重启后仍记得上次检查时间与忽略的版本。

## 检查与提示流程

1. 后台线程请求 GitHub Releases 最新版本（超时 8 秒；不阻塞界面）。优先使用 GitHub API；若匿名 API 被频率限制（403）或不可用，会自动回退读取公开的 `/releases/latest` 与发布资源页（`expanded_assets`），从页面提取版本与安装包链接；更新说明则提示前往发布页查看。
2. 若最新版本比当前版本新：
   - 自动检查：弹出「发现新版本」对话框（若该版本已被忽略则不打扰）；
   - 手动检查：同样弹出对话框（即使已忽略也会显示，并提示已忽略）。
3. 对话框显示：当前版本 → 最新版本、发布名称/时间、更新说明；按钮：
   - **下载更新**：用系统默认浏览器打开 Release 中的 `WeChatBot_Setup_*.exe` 下载链接；
   - **查看发布页**：打开 GitHub Release 页面；
   - **忽略此版本**：以后自动检查不再提示该版本；可在「关于」页取消忽略；
   - **稍后**：关闭提示。
4. 若已是最新版本：手动检查提示「当前已是最新版本」；自动检查保持静默。
5. 若网络失败、超时、GitHub API 与发布页回退都失败或返回异常：自动检查静默记录错误；手动检查弹出失败原因。稍后可重试。

下载完成后请自行运行安装包；覆盖安装不会删除 `%LOCALAPPDATA%\WeChatBot` 中的配置、提示词、记忆、聊天记录和工作区数据。

## 关于页状态

「设置 → 关于」新增「自动检测更新」卡片：

- 当前版本、最新版本、上次检查时间；
- 状态：`已是最新版本` / `发现新版本 vX` / `发现新版本 vX（已忽略）` / `检查失败：…` / `尚未检查`；自动检查关闭时附加「自动检查已关闭」；
- 按钮：检查更新、下载更新（有安装包资源时）、查看发布页、忽略此版本 / 取消忽略；
- 检查进行中会显示提示；检查完成后自动刷新卡片。

## 数据文件

`<数据目录>/update_state.json`（仅本机，含检查结果缓存，不含任何聊天/账号数据）：

```json
{
  "version": 1,
  "last_check_at": 1797570000,
  "last_status": "up_to_date",
  "current_version": "4.7.0",
  "latest_version": "4.7.0",
  "release_name": "WeChatBot Desktop 4.7.0",
  "release_url": "https://github.com/YYPDKS1/WeChatBot-Desktop/releases/tag/v4.7.0",
  "asset_name": "WeChatBot_Setup_4.7.0.exe",
  "asset_url": "https://github.com/.../WeChatBot_Setup_4.7.0.exe",
  "asset_size": 94700000,
  "notes": "...",
  "error": "",
  "ignored_version": ""
}
```

- `ignored_version`：用户忽略的版本；清空/取消忽略后恢复提示。
- 升级到新版本后，`current_version` 与当前版本不同会触发一次新的启动检查。
- 删除该文件会回到「尚未检查」状态。

## 手动触发与测试

- 应用内：设置 → 关于 → 检查更新（「程序与数据」页只放自动检查开关与间隔）。
- 环境变量 `WECHATBOT_UPDATE_API` 可覆盖更新 API 地址（测试/镜像/自建源）；`WECHATBOT_DISABLE_UPDATE_CHECK=1` 可禁用自动检查（手动仍可用）。
- 自动化测试：`tests/test_updater.py`（版本比较、Release/资源选择、成功/已是最新/错误、间隔判断、忽略版本、状态容错，全部离线 mock，不发真实网络请求）。

## 限制与说明

- 更新源固定为公开仓库 `YYPDKS1/WeChatBot-Desktop`；Fork/自建发布需修改 `app/updater.py` 的 `UPDATE_REPO`/`UPDATE_API_URL` 或设置 `WECHATBOT_UPDATE_API`。
- 只识别 Release 中的 `.exe` 安装包资源（优先 `WeChatBot_Setup_*.exe`）；没有资源时按钮改为打开发布页。
- 不校验安装包签名/哈希；下载后请确认来源为上述 GitHub 仓库的 Release。发布页正文与资源链接来自 GitHub API 或公开 Release 页面（外部数据），只作为文本/链接展示，不会被执行。
- 匿名 GitHub API 有每小时 60 次限制；触发限制时使用发布页回退，因此常规检查不依赖 API 配额。回退模式下无法获得完整更新说明、发布时间可能缺失，安装包大小显示为 0。
- GitHub 未登录 API 有 60 次/小时限制；默认 24 小时间隔下不会触发；频繁手动检查可能遇到 403 频率限制。
- 仅桌面 GUI 进程检查更新；`--bot` 后台进程不检查。`ENABLE_AUTO_UPDATE=False` 时不会发起自动请求。
- 自动更新只提示并打开浏览器，不实现后台下载/自动安装（避免在用户不知情时替换正在运行的程序）。
