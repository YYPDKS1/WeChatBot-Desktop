# WeChatBot Desktop 官网（GitHub Pages）

这是 WeChatBot Desktop 的公开官网源码，发布地址：

**https://yypdks1.github.io/WeChatBot-Desktop/**

## 视觉与配色

- 纯黑白 ChatGPT 网页风格：仅使用 `#FFFFFF`、`#0D0D0D` 与中性灰（`#F7F7F8` / `#E6E6E6` 等），不使用绿色、暖色或彩色强调。
- 软件图标保持现有黑白图标；界面截图、支持/联系二维码在官网资源中统一转为灰度，避免引入其他颜色。
- 官网不加载第三方字体、统计脚本或追踪像素。

## 目录

- `index.html`：单页官网（产品介绍、功能、界面截图、下载、自动更新说明、全局大脑说明、支持/联系、FAQ、声明）
- `styles.css` / `app.js`：样式与交互（无第三方依赖、无统计/追踪脚本）
- `assets/`：Logo、图标、二维码、脱敏界面截图
- `robots.txt` / `sitemap.xml` / `404.html`：搜索引擎与错误页

## 发布方式

GitHub Pages 从 `gh-pages` 分支根目录发布。`main` 仓库的 `website/` 是官网源码；发布时把 `website/` 的内容同步到 `gh-pages` 分支根目录即可。

## 更新内容时

1. 修改 `index.html` 中的版本号、下载链接、SHA-256、文件大小和安装包名称。
2. 若发布了新版本，把 `assets/` 中的界面截图更新为当前版本（使用脱敏示例数据，避免真实聊天/联系人/Key/本机路径）。
3. 同步 `index.html`、`styles.css`、`app.js` 和 `assets/` 到 `gh-pages` 分支；等待 GitHub Pages 构建完成。
4. 验证首页、下载链接、Release 链接、二维码图片与移动端布局。

## 安全与隐私

- 官网不加载第三方字体、统计脚本或追踪像素。
- 截图使用脱敏示例数据；不要放入真实聊天记录、联系人、API Key 或本机用户路径。
- 开发者微信/支持二维码为仓库与安装包中已公开的联系方式；支持完全自愿。
- 当前版本号、下载地址、SHA-256 必须与 GitHub Release `v4.10.1` 一致。
