# 角色论坛 / NPC 后端说明（原生桌面端）

本文件是 `app/forum.py` 与 `app/npc.py` 的接口速查。两个模块是从旧版
`config_editor.py` 中移植的**纯后端**代码：无 Flask、无 Qt、无绝对项目根目录假设，
所有函数都是普通同步函数，返回可 JSON 序列化的 `dict` / `list`；用户输入有误时
抛带中文提示的 `ValueError`，AI 不可用/失败时抛 `AIError`（见下文）。

测试：`python -m unittest discover -s tests -t . -v`（127 个用例，全部通过；不需要
真实 API Key，也不访问网络）。

---

## 1. 目录与数据格式

所有路径来自 `app.paths`（受环境变量 `WECHATBOT_DATA_DIR` 控制，测试里指向临时目录）：

| 内容 | 路径 |
| --- | --- |
| 论坛数据 | `<data>/forum_data/forum_data_<角色>.json` |
| 喜欢动态 | 同上文件内的 `liked_feed` 字段 |
| 头像 | `<data>/forum_data/avatar/<角色>_avatar.<ext>` |
| NPC 配置 | `<data>/forum_data/npc_config.json` |
| 角色设定 | `<data>/prompts/<角色>.md` |

角色名 = prompt 文件名去掉 `.md`。**角色名校验**（`validate_character_name`）：去首尾空白；
1–80 字符；不允许控制字符、`<>:"/\|?*`、以 `.` 开头/结尾、包含 `..`；所有数据/头像路径
拼接后还会再次校验必须位于目标目录内，杜绝路径穿越。

### 帖子文件（兼容旧版，保留额外字段）

```json
{
  "posts": [
    {
      "id": "post_1720000000123",
      "content": "动态正文",
      "timestamp": "2025-01-01 12:00:00",
      "likes": 23,
      "liked_by_me": false,
      "comments": [
        {
          "id": "comment_1720000000123",
          "npc_name": "小明",
          "content": "评论内容",
          "timestamp": "2025-01-01 12:01:00",
          "author": "npc",
          "parent_id": "comment_上一级ID（可选）"
        }
      ]
    }
  ],
  "npcs": [],
  "liked_feed": [
    {
      "id": "liked_1720000000123_0",
      "author": "博主名",
      "content": "AI 生成的喜欢博文",
      "timestamp": "2025-01-01 12:00",
      "likes": 120,
      "replies": 30
    }
  ]
}
```

读取时（`load_forum_data` / 所有 getter）会做旧数据兼容与自愈，**不修改磁盘**：

- 缺失 `liked_by_me`/`comments`/`likes` 等字段自动补齐；`likes` 强制为非负整数；
- 缺失 ID 的帖子/评论/喜欢项按固定规则补 ID（`post_legacy_<n>`、`comment_legacy_<n>`、
  `liked_legacy_<n>`）；重复 ID 的后续项改名为 `<id>_2`、`<id>_3`…，多次读取结果一致；
- 旧评论缺 `author` 时补 `"npc"`；旧版 `author` 值（`me`/`character`/`self`）原样保留；
- 喜欢项缺 `likes`/`replies` 时用稳定哈希补齐（每次读取一致，不会闪烁）；
- 顶层未知字段、帖子/评论上的未知字段保留；非法条目（非对象）丢弃；
- 文件损坏（JSON 解析失败或顶层不是对象）时把原文件改名为
  `forum_data_<角色>.json.corrupt-<时间戳>` 备份，并返回空数据结构，避免直接覆盖；
- 写入使用同目录临时文件 + `os.replace` 原子替换；所有读改写由模块级可重入锁保护；
- 每个角色最多保留最新 `MAX_POSTS = 100` 条帖子；帖子正文上限 2000 字、评论上限 500 字。

### NPC 配置（`npc_config.json`）

```json
{
  "selected_npcs": ["小明", "小红"],
  "npc_settings": {
    "小明": {
      "language_style": "casual",
      "relationship": "friend",
      "example_output": "",
      "other_settings": ""
    }
  }
}
```

`language_style` 可选：`formal` / `casual` / `friendly` / `professional` / `humorous` / `serious`；
`relationship` 可选：`friend` / `colleague` / `family` / `stranger` / `mentor` / `student`。
旧数据里的 `model_type` 会在读取/保存时清理；未知字段保留。

### 头像

- 上传后保存为 `<角色>_avatar.<ext>`，扩展名由**实际图片内容**（PNG/JPEG/GIF/WebP 魔数）
  决定：`jpeg` 统一存为 `.jpg`；旧的其他扩展名头像在覆盖上传时删除；旧版
  `secure_filename` 规则生成的头像不会被识别（当前 `forum_data` 为空，无需迁移）。
- 允许扩展名 `png/jpg/jpeg/gif/webp`；文件大小上限默认 5MB（`MAX_AVATAR_BYTES`）；
  内容不是有效图片、空文件、扩展名不支持等抛 `ValueError`；写入使用原子替换。
- 头像接口返回 `path`（绝对路径，原生 UI 可直接用 `QPixmap(path)` 加载），不返回二进制。

---

## 2. `app.forum` 公共 API

> 返回风格：所有 `get_*` / `list_*` 直接返回 `list`（**不再**包旧版路由的
> `{"posts": [...]}` / `{"items": [...]}`）；操作类返回 `dict`。旧路由名保留为别名，
> 返回形状同样为 `list`（见 §5）。
>
> 通用异常：非法角色名/帖子 ID/内容/参数 → `ValueError`（中文提示）；
> 帖子不存在 → `ValueError("帖子不存在")`；AI 问题 → `AIUnavailableError` / `AIError`。

### 2.1 角色与 Prompt

| 函数 | 返回 / 说明 |
| --- | --- |
| `validate_character_name(name) -> str` | 校验并返回规范化角色名；非法抛 `ValueError` |
| `list_characters(*, only_listen=False) -> list[dict]` | 扫描 `<data>/prompts/*.md`，每个 prompt 一个角色，按名称排序（见下） |
| `list_character_names(*, only_listen=False) -> list[str]` | 仅角色名列表 |
| `load_character_prompt(name) -> str \| None` | 读取设定文件；不存在返回 `None`（名字非法仍抛 `ValueError`） |

`list_characters()` 元素：

```python
{
  "name": "角色1",
  "prompt_file": "角色1.md",
  "prompt_path": "...",
  "prompt_chars": 123,
  "in_listen_list": True,
  "listen_nicknames": ["2", "好友333"],
  "post_count": 3,
  "like_count": 1,
  "liked_feed_count": 5,
  "avatar": {"filename": "角色1_avatar.png", "path": "...", "mime_type": "image/png"} | None,
}
```

`only_listen=True` 只保留被 `LISTEN_LIST` 引用的 prompt。注意：`群.md` 这类 prompt 也会被
列出（"prompt 即角色"）；不需要的话 UI 按 `in_listen_list` 过滤。读取损坏数据文件时会触发
备份（见 §1），一般 GET 不写盘。

### 2.2 帖子与点赞

| 函数 | 说明 |
| --- | --- |
| `get_forum_posts(character, limit=None) -> list[dict]` | 全部帖子（或最新 `limit` 条），时间倒序（新→旧），已规范化 |
| `get_forum_post(character, post_id) -> dict` | 单条帖子；不存在抛 `ValueError` |
| `add_forum_post(character, content, *, generate_npcs=True, rng=None) -> dict` | 手动/AI 发帖；`likes` 随机 5–50；`generate_npcs=True` 时按 NPC 配置生成评论（未配置 NPC 或 NPC 生成异常都不阻止发帖）；返回新帖子；不要求角色 prompt 存在 |
| `delete_forum_post(character, post_id) -> {"message": "删除成功", "post_id": str}` | 不存在抛 `ValueError("帖子不存在")` |
| `toggle_like_forum_post(character, post_id, like_state=None) -> {"likes": int, "liked_by_me": bool, "post_id": str}` | `like_state=None` 切换；`True/False` 显式设置；`likes` 不低于 0；帖子不存在抛 `ValueError` |
| `set_forum_post_like(character, post_id, liked: bool)` | 显式点赞/取消（`liked` 必须是 bool） |
| `get_liked_forum_posts(character) -> list[dict]` | 我点赞的帖子，时间倒序 |
| `get_forum_threads` / `get_thread_posts(character) -> list[dict]` | 含评论的帖子，时间倒序；用 `build_comment_tree` 组装楼中楼 |
| `build_comment_tree(comments) -> list[dict]` | 纯函数：扁平评论 → 根评论列表（每项带 `children`）；孤立父评论当根；自引用/环安全断开；不修改入参 |

排序规则：`(timestamp, 自然序 ID)` 倒序；同一毫秒生成的 `post_..._2` 与 `post_..._10`
按数字顺序而非字典序排列。

### 2.3 评论与回复

| 函数 | 说明 |
| --- | --- |
| `add_forum_comment(character, post_id, content, author_display_name=None) -> dict` | 旧版普通评论：`author="self"`，默认 `npc_name="<角色> 的小号"`；内容上限 500 |
| `add_forum_comment_with_parent(character, post_id, content, author, author_display, parent_comment_id=None) -> dict` | 指定 `author`（`me`/`character`/`npc`/`self` 等）与父评论；父评论必须存在；ID 帖内唯一 |
| `reply_to_post(character, post_id, content, parent_comment_id=None) -> {"my_comment": ..., "ai_comment": ..., "post_id": str}` | 用户回复帖子 + 角色 AI 回复。先校验帖子/父评论 → 调 AI（不持锁）→ 原子写入两条评论；`my_comment.author="me"`、`npc_name="我"`；`ai_comment.author="character"`、`npc_name="<角色> 的小号"`、`parent_id=my_comment.id`。AI 失败时 AI 回复退化为 `"收到啦～"`（未配置 Key）或 `"了解！"`（调用失败），用户回复不丢 |
| `generate_character_conversation_reply(character, post_content, user_message) -> str` | 单独生成角色回复；无 Key 返回 `"收到啦～"`，失败返回 `"了解！"`，最长 100 字；需要角色 prompt |
| `generate_npc_comments_for_post(character, post_id, *, replace=False, reply_probability=None, rng=None) -> list[dict]` | 为已有帖子手动生成 NPC 评论并追加（AI 调用走同一接缝）；`replace=True` 先删除该帖已有 `author=="npc"` 评论（保留 `me`/`character`），再写入新评论；返回本次新增评论。帖子不存在抛 `ValueError`；未配置 NPC 返回 `[]` 且不改动帖子 |

`reply_to_post` 在帖子不存在/父评论不存在/内容为空或超 500 字/角色设定缺失时抛
`ValueError`，且不会写入任何评论（AI 也不会被调用）。

### 2.4 AI 发帖（"看新动态"）

| 函数 | 说明 |
| --- | --- |
| `generate_forum_post(character, *, use_online=None, online_chance=0.5, rng=None) -> {"should_post": bool, "content": str, "used_online": bool}` | 只生成不落盘。`use_online=None`：配置开启联网且随机 `< online_chance` 时先取热点摘要；`True/False` 强制开/关（仍要求配置开启）。清洗后的内容 ≤5 字视为不发。 |
| `check_should_post_forum(character, *, use_online=None, online_chance=0.5, rng=None) -> (should_post, content)` | 旧函数名兼容封装，行为同上 |
| `refresh_forum(character, *, generate_npcs=True, use_online=None, online_chance=0.5, rng=None)` | "看新动态"：成功返回 `{"has_new_content": True, "post": {...}}`；AI 认为无需发帖返回 `{"has_new_content": False, "message": "暂时没有新的论坛动态"}`；`generate_npcs=True` 生成 NPC 评论 |

行为与旧版 `check_should_post_forum` 对齐：读取角色 prompt、当前时间、最近 3 条帖子
（提示词含"不要重复最近发过的内容"）、50% 概率（可配）融合联网热点（3–5 条，取前 5 行）、
相同的内容类型/tag 提示词；输出去掉 `内容：` 前缀、占位符，`\` 转换行。

**有意修复**：旧版在 AI 异常时会伪造一条随机占位动态；新版改为抛出
`AIUnavailableError`（未配置 Key/地址/模型）或 `AIError`（网络/鉴权/空返回等），
不会写入假帖子。角色 prompt 缺失/为空 → `ValueError`。UI 需在 worker 线程中调用并
`try/except` 展示 `str(exc)`。

### 2.5 喜欢动态（AI 生成的外部博文）

| 函数 | 说明 |
| --- | --- |
| `generate_likes_feed_items(character, use_online=False, *, rng=None) -> list[dict]` | 只生成不落盘：最多 3 条 `{author, content, timestamp("YYYY-MM-DD HH:MM"), likes, replies}`；`use_online=True` 且配置开启时先取热点摘要（5–8 条，取前 8 行）再生成；联网失败自动回退本地提示词 |
| `get_likes_feed(character) -> list[dict]` | 已落盘的喜欢动态，时间倒序；旧数据缺的 `id/likes/replies` 稳定补齐（不写盘） |
| `refresh_likes_feed(character, *, use_online=None, rng=None) -> {"has_new_content": True, "items": [...]}` | 生成并追加；`use_online=None` 跟随 `ENABLE_ONLINE_API`；无结果时 `{"has_new_content": False, "message": "暂时没有新的喜欢"}` |
| `delete_likes_feed_item(character, item_id) -> {"message": "已移除", "item_id": str}` | 未找到抛 `ValueError("未找到该喜欢项")` |

无 Key / AI 失败 / 返回空内容都会抛 `AIUnavailableError` / `AIError`（不再返回旧版的占位
feed）。每行按 `作者 - 内容` 解析（其次单个 `-`，否则作者记作 `博主`），`\` 被去掉，
作者最长 20 字。

### 2.6 头像

| 函数 | 说明 |
| --- | --- |
| `avatar_path(character) -> Path \| None` | 头像文件路径；无头像 `None` |
| `get_avatar(character) -> {"exists", "character", "filename", "path", "mime_type"}` | 无头像时 `exists=False` 其余为 `None`，不抛异常 |
| `upload_avatar(character, data=None, filename=None, *, source_path=None, max_bytes=MAX_AVATAR_BYTES)` | 二选一：`data`（bytes/bytearray）+ `filename`，或 `source_path`（可选 `filename`）。返回 `{"message": "头像上传成功", "character", "filename", "path", "mime_type", "size"}`；校验大小/扩展名/图片魔数；以实际格式决定扩展名；自动删除旧头像 |
| `delete_avatar(character) -> {"message": "头像删除成功", "character"}` | 无头像抛 `ValueError("头像不存在")` |
| `rename_character(old, new) -> {"renamed": bool, "old", "new", "migrated": [..]}` | 迁移论坛数据文件与头像；由 `app.prompts.rename_prompt` 自动调用。目标数据文件已存在时抛 `ValueError`（不覆盖）；目标已有头像时跳过头像迁移 |

### 2.7 低层数据接口（备份/调试/测试用）

| 函数 | 说明 |
| --- | --- |
| `forum_data_path(character) -> Path` | 纯路径计算，不创建文件 |
| `load_forum_data(character) -> dict` | 读取并规范化（`posts`/`npcs`/`liked_feed` + 额外键）；不抛文件错误 |
| `save_forum_data(character, data) -> dict` | 规范化并原子写入；`data` 非 dict 抛 `ValueError` |
| `ensure_comment_ids_in_post(post) -> post` | 原地补全/去重评论 ID 与默认字段 |

---

## 3. `app.npc` 公共 API

| 函数 | 说明 |
| --- | --- |
| `npc_config_path() -> Path` | `<data>/forum_data/npc_config.json` |
| `get_npc_settings() -> dict` | 读取并规范化；文件缺失/损坏返回空配置（损坏文件先备份为 `npc_config.json.corrupt-*`）；为选中 NPC 补默认设置；保证有 `selected_npcs`/`npc_settings` |
| `load_npc_config() -> dict` | 旧名兼容，等价于 `get_npc_settings`（不再返回 `None`） |
| `save_npc_config(data) -> dict` | 校验并**合并**保存；`data` 可只含 `selected_npcs` 或 `npc_settings`；保存后返回完整配置。校验：`selected_npcs` 为名称列表、去重、非空、≤40 字、最多 20 个；`npc_settings` 每项风格/关系必须合法、文本 ≤2000 字；`model_type` 被清理；空 dict 或两类键都缺失抛 `ValueError` |
| `save_npc_settings(data)` | 旧接口名兼容 |
| `normalize_npc_settings(settings) -> dict` | 容错规范化单个 NPC 设置（读取/预览用） |
| `generate_npc_comments(character, post_content, *, reply_probability=None, rng=None) -> list[dict]` | 按当前 NPC 配置生成评论；每个选中 NPC 独立按 `DEFAULT_REPLY_PROBABILITY = 0.6` 概率回复（可覆盖，测试常传 `1.0`）；未配置 NPC 返回 `[]`；不要求角色 prompt 存在 |
| `generate_configured_npc_comments(configured_npcs, post_content, character, *, reply_probability=0.6, rng=None) -> list[dict]` | 显式传入 `[{"name", "settings"}, ...]`；串行调用 AI |
| `generate_smart_npc_reply(npc_name, npc_settings, post_content, character, *, rng=None) -> str` | 单条 NPC 回复；AI 不可用/失败/≤3 字时回退内置模板（`generate_fallback_reply`），不抛 AI 异常 |
| `generate_fallback_reply(npc_name, language_style, relationship, *, rng=None) -> str` | 旧版备用回复模板 |

NPC 评论结构：`{"id", "npc_name", "content", "timestamp", "author": "npc"}`；`timestamp` 为
当前时间 + 2~120 分钟随机延迟（旧版行为）；`id` 在批次/帖子内唯一。写入帖子时若与已有评论
ID 冲突会自动追加 `_2`。

`app.forum` 通过模块级 `__getattr__` 惰性导出以上 NPC API（`from app import forum;
forum.get_npc_settings()` 可用），但推荐直接 `from app import npc`。

---

## 4. AI 调用接缝与配置

### 4.1 接缝

```python
# app/forum.py
def _chat_completion(prompt: str, *, settings=None, timeout=30.0,
                     max_tokens=None, temperature=None, model=None) -> str: ...
```

- 自包含的 OpenAI 兼容 `chat.completions` 调用（内聚在 `app/forum.py`，不强依赖
  `app.ai`）；非 AI 路径不会导入/调用模型，也不需要 API Key。
- 模型配置默认取 `app.config_store.active_forum_settings()`；联网热点取
  `active_online_settings()`。`ENABLE_FORUM_CUSTOM_MODEL` 的"论坛独立模型/回退主模型"
  逻辑由 `active_forum_settings()` 处理。
- `AIError` 在 `app.ai` 可导入时继承自 `app.ai.AIError`，因此 UI 用
  `except app.ai.AIError` 也能捕获论坛/NPC 的 AI 错误；`AIUnavailableError` 是
  `AIError` 子类（未配置 API Key/Base URL/模型名，或缺少 `openai`）。
- 上游异常会尽量复用 `app.ai._friendly_error` 转成中文提示（例如网络/鉴权/限流），
  原始异常保留在 `__cause__`；`<think>` 块会用 `app.ai.strip_think` 清理。
- **测试拦截点**：`patch("app.forum._chat_completion", ...)` 可拦截全部论坛与 NPC 的 AI
  调用（`app.npc._chat_completion` 是委托给 `app.forum._chat_completion` 的薄封装，patch
  `app.npc._chat_completion` 也有效）；`app.npc.generate_npc_comments_for_post` 走同一接缝。

### 4.2 AI 行为差异（有意为之）

| 场景 | 行为 |
| --- | --- |
| 发帖 / 喜欢动态 | 缺少 Key、网络/鉴权失败、空返回 → 抛 `AIUnavailableError` / `AIError`；**不写占位内容** |
| 联网热点检索 | 失败只记 warning 并回退本地提示词，不阻断发帖/喜欢动态 |
| 用户回复帖子 | AI 失败/无 Key 不阻断：用户评论 + 兜底评论（`"收到啦～"` / `"了解！"`） |
| NPC 评论 | AI 失败/无 Key 不阻断：回退旧版模板，帖子仍生成评论 |
| 角色设定缺失 | 发帖/回复/喜欢动态、以及直接调 `generate_character_conversation_reply`/`generate_likes_feed_items` 抛 `ValueError`；NPC 评论不需要角色设定 |

---

## 5. 旧版函数/路由名兼容

| 旧名 | 新版等价 |
| --- | --- |
| `get_character_forum_posts(name, limit=20)` | `get_forum_posts(name, limit=limit)`（`limit` 为 `None/0/负数` 时取全部） |
| `get_forum_threads(name)` | `get_thread_posts(name)`（返回 `list`，不再包 `{"posts": ...}`） |
| `get_likes(name)` | `get_liked_forum_posts(name)`（返回 `list`） |
| `like_forum_post(name, post_id, like_state=None)` | `toggle_like_forum_post(...)` |
| `delete_forum_post_by_id(name, post_id)` | 成功 `True`、不存在 `False`（不抛异常） |
| `check_should_post_forum(name)` | 返回 `(should_post, content)`，但错误会抛出（不再伪造动态） |
| `load_npc_config()` / `save_npc_settings()` | `get_npc_settings()` / `save_npc_config()` |
| `rename_character(old, new)` | `app.prompts.rename_prompt` 自动调用（迁移数据文件 + 头像） |

**不兼容点**：旧 Flask 路由返回 `{"posts": [...]}`、`{"items": [...]}`；新 `get_*` 直接
返回列表。旧版 `get_forum_posts` 路由只取 20 条，新 `get_forum_posts` 默认返回全部
（可传 `limit`）；如需旧行为用 `get_character_forum_posts(name)`。旧版头像的
`secure_filename` 命名不再读取。

---

## 6. 给原生 UI 的接入示例

```python
from pathlib import Path
from app import forum, npc
from app.ai import AIError          # 也能捕获 forum.AIError / forum.AIUnavailableError

# 1) 角色列表（prompt 即角色）
chars = forum.list_characters()                 # 或 forum.list_character_names()
name = chars[0]["name"]

# 2) 帖子 / 线程
posts = forum.get_forum_posts(name)             # 新→旧
thread_posts = forum.get_forum_threads(name)    # 含评论的帖子
tree = forum.build_comment_tree(thread_posts[0]["comments"])  # 带 children 的楼中楼

# 3) 点赞 / 取消
res = forum.toggle_like_forum_post(name, post_id, like_state=True)  # 或 set_forum_post_like

# 4) 回复（worker 线程；AI 失败也会写入兜底回复）
res = forum.reply_to_post(name, post_id, "我也想去海边")   # -> my_comment / ai_comment

# 5) 看新动态 / 生成喜欢（worker 线程；需 catch ValueError / AIError）
try:
    res = forum.refresh_forum(name, generate_npcs=True)
    if res["has_new_content"]:
        new_post = res["post"]
    else:
        show_toast(res["message"])
except (ValueError, AIError) as exc:
    show_error(str(exc))

try:
    feed = forum.refresh_likes_feed(name)       # -> {"has_new_content", "items"}
    liked_posts = forum.get_liked_forum_posts(name)
    feed_items = forum.get_likes_feed(name)     # 含 id 可删除
    forum.delete_likes_feed_item(name, feed_items[0]["id"])
except (ValueError, AIError) as exc:
    show_error(str(exc))

# 6) 头像
info = forum.get_avatar(name)
if info["exists"]:
    pixmap = QPixmap(info["path"])
forum.upload_avatar(name, source_path=file_dialog_path)   # 或 data=bytes, filename="a.png"
forum.delete_avatar(name)

# 7) NPC 设置与手动生成 NPC 评论
cfg = npc.get_npc_settings()                    # {"selected_npcs", "npc_settings"}
npc.save_npc_config(cfg)                        # 或 {"selected_npcs": [...], "npc_settings": {...}}
forum.generate_npc_comments_for_post(name, post_id, replace=True)  # worker 线程
```

长耗时调用（AI）：`refresh_forum`、`generate_forum_post`、`refresh_likes_feed`、
`generate_likes_feed_items`、`reply_to_post`、`add_forum_post(..., generate_npcs=True)`、
`generate_npc_comments_for_post`、`npc.generate_npc_comments`。UI 应放进
`ui.workers.run_task` 等后台线程，并 `try/except (ValueError, app.ai.AIError)`。
数据读改写由模块内 `RLock` 保护，AI 网络调用不持锁；`reply_to_post` 的"我的评论 + AI
评论"在同一临界区内原子写入，多个线程同时回复不会丢评论或产生重复 ID。

---

## 7. 测试与已知限制

```powershell
# 仓库根目录执行；使用 unittest，pytest 也可直接发现这些 TestCase
python -m unittest discover -s tests -t . -v
# 或
python -m unittest tests.test_forum tests.test_npc -v
```

- `tests/test_forum.py`：角色列表/Prompt、路径穿越与非法输入、旧数据兼容、损坏 JSON
  备份、帖子/删除/上限、点赞、线程与评论树、回复（含 AI 兜底、并发、父评论）、AI 发帖
  （提示词、最近帖子避重、联网/自定义模型路由、错误不伪造）、喜欢动态、头像（上传/
  替换/格式识别/5MB/穿越）、角色改名迁移、AI 接缝（patch `openai.OpenAI`）、隔离性。
- `tests/test_npc.py`：NPC 配置读取/合并/校验/损坏恢复/并发保存、NPC 评论生成（概率、
  延迟、提示词、清理、AI 兜底、无 Key）、与 `add_forum_post` / `refresh_forum` /
  `generate_npc_comments_for_post` 的集成、ID 冲突处理、`app.forum` 惰性导出。
- 全部用例使用临时 `WECHATBOT_DATA_DIR` 和临时 prompt/配置；不读写真实 `config.py` /
  `prompts/` / `forum_data/`，不发起真实网络请求（真实接缝测试 patch `openai.OpenAI`，
  无 Key 路径在联网前抛错）。
- 已知限制：锁为进程内锁（桌面端单实例假定；不跨进程）；在线热点依赖所配置的联网模型
  实际具备联网能力，提示词与旧版一致；昵称/角色名排序按 Unicode 码位（`Alice`、`群`、
  `角色1`）；旧 `forum_data` 的 `npcs` 顶层列表原样保留但旧版也未实际使用；`ui/pages/
  forum_page.py` 仍是占位页，需要 UI 按本文档接入。
