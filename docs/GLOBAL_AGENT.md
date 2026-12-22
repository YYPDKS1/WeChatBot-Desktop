# 全局 Agent：像真人一样用微信（4.10.0）

v4.10.0 起，WeChatBot 内置一个「全局 Agent」（`app/wechat_agent.py`）：接入的模型通过 function calling 真正操作你的微信——
给任意联系人或群发消息 / 语音 / 图片，查看聊天记录与未读消息，发朋友圈（纯文字 / 单图 / 九宫格，可重新生成照片），打语音电话、通过好友申请，并把值得长期记住的事写进全局记忆。

全局 Agent 没有对象白名单，也没有发送次数、工具调用次数或轮数上限：做什么、发给谁、发多少、什么时候结束，全部由接入的模型自己判断。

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
- 示例：聊天里说「试着发一条（朋友圈）」→ 模型回复 `[全局: 发九宫格朋友圈]`；说「发纯文字朋友圈 / 不要带图片」→ `[全局: 发纯文字朋友圈，不要配图]`；说「不要用之前的照片 / 重新生成」→ `[全局: 发朋友圈，重新生成照片，不要复用旧图]`；说「转告 333 今晚晚点回」→ 模型回复 `[全局: 转告 333 今晚晚点回]` 或直接被自然语言启发式接住。
- 记忆片段回复（`mem_...` 分支）里如果出现该标记，同样会被清理且**不执行**，避免记忆内容误触发微信操作。
- **发朋友圈也交给全局 Agent**：`_handle_global_brain_action` 识别到朋友圈请求后不再走旧的硬编码流程，而是把原话交给全局 Agent，由模型自己决定文案、发纯文字还是配图、几张图、是否重新生成、可见范围；用户明确说「纯文字 / 不要带图片」时必须发纯文字（`count=0`），说「不要用之前的照片 / 重新生成」时必须重新生成（`fresh=true`）。

## 2. 工具（12 个）

`WeChatGateway` 把微信能力包装成 function calling 工具（`_TOOLS_SPEC`）：

| 工具 | 参数 | 作用 |
| --- | --- | --- |
| `list_chats` | `include_others` / `unread_only` / `limit` | 查看会话列表：默认返回全部最近会话（含未读数、最后一条消息摘要与时间；`include_others=false` 只看监听列表） |
| `get_chat_history` | `chat`、`limit` | 读取任意会话最近的消息（`chat` 可填联系人/群名、「当前聊天」或 username，默认 20 条，最多 200） |
| `find_contact` | `keyword` | 按昵称 / 备注 / 微信号 / 群名搜索整个微信的联系人与群，并标明是否在监听列表里 |
| `send_message` | `chat`、`text` | 给任意联系人或群（或「当前聊天」）发一条文字消息 |
| `send_voice` | `chat`、`text` | 用本地 Breeze TTS + 当前音色给任意联系人或群发一条语音消息 |
| `send_image` | `chat`、`prompt` / `image` | 给任意聊天发图片：传 `prompt` 时按**模型自己撰写的完整提示词**用 ComfyUI 生成新图（横图，不再套固定模板）；传 `image` 发当前聊天工作区里已有的图片（相对路径，如 `images/xxx.png`）；都不传则发工作区最近一张图片 |
| `post_moment` | `text` / `count` / `privacy` / `fresh` | 发一条朋友圈：`text` 留空则自动生成；`count=0` 纯文字（不带图）、`1` 单图（默认）、`9` 九宫格；`fresh=true` 全部重新生成、不复用旧图；`privacy` 公开 / 仅自己可见 |
| `get_moments` | `contact` / `limit` | 查看某人（留空为自己）最近的朋友圈 |
| `get_moment_interactions` | `unread_only` / `limit` | 查看别人对我朋友圈的点赞和评论 |
| `start_voice_call` | `chat` | 给任意联系人发起微信语音通话 |
| `accept_friend_requests` | `max_accept` | 通过「新的朋友」里待接受的申请（默认 50 个，最多 1000 个） |
| `remember_fact` | `text`、`importance` | 把值得长期记住的事实写入全局记忆（重要度 1–10，默认 5） |

## 3. 对象解析与运行方式（不设限制）

- **任意联系人或群**：`WeChatGateway._resolve_target` 先匹配监听列表与当前聊天，再按 username / 精确昵称 / 备注解析任意联系人，最后在整个通讯录与群聊里做模糊匹配；只有找不到或匹配到多个候选时才返回错误提示让模型确认。`current_chat` 别名（`当前聊天 / 当前 / 这里 / 我 / current / current_chat / self`）指向发起任务的当前会话。
- **没有发送 / 工具 / 轮数上限**：`MAX_SEND_ACTIONS`、`MAX_TOOL_CALLS` 已移除，`DEFAULT_MAX_ROUNDS = 0` 表示不限制轮数；模型自己决定需要多少步、什么时候结束。`run_wechat_task(max_rounds=正数)` 仍可由调用方显式设置上限。
- 模型最终没有给出正文时，程序用动作清单生成兜底回复（`已经处理好了（共 N 项）：\n- 给…发消息：…`）；只查询没发送时回复「这次查看了微信信息，但没有执行发送操作…」。
- 没有配置 API Key 且不是免 Key 本地服务时直接提示（`WeChatAgentError`，含「API Key」字样），不执行任何微信操作；执行异常时发「全局任务执行失败：…」。
- 微信当前不在运行 / 未登录时工具返回错误说明，不抛未捕获异常。

## 4. 与现有功能的衔接

- **发朋友圈**：`post_moment` 复用 `_wechat_agent_post_moment` → `_moments_generate_text` / `_select_moments_assets` / `_moments_publish`；不再自动把单图升级成九宫格，完全按模型传的 `count`（0/1/9）与 `fresh` 执行；`fresh=True` 时 `_select_moments_assets(reuse_existing=False)` 会忽略工作区旧照片全部重新生成；会登记 `global_brain_api.begin_action("moments", …)` 并写 `moments_state.json`。
- **发语音**：`send_voice` 走 `voice.send_voice_text(chat_name, text, settings=voice.get_voice_settings())`，与普通语音消息共用音色与 Breeze 设置。
- **生成图片**：`send_image(prompt=…)` 走既有 `app/imagegen.py` 的 `imagegen.generate_image(prompt, workspace, orientation="landscape", enhance=False)`——`prompt` 由模型在调用工具前按用户要求、角色设定和聊天上下文自己写成完整画面提示词（主体、外貌/动作、场景、构图、光线、风格），生成时不再二次套固定润色模板；朋友圈配图/补拍的提示词也由 Agent 现写。
- **记忆**：`remember_fact` 写入全局记忆 `global_memory.json`（`source='wechat-agent'`）。
- **上下文**：任务完成后的摘要会写入发起会话的上下文（`_store_context_round`，标记路径用 `_replace_last_assistant_context`）与全局大脑（`_brain_note_assistant`）。
- **推理等级**：全局 Agent 请求会带上「设置 → 模型 → 推理等级」（`REASONING_EFFORT`）的设置。

## 5. 配置与排查

- 全局 Agent 使用对话模型配置（`DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` / `MODEL` / `REASONING_EFFORT`，跟随「设置 → 模型」）；`LISTEN_LIST` 只作为常用对象参考，不再是发送白名单。
- 日志（`logs\bot.log`）关键字：`全局 Agent`、`全局任务`、`WeChatAgentError`、`全局任务执行失败`。
- 模型偶尔不写 `[全局: …]` 标记时，可以直接用 `/全局 <任务>` 或 `/转告 …` 命令，或把话说得更明确（「帮我转告…」「你去发个朋友圈」）。
- 测试：`tests/test_wechat_agent.py`（使用本地 mock 函数服务与假的微信对象，不联网、不操作真实微信）：标记 / 命令 / 自然语言启发式正负例、网关读写工具（含任意联系人/群、纯文字与重新生成朋友圈）、无上限连续多轮、无 Key 报错、`bot.py` 静态接线检查。

## 6. 历史

- 4.10.0：新增全局 Agent（`app/wechat_agent.py`）与 `bot.py` 集成；12 个工具；`/全局`、`/转告` 等命令与自然语言启发式；`[全局: 任务]` 标记执行。
- 4.10.0 更新：取消监听列表发送白名单与发送/工具调用/轮数上限；朋友圈完全交由 Agent 决定（支持 `count=0` 纯文字、`fresh=true` 重新生成不复用旧图）；模型卡片新增「推理等级」选择。
- 4.10.1 更新：图像生成提示词交给 Agent 自己写（移除固定自拍外貌/场景模板，`send_image` 直接用模型写的 `prompt` 生成）。