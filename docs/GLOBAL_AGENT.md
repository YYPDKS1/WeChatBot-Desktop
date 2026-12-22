# 全局 Agent：像真人一样用微信（4.10.0）

v4.10.0 起，WeChatBot 内置一个「全局 Agent」（`app/wechat_agent.py`）：接入的 DeepSeek 模型通过 function calling 真正操作你的微信——
转告监听列表里的其他人（文字、图片、语音）、查看聊天记录与未读消息、发朋友圈（自动九宫格）、打语音电话、通过好友申请，并把值得长期记住的事写进全局记忆。

## 1. 怎么触发

两种入口最终都会走到同一个全局 Agent：

### 1.1 在微信里直接说 / 用命令

- **命令**（`app/wechat_agent.py::parse_global_command`，`_GLOBAL_CMD_RE`）：
  `/全局 <任务>`、`/全局任务 <任务>`、`/全局助手 <任务>`、`/agent <任务>`、`/wechat <任务>`、`/转告 <任务>`、`/转达 <任务>`、`/传话 <任务>`。
  只发命令不带任务（例如 `/全局`）会回复用法说明 `GLOBAL_AGENT_USAGE`。
- **自然语言**（`is_global_request` 启发式，只认「明确在让机器人去操作微信」的话，普通聊天不受影响）：
  - 转告类动词：`转告 / 转达 / 带话 / 带个话 / 传话 / 帮我告诉 / 帮忙告诉 / 帮我通知 / 帮忙通知`；
  - 监听列表里的联系人名 + `给/跟/和/对/告诉/通知/问问/问一下/找/传给/转给/发给/叫 + 名字`，或 `名字 + 那边 / 在吗`，或 `名字 + 刚才/刚刚/最近 + 说/讲/发了什么/说什么/怎么`（只对**其他**联系人生效，对自己/当前聊天不算）；
  - 话题词：`聊天记录 / 聊天内容 / 聊了什么 / 谁找我 / 未读消息 / 有没有未读 / 消息列表 / 会话列表 / 联系人 / 好友申请 / 新的朋友 / 通过好友申请 / 朋友圈点赞评论 / 打语音电话 / 语音通话给 / 打个电话给 / 监听列表 / 列表里 / 列表内` 等。
- 名字匹配规则：先精确、再唯一子串；短纯数字名字（例如 `2`、`333`）按数字/字母边界匹配，避免 `12` 命中 `2`。
- 命中后不走普通聊天回复，而是执行全局 Agent 任务；空任务回复用法说明。

### 1.2 让接入的模型自己决定（`[全局: 任务]` 标记）

- 常规聊天的 system prompt 会临时追加 `wechat_agent.global_agent_hint()`（只进本次请求，不写 `prompts/*.md`、不写聊天上下文；摘要、语音电话、主动消息不注入；首次注入时日志记录「全局 Agent 已启用：AI 回复可用 [全局: 任务] 标记把任务交给全局 Agent 执行。」）。
- 模型觉得这条消息该「动手」而不是纯聊天时，在回复**开头单独一行**写 `[全局: 任务]`（也认 `【全局：…】`、`[全局任务: …]`、`[转告: …]`、`[global: …]`）。
- `bot.py::process_user_messages()` 用 `wechat_agent.split_global_marker(reply)` 解析并去掉标记：
  1. 标记前的正文（如果有）照常发给对方；
  2. 把任务交给 `_run_wechat_agent_task()` 执行；
  3. 把执行摘要发回当前聊天，并把「正文 + 摘要」写入当前聊天的对话上下文（`_replace_last_assistant_context`）和全局大脑（`_brain_note_assistant`）。
- 示例：聊天里说「试着发一条（朋友圈）」→ 模型回复 `[全局: 发九宫格朋友圈]`；说「转告 333 今知夏点回」→ 模型回复 `[全局: 转告 333 今知夏点回]` 或直接被自然语言启发式接住。
- 记忆片段回复（`mem_...` 分支）里如果出现该标记，同样会被清理且**不执行**，避免记忆内容误触发微信操作。

## 2. 工具（12 个）

`WeChatGateway` 把微信能力包装成 DeepSeek function calling 工具（`_TOOLS_SPEC`）：

| 工具 | 参数 | 作用 |
| --- | --- | --- |
| `list_chats` | `include_others` / `unread_only` / `limit` | 查看会话列表：默认只列监听列表里的对象（含未读数、最后一条消息摘要与时间） |
| `get_chat_history` | `chat`、`limit` | 读取某个会话最近的消息（`chat` 可填监听列表里的联系人或「当前聊天」，默认 20 条，最多 50） |
| `find_contact` | `keyword` | 按昵称 / 备注 / 微信号 / 群名搜索联系人与群，并标明是否在监听列表里 |
| `send_message` | `chat`、`text` | 给监听列表里的联系人群里（或「当前聊天」）发一条文字消息 |
| `send_voice` | `chat`、`text` | 用本地 Breeze TTS + 当前音色发一条语音消息（约 300 字以内） |
| `send_image` | `chat`、`prompt` / `image` | 发图片：传 `prompt` 用 ComfyUI 生成新图（横图）；传 `image` 发当前聊天工作区里已有的图片（相对路径，如 `images/xxx.png`）；都不传则发工作区最近一张图片 |
| `post_moment` | `text` / `count` / `privacy` | 发一条朋友圈：`text` 留空则自动生成；`count=9` 发九宫格（复用工作区照片，不够自动补拍）；`privacy` 公开 / 仅自己可见 |
| `get_moments` | `contact` / `limit` | 查看某人（留空为自己）最近的朋友圈 |
| `get_moment_interactions` | `unread_only` / `limit` | 查看别人对我朋友圈的点赞和评论 |
| `start_voice_call` | `chat` | 给监听列表里的联系人发起微信语音通话（仅用户明确让打电话时使用） |
| `accept_friend_requests` | `max_accept` | 通过「新的朋友」里待接受的申请（默认 5 个，最多 10 个） |
| `remember_fact` | `text`、`importance` | 把值得长期记住的事实写入全局记忆（重要度 1–10，默认 5） |

## 3. 安全边界与上限

- **只给监听列表里的人发消息**：发送类工具（`send_message` / `send_voice` / `send_image` / `post_moment` / `start_voice_call`）只允许「监听列表里的联系人 + 当前聊天」；越界会返回「不在监听列表里…」，不会真的发送。
- `current_chat` 别名（`当前聊天 / 当前 / 这里 / 我 / current / current_chat / self`）指向发起任务的当前会话。
- **发送上限**：单次任务最多 12 次发送动作（`MAX_SEND_ACTIONS`）、最多 40 次工具调用（`MAX_TOOL_CALLS`）、最多 8 轮（`DEFAULT_MAX_ROUNDS`，最大 16）；到达上限会停止并总结已完成的动作。
- 发送上限触发后 `send_*` 工具返回提示，不再真正发送；模型最终没有给出正文时，程序用动作清单生成兜底回复（`已经处理好了（共 N 项）：\n- 给…发消息：…`）；只查询没发送时回复「这次查看了微信信息，但没有执行发送操作…」。
- 没有配置 DeepSeek API Key 时直接提示（`WeChatAgentError`，含「DeepSeek API Key」字样），不执行任何微信操作；执行异常时发「全局任务执行失败：…」。
- 微信当前不在运行 / 未登录时工具返回错误说明，不抛未捕获异常。

## 4. 与现有功能的衔接

- **发朋友圈**：`post_moment` 复用全局大脑的 `_wechat_agent_post_moment` → `_moments_generate_text` / `_select_moments_assets` / `_moments_publish`；上下文约定了九宫格时自动升为九宫格（`_should_promote_moments_nine`）；会登记 `global_brain_api.begin_action("moments", …)` 并写 `moments_state.json`，与直接说「发朋友圈」行为一致。
- **发语音**：`send_voice` 走 `voice.send_voice_text(chat_name, text, settings=voice.get_voice_settings())`，与普通语音消息共用音色与 Breeze 设置。
- **生成图片**：`send_image(prompt=…)` 走既有 `app/imagegen.py` 的 `imagegen.generate_image(prompt, workspace, orientation="landscape")`。
- **记忆**：`remember_fact` 写入全局记忆 `global_memory.json`（`source='wechat-agent'`）。
- **上下文**：任务完成后的摘要会写入发起会话的上下文（`_store_context_round`，标记路径用 `_replace_last_assistant_context`）与全局大脑（`_brain_note_assistant`）。

## 5. 配置与排查

- 无需新增配置键：全局 Agent 使用 DeepSeek Key（`DEEPSEEK_API_KEY`，跟随「设置 → 模型」）与监听列表（`LISTEN_LIST`）。
- 日志（`logs\bot.log`）关键字：`全局 Agent`、`全局任务`、`WeChatAgentError`、`全局任务执行失败`。
- 模型偶尔不写 `[全局: …]` 标记时，可以直接用 `/全局 <任务>` 或 `/转告 …` 命令，或把话说得更明确（「帮我转告…」「你去发个朋友圈」）。
- 测试：`tests/test_wechat_agent.py`（16 项，使用本地 mock 函数服务与假的微信对象，不联网、不操作真实微信）：标记 / 命令 / 自然语言启发式正负例、网关读写工具、越界拦截、发送上限、无 Key 报错、`bot.py` 静态接线检查。

## 6. 历史

- 4.10.0：新增全局 Agent（`app/wechat_agent.py`）与 `bot.py` 集成；12 个工具；`/全局`、`/转告` 等命令与自然语言启发式；`[全局: 任务]` 标记执行。