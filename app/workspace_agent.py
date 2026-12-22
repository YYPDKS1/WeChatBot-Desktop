# -*- coding: utf-8 -*-
"""DeepSeek function-calling agent that works inside one chat workspace.

The agent can list/read/write files, generate Word/Excel/PowerPoint/text/zip
artifacts and request files to be sent back to the chat.  All actual file access
goes through :mod:`app.workspaces`, which confines every operation to the
current chat's workspace under the current user's home directory.  No shell or
arbitrary program execution is available.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Iterable

from app import model_providers
from app import workspaces as ws_api
from app.config_store import get_model_settings
from app.deepseek import deepseek_extra

DEFAULT_MAX_ROUNDS = 8
MAX_TOOL_CALLS = 40
MAX_TOOL_RESULT_CHARS = 9000
MAX_CONTEXT_MESSAGES = 8
MAX_CONTEXT_CHARS = 1500
MAX_SEND_FILES = 5


class WorkspaceAgentError(RuntimeError):
    """A user-facing error while running a workspace task."""


# --------------------------------------------------------------------------- intent
_TIMESTAMP_PREFIX_RE = re.compile(r"^\s*\[\d{4}-\d{2}-\d{2}[^\]]*\]\s*")
_GROUP_PREFIX_RE = re.compile(r"^\s*\[群聊消息-(?:来自群'([^']*)'-)?(?:发送者:([^\]]*))?\]:\s*")
_WORK_CMD_RE = re.compile(r"^\s*/(?:工作|work)(?:\s+|$)", re.I)
_WORKSPACE_CMD_RE = re.compile(r"^\s*/(?:工作区|workspace|发送文件|发文件|sendfile|send_file)(?:\s+|$)", re.I)

_OUTPUT_RE = re.compile(
    r"(?:文件|文档|表格|幻灯片|演示文稿|ppt|excel|word|pdf|csv|markdown|"
    r"压缩包|压缩文件|zip|报告|周报|月报|日报|简历|计划书|方案|清单|数据表|"
    r"图表|脚本|代码|笔记|会议纪要|合同|发票|总结文档|论文|文章|"
    r"\.docx|\.xlsx|\.pptx|\.md|\.csv|\.txt|\.json|\.html)",
    re.I,
)
_ACTION_RE = re.compile(
    r"(?:做|写|生成|整理|汇总|导出|保存|转换|转成|打包|压缩|创建|制作|编辑|修改|处理|更新|合并|拆分|"
    r"发给我|发我|发送|发一下|发过来|传给|传给我|给我发)",
)


def strip_chat_envelope(text: str) -> str:
    """Remove stored-context timestamp / group-message prefixes from a message."""
    s = str(text or "").strip()
    for _ in range(4):
        before = s
        s = _TIMESTAMP_PREFIX_RE.sub("", s, count=1)
        s = _GROUP_PREFIX_RE.sub("", s, count=1)
        if s == before:
            break
    return s.strip()


def is_workspace_command(text: str) -> bool:
    return bool(_WORKSPACE_CMD_RE.match(strip_chat_envelope(text)))


def is_work_request(text: str) -> bool:
    """Heuristic: should this chat message invoke the workspace agent?

    Explicit ``/工作`` / ``/work`` always qualifies.  Natural language qualifies
    when it contains both a deliverable noun (file/doc/table/PPT/...) and an
    action verb (make/write/export/send/...), or explicitly mentions the
    workspace.  Plain chat stays on the normal fast reply path.
    """
    s = strip_chat_envelope(text)
    if not s:
        return False
    if is_workspace_command(s):
        return False
    if _WORK_CMD_RE.match(s):
        return True
    low = s.lower()
    if "工作区" in s or "workspace" in low:
        return True
    return bool(_OUTPUT_RE.search(s) and _ACTION_RE.search(s))


def extract_work_task(text: str) -> str:
    s = strip_chat_envelope(text)
    s = _WORK_CMD_RE.sub("", s, count=1).strip()
    return s


# --------------------------------------------------------------------------- tool schemas
_TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "list_files",
        "description": "列出当前工作区（或其中某个子目录）里的文件和文件夹。开始处理工作区任务时先调用它了解已有文件。",
        "parameters": {
            "type": "object",
            "properties": {
                "subdir": {"type": "string", "description": "可选，工作区内的相对子目录；留空表示工作区根目录"},
            },
        },
    },
    {
        "name": "read_file",
        "description": "读取工作区内一个文件的内容。支持文本/代码/Markdown/CSV/JSON 以及 Word(.docx)、Excel(.xlsx)、PowerPoint(.pptx)，也可列出 ZIP 内容。返回内容可能被截断。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "工作区内的相对文件路径，例如 data/报表.xlsx"},
                "max_chars": {"type": "integer", "description": "最多返回多少字符，默认 12000，最大 30000"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "在工作区内创建或覆盖一个文本文件（txt/md/csv/json/html/code 等）。不要用它写 docx/xlsx/pptx/zip，请改用对应工具。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "工作区内的相对文件路径，例如 report.md 或 notes/plan.txt"},
                "content": {"type": "string", "description": "完整文本内容"},
                "append": {"type": "boolean", "description": "是否追加到现有文件末尾，默认 false（覆盖）"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "replace_in_file",
        "description": "在已有文本或 Markdown 文件中查找并替换文本（适合小幅修改）。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
                "count": {"type": "integer", "description": "最多替换几处；0 表示全部"},
            },
            "required": ["path", "old_text", "new_text"],
        },
    },
    {
        "name": "delete_file",
        "description": "删除工作区内的一个文件（不能删除文件夹）。",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "create_docx",
        "description": "生成 Word 文档（.docx）。content 支持简单 Markdown：'# ' 一级标题、'## ' 二级标题、'### ' 三级标题、'- ' 或 '*' 项目符号、'1. ' 编号列表，其余为普通段落。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "工作区内的相对路径，必须以 .docx 结尾"},
                "title": {"type": "string", "description": "文档标题"},
                "content": {"type": "string", "description": "文档正文（简单 Markdown）"},
            },
            "required": ["path", "title", "content"],
        },
    },
    {
        "name": "create_xlsx",
        "description": "生成 Excel 工作簿（.xlsx）。sheets 为数组，每项 {name, rows}；rows 是二维数组，第一行通常为表头；单元格支持字符串/数字/布尔/空值。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "工作区内的相对路径，必须以 .xlsx 结尾"},
                "sheets": {
                    "type": "array",
                    "description": "工作表列表，例如 [{\"name\":\"销售\",\"rows\":[[\"日期\",\"金额\"],[\"2026-12-16\",100]]}]",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "rows": {"type": "array", "items": {"type": "array", "items": {}}},
                        },
                        "required": ["name", "rows"],
                    },
                },
            },
            "required": ["path", "sheets"],
        },
    },
    {
        "name": "create_pptx",
        "description": "生成 PowerPoint 演示文稿（.pptx）。slides 为数组，每项 {title, bullets}，bullets 是字符串数组（每页建议 3-6 条）。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "工作区内的相对路径，必须以 .pptx 结尾"},
                "title": {"type": "string", "description": "演示文稿标题"},
                "slides": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "bullets": {"type": "array", "items": {"type": "string"}},
                            "notes": {"type": "string"},
                        },
                        "required": ["title", "bullets"],
                    },
                },
            },
            "required": ["path", "title", "slides"],
        },
    },
    {
        "name": "create_zip",
        "description": "把工作区内的多个文件/文件夹打包成 .zip。items 为要打包的相对路径数组。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "工作区内的相对路径，必须以 .zip 结尾"},
                "items": {"type": "array", "items": {"type": "string"}, "description": "要打包的工作区相对路径，例如 [\"周报.docx\",\"data\"]"},
            },
            "required": ["path", "items"],
        },
    },
    {
        "name": "generate_image",
        "description": "用本地 ComfyUI 生成一张图片并保存到工作区 images/（Z-Image-Turbo 先生成 720P，再用 SeedVR2 7B 超分到 2K）。适合海报、插画、头像、壁纸、照片、表情包、封面、场景图等视觉需求；不要用文本文档冒充图片。",
        "parameters": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "具体画面描述：主体、外貌/动作、场景、构图、光线、风格；不要要求在图中写字或加水印/logo"},
                "orientation": {
                    "type": "string",
                    "enum": ["landscape", "portrait", "square"],
                    "description": "画幅：landscape 横版 16:9（默认），portrait 竖版 9:16，square 方形 1:1",
                },
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "send_file",
        "description": "把工作区内的一个文件作为最终成果发送给当前聊天用户。完成文件生成后，对每个需要发送的最终文件调用一次；不要发送中间文件。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "工作区内的相对文件路径"},
                "note": {"type": "string", "description": "可选，发送说明（不会作为文件名）"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "workspace_info",
        "description": "查看当前工作区路径、文件数量与发送限制。",
        "parameters": {"type": "object", "properties": {}},
    },
]

_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": t["name"],
            "description": t["description"],
            "parameters": t["parameters"],
        },
    }
    for t in _TOOLS_SPEC
]
_TOOL_NAMES = {t["name"] for t in _TOOLS_SPEC}


# --------------------------------------------------------------------------- execution
def _json_result(ok: bool, **payload: Any) -> str:
    data = {"ok": ok, **payload}
    return json.dumps(data, ensure_ascii=False)


def _truncate(text: str, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…（已截断，共 {len(text)} 字符）"


def _execute_tool(name: str, raw_args: Any, workspace: Any, state: dict[str, Any]) -> str:
    try:
        if isinstance(raw_args, str):
            args = json.loads(raw_args) if raw_args.strip() else {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}
        if not isinstance(args, dict):
            return _json_result(False, error="工具参数必须是 JSON 对象")
    except Exception as exc:
        return _json_result(False, error=f"工具参数 JSON 解析失败：{exc}")

    try:
        if name == "list_files":
            rows = ws_api.list_files(workspace, str(args.get("subdir") or ""))
            state["touched"] = True
            return _truncate(_json_result(True, workspace=str(workspace), files=rows))
        if name == "workspace_info":
            info = ws_api.workspace_info(workspace)
            return _truncate(_json_result(True, **info))
        if name == "read_file":
            data = ws_api.read_file(workspace, str(args.get("path") or ""), max_chars=int(args.get("max_chars") or 12000))
            return _truncate(_json_result(True, **data))
        if name == "write_file":
            res = ws_api.write_file(
                workspace,
                str(args.get("path") or ""),
                args.get("content") if isinstance(args.get("content"), str) else str(args.get("content") or ""),
                append=bool(args.get("append", False)),
            )
            state["created"].append(res["path"])
            state["touched"] = True
            return _json_result(True, **res)
        if name == "replace_in_file":
            res = ws_api.replace_in_file(
                workspace,
                str(args.get("path") or ""),
                str(args.get("old_text") or ""),
                str(args.get("new_text") or ""),
                count=int(args.get("count") or 0),
            )
            state["touched"] = True
            return _json_result(True, **res)
        if name == "delete_file":
            path = str(args.get("path") or "")
            res = ws_api.delete_file(workspace, path)
            state["deleted"].append(res.get("path", path))
            state["created"] = [p for p in state["created"] if p != res.get("path", path)]
            state["pending_send"] = [p for p in state["pending_send"] if p != res.get("path", path)]
            state["touched"] = True
            return _json_result(True, **res)
        if name == "create_docx":
            res = ws_api.create_docx(workspace, str(args.get("path") or ""), str(args.get("title") or ""), str(args.get("content") or ""))
            state["created"].append(res["path"])
            state["touched"] = True
            return _json_result(True, **res)
        if name == "create_xlsx":
            res = ws_api.create_xlsx(workspace, str(args.get("path") or ""), args.get("sheets") if isinstance(args.get("sheets"), list) else [])
            state["created"].append(res["path"])
            state["touched"] = True
            return _json_result(True, **res)
        if name == "create_pptx":
            res = ws_api.create_pptx(workspace, str(args.get("path") or ""), str(args.get("title") or ""), args.get("slides") if isinstance(args.get("slides"), list) else [])
            state["created"].append(res["path"])
            state["touched"] = True
            return _json_result(True, **res)
        if name == "create_zip":
            res = ws_api.create_zip(workspace, str(args.get("path") or ""), args.get("items") if isinstance(args.get("items"), list) else [])
            state["created"].append(res["path"])
            state["touched"] = True
            return _json_result(True, **res)
        if name == "generate_image":
            prompt = str(args.get("prompt") or "").strip()
            if not prompt:
                return _json_result(False, error="请提供具体的画面描述 prompt")
            orientation = str(args.get("orientation") or "").strip().lower() or None
            if orientation not in (None, "landscape", "portrait", "square"):
                orientation = None
            try:
                from app import imagegen as imagegen_api
            except Exception as exc:
                return _json_result(False, error=f"图像生成组件不可用：{exc}")
            try:
                result = imagegen_api.generate_image(
                    prompt,
                    workspace,
                    orientation=orientation,
                    enhance=False,
                    request_text=prompt,
                )
            except imagegen_api.ImageGenError as exc:
                return _json_result(False, error=str(exc))
            except Exception as exc:
                return _json_result(False, error=f"图片生成失败：{exc}")
            rel = str(result.get("rel_path") or "")
            if rel:
                state["created"].append(rel)
            state["touched"] = True
            return _json_result(
                True,
                path=rel,
                width=result.get("width"),
                height=result.get("height"),
                source_width=result.get("source_width"),
                source_height=result.get("source_height"),
                size=result.get("size"),
                orientation=result.get("orientation"),
                elapsed=result.get("elapsed"),
                note="图片已保存到工作区；请用 send_file 发送给用户（或由系统自动回传）。",
            )
        if name == "send_file":
            rel = str(args.get("path") or "")
            info = ws_api.validate_send_file(workspace, rel)
            if info["path"] not in state["pending_send"]:
                state["pending_send"].append(info["path"])
            note = str(args.get("note") or "").strip()
            return _json_result(True, queued=True, path=info["path"], name=info["name"], size=info["size"], note=note)
        return _json_result(False, error=f"未知工具：{name}")
    except ws_api.WorkspaceError as exc:
        return _json_result(False, error=str(exc))
    except Exception as exc:
        return _json_result(False, error=f"工具执行失败（{type(exc).__name__}）：{exc}")


# --------------------------------------------------------------------------- agent
def _file_summary(workspace: Any, limit: int = 30) -> str:
    try:
        rows = ws_api.list_all_files(workspace, limit=limit)
    except Exception:
        return "（工作区当前为空或无法读取）"
    if not rows:
        return "（工作区当前为空）"
    lines = []
    for row in rows:
        size = int(row.get("size") or 0)
        unit = f"{size}B" if size < 1024 else f"{size / 1024:.1f}KB"
        lines.append(f"- {row['path']} ({unit})")
    return "\n".join(lines)


def _build_system_prompt(workspace: Any, chat_name: str, role_prompt: str) -> str:
    role = (role_prompt or "").strip()
    extra = ""
    if role:
        extra = f"\n\n【角色设定（用于语气与称呼，但工作准确性优先）】\n{role[:6000]}\n"
    return (
        f"你是微信聊天「{chat_name}」的电脑工作助手（工作区模式），由 DeepSeek 驱动。\n"
        f"当前聊天的专属工作区（也是你唯一允许操作的目录）：\n{workspace}\n"
        "工作区里现有的文件：\n" + _file_summary(workspace) + "\n\n"
        "必须遵守的规则：\n"
        "1. 你只能通过提供的工具操作这个工作区内的文件；绝对不要访问、猜测或引用工作区之外的路径、系统目录或其他用户文件。所有工具都会强制限制在该工作区内。\n"
        "2. 你不能运行系统命令或程序，只能使用这些文件/文档/图像工具（读取、创建、编辑、生成 Word/Excel/PPT/文本/压缩包、生成图片、发送文件）。\n"
        "3. 需要生成文件时，用 create_docx / create_xlsx / create_pptx / write_file / create_zip 在工作区内生成；内容要完整、可直接使用。\n"
        "4. 用户要求图片/海报/插画/头像/壁纸/照片/表情包/封面/场景图时，必须用 generate_image 生成真实图片（本地 ComfyUI：720P → SeedVR2 2K），不要用文本文档或占位图冒充图片；描述要具体。用户没指定画幅时用 landscape（竖版/手机壁纸用 portrait，头像/方图用 square）。\n"
        "5. 用户要求“发给我/发送文件/把文件发过来”时，必须对最终成果调用 send_file；不要发送中间文件、草稿或临时文件。未调用 send_file 的已创建文件也可能被系统自动回传，所以不要创建无关文件。\n"
        "6. 需要基于已有资料时，先用 list_files / read_file 查看内容，不要凭空编造。工具报错时根据错误信息修正后重试。\n"
        "7. 完成后用简短自然的中文总结：做了什么、生成了哪些文件（写清文件名）；保持角色语气，但准确完成任务最重要。"
        + extra
    )


def run_workspace_task(
    task: str,
    workspace: Any,
    *,
    chat_name: str = "",
    system_prompt: str = "",
    context_messages: Iterable[dict[str, Any]] | None = None,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    on_tool: Any = None,
) -> dict[str, Any]:
    """Run a DeepSeek function-calling task confined to *workspace*.

    Returns a dict with ``reply``, ``files_created``, ``pending_send`` (list of
    validated file info dicts ready for the caller to send), tool trace, etc.
    Raises :class:`WorkspaceAgentError` on a fatal API/config failure.
    """
    task_text = str(task or "").strip()
    if not task_text:
        raise WorkspaceAgentError("请告诉 AI 要做什么，例如：/工作 帮我做一份周报并发送给我")
    try:
        workspace = ws_api._require_workspace(workspace)
    except ws_api.WorkspaceError as exc:
        raise WorkspaceAgentError(str(exc)) from exc
    settings = get_model_settings("chat")
    api_key = str(settings.get("api_key") or "").strip()
    base_url = str(settings.get("base_url") or "").strip()
    model = str(settings.get("model") or "").strip() or "deepseek-flash"
    if not api_key:
        # 4.10.0：本地部署（Ollama / LM Studio / vLLM 或 localhost 地址）允许不填 API Key
        if model_providers.is_key_optional_base(base_url):
            api_key = model_providers.NO_KEY_PLACEHOLDER
        else:
            raise WorkspaceAgentError("还没有配置 DeepSeek API Key（或其他服务商的 API Key），请先在「设置 → 模型」中填写对话模型的 API Key。")
    try:
        from openai import OpenAI
    except Exception as exc:  # pragma: no cover
        raise WorkspaceAgentError("缺少 openai 依赖，无法执行工作区任务") from exc
    try:
        client = OpenAI(api_key=api_key, base_url=base_url, timeout=60.0, max_retries=0)
    except Exception as exc:
        raise WorkspaceAgentError(f"初始化 DeepSeek 客户端失败：{exc}") from exc

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _build_system_prompt(workspace, chat_name or "当前聊天", system_prompt)}
    ]
    for item in list(context_messages or [])[-MAX_CONTEXT_MESSAGES:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "")
        content = item.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            messages.append({"role": role, "content": content.strip()[:MAX_CONTEXT_CHARS]})
    messages.append({"role": "user", "content": task_text})

    state: dict[str, Any] = {"created": [], "deleted": [], "pending_send": [], "touched": False}
    trace: list[dict[str, Any]] = []
    tool_count = 0
    rounds = 0
    final_text = ""
    max_rounds = max(1, min(int(max_rounds or DEFAULT_MAX_ROUNDS), 16))
    token_limit = settings.get("max_tokens")
    try:
        token_limit = int(token_limit) if token_limit else 4096
    except Exception:
        token_limit = 4096
    token_limit = max(512, min(token_limit, 4096))

    for round_idx in range(1, max_rounds + 1):
        rounds = round_idx
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "tools": _TOOL_SCHEMAS,
            "max_tokens": token_limit,
        }
        temperature = settings.get("temperature")
        if isinstance(temperature, (int, float)):
            kwargs["temperature"] = float(temperature)
        extra = deepseek_extra(
            base_url, model=model, tools=None, thinking=False,
            reasoning_effort=settings.get("reasoning_effort"),
        )
        if extra:
            kwargs["extra_body"] = extra
        try:
            completion = client.chat.completions.create(**kwargs)
        except Exception as exc:
            raise WorkspaceAgentError(_friendly_api_error(exc)) from exc
        if not getattr(completion, "choices", None):
            err = _extract_body_error(completion)
            raise WorkspaceAgentError(err or "DeepSeek 返回了空响应")
        choice = completion.choices[0]
        message = choice.message
        finish = str(getattr(choice, "finish_reason", "") or "")
        if finish in ("content_filter", "refusal"):
            raise WorkspaceAgentError("内容被 DeepSeek 安全策略拦截，无法完成该工作区任务。")
        content = message.content or ""
        tool_calls = list(getattr(message, "tool_calls", None) or [])
        if not tool_calls:
            final_text = str(content).strip()
            break
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": content or ""}
        serialized_calls: list[dict[str, Any]] = []
        for tc in tool_calls:
            fn = getattr(tc, "function", None)
            serialized_calls.append(
                {
                    "id": str(getattr(tc, "id", "") or ""),
                    "type": "function",
                    "function": {
                        "name": str(getattr(fn, "name", "") or ""),
                        "arguments": str(getattr(fn, "arguments", "") or "{}"),
                    },
                }
            )
        assistant_msg["tool_calls"] = serialized_calls
        messages.append(assistant_msg)
        for tc in serialized_calls:
            tool_count += 1
            if tool_count > MAX_TOOL_CALLS:
                raise WorkspaceAgentError("工具调用次数过多，已停止任务；请缩小任务范围后重试。")
            name = tc["function"]["name"]
            raw_args = tc["function"]["arguments"]
            if name not in _TOOL_NAMES:
                result = _json_result(False, error=f"未知工具：{name}")
            else:
                result = _execute_tool(name, raw_args, workspace, state)
                if on_tool is not None:
                    try:
                        on_tool(name, raw_args, result)
                    except Exception:
                        pass
            trace.append({"round": round_idx, "tool": name, "args": _truncate(raw_args, 600), "result": _truncate(result, 500)})
            messages.append({"role": "tool", "tool_call_id": tc["id"], "content": _truncate(result)})
    else:
        final_text = ""

    files_created = []
    for rel in state["created"]:
        if rel in files_created:
            continue
        try:
            info = ws_api.validate_send_file(workspace, rel)
            files_created.append(rel)
        except ws_api.WorkspaceError:
            # File may have been deleted/renamed; still report if it exists.
            try:
                ws_api.read_file(workspace, rel, max_chars=10)
                files_created.append(rel)
            except Exception:
                continue

    pending: list[dict[str, Any]] = []
    for rel in state["pending_send"]:
        try:
            info = ws_api.validate_send_file(workspace, rel)
        except ws_api.WorkspaceError:
            continue
        if all(p["path"] != info["path"] for p in pending):
            pending.append(info)
    if not pending and files_created:
        # Guarantee delivery of deliverables when the model forgot send_file.
        for rel in files_created:
            try:
                info = ws_api.validate_send_file(workspace, rel)
            except ws_api.WorkspaceError:
                continue
            if all(p["path"] != info["path"] for p in pending):
                pending.append(info)
            if len(pending) >= MAX_SEND_FILES:
                break

    if not final_text:
        if files_created:
            final_text = "任务已执行完成，生成的文件：\n" + "\n".join(f"- {p}" for p in files_created)
        elif state["touched"]:
            final_text = "已经查看了工作区，但这次没有生成新文件。可以把具体要求告诉我，我再继续处理。"
        else:
            final_text = "任务步骤较多，已停止；请把任务拆小一些再试，或直接说明要生成的文件名和内容。"

    return {
        "ok": True,
        "reply": final_text,
        "files_created": files_created,
        "pending_send": pending,
        "files_sent": [p["path"] for p in pending],
        "deleted": list(state["deleted"]),
        "rounds": rounds,
        "tool_calls": tool_count,
        "trace": trace,
        "workspace": str(workspace),
        "model": model,
    }


def _extract_body_error(completion: Any) -> str:
    try:
        err = getattr(completion, "error", None)
        if err is None:
            err = getattr(completion, "model_extra", {}).get("error") if isinstance(getattr(completion, "model_extra", None), dict) else None
        if isinstance(err, dict):
            return str(err.get("message") or err)
        if err:
            return str(err)
    except Exception:
        pass
    return ""


def _friendly_api_error(exc: Exception) -> str:
    try:
        from openai import APIConnectionError, APIStatusError, APITimeoutError, AuthenticationError, BadRequestError, RateLimitError
        if isinstance(exc, AuthenticationError):
            return "DeepSeek API Key 无效或无权限，请检查「设置 → 模型」中的 DeepSeek API Key。"
        if isinstance(exc, RateLimitError):
            return "DeepSeek API 请求过于频繁或额度不足，请稍后再试。"
        if isinstance(exc, (APIConnectionError, APITimeoutError)):
            return "无法连接 DeepSeek 服务，请检查网络与 API 地址。"
        if isinstance(exc, BadRequestError):
            detail = getattr(exc, "message", None) or str(exc)
            return f"DeepSeek 请求参数有误：{str(detail)[:220]}"
        if isinstance(exc, APIStatusError):
            detail = getattr(exc, "message", None) or str(exc)
            return f"DeepSeek API 错误（HTTP {getattr(exc, 'status_code', '?')}）：{str(detail)[:220]}"
    except Exception:
        pass
    return f"DeepSeek 工作区任务失败：{str(exc)[:240]}"
