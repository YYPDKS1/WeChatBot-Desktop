# -*- coding: utf-8 -*-
"""WeChat global agent (4.10.0).

The *global agent* lets the bot act across the whole WeChat account like a
real person: look at chats, read history, search any contact / group, relay
text / image / voice messages to anyone, post Moments (pure text / single /
nine-grid, fresh photos or reused), accept friend requests, start a voice
call or remember facts.

It is a DeepSeek function-calling loop (same style as
:mod:`app.workspace_agent`) driven by :class:`WeChatGateway`, a thin adapter
over the live ``wxbot`` WeChat client plus callbacks supplied by ``bot.py``
(Moments publishing, Breeze TTS voice sending, global memory, ComfyUI image
generation).

There is no target whitelist and no fixed send / tool-call / round limit:
the model itself decides what to do, how many steps it needs and when the
task is finished.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

from app import workspaces as ws_api
from app import model_providers
from app.config_store import get_model_settings
from app.deepseek import deepseek_extra

DEFAULT_MAX_ROUNDS = 0  # 0 = 不限制轮数，由模型自己决定何时结束
MAX_TOOL_RESULT_CHARS = 12000
MAX_CONTEXT_MESSAGES = 8
MAX_CONTEXT_CHARS = 1500
MAX_IMAGE_PROMPT_CHARS = 600
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")

_SPECIAL_CURRENT = ("", "当前聊天", "当前", "这里", "我", "current", "current_chat", "self")


class WeChatAgentError(RuntimeError):
    """A user-facing error while running a global WeChat task."""


# --------------------------------------------------------------------------- text helpers
_TIMESTAMP_PREFIX_RE = re.compile(r"^\s*\[\d{4}-\d{2}-\d{2}[^\]]*\]\s*")
_GROUP_PREFIX_RE = re.compile(r"^\s*\[群聊消息-(?:来自群'([^']*)'-)?(?:发送者:([^\]]*))?\]:\s*")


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


def _dedupe(items: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for item in items or []:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _int_arg(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))


def _fmt_time(ts: Any) -> str:
    try:
        n = int(float(ts or 0))
        if n <= 0:
            return ""
        return datetime.fromtimestamp(n).strftime("%m-%d %H:%M")
    except Exception:
        return ""


def _json_result(ok: bool, **payload: Any) -> str:
    data = {"ok": ok, **payload}
    return json.dumps(data, ensure_ascii=False)


def _truncate(text: str, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…（已截断，共 {len(text)} 字符）"


# --------------------------------------------------------------------------- commands / marker
_GLOBAL_CMD_RE = re.compile(
    r"^\s*/(?:全局|全局任务|全局助手|agent|wechat|转告|转达|传话)(?:\s+|[:：]|$)", re.I
)

GLOBAL_AGENT_USAGE = (
    "用法：/全局 <要做的事>，例如：/全局 帮我告诉333今晚七点老地方见；"
    "/全局 给333发条语音说生日快乐；/全局 帮我发条朋友圈。"
    "也可以直接说「帮我转告333……」「跟333说一声……」「给333发张图」等。"
)

_GLOBAL_MARKER_RE = re.compile(
    r"[\[【]\s*(?:全局|全局任务|转告|global)\s*[:：]\s*([^\]】\n]+?)\s*[\]】]", re.I
)


def is_global_command(text: str) -> bool:
    return bool(_GLOBAL_CMD_RE.match(strip_chat_envelope(text)))


def parse_global_command(text: str) -> tuple[bool, str]:
    """Return ``(is_command, task)`` for explicit ``/全局``-style commands."""
    s = strip_chat_envelope(text)
    m = _GLOBAL_CMD_RE.match(s)
    if not m:
        return False, ""
    return True, s[m.end():].strip()


def extract_global_task(text: str) -> str:
    ok, task = parse_global_command(text)
    return task if ok else strip_chat_envelope(text)


def split_global_marker(text: str) -> tuple[str, str]:
    """Strip ``[全局: 任务]`` delegation markers from an AI reply.

    Returns ``(clean_text, task)``.  ``task`` is empty when no marker was
    present (``clean_text`` is then the original text unchanged).
    """
    raw = str(text or "")
    tasks: list[str] = []
    for match in _GLOBAL_MARKER_RE.finditer(raw):
        task = str(match.group(1) or "").strip()
        if task and task not in tasks:
            tasks.append(task)
    if not tasks:
        return raw, ""
    clean = _GLOBAL_MARKER_RE.sub("", raw)
    clean = re.sub(r"[ \t]+\n", "\n", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, "；".join(tasks)


# --------------------------------------------------------------------------- intent heuristic
_RELAY_RE = re.compile(r"(转告|转达|带话|带个话|传话|帮我告诉|帮忙告诉|帮我通知|帮忙通知)")

_TARGET_VERB_PREFIX = r"(?:给|跟|和|对|告诉|通知|问问|问一下|找|传给|转给|发给|叫)"

_GLOBAL_TOPIC_RE = re.compile(
    r"(聊天记录|聊天内容|聊了什么|聊了啥|说了什么|说了啥|谁找我|找我了吗|有没有人找我|"
    r"未读消息|有没有未读|消息列表|会话列表|最近.{0,4}聊天|监听列表|列表里|列表内|"
    r"联系人|好友申请|新的朋友|通过.{0,6}好友申请|"
    r"朋友圈.{0,8}(点赞|评论|互动)|谁(给我)?(点赞|评论)|点赞.{0,4}评论|"
    r"打.{0,2}语音电话|发起.{0,4}语音通话|语音通话给|打个电话给)"
)


def _mentions_name(text: str, name: str) -> bool:
    if not name:
        return False
    if len(name) <= 3 and name.isdigit():
        # 短数字昵称（如 "2"、"333"）要求前后不是数字/字母，避免把 "2点" 当成人名
        return bool(re.search(r"(?<![0-9A-Za-z])" + re.escape(name) + r"(?![0-9A-Za-z])", text))
    return name in text


def is_global_request(text: str, *, listen_names: Iterable[str] = (), current_chat: str = "") -> bool:
    """Heuristic: is this message asking the bot to operate WeChat globally?

    Only high-precision natural-language cues are matched here (relay verbs,
    addressing another chat from the listening list, reading chat history /
    contacts / friend requests / Moments interactions / voice calls).  Plain
    chat (including image requests and moments phrasings handled by the
    existing routes) stays negative; the AI model can still delegate a task
    with a ``[全局: ...]`` marker when the heuristic misses.
    """
    s = strip_chat_envelope(text)
    if not s:
        return False
    if is_global_command(s):
        return False  # explicit command is handled separately
    if _RELAY_RE.search(s):
        return True
    current = str(current_chat or "").strip()
    others = [str(n).strip() for n in (listen_names or []) if str(n or "").strip() and str(n).strip() != current]
    for name in others:
        if not _mentions_name(s, name):
            continue
        escaped = re.escape(name)
        if re.search(rf"{_TARGET_VERB_PREFIX}\s*(?:一下)?\s*{escaped}(?![0-9A-Za-z])", s):
            return True
        if re.search(rf"(?<![0-9A-Za-z]){escaped}\s*(?:那边|在吗)", s):
            return True
        if re.search(rf"(?<![0-9A-Za-z]){escaped}\s*(?:刚才|刚刚|最近)?\s*(?:说|讲|发了什么|说什么|怎么)", s):
            return True
    if _GLOBAL_TOPIC_RE.search(s):
        return True
    return False


# --------------------------------------------------------------------------- system prompt / hint
GLOBAL_AGENT_HINT = (
    "\n\n【全局操作能力（全局 Agent）】你可以把任务交给「全局 Agent」，像真人一样在整个微信里替用户办事："
    "给任意联系人或群发文字消息、语音消息、图片，发朋友圈（纯文字 / 单图 / 九宫格，可重新生成照片不复用旧图），"
    "查看聊天记录/会话列表/联系人，查看朋友圈互动，通过好友申请，打语音电话，记录全局记忆。"
    "没有对象限制，也没有发送次数/步数限制。\n"
    "只要用户是在让你去做这类事情（例如让你转告/通知另一个人、给某人发消息/语音/图片、发朋友圈、"
    "看看谁找过你、翻聊天记录、通过好友申请、给谁打语音电话等），而你的文字回复本身完不成，"
    "就必须在回复开头单独一行写：[全局: 具体要做的任务]。系统会真正执行，然后把结果告诉你。\n"
    "重要：这是“真的去做”，不是嘴上答应。比如上一句刚聊到朋友圈、用户说“试着发一条/发吧/嗯嗯发吧”，"
    "就要写 [全局: 发一条朋友圈]（上下文是九宫格就说 [全局: 发九宫格朋友圈]）；"
    "用户说“发纯文字朋友圈 / 不要带图片 / 不要配图”就写 [全局: 发一条纯文字朋友圈，不要配图]；"
    "用户说“不要用之前的照片 / 不要重复使用 / 重新生成”就写 [全局: 发朋友圈，重新生成照片，不要复用旧图]。"
    "绝不能只回一句“发了”而不写标记。\n"
    "注意：普通聊天不要写这个标记；一次只写一个；带标记时可以只写标记，也可以在前面写一句自然的回应；"
    "不要假装已经完成，执行结果由系统处理。"
)


def global_agent_hint() -> str:
    """Hint appended to the normal chat system prompt (model-decided delegation)."""
    return GLOBAL_AGENT_HINT


# --------------------------------------------------------------------------- gateway
def _response_ok(result: Any) -> bool:
    """Whether a wxbot/WxResponse/boolean send result means success."""
    if result is None:
        return False
    if isinstance(result, bool):
        return result
    try:
        status = None
        success_attr = None
        if isinstance(result, Mapping):
            status = result.get("status")
            if status is None:
                status = result.get("result")
            if "is_success" in result:
                success_attr = result.get("is_success")
        else:
            status = getattr(result, "status", None)
            success_attr = getattr(result, "is_success", None)
        if isinstance(success_attr, bool):
            return success_attr
        if status is not None:
            s = str(status).strip().lower()
            if s in ("成功", "success", "ok", "1", "true", "yes", "done"):
                return True
            if s in ("失败", "fail", "failed", "error", "0", "false", "no"):
                return False
        return bool(result)
    except Exception:
        return False


def _response_detail(result: Any) -> str:
    try:
        if isinstance(result, Mapping):
            return str(result.get("message") or result.get("status") or "")
        return str(getattr(result, "message", "") or result or "")
    except Exception:
        return ""


def _latest_workspace_image(workspace: Any) -> str:
    """Newest image file under *workspace* (used when the agent relays “刚才那张图”)."""
    try:
        root = Path(workspace)
    except Exception:
        return ""
    if not root.is_dir():
        return ""
    best_path, best_mtime = "", -1.0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".git", ".tmp")]
        for name in filenames:
            if not name.lower().endswith(IMAGE_EXTS):
                continue
            path = os.path.join(dirpath, name)
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if mtime > best_mtime:
                best_path, best_mtime = path, mtime
    return best_path


class WeChatGateway:
    """Adapter between global-agent tools and the live WeChat client.

    ``wx_obj`` is the ``wxbot``/``wechatauto`` ``WeChat`` instance (duck-typed
    so tests can pass a fake).  Read helpers degrade gracefully when an
    optional API is missing; all write helpers stay inside ``listen_chats`` +
    ``current_chat``.
    """

    def __init__(
        self,
        wx_obj: Any,
        *,
        listen_chats: Iterable[str] | None = None,
        current_chat: str = "",
        workspace: Any = None,
        publish_moment: Any = None,
        send_voice: Any = None,
        remember: Any = None,
        generate_image: Any = None,
    ) -> None:
        self.wx = wx_obj
        self.listen_chats = _dedupe(listen_chats or [])
        self.current_chat = str(current_chat or "").strip()
        self.workspace = workspace
        self._publish_moment_fn = publish_moment
        self._send_voice_fn = send_voice
        self._remember_fn = remember
        self._generate_image_fn = generate_image

    # ------------------------------------------------------------- targets
    def allowed_targets(self) -> list[str]:
        """监听列表里的常聊对象 + 当前聊天（仅作参考/列会话用，不再是发送白名单）。"""
        out = list(self.listen_chats)
        if self.current_chat and self.current_chat not in out:
            out.append(self.current_chat)
        return out

    def _db(self) -> Any:
        return getattr(self.wx, "_db", None)

    def _nickname(self, username: str) -> str:
        if not username:
            return ""
        if username == "filehelper":
            return "文件传输助手"
        try:
            fn = getattr(self.wx, "GetNickname", None)
            if callable(fn):
                name = str(fn(username) or "").strip()
                if name:
                    return name
        except Exception:
            pass
        db = self._db()
        if db is not None:
            try:
                name = str(db.get_nickname(username) or "").strip()
                if name and name != username:
                    return name
            except Exception:
                pass
        return username

    def _resolve_username(self, name: str) -> str:
        text = str(name or "").strip()
        if not text:
            return ""
        if text in ("文件传输助手", "filehelper"):
            return "filehelper"
        fn = getattr(self.wx, "ResolveSession", None)
        if callable(fn):
            try:
                uname = fn(text)
                if uname:
                    return str(uname)
            except Exception:
                pass
        db = self._db()
        if db is not None:
            try:
                for hit in db.search_contact(text) or []:
                    if not isinstance(hit, Mapping):
                        continue
                    if text in (hit.get("nick_name"), hit.get("remark")):
                        return str(hit.get("username") or "")
            except Exception:
                pass
        return ""

    def _resolve_target(self, chat: str) -> tuple[str, str]:
        """Map a chat name/id to any contact/group in the account.  Returns ``(target, error)``."""
        raw = str(chat or "").strip()
        if raw in _SPECIAL_CURRENT:
            raw = self.current_chat
        if not raw:
            return "", "缺少目标聊天（chat）"
        allowed = self.allowed_targets()
        for name in allowed:
            if raw == name:
                return name, ""
        # username → display name（监听列表对象）
        try:
            for name in allowed:
                if self._resolve_username(name) == raw:
                    return name, ""
        except Exception:
            pass
        # 任意联系人或群：先按 username / 精确昵称解析
        uname = ""
        try:
            uname = self._resolve_username(raw)
        except Exception:
            uname = ""
        if uname:
            display = self._nickname(uname) or raw
            return display, ""
        # 全局搜索整个通讯录与群聊：精确匹配优先，其次模糊匹配（唯一才用）
        exact: list[str] = []
        fuzzy: list[str] = []
        db = self._db()
        if db is not None:
            try:
                for hit in db.search_contact(raw) or []:
                    if not isinstance(hit, Mapping):
                        continue
                    remark = str(hit.get("remark") or "").strip()
                    nick = str(hit.get("nick_name") or "").strip()
                    display = remark or nick
                    if not display:
                        continue
                    bucket = exact if raw in (remark, nick) else fuzzy
                    if display not in bucket:
                        bucket.append(display)
            except Exception:
                pass
            try:
                for group in db.get_groups() or []:
                    if not isinstance(group, Mapping):
                        continue
                    gname = str(group.get("name") or "").strip()
                    if not gname or raw not in gname:
                        continue
                    bucket = exact if raw == gname else fuzzy
                    if gname not in bucket:
                        bucket.append(gname)
            except Exception:
                pass
        pool = exact or fuzzy
        if len(pool) == 1:
            return pool[0], ""
        if len(pool) > 1:
            return "", (
                f"「{raw}」匹配到多个联系人或群：{'、'.join(pool[:8])}，"
                "请先在 find_contact 里确认清楚要发给谁。"
            )
        if raw.startswith(("wxid_", "gh_")) or raw.endswith("@chatroom") or raw == "filehelper":
            return raw, ""
        return "", f"找不到微信联系人/群「{raw}」，请先用 find_contact 或 list_chats 确认对象名称。"

    # ------------------------------------------------------------- read tools
    def list_chats(self, include_others: bool = True, unread_only: bool = False, limit: int = 30) -> dict[str, Any]:
        limit = _int_arg(limit, 30, 1, 200)
        db = self._db()
        sessions: list[dict[str, Any]] = []
        if db is not None:
            try:
                sessions = list(db.get_sessions(limit=200) or [])
            except Exception:
                sessions = []
        by_user: dict[str, Mapping[str, Any]] = {}
        for row in sessions:
            if isinstance(row, Mapping) and row.get("username"):
                by_user[str(row.get("username"))] = row

        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        seen_names: set[str] = set()
        for name in self.allowed_targets():
            uname = ""
            try:
                uname = self._resolve_username(name)
            except Exception:
                uname = ""
            row = by_user.get(uname) if uname else None
            item = {
                "chat": name,
                "in_listen_list": True,
                "is_current_chat": bool(self.current_chat and name == self.current_chat),
                "type": "群聊" if str(uname or "").endswith("@chatroom") else "好友",
                "unread": int(row.get("unread") or 0) if row else 0,
                "last_sender": str(row.get("last_sender") or "") if row else "",
                "last_time": _fmt_time(row.get("last_time")) if row else "",
                "last_summary": str(row.get("summary") or "")[:80] if row else "",
            }
            items.append(item)
            seen.add(uname or f"name:{name}")
            seen_names.add(name)
        if include_others:
            for row in sessions:
                uname = str(row.get("username") or "")
                if not uname or uname in seen:
                    continue
                display = self._nickname(uname)
                if not display:
                    continue
                if display in seen_names or display in self.allowed_targets():
                    seen.add(uname)
                    continue
                if uname.startswith("gh_"):
                    ctype = "公众号"
                elif uname.endswith("@chatroom"):
                    ctype = "群聊"
                else:
                    ctype = "好友"
                items.append({
                    "chat": display,
                    "in_listen_list": False,
                    "is_current_chat": False,
                    "type": ctype,
                    "unread": int(row.get("unread") or 0),
                    "last_sender": str(row.get("last_sender") or ""),
                    "last_time": _fmt_time(row.get("last_time")),
                    "last_summary": str(row.get("summary") or "")[:80],
                })
                seen.add(uname)
                seen_names.add(display)
        if unread_only:
            items = [it for it in items if int(it.get("unread") or 0) > 0]
        return {"ok": True, "chats": items[:limit], "listen_list": self.allowed_targets()}

    def get_chat_history(self, chat: str, limit: int = 20) -> dict[str, Any]:
        target = str(chat or "").strip()
        if target in _SPECIAL_CURRENT:
            target = self.current_chat
        if not target:
            return {"ok": False, "error": "缺少会话名（chat）"}
        limit = _int_arg(limit, 20, 1, 200)
        fn = getattr(self.wx, "GetHistoryText", None)
        if not callable(fn):
            return {"ok": False, "error": "当前微信后端不支持读取聊天记录"}
        try:
            username, text = fn(target, limit=limit, max_chars=20000)
        except Exception as exc:
            return {"ok": False, "error": f"读取聊天记录失败：{type(exc).__name__}: {exc}"}
        if not username:
            return {"ok": False, "error": f"找不到会话「{target}」"}
        return {
            "ok": True,
            "chat": target,
            "username": str(username),
            "text": str(text or "") or "（没有可读的聊天记录）",
        }

    def find_contact(self, keyword: str) -> dict[str, Any]:
        kw = str(keyword or "").strip()
        if not kw:
            return {"ok": False, "error": "请提供要搜索的名字关键词"}
        results: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        allowed = self.allowed_targets()
        for name in allowed:
            if kw in name:
                results.append({"name": name, "type": "监听列表", "in_listen_list": True})
                seen_names.add(name)
        db = self._db()
        if db is not None:
            try:
                for hit in (db.search_contact(kw) or [])[:50]:
                    if not isinstance(hit, Mapping):
                        continue
                    name = str(hit.get("remark") or hit.get("nick_name") or hit.get("username") or "").strip()
                    if not name or name in seen_names:
                        continue
                    results.append({
                        "name": name,
                        "username": str(hit.get("username") or ""),
                        "type": "好友",
                        "in_listen_list": name in allowed,
                    })
                    seen_names.add(name)
            except Exception:
                pass
            try:
                for group in (db.get_groups() or []):
                    if not isinstance(group, Mapping):
                        continue
                    gname = str(group.get("name") or "").strip()
                    if not gname or kw not in gname or gname in seen_names:
                        continue
                    results.append({
                        "name": gname,
                        "username": str(group.get("username") or ""),
                        "type": "群聊",
                        "member_count": int(group.get("member_count") or 0),
                        "in_listen_list": gname in allowed,
                    })
                    seen_names.add(gname)
            except Exception:
                pass
        return {"ok": True, "results": results[:50], "listen_list": allowed}

    def get_moments(self, contact: str = "", limit: int = 5) -> dict[str, Any]:
        fn = getattr(self.wx, "GetMoments", None)
        if not callable(fn):
            return {"ok": False, "error": "当前微信后端不支持读取朋友圈"}
        who = str(contact or "").strip() or None
        if who in _SPECIAL_CURRENT:
            who = None
        try:
            feeds = fn(who=who, limit=_int_arg(limit, 5, 1, 50)) or []
        except Exception as exc:
            return {"ok": False, "error": f"读取朋友圈失败：{type(exc).__name__}: {exc}"}
        out = []
        for feed in feeds:
            if not isinstance(feed, Mapping):
                continue
            likes = feed.get("likes")
            comments = feed.get("comments")
            out.append({
                "nickname": str(feed.get("nickname") or ""),
                "text": str(feed.get("text") or "")[:300],
                "time": _fmt_time(feed.get("create_time")),
                "images": len(feed.get("images") or []),
                "likes": len(likes) if isinstance(likes, list) else 0,
                "comments": len(comments) if isinstance(comments, list) else 0,
            })
        return {"ok": True, "moments": out}

    def get_moment_interactions(self, unread_only: bool = False, limit: int = 20) -> dict[str, Any]:
        fn = getattr(self.wx, "GetMomentInteractions", None)
        if not callable(fn):
            return {"ok": False, "error": "当前微信后端不支持读取朋友圈互动"}
        try:
            rows = fn(only_unread=bool(unread_only), limit=_int_arg(limit, 20, 1, 200)) or []
        except Exception as exc:
            return {"ok": False, "error": f"读取朋友圈互动失败：{type(exc).__name__}: {exc}"}
        out = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            try:
                is_like = int(row.get("type") or 0) == 1
            except (TypeError, ValueError):
                is_like = False
            out.append({
                "type": "赞" if is_like else "评论",
                "from": str(row.get("from_nickname") or ""),
                "content": str(row.get("content") or "")[:200],
                "time": _fmt_time(row.get("create_time")),
                "unread": bool(row.get("unread")),
            })
        return {"ok": True, "interactions": out}

    # ------------------------------------------------------------- write tools
    def send_message(self, chat: str, text: str) -> dict[str, Any]:
        target, err = self._resolve_target(chat)
        if not target:
            return {"ok": False, "error": err}
        msg = str(text or "").strip()
        if not msg:
            return {"ok": False, "error": "消息内容为空"}
        fn = getattr(self.wx, "SendMsg", None)
        if not callable(fn):
            return {"ok": False, "error": "当前微信后端不支持发送消息"}
        try:
            resp = fn(msg, who=target)
        except Exception as exc:
            return {"ok": False, "error": f"发送消息异常：{type(exc).__name__}: {str(exc)[:120]}"}
        if not _response_ok(resp):
            detail = _response_detail(resp)
            return {"ok": False, "error": f"微信发送失败：{detail[:120] or '未确认成功'}"}
        return {"ok": True, "chat": target, "type": "文字", "sent": msg[:200]}

    def send_voice(self, chat: str, text: str) -> dict[str, Any]:
        target, err = self._resolve_target(chat)
        if not target:
            return {"ok": False, "error": err}
        content = str(text or "").strip()
        if not content:
            return {"ok": False, "error": "语音内容为空"}
        if self._send_voice_fn is None:
            return {"ok": False, "error": "语音发送不可用（未配置 Breeze TTS）"}
        try:
            info = self._send_voice_fn(target, content) or {}
        except Exception as exc:
            return {"ok": False, "error": f"语音发送异常：{type(exc).__name__}: {str(exc)[:120]}"}
        if isinstance(info, Mapping) and info.get("ok"):
            try:
                duration = round(float(info.get("duration") or 0), 1)
            except (TypeError, ValueError):
                duration = 0.0
            return {"ok": True, "chat": target, "type": "语音", "duration": duration, "sent": content[:120]}
        detail = ""
        if isinstance(info, Mapping):
            detail = str(info.get("error") or "")
        return {"ok": False, "error": (detail or "语音消息发送失败")[:160]}

    def send_image(self, chat: str, prompt: str = "", image: str = "") -> dict[str, Any]:
        target, err = self._resolve_target(chat)
        if not target:
            return {"ok": False, "error": err}
        workspace = self.workspace
        if workspace is None:
            return {"ok": False, "error": "当前聊天没有工作区，无法发送图片"}
        path = ""
        image_arg = str(image or "").strip()
        prompt_arg = str(prompt or "").strip()
        if image_arg:
            try:
                info = ws_api.validate_send_file(workspace, image_arg)
                path = str(info.get("abs_path") or "")
            except Exception as exc:
                return {"ok": False, "error": f"图片不可用：{exc}"}
        elif prompt_arg:
            if len(prompt_arg) > MAX_IMAGE_PROMPT_CHARS:
                prompt_arg = prompt_arg[:MAX_IMAGE_PROMPT_CHARS]
            if self._generate_image_fn is None:
                return {"ok": False, "error": "图像生成不可用"}
            try:
                result = self._generate_image_fn(prompt_arg, workspace) or {}
            except Exception as exc:
                return {"ok": False, "error": f"生成图片失败：{str(exc)[:160]}"}
            path = str(result.get("path") or "") if isinstance(result, Mapping) else ""
            if not path or not os.path.isfile(path):
                return {"ok": False, "error": "生成图片失败：没有拿到图片文件"}
        else:
            path = _latest_workspace_image(workspace)
            if not path:
                return {
                    "ok": False,
                    "error": "当前聊天工作区里还没有图片；可以给 prompt 现场生成一张，或先用 /画图 生成",
                }
        if not str(path).lower().endswith(IMAGE_EXTS):
            return {"ok": False, "error": "只能发送图片文件（png/jpg/jpeg/webp/gif/bmp）"}
        fn = getattr(self.wx, "SendFiles", None)
        if not callable(fn):
            return {"ok": False, "error": "当前微信后端不支持发送文件"}
        try:
            resp = fn(filepath=path, who=target)
        except Exception as exc:
            return {"ok": False, "error": f"发送图片异常：{type(exc).__name__}: {str(exc)[:120]}"}
        if not _response_ok(resp):
            detail = _response_detail(resp)
            return {"ok": False, "error": f"微信发送图片失败：{detail[:120] or '未确认成功'}"}
        return {"ok": True, "chat": target, "type": "图片", "file": os.path.basename(path)}

    def post_moment(
        self,
        text: str = "",
        count: int = 1,
        privacy: str = "",
        task_text: str = "",
        fresh: bool = False,
    ) -> dict[str, Any]:
        if self._publish_moment_fn is None:
            return {"ok": False, "error": "发朋友圈不可用"}
        n = _int_arg(count, 1, 0, 9)
        try:
            result = self._publish_moment_fn(
                str(text or ""), str(privacy or ""), n, str(task_text or ""), bool(fresh),
            )
        except Exception as exc:
            return {"ok": False, "error": f"发朋友圈异常：{type(exc).__name__}: {str(exc)[:160]}"}
        if not isinstance(result, Mapping):
            result = {"ok": bool(result)}
        if result.get("ok"):
            return {
                "ok": True,
                "type": "朋友圈",
                "text": str(result.get("text") or "")[:200],
                "images": int(result.get("images") or 0),
                "text_only": bool(result.get("text_only")) or int(result.get("images") or 0) == 0,
                "privacy": str(result.get("privacy") or "公开"),
                "selfie": int(result.get("selfie") or 0),
                "landscape": int(result.get("landscape") or 0),
                "fresh": bool(fresh),
            }
        return {"ok": False, "error": str(result.get("error") or "朋友圈发布失败")[:200]}

    def start_voice_call(self, chat: str) -> dict[str, Any]:
        target, err = self._resolve_target(chat)
        if not target:
            return {"ok": False, "error": err}
        fn = getattr(self.wx, "VoiceCall", None)
        if not callable(fn):
            return {"ok": False, "error": "当前微信后端不支持发起语音通话"}
        try:
            ok = fn(target)
        except Exception as exc:
            return {"ok": False, "error": f"发起语音通话失败：{type(exc).__name__}: {str(exc)[:120]}"}
        if not ok:
            return {"ok": False, "error": "微信未能发起语音通话（窗口状态或对方不允许）"}
        return {"ok": True, "chat": target, "type": "语音通话"}

    def accept_friend_requests(self, max_accept: int = 50) -> dict[str, Any]:
        fn = getattr(self.wx, "AcceptFriendRequests", None)
        if not callable(fn):
            return {"ok": False, "error": "当前微信后端不支持通过好友申请"}
        try:
            resp = fn(max_accept=_int_arg(max_accept, 50, 1, 1000), dry_run=False)
        except Exception as exc:
            return {"ok": False, "error": f"处理好友申请失败：{type(exc).__name__}: {str(exc)[:120]}"}
        data: Mapping[str, Any] = {}
        if isinstance(resp, Mapping) and isinstance(resp.get("data"), Mapping):
            data = resp["data"]
        try:
            accepted = int(data.get("accepted_count") or 0)
        except (TypeError, ValueError):
            accepted = 0
        names = []
        for item in (data.get("accepted") or []):
            if isinstance(item, Mapping):
                name = str(item.get("name") or item.get("user_name") or "").strip()
                if name:
                    names.append(name)
        if _response_ok(resp) or accepted:
            return {
                "ok": True,
                "accepted_count": accepted,
                "accepted": names,
                "message": _response_detail(resp)[:160],
            }
        return {"ok": False, "error": _response_detail(resp)[:160] or "没有可接受的好友申请"}

    def remember_fact(self, text: str, importance: int = 5) -> dict[str, Any]:
        content = str(text or "").strip()
        if not content:
            return {"ok": False, "error": "记忆内容为空"}
        if self._remember_fn is None:
            return {"ok": False, "error": "全局记忆不可用"}
        try:
            result = self._remember_fn(content, _int_arg(importance, 5, 1, 10))
        except Exception as exc:
            return {"ok": False, "error": f"写入全局记忆失败：{type(exc).__name__}: {str(exc)[:120]}"}
        if isinstance(result, Mapping):
            if result.get("ok") is False:
                return {"ok": False, "error": str(result.get("error") or "写入全局记忆失败")[:160]}
            return {"ok": True, "added": int(result.get("added") or 0), "text": content[:200]}
        return {"ok": True, "added": 0, "text": content[:200]}


# --------------------------------------------------------------------------- tool schemas
_TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "list_chats",
        "description": (
            "查看微信会话列表：默认返回全部最近会话（含监听列表对象、其他好友/群、未读数、最后一条消息摘要与时间）。"
            "给某人发消息前可先用它确认对象。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "include_others": {"type": "boolean", "description": "是否包含不在监听列表里的其他会话，默认 true"},
                "unread_only": {"type": "boolean", "description": "只看有未读消息的会话，默认 false"},
                "limit": {"type": "integer", "description": "最多返回多少个会话，默认 30，最多 200"},
            },
        },
    },
    {
        "name": "get_chat_history",
        "description": "读取任意会话最近的聊天记录（文本）。chat 可填联系人/群名、「当前聊天」或 username。",
        "parameters": {
            "type": "object",
            "properties": {
                "chat": {"type": "string", "description": "会话名（联系人/群名），或「当前聊天」"},
                "limit": {"type": "integer", "description": "读取最近多少条消息，默认 20，最多 200"},
            },
            "required": ["chat"],
        },
    },
    {
        "name": "find_contact",
        "description": "按昵称/备注/微信号/群名搜索整个微信的联系人和群聊，并标明是否在监听列表里。",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "名字关键词"},
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "send_message",
        "description": "给任意联系人或群（或「当前聊天」）发送一条文字消息。用户让你转告/通知别人时使用。",
        "parameters": {
            "type": "object",
            "properties": {
                "chat": {"type": "string", "description": "目标联系人/群名，或「当前聊天」"},
                "text": {"type": "string", "description": "要发送的文字内容（自然、简短，像微信聊天）"},
            },
            "required": ["chat", "text"],
        },
    },
    {
        "name": "send_voice",
        "description": "用本地 Breeze TTS 合成语音，并用当前音色给任意联系人或群发送一条微信语音消息。",
        "parameters": {
            "type": "object",
            "properties": {
                "chat": {"type": "string", "description": "目标联系人/群名，或「当前聊天」"},
                "text": {"type": "string", "description": "要朗读的语音内容（口语化、自然）"},
            },
            "required": ["chat", "text"],
        },
    },
    {
        "name": "send_image",
        "description": (
            "给指定聊天发送一张图片。传 prompt 则按你写的提示词生成新图（ComfyUI）后发送；传 image 则发当前聊天工作区里已有的图片"
            "（填相对路径，如 images/xxx.png）；都不传则发送当前聊天工作区里最近的一张图片。"
            "需要生成新图时，prompt 必须由你根据用户要求、角色设定和聊天上下文自己写成完整画面提示词"
            "（主体、外貌/动作、场景、构图、光线、风格），不要只复述用户原话，也不要套固定模板。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "chat": {"type": "string", "description": "目标联系人/群名，或「当前聊天」"},
                "prompt": {"type": "string", "description": "生成新图时必填：由你亲自撰写的完整画面提示词；不要只复述用户原话，不要套固定模板"},
                "image": {"type": "string", "description": "可选：当前聊天工作区里的图片相对路径"},
            },
            "required": ["chat"],
        },
    },
    {
        "name": "post_moment",
        "description": (
            "发一条朋友圈：text 可传用户指定的文案（不传则自动生成）；"
            "count=0 发纯文字朋友圈（不带图片），count=1 单图（默认），count=9 九宫格；"
            "fresh=true 表示全部重新生成新照片、不复用工作区已有旧照片（用户说不要用之前的照片/不要重复使用/重新生成/重新拍时必须传 true）；"
            "privacy 可传「公开」或「仅自己可见」。用户的每一条要求（纯文字、不要图片、重新生成、几张图、可见范围）都必须照做。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "可选：朋友圈文案；留空则自动生成"},
                "count": {"type": "integer", "description": "图片数量：0=纯文字不带图，1=单图（默认），9=九宫格"},
                "privacy": {"type": "string", "description": "可见范围：公开（默认）/ 仅自己可见"},
                "fresh": {"type": "boolean", "description": "是否重新生成全部照片（不复用旧图），默认 false"},
            },
        },
    },
    {
        "name": "get_moments",
        "description": "查看某人（或自己）最近的朋友圈动态。",
        "parameters": {
            "type": "object",
            "properties": {
                "contact": {"type": "string", "description": "可选：联系人名；留空看自己的朋友圈"},
                "limit": {"type": "integer", "description": "最多几条，默认 5，最多 50"},
            },
        },
    },
    {
        "name": "get_moment_interactions",
        "description": "查看别人对我朋友圈的点赞和评论。",
        "parameters": {
            "type": "object",
            "properties": {
                "unread_only": {"type": "boolean", "description": "只看未读的，默认 false"},
                "limit": {"type": "integer", "description": "最多几条，默认 20，最多 200"},
            },
        },
    },
    {
        "name": "start_voice_call",
        "description": "给任意联系人发起微信语音通话。",
        "parameters": {
            "type": "object",
            "properties": {
                "chat": {"type": "string", "description": "目标联系人名"},
            },
            "required": ["chat"],
        },
    },
    {
        "name": "accept_friend_requests",
        "description": "通过「新的朋友」里待接受的好友申请。",
        "parameters": {
            "type": "object",
            "properties": {
                "max_accept": {"type": "integer", "description": "最多通过几个，默认 50，最多 1000"},
            },
        },
    },
    {
        "name": "remember_fact",
        "description": "把值得长期记住的事实写入全局记忆。",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要记住的事实，简短明确"},
                "importance": {"type": "integer", "description": "重要度 1-10，默认 5"},
            },
            "required": ["text"],
        },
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
_SEND_TOOLS = {"send_message", "send_voice", "send_image", "post_moment", "start_voice_call"}


def _summarize_action(name: str, args: Mapping[str, Any], result: Mapping[str, Any]) -> str:
    try:
        if name == "send_message":
            return f"给{result.get('chat') or args.get('chat')}发消息：{str(args.get('text') or '')[:30]}"
        if name == "send_voice":
            return f"给{result.get('chat') or args.get('chat')}发语音：{str(args.get('text') or '')[:30]}"
        if name == "send_image":
            return f"给{result.get('chat') or args.get('chat')}发图片：{result.get('file') or ''}"
        if name == "post_moment":
            if int(result.get("images") or 0) <= 0:
                return f"发纯文字朋友圈（{result.get('privacy')}）"
            return f"发朋友圈（{result.get('images')}张图，{result.get('privacy')}）"
        if name == "start_voice_call":
            return f"给{result.get('chat') or args.get('chat')}打语音电话"
        if name == "accept_friend_requests":
            return f"通过好友申请 {result.get('accepted_count')} 个"
        if name == "remember_fact":
            return f"记住：{str(args.get('text') or '')[:30]}"
    except Exception:
        pass
    return name


def _execute_tool(name: str, raw_args: Any, gateway: WeChatGateway, state: dict[str, Any]) -> str:
    try:
        if isinstance(raw_args, str):
            args = json.loads(raw_args) if raw_args.strip() else {}
        elif isinstance(raw_args, Mapping):
            args = dict(raw_args)
        else:
            args = {}
        if not isinstance(args, dict):
            args = {}
        if name not in _TOOL_NAMES:
            return _json_result(False, error=f"未知工具：{name}")
        if name == "list_chats":
            result = gateway.list_chats(
                include_others=bool(args.get("include_others", True)),
                unread_only=bool(args.get("unread_only")),
                limit=_int_arg(args.get("limit"), 30, 1, 200),
            )
        elif name == "get_chat_history":
            result = gateway.get_chat_history(str(args.get("chat") or ""), limit=_int_arg(args.get("limit"), 20, 1, 200))
        elif name == "find_contact":
            result = gateway.find_contact(str(args.get("keyword") or ""))
        elif name == "send_message":
            result = gateway.send_message(str(args.get("chat") or ""), str(args.get("text") or ""))
        elif name == "send_voice":
            result = gateway.send_voice(str(args.get("chat") or ""), str(args.get("text") or ""))
        elif name == "send_image":
            result = gateway.send_image(
                str(args.get("chat") or ""),
                prompt=str(args.get("prompt") or ""),
                image=str(args.get("image") or ""),
            )
        elif name == "post_moment":
            result = gateway.post_moment(
                text=str(args.get("text") or ""),
                count=_int_arg(args.get("count"), 1, 0, 9),
                privacy=str(args.get("privacy") or ""),
                task_text=str(args.get("task_text") or state.get("task") or ""),
                fresh=bool(args.get("fresh")),
            )
        elif name == "get_moments":
            result = gateway.get_moments(contact=str(args.get("contact") or ""), limit=_int_arg(args.get("limit"), 5, 1, 50))
        elif name == "get_moment_interactions":
            result = gateway.get_moment_interactions(
                unread_only=bool(args.get("unread_only")), limit=_int_arg(args.get("limit"), 20, 1, 200)
            )
        elif name == "start_voice_call":
            result = gateway.start_voice_call(str(args.get("chat") or ""))
        elif name == "accept_friend_requests":
            result = gateway.accept_friend_requests(max_accept=_int_arg(args.get("max_accept"), 50, 1, 1000))
        elif name == "remember_fact":
            result = gateway.remember_fact(str(args.get("text") or ""), importance=_int_arg(args.get("importance"), 5, 1, 10))
        else:  # pragma: no cover - guarded by _TOOL_NAMES
            return _json_result(False, error=f"未知工具：{name}")
        if not isinstance(result, Mapping):
            result = {"ok": bool(result)}
        if name in _SEND_TOOLS and result.get("ok"):
            state["send_count"] = int(state.get("send_count") or 0) + 1
            state.setdefault("actions", []).append(_summarize_action(name, args, result))
        return json.dumps(dict(result), ensure_ascii=False)
    except Exception as exc:
        return _json_result(False, error=f"工具执行失败（{type(exc).__name__}）：{exc}")


# --------------------------------------------------------------------------- agent loop
def _build_system_prompt(gateway: WeChatGateway, chat_name: str, role_prompt: str) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    targets = gateway.allowed_targets()
    role = (role_prompt or "").strip()
    role_block = ""
    if role:
        role_block = (
            "\n\n【角色设定（用于说话语气与称呼；完成任务、准确传达信息优先）】\n"
            f"{role[:4000]}\n"
        )
    return (
        "你是这个微信账号的「全局操作 Agent」，替账号主人（当前在微信里和你说话的人）"
        "像真人一样使用整个微信办事：转告消息、发消息/语音/图片、发朋友圈、查微信信息。\n"
        f"当前时间：{now}\n"
        f"当前聊天：{chat_name or '（未知）'}\n"
        f"监听列表（用户常聊对象，仅供参考；你也可以给微信里任意其他联系人或群发消息）：{'、'.join(targets) or '（空）'}\n"
        + role_block
        + "\n必须遵守的规则：\n"
        "1. 你可以像账号主人一样操作整个微信：给任意联系人或群发消息、语音、图片、打语音电话、发朋友圈、"
        "查聊天记录、通过好友申请，没有对象白名单。对象不明确时先用 find_contact / list_chats / get_chat_history 确认；"
        "有多个同名候选或无法确定是谁时先问用户，不要发错人。\n"
        "2. 用户让你“转告/告诉/通知/带话/跟某某说/问某某”时：先确认对象（必要时用 list_chats、find_contact、"
        "get_chat_history 了解情况），再用 send_message 发一条自然得体的消息。除用户明确要求原话转达外，"
        "用你自己的口吻表达，不要机械复述“用户让我告诉你”。\n"
        "3. 用户说“发语音/语音告诉他”时用 send_voice；说“发图片/发张图/把刚才那张图/照片发给他”时用 send_image"
        "（当前聊天工作区已有图片就直接复用：image 留空会发最近一张，也可传 image 相对路径；"
        "用户要新图或没有可用图片时传 prompt 现场生成——prompt 必须由你根据用户要求、角色设定和聊天上下文"
        "自己写成完整画面提示词：主体、外貌/动作、场景、构图、光线、风格；不要只复述用户原话，也不要套固定模板）。\n"
        "4. 用户让你发朋友圈时用 post_moment：text 传用户指定的文案（没指定就留空让系统自动写）；"
        "用户说纯文字/纯文本/不要配图/不要带图片时 count=0（纯文字，不带图片）；"
        "用户说九宫格/九张图或上下文明确约定九宫格时 count=9，否则 count=1；"
        "用户说不要用之前的照片/不要重复使用/重新生成/重新拍时 fresh=true（全部重新生成，不复用旧图）；"
        "用户说仅自己可见时 privacy=\"仅自己可见\"。用户的每一条明确要求都必须照做，不能擅自改成九宫格或复用旧图。\n"
        "5. 只调用工具真正完成任务，绝对不能凭空声称已经发送或已经发布；工具失败就如实说明原因，"
        "同一操作失败时自己判断是否换种方式重试，但不要重复发送相同内容。\n"
        "6. 这次任务没有发送次数、工具调用次数或轮数上限：需要多少步、什么时候完成都由你自己判断。\n"
        "7. 完成后用简短自然的中文总结你做了什么、成功没有，保持角色语气但准确清楚；不要输出 JSON 或工具细节。\n"
    )


def _friendly_api_error(exc: Exception) -> str:
    try:
        from openai import (
            APIConnectionError,
            APIStatusError,
            APITimeoutError,
            AuthenticationError,
            BadRequestError,
            RateLimitError,
        )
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
    return f"DeepSeek 全局 Agent 任务失败：{str(exc)[:240]}"


def _extract_body_error(completion: Any) -> str:
    try:
        err = getattr(completion, "error", None)
        if err is None:
            extra = getattr(completion, "model_extra", None)
            err = extra.get("error") if isinstance(extra, dict) else None
        if isinstance(err, dict):
            return str(err.get("message") or err)
        if err:
            return str(err)
    except Exception:
        pass
    return ""


def run_wechat_task(
    task: str,
    gateway: WeChatGateway,
    *,
    chat_name: str = "",
    system_prompt: str = "",
    context_messages: Iterable[dict[str, Any]] | None = None,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    on_tool: Any = None,
) -> dict[str, Any]:
    """Run a DeepSeek function-calling global WeChat task through *gateway*.

    Returns a dict with ``reply`` (natural-language summary), ``actions``
    (successful outgoing operations), ``trace``, ``rounds`` and ``tool_calls``.
    Raises :class:`WeChatAgentError` on a fatal API/config failure.
    """
    task_text = str(task or "").strip()
    if not task_text:
        raise WeChatAgentError("请告诉我要做什么，例如：/全局 帮我告诉333今晚七点见")
    if gateway is None:
        raise WeChatAgentError("全局 Agent 网关不可用")
    settings = get_model_settings("chat")
    api_key = str(settings.get("api_key") or "").strip()
    base_url = str(settings.get("base_url") or "").strip()
    model = str(settings.get("model") or "").strip() or "deepseek-flash"
    if not api_key:
        # 4.10.0：本地部署（Ollama / LM Studio / vLLM 或 localhost 地址）允许不填 API Key
        if model_providers.is_key_optional_base(base_url):
            api_key = model_providers.NO_KEY_PLACEHOLDER
        else:
            raise WeChatAgentError("还没有配置 DeepSeek API Key（或其他服务商的 API Key），请先在「设置 → 模型」中填写对话模型的 API Key。")
    try:
        from openai import OpenAI
    except Exception as exc:  # pragma: no cover
        raise WeChatAgentError("缺少 openai 依赖，无法执行全局 Agent 任务") from exc
    try:
        client = OpenAI(api_key=api_key, base_url=base_url, timeout=90.0, max_retries=0)
    except Exception as exc:
        raise WeChatAgentError(f"初始化 DeepSeek 客户端失败：{exc}") from exc

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _build_system_prompt(gateway, chat_name or "当前聊天", system_prompt)}
    ]
    for item in list(context_messages or [])[-MAX_CONTEXT_MESSAGES:]:
        if not isinstance(item, Mapping):
            continue
        role = str(item.get("role") or "")
        content = item.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            messages.append({"role": role, "content": content.strip()[:MAX_CONTEXT_CHARS]})
    messages.append({"role": "user", "content": task_text})

    state: dict[str, Any] = {"send_count": 0, "actions": [], "task": task_text}
    trace: list[dict[str, Any]] = []
    tool_count = 0
    rounds = 0
    final_text = ""
    try:
        max_rounds = int(max_rounds or 0)
    except (TypeError, ValueError):
        max_rounds = 0
    if max_rounds < 0:
        max_rounds = 0  # 0 / 负数 = 不限制，由模型自己决定何时结束
    token_limit = settings.get("max_tokens")
    try:
        token_limit = int(token_limit) if token_limit else 4096
    except Exception:
        token_limit = 4096
    token_limit = max(512, token_limit)

    while max_rounds <= 0 or rounds < max_rounds:
        rounds += 1
        round_idx = rounds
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
            raise WeChatAgentError(_friendly_api_error(exc)) from exc
        if not getattr(completion, "choices", None):
            err = _extract_body_error(completion)
            raise WeChatAgentError(err or "DeepSeek 返回了空响应")
        choice = completion.choices[0]
        message = choice.message
        finish = str(getattr(choice, "finish_reason", "") or "")
        if finish in ("content_filter", "refusal"):
            raise WeChatAgentError("内容被 DeepSeek 安全策略拦截，无法完成该任务。")
        content = message.content or ""
        tool_calls = list(getattr(message, "tool_calls", None) or [])
        if not tool_calls:
            final_text = str(content).strip()
            break
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": content or ""}
        serialized_calls: list[dict[str, Any]] = []
        for tc in tool_calls:
            fn = getattr(tc, "function", None)
            serialized_calls.append({
                "id": str(getattr(tc, "id", "") or ""),
                "type": "function",
                "function": {
                    "name": str(getattr(fn, "name", "") or ""),
                    "arguments": str(getattr(fn, "arguments", "") or "{}"),
                },
            })
        assistant_msg["tool_calls"] = serialized_calls
        messages.append(assistant_msg)
        for tc in serialized_calls:
            tool_count += 1
            name = tc["function"]["name"]
            raw_args = tc["function"]["arguments"]
            if name not in _TOOL_NAMES:
                result = _json_result(False, error=f"未知工具：{name}")
            else:
                result = _execute_tool(name, raw_args, gateway, state)
                if on_tool is not None:
                    try:
                        on_tool(name, raw_args, result)
                    except Exception:
                        pass
            trace.append({
                "round": round_idx,
                "tool": name,
                "args": _truncate(raw_args, 600),
                "result": _truncate(result, 500),
            })
            messages.append({"role": "tool", "tool_call_id": tc["id"], "content": _truncate(result)})

    actions = list(state.get("actions") or [])
    if not final_text:
        if actions:
            final_text = f"已经处理好了（共 {len(actions)} 项）：\n" + "\n".join(f"- {item}" for item in actions)
        elif tool_count:
            final_text = "这次查看了微信信息，但没有执行发送操作；可以告诉我更具体的需求。"
        else:
            final_text = "任务没有完成；可以告诉我更具体的需求再试。"

    return {
        "ok": True,
        "reply": final_text,
        "actions": actions,
        "rounds": rounds,
        "tool_calls": tool_count,
        "trace": trace,
        "model": model,
    }