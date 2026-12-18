# -*- coding: utf-8 -*-
"""角色论坛页：角色小号的动态、评论互动、喜欢内容与 NPC 设置。

数据读写全部通过 ``app.forum`` / ``app.npc``；所有 AI 调用都放进
``ui.workers.run_task`` 的后台线程中执行，UI 线程只负责渲染与错误提示。
"""
from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QByteArray, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app import forum, npc, paths
from app.ai import AIError
from app.config_store import load_config
from ui.dialogs import BaseDialog, confirm, error as show_error_dialog, info as show_info_dialog
from ui.icons import IconLabel, icon
from ui.theme import theme
from ui.widgets import (
    AppButton,
    EmptyState,
    FormField,
    IconButton,
    PageHeader,
    clear_layout,
    elide_text,
    hline,
    make_label,
    set_prop,
)
from ui.workers import run_task

MAX_CONTENT_WIDTH = 960
POST_AVATAR_SIZE = 38
COMMENT_AVATAR_SIZE = 24
MAX_POST_EXCERPT = 60

LANGUAGE_STYLES = tuple(
    getattr(npc, "LANGUAGE_STYLES", ("formal", "casual", "friendly", "professional", "humorous", "serious"))
)
RELATIONSHIPS = tuple(
    getattr(npc, "RELATIONSHIPS", ("friend", "colleague", "family", "stranger", "mentor", "student"))
)
STYLE_DESCRIPTIONS = dict(getattr(npc, "STYLE_DESCRIPTIONS", {}) or {})
RELATIONSHIP_DESCRIPTIONS = dict(getattr(npc, "RELATIONSHIP_DESCRIPTIONS", {}) or {})
NPC_MAX = int(getattr(npc, "MAX_NPCS", 20))
NPC_NAME_MAX = int(getattr(npc, "MAX_NPC_NAME_LENGTH", 40))
NPC_TEXT_MAX = int(getattr(npc, "MAX_NPC_TEXT_LENGTH", 2000))
COMMENT_MAX = int(getattr(forum, "MAX_COMMENT_LENGTH", 500))

STYLE_LABELS = {
    "formal": "正式",
    "casual": "随意",
    "friendly": "友好",
    "professional": "专业",
    "humorous": "幽默",
    "serious": "严肃",
}
RELATIONSHIP_LABELS = {
    "friend": "朋友",
    "colleague": "同事",
    "family": "家人",
    "stranger": "陌生人",
    "mentor": "导师",
    "student": "学生",
}

_HASHTAG_RE = re.compile(r"#([^\s#<>]+)")
_HEART_ICON_CACHE: dict[tuple[str, int], QIcon] = {}


class _UserFacingError(Exception):
    """An error whose text is already safe to show to the user."""


# ---------------------------------------------------------------------------
# Small formatting helpers
# ---------------------------------------------------------------------------
def _clean_message(value: Any) -> str:
    text = str(value or "").strip()
    return text or "操作失败，请稍后重试。"


def _friendly_message(exc: BaseException) -> str:
    return _clean_message(exc)


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_timestamp(raw: Any) -> datetime | None:
    text = str(raw or "").strip().replace("T", " ").replace("/", "-")
    if not text:
        return None
    for fmt, size in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(text[:size], fmt)
        except ValueError:
            continue
    return None


def _relative_time(raw: Any) -> str:
    dt = _parse_timestamp(raw)
    if dt is None:
        text = str(raw or "").strip()
        return text[:16] if text else ""
    now = datetime.now()
    seconds = (now - dt).total_seconds()
    if seconds < 0:
        # NPC 评论的时间戳按旧版行为会落在未来 2~120 分钟，统一显示为“刚刚”。
        return "刚刚" if seconds > -7200 else dt.strftime("%m月%d日 %H:%M")
    if seconds < 60:
        return "刚刚"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} 分钟前"
    hours = int(seconds // 3600)
    if hours < 24:
        return f"{hours} 小时前"
    days = int(seconds // 86400)
    if days < 7:
        return f"{days} 天前"
    if dt.year == now.year:
        return dt.strftime("%m月%d日")
    return dt.strftime("%Y年%m月%d日")


def _excerpt(value: Any, limit: int = 200) -> str:
    clean = " ".join(str(value or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def _handle_name(name: str) -> str:
    text = str(name or "").strip().lower().replace(" ", "_")
    return text or "character"


def _comment_kind(comment: dict[str, Any]) -> str:
    author = str(comment.get("author") or "npc").strip().lower()
    if author == "me":
        return "me"
    if author in ("character", "self"):
        return "character"
    return "npc"


def _comment_display_name(comment: dict[str, Any], character: str) -> str:
    kind = _comment_kind(comment)
    name = str(comment.get("npc_name") or "").strip()
    if kind == "me":
        return "我"
    if kind == "character":
        return name or f"{character} 的小号"
    return name or "NPC"


def _html_block(block: str) -> str:
    return html.escape(block).replace("\n", "<br>")


def _rich_content(value: Any) -> str:
    """Escape plain text and emphasise ``#hashtag`` tokens."""
    raw = str(value or "")
    accent = theme.c("text")
    parts: list[str] = []
    pos = 0
    for match in _HASHTAG_RE.finditer(raw):
        parts.append(_html_block(raw[pos:match.start()]))
        parts.append(f'<span style="color:{accent}; font-weight:600;">#{html.escape(match.group(1))}</span>')
        pos = match.end()
    parts.append(_html_block(raw[pos:]))
    return "".join(parts) or " "


def _repolish(widget: QWidget) -> None:
    try:
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()
    except Exception:
        pass


def _heart_icon(filled: bool, color: str, size: int = 15) -> QIcon:
    """Outline heart for ``liked=False``; a solid monochrome heart when liked."""
    if not filled:
        return icon("heart", color, size)
    key = (color, size)
    cached = _HEART_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        svg_path = paths.resource_dir() / "assets" / "icons" / "heart.svg"
        svg = svg_path.read_text(encoding="utf-8")
        svg = svg.replace('fill="none"', 'fill="currentColor"', 1).replace("currentColor", color)
        svg = re.sub(r'width="24"', f'width="{size}"', svg, count=1)
        svg = re.sub(r'height="24"', f'height="{size}"', svg, count=1)
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        qicon = QIcon()
        for dpr in (1.0, 2.0):
            px = max(1, int(round(size * dpr)))
            pixmap = QPixmap(px, px)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            renderer.render(painter)
            painter.end()
            pixmap.setDevicePixelRatio(dpr)
            qicon.addPixmap(pixmap)
        _HEART_ICON_CACHE[key] = qicon
        return qicon
    except Exception:
        return icon("heart", color, size)


def _page_qss() -> str:
    c = theme.tokens()
    # Explicit page background: the page carries its own stylesheet (for the
    # cards, comment branches and small buttons), so Qt would otherwise paint
    # the platform's default window colour behind it instead of the app's.
    return f"""
ForumPage {{ background: {c['bg']}; }}
QLabel#forumProfileName {{ font-size: 17px; font-weight: 700; color: {c['text']}; }}
QLabel#forumProfileHandle {{ font-size: 12px; color: {c['text_tertiary']}; }}
QLabel#forumStatValue {{ font-size: 15px; font-weight: 650; color: {c['text']}; }}
QLabel#forumStatLabel {{ font-size: 11px; color: {c['text_tertiary']}; }}
QLabel#forumAuthor {{ font-size: 14px; font-weight: 600; color: {c['text']}; }}
QLabel#forumHandle {{ font-size: 12px; color: {c['text_tertiary']}; }}
QLabel#forumTime {{ font-size: 11px; color: {c['text_tertiary']}; }}
QLabel#forumCount {{ font-size: 12px; color: {c['text_tertiary']}; }}
QLabel#forumPostContent {{ font-size: 15px; color: {c['text']}; }}
QLabel#forumCommentContent {{ font-size: 13px; color: {c['text']}; }}
QLabel#forumCommentAuthor {{ font-size: 12px; font-weight: 600; color: {c['text']}; }}
QLabel#forumCommentTime {{ font-size: 11px; color: {c['text_tertiary']}; }}
QLabel#forumSectionTitle {{ font-size: 14px; font-weight: 600; color: {c['text']}; }}
QLabel#forumMiniPill {{ font-size: 10px; color: {c['text_secondary']}; background: {c['bg_chip']}; border-radius: 7px; padding: 2px 6px; }}
QLabel#forumMiniPillDark {{ font-size: 10px; color: {c['accent_text']}; background: {c['accent']}; border-radius: 7px; padding: 2px 6px; }}
QFrame#commentBranch {{ border-left: 2px solid {c['border']}; background: transparent; }}
QScrollArea#forumFeedScroll {{ background: transparent; border: none; }}
QScrollArea#forumFeedScroll > QWidget {{ background: transparent; }}
QScrollArea#forumFeedScroll > QWidget > QWidget {{ background: transparent; }}
QPushButton#likeButton {{ font-size: 12px; padding: 5px 9px; }}
QPushButton#likeButton[liked="true"] {{ background: {c['bg_active']}; color: {c['text']}; font-weight: 600; }}
QPushButton#likeButton[liked="true"]:hover {{ background: {c['bg_active']}; }}
QPushButton#postActionButton {{ font-size: 12px; }}
QPushButton#commentReplyButton {{ font-size: 12px; color: {c['text_tertiary']}; }}
QPushButton#commentReplyButton:hover {{ color: {c['text']}; }}
QPushButton#commentReplyButton:disabled {{ color: {c['text_tertiary']}; }}
"""


# ---------------------------------------------------------------------------
# Basic custom widgets
# ---------------------------------------------------------------------------
class _Spinner(QWidget):
    """Small rotating arc used while data or AI content is loading."""

    def __init__(self, size: int = 16, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = max(12, int(size))
        self._angle = 0
        self.setFixedSize(self._size, self._size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._timer = QTimer(self)
        self._timer.setInterval(55)
        self._timer.timeout.connect(self._tick)
        theme.changed.connect(self.update)
        self.hide()

    def start(self) -> None:
        self._angle = 0
        self._timer.start()
        self.show()
        self.update()

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    def _tick(self) -> None:
        self._angle = (self._angle + 26) % 360
        self.update()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        inset = 2.0
        rect = QRectF(inset, inset, self._size - inset * 2, self._size - inset * 2)
        pen = QPen(QColor(theme.c("text_secondary")), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, int(-self._angle * 16), 270 * 16)
        painter.end()


class _RoundAvatar(QWidget):
    """Circular avatar: uploaded photo when available, stable monochrome initial otherwise."""

    def __init__(
        self,
        name: str = "?",
        size: int = 36,
        *,
        dark: bool | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._name = (name or "?").strip() or "?"
        self._size = int(size)
        self._dark = dark
        self._pixmap: QPixmap | None = None
        self.setFixedSize(self._size, self._size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        theme.changed.connect(self.update)

    def set_name(self, name: str) -> None:
        self._name = (name or "?").strip() or "?"
        self.update()

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self.update()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0, 0, self._size, self._size)
        path = QPainterPath()
        path.addEllipse(rect)
        painter.setClipPath(path)

        if self._pixmap is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.c("bg_active")))
            painter.drawEllipse(rect)
            dpr = float(self.devicePixelRatioF() or 1.0)
            target = max(1, int(round(self._size * dpr)))
            scaled = self._pixmap.scaled(
                target,
                target,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(dpr)
            logical_w = scaled.width() / dpr
            logical_h = scaled.height() / dpr
            painter.drawPixmap(
                QPointF(-(logical_w - self._size) / 2.0, -(logical_h - self._size) / 2.0), scaled
            )
            painter.end()
            return

        if self._dark is None:
            digest = hashlib.md5(self._name.encode("utf-8")).digest()[0]
            dark = digest % 3 != 0
            if theme.is_dark:
                dark = not dark
        else:
            dark = bool(self._dark)
        bg = QColor(theme.c("accent") if dark else theme.c("bg_active"))
        fg = QColor(theme.c("accent_text") if dark else theme.c("text"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawEllipse(rect)
        glyph = self._name[0].upper()
        font = QFont(self.font())
        font.setPixelSize(max(10, int(self._size * 0.42)))
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(fg)
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, glyph)
        painter.end()


def _icon_count(icon_name: str, count: int, tooltip: str = "") -> QWidget:
    host = QWidget()
    layout = QHBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
    layout.addWidget(IconLabel(icon_name, "tertiary", 14))
    layout.addWidget(make_label(str(count), "forumCount"))
    if tooltip:
        host.setToolTip(tooltip)
    return host


# ---------------------------------------------------------------------------
# Post / comment / liked-feed cards
# ---------------------------------------------------------------------------
class _PostCard(QFrame):
    like_requested = Signal(str, bool)
    reply_requested = Signal(str, object)
    delete_requested = Signal(str)
    toggle_requested = Signal(str)

    def __init__(
        self,
        post: dict[str, Any],
        character: str,
        *,
        avatar_pixmap: QPixmap | None = None,
        expanded: bool = False,
        force_comments: bool = False,
        ai_busy: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.post = post if isinstance(post, dict) else {}
        self.post_id = str(self.post.get("id") or "")
        self.character = character or ""
        self._avatar_pixmap = avatar_pixmap
        self._expanded = bool(expanded)
        self._force_comments = bool(force_comments)
        self._ai_busy = bool(ai_busy)
        self._like_pending = False
        self._like_state = bool(self.post.get("liked_by_me"))
        self._likes = max(0, _to_int(self.post.get("likes"), 0))
        self._comment_host: QWidget | None = None
        self._toggle_btn: AppButton | None = None
        self._reply_controls: list[QWidget] = []
        self._build()

    # -- construction -------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(11)
        avatar = _RoundAvatar(self.character or "?", POST_AVATAR_SIZE)
        avatar.set_pixmap(self._avatar_pixmap)
        top.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        author_full = f"{self.character} 的小号"
        author_text = elide_text(author_full, 26) if len(author_full) > 26 else author_full
        author_label = make_label(author_text, "forumAuthor")
        if author_text != author_full:
            author_label.setToolTip(author_full)
        head.addWidget(author_label)
        handle_full = f"@{_handle_name(self.character)}"
        handle_text = elide_text(handle_full, 26) if len(handle_full) > 26 else handle_full
        handle_label = make_label(handle_text, "forumHandle")
        if handle_text != handle_full:
            handle_label.setToolTip(handle_full)
        head.addWidget(handle_label)
        head.addStretch(1)
        raw_time = str(self.post.get("timestamp") or "")
        time_label = make_label(_relative_time(raw_time), "forumTime")
        if raw_time:
            time_label.setToolTip(raw_time)
        head.addWidget(time_label)
        col.addLayout(head)

        content = make_label("", "forumPostContent", wrap=True, selectable=True)
        content.setTextFormat(Qt.TextFormat.RichText)
        content.setText(_rich_content(self.post.get("content")))
        content.setOpenExternalLinks(False)
        content.setMinimumWidth(0)
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        col.addWidget(content)

        col.addLayout(self._build_actions())

        comments = self.post.get("comments")
        if not isinstance(comments, list):
            comments = []
        if comments:
            self._comment_host = self._build_comments(comments)
            self._comment_host.setVisible(self._force_comments or self._expanded)
            col.addWidget(self._comment_host)

        top.addLayout(col, 1)
        root.addLayout(top)
        self.set_ai_busy(self._ai_busy)

    def _build_actions(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 2, 0, 0)
        row.setSpacing(2)

        self.like_btn = AppButton(str(self._likes), "ghost", height=30, object_name="likeButton")
        self.like_btn.clicked.connect(self._on_like_clicked)
        self._apply_like_visual()
        row.addWidget(self.like_btn)

        self.reply_btn = AppButton(
            "回复",
            "ghost",
            icon_name="message-circle",
            icon_tone="secondary",
            icon_size=14,
            height=30,
            object_name="postActionButton",
        )
        self.reply_btn.setToolTip("回复这条动态")
        self.reply_btn.clicked.connect(lambda: self.reply_requested.emit(self.post_id, None))
        self._reply_controls.append(self.reply_btn)
        row.addWidget(self.reply_btn)

        comments = self.post.get("comments") if isinstance(self.post.get("comments"), list) else []
        if comments:
            if self._force_comments:
                chip = QWidget()
                chip_layout = QHBoxLayout(chip)
                chip_layout.setContentsMargins(8, 0, 4, 0)
                chip_layout.setSpacing(4)
                chip_layout.addWidget(IconLabel("messages-square", "tertiary", 13))
                chip_layout.addWidget(make_label(f"{len(comments)} 条评论", "forumTime"))
                row.addWidget(chip)
            else:
                self._toggle_btn = AppButton(
                    "",
                    "ghost",
                    icon_name="messages-square",
                    icon_tone="secondary",
                    icon_size=14,
                    height=30,
                    object_name="postActionButton",
                )
                self._toggle_btn.clicked.connect(lambda: self.toggle_requested.emit(self.post_id))
                self._update_toggle_text()
                row.addWidget(self._toggle_btn)

        row.addStretch(1)
        self.delete_btn = IconButton("trash-2", "删除这条动态", tone="secondary", size=14, icon_size=15)
        self.delete_btn.clicked.connect(lambda: self.delete_requested.emit(self.post_id))
        row.addWidget(self.delete_btn)
        return row

    def _build_comments(self, comments: list[Any]) -> QWidget:
        host = QWidget()
        outer = QVBoxLayout(host)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        outer.addWidget(hline())
        try:
            tree = forum.build_comment_tree(comments)
        except Exception:
            tree = []
            for item in comments:
                if isinstance(item, dict):
                    node = dict(item)
                    node["children"] = []
                    tree.append(node)
        tree_host = QWidget()
        tree_layout = QVBoxLayout(tree_host)
        tree_layout.setContentsMargins(0, 0, 0, 0)
        tree_layout.setSpacing(10)
        for node in tree:
            if isinstance(node, dict):
                tree_layout.addWidget(self._build_comment_node(node))
        outer.addWidget(tree_host)
        return host

    def _build_comment_node(self, node: dict[str, Any]) -> QWidget:
        row = QWidget()
        outer = QHBoxLayout(row)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        outer.setAlignment(Qt.AlignmentFlag.AlignTop)

        kind = _comment_kind(node)
        display = _comment_display_name(node, self.character)
        avatar = _RoundAvatar(display, COMMENT_AVATAR_SIZE, dark=(kind == "me"))
        if kind == "character" and self._avatar_pixmap is not None:
            avatar.set_pixmap(self._avatar_pixmap)
        outer.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(5)
        head.addWidget(make_label(display, "forumCommentAuthor"))
        if kind == "character":
            head.addWidget(make_label("作者", "forumMiniPill"))
        elif kind == "npc":
            head.addWidget(make_label("NPC", "forumMiniPill"))
        raw_time = str(node.get("timestamp") or "")
        time_label = make_label(_relative_time(raw_time), "forumCommentTime")
        if raw_time:
            time_label.setToolTip(raw_time)
        head.addWidget(time_label)
        head.addStretch(1)
        reply_link = AppButton("回复", "link", height=22, object_name="commentReplyButton")
        reply_link.setToolTip("回复这条评论")
        comment_id = str(node.get("id") or "")
        reply_link.clicked.connect(
            lambda _=False, cid=comment_id: self.reply_requested.emit(self.post_id, cid or None)
        )
        self._reply_controls.append(reply_link)
        head.addWidget(reply_link, 0, Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(head)

        content = make_label("", "forumCommentContent", wrap=True, selectable=True)
        content.setTextFormat(Qt.TextFormat.RichText)
        content.setText(_rich_content(node.get("content")))
        content.setOpenExternalLinks(False)
        content.setMinimumWidth(0)
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        col.addWidget(content)

        children = node.get("children")
        if isinstance(children, list) and children:
            branch = QFrame()
            branch.setObjectName("commentBranch")
            branch_layout = QVBoxLayout(branch)
            branch_layout.setContentsMargins(10, 6, 0, 0)
            branch_layout.setSpacing(9)
            for child in children:
                if isinstance(child, dict):
                    branch_layout.addWidget(self._build_comment_node(child))
            col.addWidget(branch)

        outer.addLayout(col, 1)
        return row

    # -- state --------------------------------------------------------------
    def _apply_like_visual(self) -> None:
        self.like_btn.setText(str(self._likes))
        color = theme.c("text") if self._like_state else theme.c("text_secondary")
        self.like_btn.setIcon(_heart_icon(self._like_state, color, 15))
        self.like_btn.setIconSize(QSize(15, 15))
        self.like_btn._icon_name = None  # type: ignore[attr-defined]
        set_prop(self.like_btn, "liked", self._like_state)
        self.like_btn.setToolTip("取消点赞" if self._like_state else "点赞")

    def apply_like_state(self, liked: bool, likes: int) -> None:
        self._like_state = bool(liked)
        self._likes = max(0, _to_int(likes, 0))
        self._apply_like_visual()
        self.like_btn.setEnabled(not self._like_pending)

    def set_like_pending(self, pending: bool) -> None:
        self._like_pending = bool(pending)
        self.like_btn.setEnabled(not self._like_pending)
        self.like_btn.setToolTip("处理中…" if self._like_pending else ("取消点赞" if self._like_state else "点赞"))

    def set_delete_pending(self, pending: bool) -> None:
        self.delete_btn.setEnabled(not pending)
        self.delete_btn.setToolTip("正在删除…" if pending else "删除这条动态")

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        if self._comment_host is not None:
            self._comment_host.setVisible(self._force_comments or self._expanded)
        self._update_toggle_text()

    def set_ai_busy(self, busy: bool) -> None:
        self._ai_busy = bool(busy)
        for widget in self._reply_controls:
            try:
                widget.setEnabled(not self._ai_busy)
            except RuntimeError:
                pass

    def _update_toggle_text(self) -> None:
        if self._toggle_btn is None:
            return
        comments = self.post.get("comments") if isinstance(self.post.get("comments"), list) else []
        count = len(comments)
        if self._expanded:
            self._toggle_btn.setText("收起评论")
            self._toggle_btn.setToolTip("收起评论")
        else:
            self._toggle_btn.setText(f"查看 {count} 条评论")
            self._toggle_btn.setToolTip(f"展开 {count} 条评论")

    def _on_like_clicked(self) -> None:
        if self._like_pending:
            return
        self.like_requested.emit(self.post_id, not self._like_state)


class _FeedItemCard(QFrame):
    """A read-only external post generated for the character's "likes" feed."""

    delete_requested = Signal(str)

    def __init__(self, item: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.item = item if isinstance(item, dict) else {}
        self.item_id = str(self.item.get("id") or "")

        author = str(self.item.get("author") or "博主").strip() or "博主"
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(11)
        top.addWidget(_RoundAvatar(author, POST_AVATAR_SIZE), 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        author_text = elide_text(author, 20) if len(author) > 20 else author
        author_label = make_label(author_text, "forumAuthor")
        if author_text != author:
            author_label.setToolTip(author)
        head.addWidget(author_label)
        head.addWidget(make_label("推荐", "forumMiniPill"))
        head.addStretch(1)
        raw_time = str(self.item.get("timestamp") or "")
        time_label = make_label(_relative_time(raw_time), "forumTime")
        if raw_time:
            time_label.setToolTip(raw_time)
        head.addWidget(time_label)
        col.addLayout(head)

        content = make_label("", "forumPostContent", wrap=True, selectable=True)
        content.setTextFormat(Qt.TextFormat.RichText)
        content.setText(_rich_content(self.item.get("content")))
        content.setOpenExternalLinks(False)
        content.setMinimumWidth(0)
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        col.addWidget(content)

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 2, 0, 0)
        foot.setSpacing(12)
        foot.addWidget(_icon_count("heart", max(0, _to_int(self.item.get("likes"), 0)), "点赞数"))
        foot.addWidget(_icon_count("message-circle", max(0, _to_int(self.item.get("replies"), 0)), "回复数"))
        foot.addStretch(1)
        self.delete_btn = IconButton("trash-2", "移除这条喜欢内容", tone="secondary", size=14, icon_size=15)
        self.delete_btn.clicked.connect(lambda: self.delete_requested.emit(self.item_id))
        foot.addWidget(self.delete_btn)
        col.addLayout(foot)

        top.addLayout(col, 1)
        root.addLayout(top)

    def set_delete_pending(self, pending: bool) -> None:
        self.delete_btn.setEnabled(not pending)
        self.delete_btn.setToolTip("正在移除…" if pending else "移除这条喜欢内容")


# ---------------------------------------------------------------------------
# Reply dialog
# ---------------------------------------------------------------------------
class _ReplyEdit(QTextEdit):
    submit_requested = Signal()

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            event.accept()
            self.submit_requested.emit()
            return
        super().keyPressEvent(event)


class ReplyDialog(BaseDialog):
    """Collects a user reply (max 500 chars) with a quote of the target post/comment."""

    def __init__(
        self,
        parent: QWidget | None,
        character: str,
        post: dict[str, Any],
        parent_comment: dict[str, Any] | None = None,
    ) -> None:
        self.character = character or ""
        self.post = post if isinstance(post, dict) else {}
        self.parent_comment = parent_comment if isinstance(parent_comment, dict) else None
        self.result_text = ""
        self._max_len = COMMENT_MAX
        super().__init__(parent, "回复评论" if self.parent_comment else "回复动态", width=620)
        self._build()
        self.resize(620, 500)

    def _build(self) -> None:
        context = QFrame()
        context.setObjectName("sectionCard")
        context_layout = QVBoxLayout(context)
        context_layout.setContentsMargins(12, 10, 12, 10)
        context_layout.setSpacing(5)

        post_excerpt = _excerpt(self.post.get("content"), 240)
        if self.parent_comment is not None:
            display = _comment_display_name(self.parent_comment, self.character)
            context_layout.addWidget(make_label(f"回复 {display}", "fieldLabel"))
            quote_label = make_label(_excerpt(self.parent_comment.get("content"), 200), "dialogBody", wrap=True, selectable=True)
            quote_label.setMinimumWidth(0)
            context_layout.addWidget(quote_label)
            context_layout.addWidget(hline())
            context_layout.addWidget(make_label(f"动态原文 · {self.character} 的小号", "hint"))
            original = make_label(post_excerpt, "hint", wrap=True)
            original.setMinimumWidth(0)
            context_layout.addWidget(original)
        else:
            context_layout.addWidget(make_label(f"{self.character} 的小号", "fieldLabel"))
            original = make_label(post_excerpt, "dialogBody", wrap=True, selectable=True)
            original.setMinimumWidth(0)
            context_layout.addWidget(original)
        self.body_layout.addWidget(context)

        self.edit = _ReplyEdit()
        self.edit.setAcceptRichText(False)
        self.edit.setPlaceholderText("写下你想说的话…")
        self.edit.setMinimumHeight(118)
        self.edit.setMaximumHeight(168)
        self.edit.textChanged.connect(self._on_text_changed)
        self.edit.submit_requested.connect(self._submit)
        self.body_layout.addWidget(self.edit)

        meter = QHBoxLayout()
        meter.setContentsMargins(0, 0, 0, 0)
        meter.setSpacing(8)
        hint = make_label("Ctrl+Enter 发送 · 发送后角色会自动回复你", "hint")
        meter.addWidget(hint)
        meter.addStretch(1)
        self.counter_label = make_label("0 / 500", "hint")
        meter.addWidget(self.counter_label)
        self.body_layout.addLayout(meter)

        self.error_label = make_label("", "errorText", wrap=True)
        self.error_label.setVisible(False)
        self.body_layout.addWidget(self.error_label)

        cancel = AppButton("取消", "secondary", height=36)
        cancel.clicked.connect(self.reject)
        self.add_footer_button(cancel)
        self.send_btn = AppButton("发送回复", "primary", icon_name="send", icon_tone="onAccent", icon_size=15, height=36)
        self.send_btn.setDefault(True)
        self.send_btn.clicked.connect(self._submit)
        self.add_footer_button(self.send_btn)

    def _on_text_changed(self) -> None:
        text = self.edit.toPlainText()
        if len(text) > self._max_len:
            cursor_pos = self.edit.textCursor().position()
            self.edit.blockSignals(True)
            self.edit.setPlainText(text[: self._max_len])
            cursor = self.edit.textCursor()
            cursor.setPosition(min(cursor_pos, self._max_len))
            self.edit.setTextCursor(cursor)
            self.edit.blockSignals(False)
            text = text[: self._max_len]
        self._update_counter(len(text))
        if self.error_label.isVisible():
            self.error_label.setVisible(False)

    def _update_counter(self, length: int) -> None:
        self.counter_label.setText(f"{length} / {self._max_len}")
        object_name = "errorText" if length >= self._max_len else "hint"
        if self.counter_label.objectName() != object_name:
            self.counter_label.setObjectName(object_name)
            _repolish(self.counter_label)

    def _show_error(self, message: str) -> None:
        self.error_label.setText(_clean_message(message))
        self.error_label.setVisible(True)
        self.edit.setFocus()

    def _submit(self) -> None:
        text = self.edit.toPlainText().strip()
        if not text:
            self._show_error("回复内容不能为空，写点什么再发送吧。")
            return
        if len(text) > self._max_len:
            self._show_error(f"回复内容不能超过 {self._max_len} 字。")
            return
        self.result_text = text
        self.accept()

    def text(self) -> str:
        return self.result_text


# ---------------------------------------------------------------------------
# NPC settings dialog
# ---------------------------------------------------------------------------
class _NpcRow(QFrame):
    """One editable NPC card inside :class:`NpcSettingsDialog`."""

    remove_requested = Signal(object)

    def __init__(
        self,
        name: str = "",
        settings: dict[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("sectionCard")
        try:
            normalized = npc.normalize_npc_settings(settings or {})
        except Exception:
            normalized = dict(settings or {})
        self._build(name, normalized)

    def _build(self, name: str, settings: dict[str, Any]) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        self.index_label = make_label("NPC", "pill")
        top.addWidget(self.index_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.name_edit = QLineEdit(str(name or ""))
        self.name_edit.setPlaceholderText("NPC 名称（如：小明）")
        self.name_edit.setMaxLength(NPC_NAME_MAX)
        self.name_edit.setMinimumWidth(140)
        top.addWidget(self.name_edit, 1)
        self.remove_btn = IconButton("trash-2", "移除这个 NPC", tone="secondary", size=14, icon_size=15)
        self.remove_btn.clicked.connect(lambda: self.remove_requested.emit(self))
        top.addWidget(self.remove_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(top)

        combos = QHBoxLayout()
        combos.setContentsMargins(0, 0, 0, 0)
        combos.setSpacing(10)
        self.style_combo = QComboBox()
        for key in LANGUAGE_STYLES:
            self.style_combo.addItem(STYLE_LABELS.get(key, key), key)
            desc = STYLE_DESCRIPTIONS.get(key, "")
            if desc:
                self.style_combo.setItemData(self.style_combo.count() - 1, desc, Qt.ItemDataRole.ToolTipRole)
        self.rel_combo = QComboBox()
        for key in RELATIONSHIPS:
            self.rel_combo.addItem(RELATIONSHIP_LABELS.get(key, key), key)
            desc = RELATIONSHIP_DESCRIPTIONS.get(key, "")
            if desc:
                self.rel_combo.setItemData(self.rel_combo.count() - 1, desc, Qt.ItemDataRole.ToolTipRole)
        self._set_combo(self.style_combo, str(settings.get("language_style") or "casual"), LANGUAGE_STYLES)
        self._set_combo(self.rel_combo, str(settings.get("relationship") or "friend"), RELATIONSHIPS)
        combos.addWidget(FormField("语言风格", self.style_combo), 1)
        combos.addWidget(FormField("关系", self.rel_combo), 1)
        layout.addLayout(combos)

        self.desc_label = make_label("", "hint", wrap=True)
        layout.addWidget(self.desc_label)

        fields = QHBoxLayout()
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setSpacing(10)
        self.example_edit = QLineEdit(str(settings.get("example_output") or ""))
        self.example_edit.setPlaceholderText("TA 平时说话的示例，如：这也太离谱了吧哈哈哈")
        self.example_edit.setMaxLength(NPC_TEXT_MAX)
        self.other_edit = QLineEdit(str(settings.get("other_settings") or ""))
        self.other_edit.setPlaceholderText("补充要求，如：喜欢用反问句、偶尔用表情")
        self.other_edit.setMaxLength(NPC_TEXT_MAX)
        fields.addWidget(FormField("示例输出", self.example_edit), 1)
        fields.addWidget(FormField("其他设置", self.other_edit), 1)
        layout.addLayout(fields)

        self.style_combo.currentIndexChanged.connect(self._update_description)
        self.rel_combo.currentIndexChanged.connect(self._update_description)
        self._update_description()

    @staticmethod
    def _set_combo(combo: QComboBox, key: str, allowed: tuple[str, ...]) -> None:
        target = key if key in allowed else allowed[0]
        index = combo.findData(target)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _update_description(self) -> None:
        style = str(self.style_combo.currentData() or "casual")
        relationship = str(self.rel_combo.currentData() or "friend")
        style_text = STYLE_DESCRIPTIONS.get(style, STYLE_LABELS.get(style, style))
        relation_text = RELATIONSHIP_DESCRIPTIONS.get(relationship, RELATIONSHIP_LABELS.get(relationship, relationship))
        self.desc_label.setText(f"语言风格：{style_text} · 关系：{relation_text}")

    def name(self) -> str:
        return self.name_edit.text().strip()

    def settings(self) -> dict[str, Any]:
        return {
            "language_style": str(self.style_combo.currentData() or "casual"),
            "relationship": str(self.rel_combo.currentData() or "friend"),
            "example_output": self.example_edit.text().strip(),
            "other_settings": self.other_edit.text().strip(),
        }

    def focus_name(self) -> None:
        self.name_edit.setFocus()
        self.name_edit.selectAll()


class NpcSettingsDialog(BaseDialog):
    """Edit the NPCs that comment on the character's forum posts."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, "NPC 设置", width=860)
        self._rows: list[_NpcRow] = []
        self.saved_config: dict[str, Any] | None = None
        self._build()
        self._load()
        self.resize(860, 700)

    def _build(self) -> None:
        intro = make_label(
            "NPC 会以评论者的身份在角色小号的动态下留言。列表中的 NPC 会按各自设定自动回复；最多 20 个。",
            "dialogBody",
            wrap=True,
        )
        self.body_layout.addWidget(intro)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("npcScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setMinimumHeight(320)
        self.scroll.setMaximumHeight(430)
        # Keep the viewport transparent through the dialog style sheet instead
        # of a viewport-level style sheet, so rows added while the dialog is
        # open still receive the application's input/label styles.
        self.setStyleSheet(
            "QScrollArea#npcScroll { background: transparent; border: none; }"
            "QScrollArea#npcScroll > QWidget { background: transparent; }"
            "QScrollArea#npcScroll > QWidget > QWidget { background: transparent; }"
        )
        self.rows_host = QWidget()
        self.rows_host.setObjectName("npcRowsHost")
        self.rows_outer = QVBoxLayout(self.rows_host)
        self.rows_outer.setContentsMargins(0, 0, 4, 0)
        self.rows_outer.setSpacing(10)
        self.rows_layout = QVBoxLayout()
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(10)
        self.rows_outer.addLayout(self.rows_layout)
        self._empty_hint = self._build_empty_hint()
        self.rows_outer.addWidget(self._empty_hint)
        self.rows_outer.addStretch(1)
        self.scroll.setWidget(self.rows_host)
        self.body_layout.addWidget(self.scroll, 1)

        self.error_label = make_label("", "errorText", wrap=True)
        self.error_label.setVisible(False)
        self.body_layout.addWidget(self.error_label)

        self.add_btn = AppButton("添加 NPC", "secondary", icon_name="plus", height=34)
        self.add_btn.clicked.connect(self._on_add_clicked)
        self.count_label = make_label("", "hint")
        self.footer.insertWidget(0, self.add_btn)
        self.footer.insertWidget(1, self.count_label)

        cancel = AppButton("取消", "secondary", height=36)
        cancel.clicked.connect(self.reject)
        self.add_footer_button(cancel)
        self.save_btn = AppButton("保存设置", "primary", height=36)
        self.save_btn.clicked.connect(self._save)
        self.add_footer_button(self.save_btn)

    def _build_empty_hint(self) -> QFrame:
        host = QFrame()
        host.setObjectName("cardFlat")
        layout = QVBoxLayout(host)
        layout.setContentsMargins(20, 30, 20, 30)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(IconLabel("users", "tertiary", 26), 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(make_label("还没有 NPC", "cardTitle", alignment=Qt.AlignmentFlag.AlignHCenter))
        layout.addWidget(
            make_label(
                "点击下方「添加 NPC」，让 TA 们在动态下留言互动。",
                "hint",
                wrap=True,
                alignment=Qt.AlignmentFlag.AlignHCenter,
            )
        )
        return host

    # -- data ---------------------------------------------------------------
    def _load(self) -> None:
        try:
            cfg = npc.get_npc_settings()
        except Exception as exc:
            cfg = {"selected_npcs": [], "npc_settings": {}}
            self._show_error(f"读取 NPC 配置失败：{_friendly_message(exc)}")
        selected: list[str] = []
        raw_selected = cfg.get("selected_npcs") if isinstance(cfg, dict) else None
        if isinstance(raw_selected, (list, tuple)):
            for item in raw_selected:
                if isinstance(item, str) and item.strip() and item.strip() not in selected:
                    selected.append(item.strip())
        settings_map = cfg.get("npc_settings") if isinstance(cfg, dict) else {}
        if not isinstance(settings_map, dict):
            settings_map = {}
        for name in selected:
            raw = settings_map.get(name)
            self._add_row(name, raw if isinstance(raw, dict) else None, scroll=False)
        self._update_state()

    def _add_row(
        self,
        name: str = "",
        settings: dict[str, Any] | None = None,
        *,
        scroll: bool = True,
    ) -> _NpcRow | None:
        if len(self._rows) >= NPC_MAX:
            self._show_error(f"最多只能添加 {NPC_MAX} 个 NPC。")
            return None
        row = _NpcRow(name, settings, self.rows_host)
        row.remove_requested.connect(self._remove_row)
        self._rows.append(row)
        self.rows_layout.addWidget(row)
        self._renumber()
        self._clear_error()
        self._update_state()
        if scroll:
            QTimer.singleShot(0, self._scroll_to_bottom)
            if not name:
                QTimer.singleShot(0, row.focus_name)
        return row

    def _on_add_clicked(self) -> None:
        self._add_row("", None)

    def _remove_row(self, row: _NpcRow) -> None:
        if row not in self._rows:
            return
        self._rows.remove(row)
        self.rows_layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        self._renumber()
        self._clear_error()
        self._update_state()

    def _renumber(self) -> None:
        for index, row in enumerate(self._rows, start=1):
            row.index_label.setText(f"NPC {index}")

    def _update_state(self) -> None:
        total = len(self._rows)
        self.count_label.setText(f"已配置 {total} / {NPC_MAX} 个 NPC" if total else "还没有 NPC")
        self.add_btn.setEnabled(total < NPC_MAX)
        if total >= NPC_MAX:
            self.add_btn.setToolTip(f"最多只能添加 {NPC_MAX} 个 NPC")
        else:
            self.add_btn.setToolTip("添加一个会参与动态评论的 NPC")
        self._empty_hint.setVisible(total == 0)

    def _scroll_to_bottom(self) -> None:
        try:
            bar = self.scroll.verticalScrollBar()
            bar.setValue(bar.maximum())
        except RuntimeError:
            pass

    def _show_error(self, message: str) -> None:
        self.error_label.setText(_clean_message(message))
        self.error_label.setVisible(True)

    def _clear_error(self) -> None:
        self.error_label.setText("")
        self.error_label.setVisible(False)

    # -- saving -------------------------------------------------------------
    def collect_config(self) -> dict[str, Any]:
        selected: list[str] = []
        settings: dict[str, Any] = {}
        for row in self._rows:
            name = row.name()
            selected.append(name)
            settings[name] = row.settings()
        return {"selected_npcs": selected, "npc_settings": settings}

    def _save(self) -> None:
        self._clear_error()
        seen: set[str] = set()
        for index, row in enumerate(self._rows, start=1):
            name = row.name()
            if not name:
                self._show_error(f"第 {index} 个 NPC 还没有填写名称。")
                row.focus_name()
                return
            if name in seen:
                self._show_error(f"NPC 名称重复：{name}，请修改后再保存。")
                row.focus_name()
                return
            seen.add(name)
        if len(self._rows) > NPC_MAX:
            self._show_error(f"最多只能配置 {NPC_MAX} 个 NPC。")
            return
        config = self.collect_config()
        try:
            saved = npc.save_npc_config(config)
        except ValueError as exc:
            self._show_error(_friendly_message(exc))
            return
        except Exception as exc:
            self._show_error(f"保存 NPC 设置失败：{_friendly_message(exc)}")
            return
        self.saved_config = saved if isinstance(saved, dict) else config
        self.accept()


# ---------------------------------------------------------------------------
# Forum page
# ---------------------------------------------------------------------------
class ForumPage(QWidget):
    """Native character forum page (kept compatible with MainWindow)."""

    MAX_CONTENT_WIDTH = MAX_CONTENT_WIDTH

    def __init__(self, window: Any) -> None:
        super().__init__()
        self.window_ref = window

        self._characters: list[dict[str, Any]] = []
        self._char_map: dict[str, dict[str, Any]] = {}
        self._current: str = ""
        self._chars_error: str = ""
        self._data_error: str = ""
        self._tab: str = "posts"
        self._posts: list[dict[str, Any]] = []
        self._threads: list[dict[str, Any]] = []
        self._liked_posts: list[dict[str, Any]] = []
        self._likes_feed: list[dict[str, Any]] = []
        self._expanded: set[str] = set()
        self._post_widgets: dict[str, _PostCard] = {}
        self._feed_loading: bool = False
        self._load_token: int = 0
        self._ai_busy: str | None = None
        self._busy_text: str = ""
        self._ai_token: int = 0
        self._pending_deletes: set[str] = set()
        self._avatar_pixmap: QPixmap | None = None
        self._avatar_key: str = ""
        self._notice_kind: str = ""

        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(self._clear_notice)

        self._build_ui()
        self._update_responsive_margins()
        self._apply_page_style()
        theme.changed.connect(self._on_theme_changed)
        self.refresh()

    # ================================================================== layout
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header_wrap = QWidget()
        header_layout = QHBoxLayout(header_wrap)
        header_layout.setContentsMargins(32, 20, 28, 12)
        header_layout.setSpacing(10)
        self._header_layout = header_layout

        self.header = PageHeader("角色论坛", "角色小号的动态、评论互动与喜欢的博文")
        self.refresh_btn = AppButton("刷新", "secondary", icon_name="refresh-cw", height=34)
        self.refresh_btn.setToolTip("重新读取角色与论坛数据")
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)
        self.header.add_action(self.refresh_btn)
        self.npc_btn = AppButton("NPC 设置", "secondary", icon_name="users", height=34)
        self.npc_btn.setToolTip("配置在动态下留言互动的 NPC 人设")
        self.npc_btn.clicked.connect(self._open_npc_settings)
        self.header.add_action(self.npc_btn)
        self.post_btn = AppButton(
            "让 TA 发一条",
            "primary",
            icon_name="sparkles",
            icon_tone="onAccent",
            icon_size=15,
            height=34,
        )
        self.post_btn.setToolTip("让角色以小号的口吻生成一条新动态")
        self.post_btn.clicked.connect(self._generate_post)
        self.header.add_action(self.post_btn)
        header_layout.addWidget(self.header, 1)
        root.addWidget(header_wrap)

        self.body_stack = QStackedWidget()
        self.body_stack.addWidget(self._build_no_prompt_page())
        self.body_stack.addWidget(self._build_content_page())
        root.addWidget(self.body_stack, 1)

    def _build_no_prompt_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 8, 28, 24)
        layout.setSpacing(0)
        self._no_prompt_layout = layout
        return page

    def _build_content_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 4, 28, 24)
        layout.setSpacing(12)
        self._content_layout = layout

        layout.addWidget(self._build_profile_card())
        layout.addWidget(self._build_tabs_row())

        self.notice = QFrame()
        self.notice.setObjectName("cardFlat")
        self.notice.setVisible(False)
        notice_layout = QHBoxLayout(self.notice)
        notice_layout.setContentsMargins(14, 10, 8, 10)
        notice_layout.setSpacing(8)
        self.notice_icon = IconLabel("info", "secondary", 16)
        notice_layout.addWidget(self.notice_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.notice_label = make_label("", "hint", wrap=True, selectable=True)
        self.notice_label.setMinimumWidth(0)
        notice_layout.addWidget(self.notice_label, 1)
        self.notice_close = IconButton("x", "关闭提示", tone="secondary", size=13, icon_size=13)
        self.notice_close.clicked.connect(self._clear_notice)
        notice_layout.addWidget(self.notice_close, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.notice)

        self.feed_scroll = QScrollArea()
        self.feed_scroll.setObjectName("forumFeedScroll")
        self.feed_scroll.setWidgetResizable(True)
        self.feed_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.feed_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.feed_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # Transparency is handled by the page stylesheet (objectName selector).
        # A widget-level stylesheet on the viewport would shadow the app style
        # sheet for cards/buttons that are created later (e.g. empty-state CTAs).
        self.feed_host = QWidget()
        self.feed_host.setObjectName("forumFeedHost")
        self.feed_layout = QVBoxLayout(self.feed_host)
        self.feed_layout.setContentsMargins(0, 2, 6, 16)
        self.feed_layout.setSpacing(10)
        self.feed_scroll.setWidget(self.feed_host)
        layout.addWidget(self.feed_scroll, 1)

        return page

    def _build_profile_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(14)

        self.profile_avatar = _RoundAvatar("?", 54)
        layout.addWidget(self.profile_avatar, 0, Qt.AlignmentFlag.AlignVCenter)

        mid = QVBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(4)

        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(8)
        self.profile_name = make_label("", "forumProfileName")
        name_row.addWidget(self.profile_name)
        self.profile_pill = make_label("", "badgeMuted")
        name_row.addWidget(self.profile_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch(1)
        mid.addLayout(name_row)

        self.profile_handle = make_label("", "forumProfileHandle")
        mid.addWidget(self.profile_handle)

        stats_row = QHBoxLayout()
        stats_row.setContentsMargins(0, 0, 0, 0)
        stats_row.setSpacing(18)
        self.stat_values: dict[str, QLabel] = {}
        for key, caption in (("posts", "动态"), ("likes", "我赞过"), ("feed", "喜欢动态")):
            box = QWidget()
            box_layout = QHBoxLayout(box)
            box_layout.setContentsMargins(0, 0, 0, 0)
            box_layout.setSpacing(4)
            value_label = make_label("0", "forumStatValue")
            caption_label = make_label(caption, "forumStatLabel")
            box_layout.addWidget(value_label)
            box_layout.addWidget(caption_label, 0, Qt.AlignmentFlag.AlignVCenter)
            stats_row.addWidget(box)
            self.stat_values[key] = value_label
        stats_row.addStretch(1)
        mid.addLayout(stats_row)
        layout.addLayout(mid, 1)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(6)
        right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        select_row = QHBoxLayout()
        select_row.setContentsMargins(0, 0, 0, 0)
        select_row.setSpacing(6)
        select_row.addStretch(1)
        select_row.addWidget(make_label("角色", "hint"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.char_combo = QComboBox()
        self.char_combo.setMinimumWidth(150)
        self.char_combo.setMaximumWidth(200)
        self.char_combo.setToolTip("切换要查看的角色小号")
        self.char_combo.currentIndexChanged.connect(self._on_character_changed)
        select_row.addWidget(self.char_combo)
        right.addLayout(select_row)

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(4)
        action_row.addStretch(1)
        self.avatar_btn = AppButton("更换头像", "secondary", icon_name="image", height=32)
        self.avatar_btn.setToolTip("支持 PNG / JPG / GIF / WebP，最大 5MB")
        self.avatar_btn.clicked.connect(self._change_avatar)
        action_row.addWidget(self.avatar_btn)
        self.avatar_delete_btn = IconButton("trash-2", "删除头像", tone="secondary", size=16, icon_size=16)
        self.avatar_delete_btn.setVisible(False)
        self.avatar_delete_btn.clicked.connect(self._delete_avatar)
        action_row.addWidget(self.avatar_delete_btn)
        right.addLayout(action_row)

        layout.addLayout(right)
        return card

    def _build_tabs_row(self) -> QWidget:
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        pill = QFrame()
        pill.setObjectName("pillFrame")
        pill_layout = QHBoxLayout(pill)
        pill_layout.setContentsMargins(4, 4, 4, 4)
        pill_layout.setSpacing(2)
        self.tab_group = QButtonGroup(self)
        self.tab_group.setExclusive(True)

        self.tab_posts = AppButton(
            "动态",
            "ghost",
            icon_name="message-square-text",
            icon_tone="secondary",
            icon_size=15,
            height=32,
            object_name="navButton",
        )
        self.tab_threads = AppButton(
            "回复",
            "ghost",
            icon_name="messages-square",
            icon_tone="secondary",
            icon_size=15,
            height=32,
            object_name="navButton",
        )
        self.tab_likes = AppButton(
            "喜欢",
            "ghost",
            icon_name="heart",
            icon_tone="secondary",
            icon_size=15,
            height=32,
            object_name="navButton",
        )
        for index, (button, key) in enumerate(
            ((self.tab_posts, "posts"), (self.tab_threads, "threads"), (self.tab_likes, "likes"))
        ):
            button.setCheckable(True)
            button.setMinimumWidth(108)
            self.tab_group.addButton(button, index)
            pill_layout.addWidget(button)
            button.clicked.connect(lambda _=False, k=key: self._on_tab_clicked(k))
        self.tab_posts.setChecked(True)
        row.addWidget(pill)
        row.addStretch(1)

        self.busy_spinner = _Spinner(16)
        row.addWidget(self.busy_spinner)
        self.busy_label = make_label("", "hint")
        self.busy_label.setVisible(False)
        row.addWidget(self.busy_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.tab_hint = make_label("", "hint")
        row.addWidget(self.tab_hint, 0, Qt.AlignmentFlag.AlignVCenter)

        self.refresh_likes_btn = AppButton("刷新喜欢", "secondary", icon_name="heart", icon_tone="secondary", icon_size=14, height=32)
        self.refresh_likes_btn.setToolTip("让 AI 为 TA 生成新的喜欢动态")
        self.refresh_likes_btn.clicked.connect(self._refresh_likes)
        self.refresh_likes_btn.setVisible(False)
        row.addWidget(self.refresh_likes_btn)
        return host

    def _apply_page_style(self) -> None:
        try:
            self.setStyleSheet(_page_qss())
        except Exception:
            pass

    def _update_responsive_margins(self) -> None:
        if not hasattr(self, "_header_layout"):
            return
        width = max(int(self.width()), 0)
        base = 32 + 28
        available = max(0, width - base)
        content = min(self.MAX_CONTENT_WIDTH, available)
        side = max(0, (available - content) // 2)
        self._header_layout.setContentsMargins(32 + side, 20, 28 + side, 12)
        self._content_layout.setContentsMargins(32 + side, 4, 28 + side, 24)
        self._no_prompt_layout.setContentsMargins(32 + side, 8, 28 + side, 24)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_responsive_margins()

    # ================================================================== refresh / data
    def on_shown(self) -> None:
        self.refresh()

    def refresh(self) -> bool:
        """Reload characters + current tab data. Safe to call from MainWindow."""
        self._feed_loading = False
        self._load_token += 1
        self._clear_notice()
        self._load_characters()
        if self._chars_error:
            self._current = ""
            self._posts = []
            self._threads = []
            self._liked_posts = []
            self._likes_feed = []
            self._data_error = ""
            self._post_widgets = {}
            self._expanded.clear()
            self.body_stack.setCurrentIndex(0)
            self._render_no_prompts()
            self._update_tab_labels()
            self._update_controls()
            self._toast("读取角色列表失败", "error")
            return False
        self._choose_character()
        self._rebuild_character_combo()
        if not self._characters:
            self._current = ""
            self._posts = []
            self._threads = []
            self._liked_posts = []
            self._likes_feed = []
            self._data_error = ""
            self._post_widgets = {}
            self._expanded.clear()
            self.body_stack.setCurrentIndex(0)
            self._render_no_prompts()
            self._update_tab_labels()
            self._update_controls()
            return True
        self.body_stack.setCurrentIndex(1)
        ok = self._load_current_data(reset_scroll=True)
        if not ok:
            self._toast("读取论坛数据失败，请稍后重试", "error")
        return ok

    def _load_characters(self) -> None:
        self._chars_error = ""
        try:
            raw = forum.list_characters()
        except Exception as exc:
            self._characters = []
            self._char_map = {}
            self._chars_error = _friendly_message(exc)
            return
        characters: list[dict[str, Any]] = []
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            characters.append(entry)
        self._characters = characters
        self._char_map = {str(entry["name"]): entry for entry in characters}

    def _preferred_character(self, names: list[str]) -> str:
        if not names:
            return ""
        try:
            listen = load_config().get("LISTEN_LIST") or []
        except Exception:
            listen = []
        if isinstance(listen, (list, tuple)):
            for item in listen:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    prompt = str(item[1]).strip()
                    if prompt in names:
                        return prompt
        for entry in self._characters:
            name = str(entry.get("name") or "")
            if entry.get("in_listen_list") and name in names:
                return name
        return names[0]

    def _choose_character(self) -> None:
        names = [str(entry.get("name") or "") for entry in self._characters]
        if self._current in names:
            return
        self._current = self._preferred_character(names)

    def _rebuild_character_combo(self) -> None:
        self.char_combo.blockSignals(True)
        self.char_combo.clear()
        names: list[str] = []
        for index, entry in enumerate(self._characters):
            name = str(entry.get("name") or "")
            names.append(name)
            self.char_combo.addItem(name, name)
            tip_lines = [name]
            tip_lines.append(
                f"动态 {_to_int(entry.get('post_count'))} · 我赞过 {_to_int(entry.get('like_count'))}"
                f" · 喜欢动态 {_to_int(entry.get('liked_feed_count'))}"
            )
            nicknames = [str(n) for n in (entry.get("listen_nicknames") or []) if str(n).strip()]
            if nicknames:
                tip_lines.append("监听对象：" + "、".join(nicknames[:6]))
            self.char_combo.setItemData(index, "\n".join(tip_lines), Qt.ItemDataRole.ToolTipRole)
        if self._current in names:
            self.char_combo.setCurrentIndex(names.index(self._current))
        elif names:
            self.char_combo.setCurrentIndex(0)
        self.char_combo.blockSignals(False)

    def _load_current_data(
        self,
        *,
        reset_scroll: bool = False,
        keep_scroll: bool = False,
        scroll_to_post: str | None = None,
    ) -> bool:
        name = self._current
        self._feed_loading = False
        self._data_error = ""
        posts: list[Any] = []
        threads: list[Any] = []
        liked: list[Any] = []
        feed: list[Any] = []
        if name:
            try:
                posts = forum.get_forum_posts(name)
                threads = forum.get_forum_threads(name)
                liked = forum.get_liked_forum_posts(name)
                feed = forum.get_likes_feed(name)
            except Exception as exc:
                self._data_error = _friendly_message(exc)
        if self._data_error:
            self._posts = []
            self._threads = []
            self._liked_posts = []
            self._likes_feed = []
        else:
            self._posts = [p for p in posts if isinstance(p, dict)] if isinstance(posts, list) else []
            self._threads = [p for p in threads if isinstance(p, dict)] if isinstance(threads, list) else []
            self._liked_posts = [p for p in liked if isinstance(p, dict)] if isinstance(liked, list) else []
            self._likes_feed = [f for f in feed if isinstance(f, dict)] if isinstance(feed, list) else []
        self._post_widgets = {}
        if self._data_error:
            self._update_profile()
        else:
            self._update_profile_from_data()
        self._update_tab_labels()
        self._render_feed(
            reset_scroll=reset_scroll,
            keep_scroll=(keep_scroll and not reset_scroll),
            scroll_to_post=scroll_to_post,
        )
        self._update_controls()
        return not self._data_error

    # ================================================================== profile
    def _invalidate_avatar(self) -> None:
        self._avatar_key = ""
        self._avatar_pixmap = None

    def _load_avatar(self, character: str, entry: dict[str, Any] | None = None) -> QPixmap | None:
        path: str = ""
        if entry and isinstance(entry.get("avatar"), dict):
            candidate = entry["avatar"].get("path")
            if candidate:
                try:
                    if Path(str(candidate)).is_file():
                        path = str(candidate)
                except OSError:
                    path = ""
        if not path:
            try:
                info = forum.get_avatar(character)
                if info.get("exists") and info.get("path"):
                    path = str(info["path"])
            except Exception:
                path = ""
        if not path:
            self._avatar_key = ""
            self._avatar_pixmap = None
            return None
        key = path
        try:
            stat = Path(path).stat()
            key = f"{path}|{stat.st_mtime_ns}|{stat.st_size}"
        except OSError:
            pass
        if key == self._avatar_key and self._avatar_pixmap is not None:
            return self._avatar_pixmap
        pixmap = QPixmap(path)
        if pixmap.isNull():
            self._avatar_key = ""
            self._avatar_pixmap = None
            return None
        self._avatar_key = key
        self._avatar_pixmap = pixmap
        return pixmap

    def _update_profile(
        self,
        entry: dict[str, Any] | None = None,
        counts: dict[str, int] | None = None,
    ) -> None:
        name = self._current
        if not name:
            return
        if entry is None:
            entry = self._char_map.get(name) or {}
        pixmap = self._load_avatar(name, entry)
        self.profile_avatar.set_name(name)
        self.profile_avatar.set_pixmap(pixmap)
        self.profile_avatar.setToolTip(f"{name} 的头像" if pixmap is not None else f"{name} 还没有头像")

        full_name = f"{name} 的小号"
        shown_name = elide_text(full_name, 26) if len(full_name) > 26 else full_name
        self.profile_name.setText(shown_name)
        self.profile_name.setToolTip(full_name if shown_name != full_name else "")

        prompt_chars = _to_int(entry.get("prompt_chars"), 0)
        handle_full = f"@{_handle_name(name)} · 角色设定 {prompt_chars} 字"
        handle_shown = elide_text(handle_full, 44) if len(handle_full) > 44 else handle_full
        self.profile_handle.setText(handle_shown)
        self.profile_handle.setToolTip(handle_full if handle_shown != handle_full else "")

        nicknames = [str(n) for n in (entry.get("listen_nicknames") or []) if str(n).strip()]
        if entry.get("in_listen_list"):
            self.profile_pill.setText("监听中")
            self.profile_pill.setObjectName("badgeSuccess")
            if nicknames:
                tooltip = "已绑定监听对象：" + "、".join(nicknames)
                if len(tooltip) > 72:
                    tooltip = tooltip[:71] + "…"
            else:
                tooltip = "该角色已绑定到监听列表"
            self.profile_pill.setToolTip(tooltip)
        else:
            self.profile_pill.setText("未绑定监听")
            self.profile_pill.setObjectName("badgeMuted")
            self.profile_pill.setToolTip("该角色还没有绑定到任何监听对象，仍可在这里查看与生成小号动态。")
        _repolish(self.profile_pill)

        if counts is None:
            counts = {
                "posts": _to_int(entry.get("post_count")),
                "likes": _to_int(entry.get("like_count")),
                "feed": _to_int(entry.get("liked_feed_count")),
            }
        for key in ("posts", "likes", "feed"):
            label = self.stat_values.get(key)
            if label is not None:
                label.setText(str(max(0, _to_int(counts.get(key), 0))))
        self.avatar_delete_btn.setVisible(pixmap is not None)

    def _update_profile_from_data(self) -> None:
        if not self._current:
            return
        counts = {
            "posts": len(self._posts),
            "likes": sum(1 for post in self._posts if isinstance(post, dict) and post.get("liked_by_me")),
            "feed": len(self._likes_feed),
        }
        self._update_profile(counts=counts)

    # ================================================================== feed rendering
    def _render_feed(
        self,
        *,
        reset_scroll: bool = False,
        keep_scroll: bool = False,
        scroll_to_post: str | None = None,
    ) -> None:
        try:
            old_value = self.feed_scroll.verticalScrollBar().value()
        except RuntimeError:
            old_value = 0
        clear_layout(self.feed_layout)
        self._post_widgets = {}

        if self._feed_loading:
            self.feed_layout.addWidget(self._make_loading_card("正在加载角色论坛…", "正在读取动态、回复与喜欢内容"))
            self.feed_layout.addStretch(1)
            self._schedule_scroll("top")
            return
        if not self._current or not self._characters:
            self.feed_layout.addStretch(1)
            return
        if self._data_error:
            self.feed_layout.addWidget(self._make_error_card(self._data_error))
            self.feed_layout.addStretch(1)
            self._schedule_scroll("top")
            return

        if self._tab == "posts":
            self._render_posts()
        elif self._tab == "threads":
            self._render_threads()
        else:
            self._render_likes()
        self.feed_layout.addStretch(1)

        if scroll_to_post:
            self._schedule_scroll("post", post_id=scroll_to_post)
        elif keep_scroll and not reset_scroll:
            self._schedule_scroll("keep", value=old_value)
        else:
            self._schedule_scroll("top")

    def _schedule_scroll(self, mode: str, *, value: int = 0, post_id: str = "") -> None:
        def apply() -> None:
            try:
                if mode == "post":
                    self._scroll_to_post(post_id)
                    return
                bar = self.feed_scroll.verticalScrollBar()
                if mode == "keep":
                    bar.setValue(min(max(0, value), bar.maximum()))
                else:
                    bar.setValue(0)
            except RuntimeError:
                pass

        QTimer.singleShot(0, apply)

    def _scroll_to_post(self, post_id: str) -> None:
        card = self._post_widgets.get(post_id)
        if card is None:
            return
        try:
            y = card.mapTo(self.feed_host, QPoint(0, 0)).y()
            bar = self.feed_scroll.verticalScrollBar()
            bar.setValue(max(0, min(bar.maximum(), y - 8)))
        except RuntimeError:
            pass

    def _make_loading_card(self, message: str, detail: str = "") -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        spinner = _Spinner(20)
        spinner.start()
        layout.addWidget(spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        col.addWidget(make_label(message, "fieldLabel"))
        if detail:
            col.addWidget(make_label(detail, "hint", wrap=True))
        layout.addLayout(col, 1)
        layout.addStretch(1)
        return card

    def _busy_card(self) -> QFrame:
        if self._ai_busy == "post":
            detail = "角色正在构思新动态，完成后会出现在「动态」顶部，并让 NPC 来评论。"
        elif self._ai_busy == "likes":
            detail = "AI 正在为 TA 挑选喜欢的外部博文，完成后会出现在这里。"
        else:
            detail = ""
        return self._make_busy_card(self._busy_text or "正在处理…", detail)

    def _make_busy_card(self, message: str, detail: str = "") -> QFrame:
        card = QFrame()
        card.setObjectName("cardFlat")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(11)
        spinner = _Spinner(18)
        spinner.start()
        layout.addWidget(spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        col.addWidget(make_label(message, "fieldLabel"))
        if detail:
            detail_label = make_label(detail, "hint", wrap=True)
            detail_label.setMinimumWidth(0)
            col.addWidget(detail_label)
        layout.addLayout(col, 1)
        return card

    def _centered_state(
        self,
        icon_name: str,
        title: str,
        message: str = "",
        action: QWidget | None = None,
    ) -> QWidget:
        """Empty/error state with full-width wrapping text (no clipped descriptions)."""
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(24, 36, 24, 36)
        layout.setSpacing(10)

        holder = QFrame()
        holder.setFixedSize(56, 56)
        holder.setObjectName("forumStateIcon")
        holder.setStyleSheet(
            f"QFrame#forumStateIcon {{ background: {theme.c('bg_subtle')}; "
            f"border: 1px solid {theme.c('border_subtle')}; border-radius: 28px; }}"
        )
        holder_layout = QHBoxLayout(holder)
        holder_layout.setContentsMargins(0, 0, 0, 0)
        holder_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        holder_layout.addWidget(IconLabel(icon_name, "secondary", 24))
        layout.addWidget(holder, 0, Qt.AlignmentFlag.AlignHCenter)

        layout.addWidget(make_label(title, "emptyTitle", alignment=Qt.AlignmentFlag.AlignHCenter))
        if message:
            detail = make_label(message, "emptyDesc", wrap=True, selectable=True, alignment=Qt.AlignmentFlag.AlignHCenter)
            detail.setMinimumWidth(0)
            layout.addWidget(detail)
        if action is not None:
            layout.addSpacing(6)
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.addStretch(1)
            row.addWidget(action)
            row.addStretch(1)
            layout.addLayout(row)
        return host

    def _make_error_card(self, message: str) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(0)
        retry = AppButton("重新加载", "secondary", icon_name="refresh-cw", height=36)
        retry.clicked.connect(self._on_refresh_clicked)
        layout.addWidget(self._centered_state("circle-alert", "读取论坛数据失败", message, retry))
        return card

    def _empty_card(self, icon_name: str, title: str, description: str, action: QWidget | None = None) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(0)
        layout.addWidget(EmptyState(icon_name, title, description, action=action))
        return card

    def _inline_hint_card(
        self,
        icon_name: str,
        text: str,
        button_text: str,
        callback: Callable[[], None],
        *,
        enabled: bool = True,
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("cardFlat")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(14, 10, 12, 10)
        layout.setSpacing(9)
        layout.addWidget(IconLabel(icon_name, "secondary", 16), 0, Qt.AlignmentFlag.AlignVCenter)
        label = make_label(text, "hint", wrap=True)
        label.setMinimumWidth(0)
        layout.addWidget(label, 1)
        button = AppButton(button_text, "secondary", height=30)
        button.setEnabled(enabled)
        button.clicked.connect(lambda _=False: callback())
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        return card

    def _section_header(self, icon_name: str, title: str, count: int, hint: str = "") -> QWidget:
        host = QWidget()
        layout = QHBoxLayout(host)
        layout.setContentsMargins(2, 8, 2, 0)
        layout.setSpacing(7)
        layout.addWidget(IconLabel(icon_name, "secondary", 16))
        layout.addWidget(make_label(title, "forumSectionTitle"))
        layout.addWidget(make_label(str(int(count)), "pill"), 0, Qt.AlignmentFlag.AlignVCenter)
        if hint:
            layout.addWidget(make_label(hint, "hint"))
        layout.addStretch(1)
        return host

    def _render_posts(self) -> None:
        busy = self._ai_busy == "post"
        if busy:
            self.feed_layout.addWidget(self._busy_card())
        if not self._posts:
            if not busy:
                self.feed_layout.addWidget(self._empty_posts_card())
            return
        for post in self._posts:
            self._add_post_card(post, force_comments=False)

    def _render_threads(self) -> None:
        if not self._threads:
            action = AppButton("去看看动态", "secondary", height=36)
            action.clicked.connect(lambda: self._show_tab("posts"))
            self.feed_layout.addWidget(
                self._empty_card(
                    "messages-square",
                    "还没有对话",
                    "在动态下回复一条，角色和 NPC 的评论会出现在这里。",
                    action,
                )
            )
            return
        for post in self._threads:
            self._add_post_card(post, force_comments=True)

    def _render_likes(self) -> None:
        busy = self._ai_busy == "likes"
        if busy:
            self.feed_layout.addWidget(self._busy_card())
        feed = self._likes_feed
        liked = self._liked_posts
        if not feed and not liked:
            if not busy:
                action = AppButton("刷新喜欢", "primary", icon_name="heart", icon_tone="onAccent", icon_size=15, height=36)
                action.setEnabled(self._ai_busy is None)
                action.clicked.connect(self._refresh_likes)
                self.feed_layout.addWidget(
                    self._empty_card(
                        "heart",
                        "还没有喜欢的内容",
                        "给动态点个赞，或点击「刷新喜欢」让 AI 为 TA 生成一些喜欢的博文。",
                        action,
                    )
                )
            return

        if feed:
            self.feed_layout.addWidget(self._section_header("sparkles", "TA 喜欢的内容", len(feed), "AI 生成的喜欢动态"))
            for item in feed:
                card = _FeedItemCard(item)
                card.delete_requested.connect(self._on_delete_feed_item)
                self.feed_layout.addWidget(card)
        elif liked:
            self.feed_layout.addWidget(
                self._inline_hint_card(
                    "sparkles",
                    "还没有喜欢动态。点击「刷新喜欢」，让 AI 为 TA 找些感兴趣的内容。",
                    "刷新喜欢",
                    self._refresh_likes,
                    enabled=self._ai_busy is None,
                )
            )

        if liked:
            self.feed_layout.addWidget(self._section_header("heart", "我赞过的动态", len(liked), "点过赞的帖子会收录在这里"))
            for post in liked:
                self._add_post_card(post, force_comments=False)
        elif feed:
            self.feed_layout.addWidget(
                self._inline_hint_card(
                    "heart",
                    "还没有赞过的动态。去「动态」里给喜欢的帖子点个赞吧。",
                    "去看看动态",
                    lambda: self._show_tab("posts"),
                )
            )

    def _empty_posts_card(self) -> QFrame:
        action = AppButton("让 TA 发一条", "primary", icon_name="sparkles", icon_tone="onAccent", icon_size=15, height=36)
        action.setEnabled(self._ai_busy is None)
        action.clicked.connect(self._generate_post)
        return self._empty_card(
            "message-square-text",
            "小号还没有动态",
            "点击「让 TA 发一条」，看看小号最近想分享什么。",
            action,
        )

    def _add_post_card(self, post: dict[str, Any], *, force_comments: bool) -> None:
        post_id = str(post.get("id") or "")
        card = _PostCard(
            post,
            self._current,
            avatar_pixmap=self._avatar_pixmap,
            expanded=(post_id in self._expanded),
            force_comments=force_comments,
            ai_busy=bool(self._ai_busy),
        )
        card.like_requested.connect(self._on_like_requested)
        card.reply_requested.connect(self._on_reply_requested)
        card.delete_requested.connect(self._on_delete_post)
        card.toggle_requested.connect(self._on_toggle_comments)
        self.feed_layout.addWidget(card)
        if post_id:
            self._post_widgets[post_id] = card

    # ================================================================== tabs / controls
    def _on_tab_clicked(self, key: str) -> None:
        if key == self._tab:
            self._schedule_scroll("top")
            return
        self._show_tab(key)

    def _show_tab(self, key: str) -> None:
        if key not in ("posts", "threads", "likes"):
            return
        self._tab = key
        self.tab_posts.setChecked(key == "posts")
        self.tab_threads.setChecked(key == "threads")
        self.tab_likes.setChecked(key == "likes")
        self._clear_notice()
        self._update_tab_labels()
        self._render_feed(reset_scroll=True)
        self._update_controls()

    def _select_tab_silently(self, key: str) -> None:
        if key not in ("posts", "threads", "likes"):
            return
        self._tab = key
        self.tab_posts.setChecked(key == "posts")
        self.tab_threads.setChecked(key == "threads")
        self.tab_likes.setChecked(key == "likes")

    def _update_tab_labels(self) -> None:
        post_count = len(self._posts)
        thread_count = len(self._threads)
        liked_count = len(self._liked_posts)
        feed_count = len(self._likes_feed)
        self.tab_posts.setText(f"动态 {post_count}")
        self.tab_threads.setText(f"回复 {thread_count}")
        self.tab_likes.setText(f"喜欢 {liked_count + feed_count}")
        if self._tab == "posts":
            hint = f"共 {post_count} 条动态" if post_count else "还没有动态"
        elif self._tab == "threads":
            hint = f"{thread_count} 条动态有回复" if thread_count else "还没有带回复的动态"
        else:
            hint = f"我赞过 {liked_count} 条 · 喜欢动态 {feed_count} 条"
        self.tab_hint.setText(hint)

    def _update_controls(self) -> None:
        has_char = bool(self._current and self._characters)
        busy = self._ai_busy
        busy_any = busy is not None

        self.post_btn.setEnabled(has_char and not busy_any)
        if busy == "post":
            self.post_btn.setText("正在生成…")
            self.post_btn.set_theme_icon("loader-circle", "secondary", 15)
        else:
            self.post_btn.setText("让 TA 发一条")
            self.post_btn.set_theme_icon("sparkles", "onAccent", 15)

        self.refresh_btn.setEnabled(True)
        self.npc_btn.setEnabled(not busy_any)
        self.avatar_btn.setEnabled(has_char and not busy_any)
        self.avatar_delete_btn.setEnabled(has_char and not busy_any)
        self.char_combo.setEnabled(bool(self._characters) and not busy_any)

        show_likes = has_char and self._tab == "likes" and self.body_stack.currentIndex() == 1
        self.refresh_likes_btn.setVisible(show_likes)
        self.refresh_likes_btn.setEnabled(show_likes and not busy_any)
        if busy == "likes":
            self.refresh_likes_btn.setText("生成中…")
            self.refresh_likes_btn.set_theme_icon("loader-circle", "secondary", 14)
        else:
            self.refresh_likes_btn.setText("刷新喜欢")
            self.refresh_likes_btn.set_theme_icon("heart", "secondary", 14)

        if busy_any:
            self.busy_spinner.start()
            self.busy_label.setText(self._busy_text or "处理中…")
            self.busy_label.setVisible(True)
            self.tab_hint.setVisible(False)
        else:
            self.busy_spinner.stop()
            self.busy_label.setVisible(False)
            self.busy_label.setText("")
            self.tab_hint.setVisible(True)

        for card in list(self._post_widgets.values()):
            try:
                card.set_ai_busy(busy_any)
            except RuntimeError:
                pass

    # ================================================================== notices / toasts / dialogs
    def _toast(self, message: str, kind: str = "success") -> None:
        try:
            show = getattr(self.window_ref, "show_toast", None)
            if callable(show):
                show(message, kind)
        except Exception:
            pass

    def _set_notice(self, message: str, kind: str = "info") -> None:
        text = _clean_message(message)
        styles = {
            "error": ("dangerCard", "circle-alert", "danger"),
            "warning": ("warningCard", "triangle-alert", "warning"),
            "success": ("successCard", "circle-check", "success"),
            "info": ("cardFlat", "info", "secondary"),
        }
        object_name, icon_name, tone = styles.get(kind, styles["info"])
        self._notice_kind = kind
        self.notice.setObjectName(object_name)
        self.notice_icon.set_icon(icon_name, tone)
        self.notice_label.setText(text)
        self.notice_label.setToolTip(text if len(text) > 80 else "")
        _repolish(self.notice)
        self.notice.setVisible(True)
        self._notice_timer.stop()
        if kind != "error":
            self._notice_timer.start(6500)

    def _clear_notice(self) -> None:
        try:
            self._notice_timer.stop()
        except Exception:
            pass
        self._notice_kind = ""
        try:
            self.notice.setVisible(False)
            self.notice_label.setText("")
        except RuntimeError:
            pass

    def _show_info(self, title: str, message: str) -> None:
        try:
            show_info_dialog(self.window_ref, title, message)
        except Exception:
            pass

    def _handle_ai_error(self, title: str, message: str) -> None:
        text = _clean_message(message)
        self._set_notice(text, "error")
        try:
            show_error_dialog(self.window_ref, title, text)
        except Exception:
            pass

    def _open_prompts_page(self) -> None:
        try:
            self.window_ref.show_page("prompts")
        except Exception:
            pass

    def _open_npc_settings(self) -> None:
        try:
            dialog = NpcSettingsDialog(self.window_ref)
        except Exception as exc:
            try:
                show_error_dialog(self.window_ref, "无法打开 NPC 设置", _friendly_message(exc))
            except Exception:
                pass
            return
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        cfg = dialog.saved_config or {}
        selected = cfg.get("selected_npcs") if isinstance(cfg, dict) else None
        count = len(selected) if isinstance(selected, list) else 0
        if count:
            text = f"NPC 设置已保存，已启用 {count} 个 NPC；新生成的动态会按新设定互动。"
        else:
            text = "NPC 设置已保存。当前没有配置 NPC，新动态不会生成 NPC 评论。"
        self._toast("NPC 设置已保存", "success")
        self._set_notice(text, "success")

    # ================================================================== background tasks
    def _guard(self, fn: Callable[[], Any]) -> Callable[[], Any]:
        def run() -> Any:
            try:
                return fn()
            except (ValueError, AIError, forum.AIError, forum.AIUnavailableError) as exc:
                raise _UserFacingError(_friendly_message(exc)) from exc
            except Exception as exc:
                raise _UserFacingError(f"操作失败：{_friendly_message(exc)}") from exc

        return run

    def _start_ai(
        self,
        kind: str,
        message: str,
        fn: Callable[[], Any],
        on_success: Callable[[Any, str], None],
        error_title: str,
    ) -> None:
        if self._ai_busy is not None:
            self._toast("正在处理上一个操作，请稍候", "info")
            return
        character = self._current
        token = self._ai_token
        self._ai_busy = kind
        self._busy_text = message
        self._clear_notice()
        self._update_controls()
        if kind in ("post", "likes"):
            self._render_feed(keep_scroll=True)

        def ok(result: Any) -> None:
            if token != self._ai_token:
                return
            self._clear_ai_busy()
            on_success(result, character)

        def fail(message_text: str) -> None:
            if token != self._ai_token:
                return
            self._clear_ai_busy()
            if kind in ("post", "likes"):
                self._render_feed(keep_scroll=True)
            self._handle_ai_error(error_title, message_text)

        run_task(self, self._guard(fn), ok, fail)

    def _clear_ai_busy(self) -> None:
        self._ai_busy = None
        self._busy_text = ""
        self._update_controls()

    # ================================================================== actions: character / avatar / NPC
    def _on_refresh_clicked(self) -> None:
        ok = self.refresh()
        if ok:
            self._toast("论坛数据已刷新", "success")

    def _on_character_changed(self, index: int) -> None:
        if index < 0:
            return
        name = str(self.char_combo.itemData(index) or "")
        if not name or name == self._current:
            return
        if self._ai_busy is not None:
            # The combo is disabled while busy; keep the UI state consistent.
            self._rebuild_character_combo()
            return
        self._current = name
        self._ai_token += 1
        self._clear_ai_busy()
        self._load_token += 1
        token = self._load_token
        self._expanded.clear()
        self._posts = []
        self._threads = []
        self._liked_posts = []
        self._likes_feed = []
        self._data_error = ""
        self._post_widgets = {}
        self._clear_notice()
        self._feed_loading = True
        self._update_profile(entry=self._char_map.get(name))
        self._update_tab_labels()
        self._render_feed(reset_scroll=True)
        self._update_controls()
        QTimer.singleShot(0, lambda: self._finish_character_switch(token, name))

    def _finish_character_switch(self, token: int, name: str) -> None:
        if token != self._load_token or name != self._current:
            return
        self._feed_loading = False
        self._load_current_data(reset_scroll=True)

    def _change_avatar(self) -> None:
        if self._ai_busy is not None:
            return
        name = self._current
        if not name:
            self._toast("请先创建或选择一个角色", "warning")
            return
        try:
            selected, _filter = QFileDialog.getOpenFileName(
                self.window_ref,
                "选择角色头像",
                str(paths.forum_avatar_dir()),
                "图片文件 (*.png *.jpg *.jpeg *.gif *.webp);;所有文件 (*)",
            )
        except Exception:
            selected = ""
        if not selected:
            return
        self._start_ai(
            "avatar",
            "正在更新头像…",
            lambda: forum.upload_avatar(name, source_path=selected),
            self._on_avatar_changed,
            "更换头像失败",
        )

    def _on_avatar_changed(self, result: Any, character: str) -> None:
        if character != self._current:
            return
        self._invalidate_avatar()
        self.refresh()
        self._toast("头像已更新", "success")

    def _delete_avatar(self) -> None:
        if self._ai_busy is not None:
            return
        name = self._current
        if not name:
            return
        if not confirm(
            self.window_ref,
            "删除头像",
            f"确定删除「{name}」的头像吗？\n\n删除后会显示默认的字母头像，可以随时重新上传。",
            confirm_text="删除头像",
            danger=True,
        ):
            return
        self._start_ai(
            "avatar",
            "正在删除头像…",
            lambda: forum.delete_avatar(name),
            self._on_avatar_deleted,
            "删除头像失败",
        )

    def _on_avatar_deleted(self, result: Any, character: str) -> None:
        if character != self._current:
            return
        self._invalidate_avatar()
        self.refresh()
        self._toast("头像已删除", "success")

    # ================================================================== actions: AI post / likes / reply
    def _generate_post(self) -> None:
        if self._ai_busy is not None:
            return
        name = self._current
        if not name:
            self._toast("请先创建或选择一个角色", "warning")
            return
        self._start_ai(
            "post",
            "正在逛论坛，写一条新动态…",
            lambda: forum.refresh_forum(name),
            self._on_post_generated,
            "生成动态失败",
        )

    def _on_post_generated(self, result: Any, character: str) -> None:
        if character != self._current:
            return
        data = result if isinstance(result, dict) else {}
        if not data.get("has_new_content"):
            message = _clean_message(data.get("message") or "暂时没有新的论坛动态")
            self._set_notice(message, "info")
            if self._tab == "posts":
                self._render_feed(keep_scroll=True)
            self._show_info("暂时没有新动态", message)
            return
        new_post = data.get("post") if isinstance(data.get("post"), dict) else {}
        new_id = str(new_post.get("id") or "")
        if new_id:
            self._expanded.add(new_id)
        self._select_tab_silently("posts")
        self._clear_notice()
        self._load_current_data(reset_scroll=True)
        self._toast("TA 发了一条新动态", "success")

    def _refresh_likes(self) -> None:
        if self._ai_busy is not None:
            return
        name = self._current
        if not name:
            self._toast("请先创建或选择一个角色", "warning")
            return
        self._start_ai(
            "likes",
            "正在为 TA 生成喜欢动态…",
            lambda: forum.refresh_likes_feed(name),
            self._on_likes_refreshed,
            "刷新喜欢失败",
        )

    def _on_likes_refreshed(self, result: Any, character: str) -> None:
        if character != self._current:
            return
        data = result if isinstance(result, dict) else {}
        if not data.get("has_new_content"):
            message = _clean_message(data.get("message") or "暂时没有新的喜欢")
            self._set_notice(message, "info")
            if self._tab == "likes":
                self._render_feed(keep_scroll=True)
            self._show_info("暂时没有新的喜欢", message)
            return
        items = data.get("items") if isinstance(data.get("items"), list) else []
        self._clear_notice()
        self._load_current_data(reset_scroll=True)
        count = len(items)
        self._toast(f"已生成 {count} 条喜欢动态" if count else "喜欢动态已更新", "success")

    def _find_post(self, post_id: str) -> dict[str, Any] | None:
        target = str(post_id)
        for collection in (self._posts, self._threads, self._liked_posts):
            for post in collection:
                if isinstance(post, dict) and str(post.get("id") or "") == target:
                    return post
        return None

    def _on_reply_requested(self, post_id: str, parent_comment_id: Any = None) -> None:
        if self._ai_busy is not None:
            self._toast("正在处理其他操作，请稍候", "info")
            return
        name = self._current
        if not name:
            return
        post = self._find_post(post_id)
        if post is None:
            self._set_notice("这条动态可能已被删除，请刷新后重试。", "warning")
            return
        parent_comment: dict[str, Any] | None = None
        parent_id: str | None = None
        if parent_comment_id:
            parent_id = str(parent_comment_id)
            comments = post.get("comments") if isinstance(post.get("comments"), list) else []
            for comment in comments:
                if isinstance(comment, dict) and str(comment.get("id") or "") == parent_id:
                    parent_comment = comment
                    break
            if parent_comment is None:
                self._set_notice("要回复的评论可能已被删除，请刷新后重试。", "warning")
                return
        try:
            dialog = ReplyDialog(self.window_ref, name, post, parent_comment)
        except Exception as exc:
            try:
                show_error_dialog(self.window_ref, "无法打开回复窗口", _friendly_message(exc))
            except Exception:
                pass
            return
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        text = dialog.text().strip()
        if not text:
            return
        self._clear_notice()

        def done(result: Any, character: str) -> None:
            if character != self._current:
                return
            self._expanded.add(post_id)
            self._clear_notice()
            self._load_current_data(keep_scroll=True, scroll_to_post=post_id)
            self._toast("回复已发布，角色已回应", "success")

        self._start_ai(
            "reply",
            "正在发送回复并等待角色回复…",
            lambda: forum.reply_to_post(name, post_id, text, parent_comment_id=parent_id),
            done,
            "回复失败",
        )

    # ================================================================== actions: like / toggle / delete
    def _apply_like_locally(self, post_id: str, liked: bool, likes: int) -> None:
        target = str(post_id)
        found: dict[str, Any] | None = None
        for collection in (self._posts, self._threads, self._liked_posts):
            for item in collection:
                if isinstance(item, dict) and str(item.get("id") or "") == target:
                    item["liked_by_me"] = bool(liked)
                    item["likes"] = max(0, _to_int(likes, 0))
                    if found is None:
                        found = item
        existing = next(
            (p for p in self._liked_posts if isinstance(p, dict) and str(p.get("id") or "") == target),
            None,
        )
        if liked and existing is None:
            post = next(
                (p for p in self._posts if isinstance(p, dict) and str(p.get("id") or "") == target),
                None,
            ) or found
            if post is not None:
                self._liked_posts.append(post)
                self._liked_posts.sort(
                    key=lambda p: (str(p.get("timestamp") or ""), str(p.get("id") or "")), reverse=True
                )
        elif not liked and existing is not None:
            self._liked_posts = [
                p for p in self._liked_posts if not (isinstance(p, dict) and str(p.get("id") or "") == target)
            ]

    def _on_like_requested(self, post_id: str, desired: bool) -> None:
        name = self._current
        card = self._post_widgets.get(post_id)
        if not name or card is None:
            return
        if getattr(card, "_like_pending", False):
            return
        card.set_like_pending(True)

        def ok(result: Any) -> None:
            if name != self._current:
                return
            data = result if isinstance(result, dict) else {}
            liked = bool(data.get("liked_by_me"))
            likes = max(0, _to_int(data.get("likes"), 0))
            current_card = self._post_widgets.get(post_id)
            if current_card is not None:
                current_card.set_like_pending(False)
                current_card.apply_like_state(liked, likes)
            self._apply_like_locally(post_id, liked, likes)
            self._update_profile_from_data()
            self._update_tab_labels()
            if self._tab == "likes":
                self._render_feed(keep_scroll=True)
                self._update_controls()

        def fail(message: str) -> None:
            if name != self._current:
                return
            current_card = self._post_widgets.get(post_id)
            if current_card is not None:
                current_card.set_like_pending(False)
            text = _clean_message(message)
            self._set_notice(f"点赞失败：{text}", "error")
            self._toast("点赞失败", "error")

        run_task(
            self,
            self._guard(lambda: forum.toggle_like_forum_post(name, post_id, like_state=desired)),
            ok,
            fail,
        )

    def _on_toggle_comments(self, post_id: str) -> None:
        card = self._post_widgets.get(post_id)
        if card is None:
            return
        if post_id in self._expanded:
            self._expanded.discard(post_id)
            card.set_expanded(False)
        else:
            self._expanded.add(post_id)
            card.set_expanded(True)

    def _on_delete_post(self, post_id: str) -> None:
        name = self._current
        if not name or post_id in self._pending_deletes:
            return
        post = self._find_post(post_id)
        excerpt = _excerpt(post.get("content") if post else "", MAX_POST_EXCERPT)
        message = "确定删除这条动态吗？删除后不可恢复，下面的评论也会一并删除。"
        if excerpt:
            message = f"确定删除这条动态吗？\n\n「{excerpt}」\n\n删除后不可恢复，下面的评论也会一并删除。"
        if not confirm(self.window_ref, "删除动态", message, confirm_text="删除", danger=True):
            return
        card = self._post_widgets.get(post_id)
        if card is not None:
            card.set_delete_pending(True)
        self._pending_deletes.add(post_id)

        def ok(result: Any) -> None:
            self._pending_deletes.discard(post_id)
            if name != self._current:
                return
            self._expanded.discard(post_id)
            self._clear_notice()
            self._load_current_data(keep_scroll=True)
            self._toast("动态已删除", "success")

        def fail(message_text: str) -> None:
            self._pending_deletes.discard(post_id)
            if name != self._current:
                return
            current_card = self._post_widgets.get(post_id)
            if current_card is not None:
                current_card.set_delete_pending(False)
            text = _clean_message(message_text)
            self._set_notice(f"删除失败：{text}", "error")
            self._toast("删除失败", "error")

        run_task(self, self._guard(lambda: forum.delete_forum_post(name, post_id)), ok, fail)

    def _on_delete_feed_item(self, item_id: str) -> None:
        name = self._current
        if not name:
            return
        item = next(
            (entry for entry in self._likes_feed if isinstance(entry, dict) and str(entry.get("id") or "") == str(item_id)),
            None,
        )
        author = str(item.get("author") or "博主") if item else ""
        excerpt = _excerpt(item.get("content") if item else "", 50)
        message = "确定移除这条喜欢内容吗？"
        if excerpt:
            message = f"确定移除这条喜欢内容吗？\n\n{author}：{excerpt}"
        if not confirm(self.window_ref, "移除喜欢内容", message, confirm_text="移除", danger=True):
            return

        def ok(result: Any) -> None:
            if name != self._current:
                return
            self._clear_notice()
            self._load_current_data(keep_scroll=True)
            self._toast("已移除该喜欢内容", "success")

        def fail(message_text: str) -> None:
            if name != self._current:
                return
            text = _clean_message(message_text)
            self._set_notice(f"移除失败：{text}", "error")
            self._toast("移除失败", "error")

        run_task(self, self._guard(lambda: forum.delete_likes_feed_item(name, item_id)), ok, fail)

    # ================================================================== responsive / theme / empty state
    def _render_no_prompts(self) -> None:
        clear_layout(self._no_prompt_layout)
        self._no_prompt_layout.addStretch(1)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        card = QFrame()
        card.setObjectName("card")
        card.setMaximumWidth(640)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(10, 8, 10, 8)
        card_layout.setSpacing(0)
        if self._chars_error:
            button = AppButton("重新加载", "primary", icon_name="refresh-cw", icon_tone="onAccent", height=38)
            button.clicked.connect(self._on_refresh_clicked)
            state = self._centered_state(
                "circle-alert",
                "读取角色失败",
                f"{self._chars_error}\n请检查数据目录后重试，或点击「重新加载」。",
                button,
            )
        else:
            button = AppButton("去创建提示词", "primary", icon_name="plus", icon_tone="onAccent", height=38)
            button.clicked.connect(self._open_prompts_page)
            state = EmptyState(
                "sparkles",
                "还没有可用的角色",
                "先创建一个提示词角色，再回来看看 TA 的小号动态。",
                action=button,
            )
        card_layout.addWidget(state)
        row.addWidget(card, 10)
        row.addStretch(1)
        self._no_prompt_layout.addLayout(row)
        self._no_prompt_layout.addStretch(2)

    def _on_theme_changed(self) -> None:
        self._apply_page_style()
        if self._characters and self.body_stack.currentIndex() == 1:
            if self._data_error:
                self._update_profile()
            else:
                self._update_profile_from_data()
            self._render_feed(keep_scroll=True)
        else:
            self._render_no_prompts()
        self._update_controls()


__all__ = ["ForumPage", "ReplyDialog", "NpcSettingsDialog"]
