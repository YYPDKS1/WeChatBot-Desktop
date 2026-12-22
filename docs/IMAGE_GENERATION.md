# 本地图像生成（ComfyUI：Z-Image-Turbo + SeedVR2 7B）

4.4.0 起，WeChatBot 支持在聊天中生成图片。图片**完全在本机生成**，不调用云端生图 API。

## 1. 本机环境（当前机器已实测）

| 项目 | 值 |
| --- | --- |
| ComfyUI | `D:\Comfy UI\ComfyUI\ComfyUI`，ComfyUI 0.46.3（ComfyUI Desktop 托管），服务 `http://127.0.0.1:8188` |
| GPU | NVIDIA GeForce RTX 2070 SUPER 8GB |
| Z-Image Turbo 模型 | `diffusion_models/z_image_turbo_bf16.safetensors`（11.46GB） |
| Z-Image 文本编码器 | `text_encoders/qwen_3_4b.safetensors`（7.49GB），CLIP 类型 `lumina2` |
| Z-Image VAE | `vae/ae.safetensors` |
| SeedVR2 7B 模型 | `diffusion_models/seedvr2_7b_int8_convrot.safetensors`（7.76GB） |
| SeedVR2 VAE | `vae/seedvr2_ema_vae_fp16.safetensors` |
| 模型根目录 | `C:\Users\Administrator\AppData\Local\Comfy-Desktop\ComfyUI-Shared\models` |

实测耗时（RTX 2070 SUPER 8GB）：Z-Image-Turbo 720P 约 21–40 秒（首次/冷启动更久），SeedVR2 7B 超分到 2K 约 18 秒；整个链路约 39–60 秒。输出 2560×1440 PNG 约 5MB。

## 2. 生成流程

### 阶段一：Z-Image-Turbo 720P

- 节点：`UNETLoader`（z_image_turbo_bf16）→ `ModelSamplingAuraFlow(shift=3)` → `KSampler`（steps=8，cfg=1.0，`res_multistep`/`simple`，denoise=1.0）
- 文本编码：`CLIPLoader`（qwen_3_4b，type=lumina2）→ `CLIPTextEncode`
- 负向：`ConditioningZeroOut`（cfg=1 下不参与）
- 潜空间：`EmptySD3LatentImage`（横版 1280×720 / 竖版 720×1280 / 方图 1024×1024）→ `VAEDecode`
- 输出：`SaveImage` → ComfyUI output/WeChatBot/zimage

### 阶段二：SeedVR2 7B → 2K

将阶段一的 720P PNG 上传到 ComfyUI input，使用 ComfyUI 内置 SeedVR2 节点：

```
LoadImage → ResizeImageMaskNode(scale by multiplier=2.0, lanczos)
          → SeedVR2Preprocess → VAEEncodeTiled (seedvr2_ema_vae_fp16)
          → SeedVR2Conditioning (seedvr2_7b_int8_convrot)
          → KSampler(steps=1, cfg=1.0, euler, simple, denoise=1.0, seed=959948902156062)
          → VAEDecodeTiled → SeedVR2PostProcessing(none)
          → SaveImage → ComfyUI output/WeChatBot/seedvr2
```

以 1280×720 为例，×2 后为 2560×1440（2K）；竖版 720×1280 → 1440×2560；方图 1024×1024 → 2048×2048。

> 选择两阶段而不是单个 ComfyUI prompt：8GB 显存下分别加载 Z-Image 与 SeedVR2 更稳；也便于单独统计耗时、定位是生成还是超分出错。

## 3. 代码结构

- `app/imagegen.py`
  - 意图识别：`is_image_command`、`is_image_request`、`extract_image_request`、`extract_image_prompt`、`detect_orientation`
  - AI 自动配图：`auto_image_enabled`、`auto_image_hint`、`split_image_markers`
  - ComfyUI 客户端：`check_comfy`、`_submit_and_wait`、`_upload_image`、`_download_image`、`generate_image`
  - 工作流：`_zimage_workflow`、`_seedvr2_workflow`
  - 提示词：`enhance_prompt`、`author_photo_prompts`、`should_enhance_prompt`（由接入的对话模型结合角色设定与聊天上下文自己写完整提示词，不再使用固定模板；无 Key 时回退原请求）
  - 图片保存：`<聊天工作区>/images/画图_YYYYMMDD_HHMMSS_<seed4>.png`（字体、尺寸、文件均在本地）
- `bot.py`
  - `/画图` 等命令、自然语言画图、AI `[画图: ...]` 标记、图片发送（`wx.SendFiles`，PNG 为微信图片消息）
- `ui/pages/chat_page.py`
  - 测试对话内联显示 2K 图片；`app/store.py` 增加可选 `image` 字段
- `ui/pages/settings_page.py`
  - 设置 → 模型 → 图像生成（本地 ComfyUI），含「测试 ComfyUI」
- `app/workspace_agent.py`
  - 新工具 `generate_image(prompt, orientation)`；工作区任务可直接画图并回传
- `app/config_schema.py` / `config.py`
  - `ENABLE_IMAGE_GENERATION`、`COMFYUI_BASE_URL`、`IMAGE_GEN_MODEL`、`IMAGE_GEN_UPSCALE_MODEL`、`IMAGE_GEN_AUTO`、`IMAGE_GEN_ENHANCE_PROMPT`、`IMAGE_GEN_TIMEOUT`

## 4. 聊天入口与行为

### 微信

- `/画图 <描述>`（别名 `/生图`、`/绘图`、`/画`、`/image`、`/draw`、`/img`）
- 自然语言：命中“画/生成/做/来 + 一张/一幅 + 画面/图片/海报/壁纸/头像/插画/照片/表情包/logo 等”或“画一张猫”“来张赛博朋克图”等；不命中“你会画图吗 / 怎么画图 / 图片识别 / 发个表情包 / 这张图 / 生成表格周报”等。
- 群聊：显式 `/画图` 命令绕过 @/关键词/回复概率（与 `/工作` 一致）；自然语言画图请求仍遵守群聊触发规则。
- 流程：快速检查 ComfyUI → 发“好，正在画，稍等一会儿～” → 生成 720P → SeedVR2 2K → 发“画好了，2K 图片发给你。” → `wx.SendFiles` 发送 PNG（微信显示为图片消息）。失败时发送“图片生成失败：原因”；不阻塞其他逻辑。
- AI 自动配图：当 `IMAGE_GEN_AUTO=True` 时，普通聊天的系统提示要求接入模型自己结合角色设定与聊天上下文写 `[画图: 具体描述]` 提示词（不要套固定模板）；收到回复后系统移除标记、发送正文，再把 Agent 写好的描述直接生成并发送图片（最多 2 张）。`/画图`、自然语言画图与照片请求同样由 Agent 自己写提示词；标记不会进入聊天上下文。
- 每次生图结果会写入一轮聊天上下文（用户请求 + 画好了说明/图片路径），方便后续“再画一张”等对话。
- 图片同时保存在该聊天的工作区 `images/`，可用 `/工作区` 查看、`/发文件 images/xxx.png` 重发。

### 本机测试对话

- `/画图`/自然语言触发；生成完成后 2K 图片直接内联显示在对话中（历史重载可见），可点“打开 2K 原图”；保存到该测试对话工作区 `images/`。
- 不启用 AI 自动配图标记，避免测试对话中意外触发生成；`/工作` 工作区 Agent 仍可用 `generate_image`。

### 工作区 Agent

- `/工作 帮我画一张海报并发送给我`、`/工作 生成一张竖版手机壁纸` 等：模型调用 `generate_image` → 保存到工作区 `images/` → `send_file` 或系统自动回传。
- 工具描述要求不要用文本文档冒充图片。

## 5. 设置

**设置 → 模型 → 图像生成（本地 ComfyUI）**：

- 启用图像生成（默认开）
- ComfyUI 地址（默认 `http://127.0.0.1:8188`）
- Z-Image Turbo 模型（默认 `z_image_turbo_bf16.safetensors`）
- SeedVR2 7B 超分模型（默认 `seedvr2_7b_int8_convrot.safetensors`）
- AI 聊天可自动配图（默认开）
- 由接入模型写画面提示词（默认开；无 Key 自动跳过）
- 单阶段超时（默认 600 秒）
- **测试 ComfyUI**：检查连通性、版本、GPU 与五个模型是否齐全（不生成图片）

修复后请点一次测试；显示“已连接 / 模型齐全”即可。

## 6. 测试

- `tests/test_imagegen.py`（11 项）：命令/自然语言/提示词提取/画幅、标记解析、配置字段、ComfyUI 检测、mock 工作流（横/竖/方）、错误/缺失模型/超时/ComfyUI 离线、Agent 提示词扩写与回退
- `tests/mock_comfyui.py`：本地 mock ComfyUI（无 GPU），模拟 `/prompt`、`/history`、`/upload/image`、`/view`、`/object_info`，生成真实可解码 PNG
- `tests/test_workspaces.py`：Agent `generate_image` 工具调用与自动回传
- 真实 ComfyUI 实测：`app.imagegen.generate_image` 生成 1280×720 → 2560×1440 PNG（见验收记录）
- 真实微信发送：`wx.SendFiles` 发送 2K PNG 到「文件传输助手」，显示为 `SelfImageMessage`（图片消息）

## 7. 已知限制

- 仅支持文生图，不支持图生图/局部重绘/参考图；若需要改图，可重新描述生成。
- 画面中的文字/logo/水印无法保证准确；提示词与系统指令都建议避免要求文字。
- 不执行系统命令；ComfyUI 需由用户自行启动，App 不会自动拉起（避免影响显存/其他任务）。
- 生成任务在 Bot checker 线程中同步等待（约 40–70 秒），期间该 Bot 实例的其他聊天处理会排队；应用内测试对话独立跑在 UI 后台线程，期间测试对话不可发送新消息。
- ComfyUI 的 input/output 目录会保留上传/生成文件（`output/WeChatBot/`），长期使用可自行清理；WeChatBot 工作区只保留最终 2K 图片。
- 默认模型文件名针对当前机器的 ComfyUI 模型；如你的模型文件名不同，请在设置中修改，先用「测试 ComfyUI」确认。
