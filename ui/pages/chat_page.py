# -*- coding: utf-8 -*-
"""ChatGPT-style page: in-app test conversations and WeChat transcript viewer."""
from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImageReader,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app import ai, contexts, imagegen, prompts, store, workspace_agent, workspaces
from app.config_store import load_config
from ui.dialogs import BaseDialog, alert, confirm, error, info
from ui.icons import IconLabel, logo_pixmap
from ui.theme import theme
from ui.widgets import (
    AppButton,
    Avatar,
    IconButton,
    LogoMark,
    ScrollPage,
    clear_layout,
    elide_text,
    hline,
    make_label,
)
from ui.workers import StreamThread, run_task
from ui.workspace_dialog import WorkspaceDialog


def _fit_wrapped_label(label: QLabel, text: str, max_width: int, *, auto_width: bool = False) -> None:
    """Give wrap labels an explicit width+height.

    QLabel's heightForWidth inside a QScrollArea could otherwise make the
    content's minimumSizeHint larger than the laid-out rows (leaving a large
    blank area below the last message).  Measuring at a fixed width keeps the
    layout deterministic for both short chats and long transcripts.
    """
    font = QFont(label.font())
    font.setPixelSize(15)
    label.setFont(font)
    label.setText(text)
    label.setWordWrap(True)
    fm = QFontMetrics(font)
    if auto_width:
        natural = 0
        for line in text.split("\n"):
            natural = max(natural, fm.horizontalAdvance(line))
        width = max(36, min(max_width, natural + 4))
    else:
        width = max_width
    label.setFixedWidth(width)
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    height = label.heightForWidth(width)
    if height <= 0:
        height = fm.boundingRect(QRect(0, 0, width, 100000), int(Qt.TextFlag.TextWordWrap), text).height()
    label.setFixedHeight(max(20, height + 2))


def _refit_wrapped_label(label: QLabel, text: str, width: int) -> None:
    label.setText(text)
    height = label.heightForWidth(width)
    if height <= 0:
        fm = QFontMetrics(label.font())
        height = fm.boundingRect(QRect(0, 0, width, 100000), int(Qt.TextFlag.TextWordWrap), text).height()
    label.setFixedHeight(max(20, height + 2))


class RoundedImagePreview(QWidget):
    """Rounded-corner preview of a generated workspace image (2K PNG scaled down)."""

    def __init__(self, parent: QWidget | None = None, *, radius: int = 14) -> None:
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._source_size = QSize()
        self._radius = radius
        self.setObjectName("imagePreview")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    @property
    def source_size(self) -> QSize:
        return QSize(self._source_size)

    @property
    def preview_pixmap(self) -> QPixmap:
        return self._pixmap

    def set_image_path(self, path: Path | str, *, max_width: int = 520, max_height: int = 360) -> bool:
        """Load (scaled) from *path*; returns False for a missing/corrupt image."""
        try:
            if not Path(path).is_file():
                return False
            reader = QImageReader(str(path))
            reader.setAutoTransform(True)
            origin = reader.size()
            if not origin.isValid() or origin.width() <= 0 or origin.height() <= 0:
                return False
            scale = min(max_width / origin.width(), max_height / origin.height(), 1.0)
            target_w = max(1, int(round(origin.width() * scale)))
            target_h = max(1, int(round(origin.height() * scale)))
            if scale < 1.0:
                reader.setScaledSize(QSize(target_w, target_h))
            image = reader.read()
            if image.isNull():
                return False
            pixmap = QPixmap.fromImage(image)
            if pixmap.isNull():
                return False
            if pixmap.width() != target_w or pixmap.height() != target_h:
                pixmap = pixmap.scaled(
                    target_w,
                    target_h,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            self._pixmap = pixmap
            self._source_size = origin
            self.setFixedSize(pixmap.size())
            self.updateGeometry()
            self.update()
            return True
        except Exception:
            return False

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            rect = QRectF(self.rect())
            path = QPainterPath()
            path.addRoundedRect(rect, self._radius, self._radius)
            painter.fillPath(path, QColor(theme.c("bg_elevated")))
            painter.setClipPath(path)
            if not self._pixmap.isNull():
                painter.drawPixmap(0, 0, self._pixmap)
            painter.setClipping(False)
            pen = QPen(QColor(theme.c("border")))
            pen.setWidthF(1.0)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), self._radius, self._radius)
        finally:
            painter.end()


class ComposerEdit(QTextEdit):
    submitted = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("composerEdit")
        self.setPlaceholderText("输入消息…")
        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMinimumHeight(40)
        self.setMaximumHeight(150)
        self.document().setDocumentMargin(2)
        self.document().contentsChanged.connect(self._adjust_height)
        self._adjust_height()

    def _adjust_height(self) -> None:
        height = int(self.document().size().height()) + 22
        height = max(40, min(150, height))
        if self.height() != height:
            self.setFixedHeight(height)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            event.accept()
            self.submitted.emit()
            return
        super().keyPressEvent(event)


class ContextEditorDialog(BaseDialog):
    """Structured editor for a WeChat context (user/assistant messages)."""

    def __init__(self, parent: QWidget, user: str, entries: list[dict[str, Any]], is_group: bool = False) -> None:
        super().__init__(parent, f"编辑上下文 · {user}", width=720)
        self.entries = [dict(e) for e in entries if isinstance(e, dict)]
        self.result_entries: list[dict[str, Any]] = []
        self._rows: list[dict[str, Any]] = []
        self._error_label = make_label("", "errorText", wrap=True)
        self._error_label.setVisible(False)
        hint = (
            "群聊消息开头的 [群聊消息-来自群'…'-发送者:…]: 前缀用于区分群聊和发送者，请保留并只修改冒号后的正文；"
            "修改后会合并连续的同角色消息，保存前 Bot 必须处于停止状态。"
            if is_group
            else "修改后会合并连续的同角色消息，保存前 Bot 必须处于停止状态。"
        )
        self.body_layout.addWidget(make_label(hint, "dialogBody", wrap=True))
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setMinimumHeight(320)
        self.scroll.setMaximumHeight(430)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # The scroll viewport lives in a translucent frameless dialog and would
        # otherwise use the platform's dark palette background; paint it with
        # the dialog surface explicitly.
        from PySide6.QtGui import QColor, QPalette

        palette = self.scroll.viewport().palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(theme.c("bg_elevated")))
        palette.setColor(QPalette.ColorRole.Base, QColor(theme.c("bg_elevated")))
        self.scroll.viewport().setPalette(palette)
        self.scroll.viewport().setAutoFillBackground(True)
        self._rows_host = QWidget()
        self._rows_host.setObjectName("dialogRowsHost")
        self._rows_host.setStyleSheet("QWidget#dialogRowsHost { background: transparent; }")
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(4, 4, 8, 4)
        self._rows_layout.setSpacing(10)
        self._rows_layout.addStretch(1)
        self.scroll.setWidget(self._rows_host)
        self.body_layout.addWidget(self.scroll)
        self.add_user_button = AppButton("添加用户消息", "secondary", icon_name="plus", height=34)
        self.add_user_button.clicked.connect(lambda: self._add_row("user", ""))
        self.add_ai_button = AppButton("添加角色回复", "secondary", icon_name="plus", height=34)
        self.add_ai_button.clicked.connect(lambda: self._add_row("assistant", ""))
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.add_user_button)
        row.addWidget(self.add_ai_button)
        row.addStretch(1)
        self.body_layout.addLayout(row)
        self.body_layout.addWidget(self._error_label)
        cancel = AppButton("取消", "secondary", height=36)
        cancel.clicked.connect(self.reject)
        self.add_footer_button(cancel)
        save = AppButton("保存上下文", "primary", height=36)
        save.clicked.connect(self._save)
        self.add_footer_button(save)
        self.resize(780, 680)
        for entry in self.entries:
            self._add_row(str(entry.get("role", "user")), str(entry.get("content", "")))
        if not self.entries:
            self._add_row("user", "")

    def _add_row(self, role: str, content: str) -> None:
        card = QFrame()
        card.setObjectName("sectionCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        role_combo = QComboBox()
        role_combo.addItem("用户消息", "user")
        role_combo.addItem("角色回复", "assistant")
        role_combo.setCurrentIndex(0 if role != "assistant" else 1)
        role_combo.setFixedWidth(130)
        top.addWidget(role_combo)
        top.addStretch(1)
        delete_btn = IconButton("trash-2", "删除这条消息", tone="danger")
        top.addWidget(delete_btn)
        layout.addLayout(top)
        edit = QTextEdit()
        edit.setObjectName("codeEditor")
        edit.setAcceptRichText(False)
        edit.setPlainText(content)
        edit.setMinimumHeight(78)
        edit.setMaximumHeight(140)
        layout.addWidget(edit)
        row_data = {"card": card, "role": role_combo, "edit": edit, "delete": delete_btn}
        self._rows.append(row_data)
        delete_btn.clicked.connect(lambda _=False, data=row_data: self._remove_row(data))
        # Insert before the trailing stretch.
        self._rows_layout.insertWidget(self._rows_layout.count() - 1, card)

    def _remove_row(self, data: dict[str, Any]) -> None:
        if data in self._rows:
            self._rows.remove(data)
        data["card"].setParent(None)
        data["card"].deleteLater()

    def _save(self) -> None:
        entries: list[dict[str, Any]] = []
        for row in self._rows:
            role = row["role"].currentData() or "user"
            content = row["edit"].toPlainText().strip()
            if not content:
                continue
            entries.append({"role": role, "content": content})
        if not entries:
            self._show_error("至少保留一条非空消息。")
            return
        try:
            self.result_entries = contexts.normalize_context(entries)
        except Exception as exc:
            self._show_error(str(exc))
            return
        self.accept()

    def _show_error(self, message: str) -> None:
        self._error_label.setText(message)
        self._error_label.setVisible(True)


class ChatPage(QWidget):
    def __init__(self, window: Any) -> None:
        super().__init__(window)
        self.window_ref = window
        self._mode = "test"  # test | wechat
        self._current_session_id: str | None = None
        self._current_prompt: str = ""
        self._messages: list[dict[str, Any]] = []
        self._wechat_user: str | None = None
        self._wechat_data: dict[str, Any] | None = None
        self._stream_thread: StreamThread | None = None
        self._streaming = False
        self._cancel_requested = False
        self._stream_label: QLabel | None = None
        self._stream_text = ""
        self._stream_error = False
        # Workspace AI work mode / image generation (test chat only; blocking
        # background task; both share the _working busy/guard state).
        self._working = False
        self._work_kind = "work"  # work | image (for guard/busy copy)
        self._work_session_id: str | None = None
        self._work_row: QWidget | None = None
        self._work_thread: Any = None
        self._image_session_id: str | None = None
        self._image_row: QWidget | None = None
        self._image_thread: Any = None
        self._prompt_names: list[str] = []
        self._build_ui()
        self._connect_theme()
        self.refresh_prompts(initial=True)
        self._restore_last_session()

    # ------------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header
        header = QWidget()
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(32, 20, 28, 12)
        header_layout.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        self.header_title = make_label("对话", "pageTitle")
        self.header_sub = make_label("在本机测试角色与模型，不会发送到微信", "pageSubtitle")
        title_col.addWidget(self.header_title)
        title_col.addWidget(self.header_sub)
        header_layout.addLayout(title_col, 1)

        # Workspace button (both test and WeChat modes).
        self.workspace_btn = AppButton("工作区", "secondary", icon_name="folder-open", height=34)
        self.workspace_btn.setToolTip("查看当前聊天的专属工作区（AI 只能读写该文件夹内的文件）")
        self.workspace_btn.clicked.connect(self._open_workspace)
        header_layout.addWidget(self.workspace_btn)

        # Test-mode controls
        self.test_controls = QWidget()
        test_layout = QHBoxLayout(self.test_controls)
        test_layout.setContentsMargins(0, 0, 0, 0)
        test_layout.setSpacing(8)
        self.prompt_label = make_label("角色", "hint")
        test_layout.addWidget(self.prompt_label)
        self.prompt_combo = QComboBox()
        self.prompt_combo.setMinimumWidth(148)
        self.prompt_combo.setMaximumWidth(220)
        self.prompt_combo.setToolTip("选择一个提示词角色作为本次对话的人设")
        self.prompt_combo.currentIndexChanged.connect(self._on_prompt_changed)
        test_layout.addWidget(self.prompt_combo)
        self.new_chat_btn = AppButton("新对话", "secondary", icon_name="square-pen", height=34)
        self.new_chat_btn.clicked.connect(self.window_ref.new_chat)
        test_layout.addWidget(self.new_chat_btn)
        self.delete_session_btn = IconButton("trash-2", "删除当前对话", tone="secondary")
        self.delete_session_btn.clicked.connect(self._delete_current_session)
        test_layout.addWidget(self.delete_session_btn)
        header_layout.addWidget(self.test_controls)

        # WeChat-mode controls
        self.wechat_controls = QWidget()
        wechat_layout = QHBoxLayout(self.wechat_controls)
        wechat_layout.setContentsMargins(0, 0, 0, 0)
        wechat_layout.setSpacing(8)
        self.edit_ctx_btn = AppButton("编辑上下文", "secondary", icon_name="square-pen", height=34)
        self.edit_ctx_btn.clicked.connect(self._edit_context)
        wechat_layout.addWidget(self.edit_ctx_btn)
        self.refresh_ctx_btn = IconButton("refresh-cw", "刷新聊天记录", tone="secondary")
        self.refresh_ctx_btn.clicked.connect(self._reload_wechat)
        wechat_layout.addWidget(self.refresh_ctx_btn)
        self.new_chat_from_wechat_btn = AppButton("新对话", "primary", icon_name="square-pen", height=34)
        self.new_chat_from_wechat_btn.clicked.connect(self.window_ref.new_chat)
        wechat_layout.addWidget(self.new_chat_from_wechat_btn)
        header_layout.addWidget(self.wechat_controls)
        self.wechat_controls.setVisible(False)
        root.addWidget(header)

        # Body: empty state / scroll area
        self.body_stack = QStackedWidget()
        self.body_stack.setContentsMargins(0, 0, 0, 0)
        self.empty_page = self._build_empty_state()
        self.body_stack.addWidget(self.empty_page)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("chatScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_content = QWidget()
        self.scroll_content.setObjectName("chatScrollContent")
        self.scroll_layout = QVBoxLayout(self.scroll_content)
        self.scroll_layout.setContentsMargins(28, 10, 28, 24)
        self.scroll_layout.setSpacing(18)
        self.scroll_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.scroll_content)
        self.body_stack.addWidget(self.scroll)
        root.addWidget(self.body_stack, 1)

        # WeChat info bar + composer
        self.wechat_bar = QFrame()
        self.wechat_bar.setObjectName("composerDisabled")
        wb_layout = QHBoxLayout(self.wechat_bar)
        wb_layout.setContentsMargins(14, 10, 12, 10)
        wb_layout.setSpacing(9)
        wb_layout.addWidget(IconLabel("history", "secondary", 16))
        self.wechat_bar_label = make_label("", "hint", wrap=True)
        wb_layout.addWidget(self.wechat_bar_label, 1)
        self.wechat_clear_btn = AppButton("清空上下文", "danger", icon_name="trash-2", height=32)
        self.wechat_clear_btn.clicked.connect(self._clear_context)
        wb_layout.addWidget(self.wechat_clear_btn)
        self.wechat_bar_wrap = QWidget()
        wb_wrap_layout = QHBoxLayout(self.wechat_bar_wrap)
        wb_wrap_layout.setContentsMargins(28, 0, 28, 22)
        wb_wrap_layout.addStretch(1)
        self.wechat_bar.setMinimumWidth(620)
        self.wechat_bar.setMaximumWidth(840)
        wb_wrap_layout.addWidget(self.wechat_bar, 1)
        wb_wrap_layout.addStretch(1)
        self.wechat_bar_wrap.setVisible(False)
        root.addWidget(self.wechat_bar_wrap)

        self.composer_wrap = QWidget()
        composer_wrap_layout = QHBoxLayout(self.composer_wrap)
        composer_wrap_layout.setContentsMargins(28, 0, 28, 22)
        composer_wrap_layout.addStretch(1)
        self.composer = QFrame()
        self.composer.setObjectName("composer")
        self.composer.setMaximumWidth(800)
        composer_layout = QVBoxLayout(self.composer)
        composer_layout.setContentsMargins(14, 8, 10, 8)
        composer_layout.setSpacing(2)
        self.composer_edit = ComposerEdit()
        self.composer_edit.submitted.connect(self._send)
        composer_layout.addWidget(self.composer_edit)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(4, 0, 0, 0)
        bottom.setSpacing(6)
        self.composer_hint = make_label("Enter 发送 · Shift+Enter 换行", "hint")
        bottom.addWidget(self.composer_hint)
        bottom.addStretch(1)
        self.send_btn = AppButton("", "primary", object_name="sendButton", height=36)
        self.send_btn.setFixedSize(36, 36)
        self.send_btn.setIconSize(QSize(17, 17))
        self.send_btn.set_theme_icon("arrow-up", "onAccent", 17)
        self.send_btn.setToolTip("发送 (Enter)")
        self.send_btn.clicked.connect(self._send)
        bottom.addWidget(self.send_btn)
        composer_layout.addLayout(bottom)
        composer_wrap_layout.addWidget(self.composer, 1)
        composer_wrap_layout.addStretch(1)
        root.addWidget(self.composer_wrap)

    def _build_empty_state(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(32, 20, 32, 24)
        layout.addStretch(1)
        center = QWidget()
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(10)
        center_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_logo = LogoMark(56)
        center_layout.addWidget(self.empty_logo, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty_title = make_label("有什么可以帮你的？", "emptyTitle", alignment=Qt.AlignmentFlag.AlignHCenter)
        center_layout.addWidget(self.empty_title)
        self.empty_desc = make_label("先在这里试聊角色和模型，确认效果满意后再开启微信自动回复。", "emptyDesc", wrap=True, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.empty_desc.setMaximumWidth(460)
        center_layout.addWidget(self.empty_desc)
        center_layout.addSpacing(8)
        self.suggestion_host = QWidget()
        self.suggestion_layout = QGridLayout(self.suggestion_host)
        self.suggestion_layout.setContentsMargins(0, 0, 0, 0)
        self.suggestion_layout.setHorizontalSpacing(8)
        self.suggestion_layout.setVerticalSpacing(8)
        suggestions = [
            ("以角色的口吻跟我打个招呼", "以角色的口吻跟我打个招呼"),
            ("今天过得怎么样？", "今天过得怎么样？"),
            ("帮我写一段自然的朋友圈文案", "帮我写一段自然的朋友圈文案"),
            ("用两句话介绍你自己", "用两句话介绍你自己"),
        ]
        for idx, (label, prompt_text) in enumerate(suggestions):
            btn = AppButton(label, "chip", height=36)
            btn.clicked.connect(lambda _=False, text=prompt_text: self._use_suggestion(text))
            self.suggestion_layout.addWidget(btn, idx // 2, idx % 2)
        self.suggestion_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        center_layout.addWidget(self.suggestion_host, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty_workspace_hint = make_label(
            "也可以发 /工作 帮我做一份周报并发给我，让 AI 在专属工作区里干活。",
            "hint",
            wrap=True,
            alignment=Qt.AlignmentFlag.AlignHCenter,
        )
        self.empty_workspace_hint.setMaximumWidth(520)
        center_layout.addWidget(self.empty_workspace_hint, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty_image_hint = make_label(
            "需要图片？发 /画图 一只橘猫在窗台上睡觉，让本地 ComfyUI 生成 2K 图片。",
            "hint",
            alignment=Qt.AlignmentFlag.AlignHCenter,
        )
        self.empty_image_hint.setMaximumWidth(560)
        center_layout.addWidget(self.empty_image_hint, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty_banner = QFrame()
        self.empty_banner.setObjectName("warningCard")
        banner_layout = QHBoxLayout(self.empty_banner)
        banner_layout.setContentsMargins(12, 8, 12, 8)
        banner_layout.setSpacing(8)
        banner_layout.addWidget(IconLabel("info", "warning", 15))
        self.empty_banner_label = make_label("", "hint", wrap=True)
        banner_layout.addWidget(self.empty_banner_label, 1)
        self.empty_banner.setMaximumWidth(520)
        center_layout.addSpacing(4)
        center_layout.addWidget(self.empty_banner, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(center)
        layout.addStretch(2)
        return host

    # ------------------------------------------------------------------ theme
    def _connect_theme(self) -> None:
        theme.changed.connect(self._refresh_theme)

    def _refresh_theme(self) -> None:
        self.empty_logo.setPixmap(logo_pixmap(56))
        if self._streaming or self._working:
            # Do not tear down a streaming/work bubble while it is being updated.
            return
        # Message bubbles are rebuilt using the current palette when reloaded.
        if self._mode == "wechat":
            self._reload_wechat(keep_scroll=True)
        elif self._messages:
            self._render_messages()

    # ------------------------------------------------------------------ prompts
    def refresh_prompts(self, initial: bool = False) -> None:
        names = prompts.list_prompt_names()
        self._prompt_names = names
        previous = self._current_prompt
        cfg = load_config()
        if not previous:
            previous = store.load_ui_settings().get("last_prompt", "") or cfg.get("last_prompt", "")
        if not previous:
            # Prefer the prompt already assigned to the first listened chat.
            for item in cfg.get("LISTEN_LIST", []):
                if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[1]) in names:
                    previous = str(item[1])
                    break
        self.prompt_combo.blockSignals(True)
        self.prompt_combo.clear()
        for name in names:
            self.prompt_combo.addItem(name, name)
        if not names:
            self.prompt_combo.addItem("暂无提示词", "")
        if previous and previous in names:
            idx = names.index(previous)
            self.prompt_combo.setCurrentIndex(idx)
            self._current_prompt = previous
        elif names:
            self.prompt_combo.setCurrentIndex(0)
            self._current_prompt = names[0]
        else:
            self._current_prompt = ""
        self.prompt_combo.blockSignals(False)
        self._update_composer_state()

    def _on_prompt_changed(self, index: int) -> None:
        if index < 0:
            return
        value = self.prompt_combo.itemData(index) or ""
        self._current_prompt = str(value)
        if self._streaming or self._working:
            return
        store.save_ui_settings({"last_prompt": self._current_prompt})
        if self._current_session_id:
            store.update_session(self._current_session_id, {"prompt_name": self._current_prompt})
        self._update_placeholder()

    def _update_placeholder(self) -> None:
        if self._current_prompt:
            self.composer_edit.setPlaceholderText(f"给「{self._current_prompt}」发消息…")
        else:
            self.composer_edit.setPlaceholderText("请先创建提示词角色…")

    def _update_composer_state(self) -> None:
        has_prompt = bool(self._current_prompt)
        busy = self._streaming or self._working
        self.composer_edit.setEnabled(has_prompt and not busy)
        if not busy:
            self.send_btn.setEnabled(has_prompt)
        self.delete_session_btn.setVisible(bool(self._current_session_id) and self._mode == "test" and not busy)
        self._update_placeholder()
        if has_prompt:
            self.empty_banner.setVisible(False)
        else:
            self.empty_banner_label.setText("还没有提示词。请先到左侧「提示词」中创建一个角色，再回来试聊。")
            self.empty_banner.setVisible(True)

    # ------------------------------------------------------------------ session routing
    def _restore_last_session(self) -> None:
        settings = store.load_ui_settings()
        session_id = settings.get("last_session_id", "")
        if session_id:
            session = store.get_session(session_id)
            if session:
                self.open_session(session_id, notify=False)
                return
        self._enter_new_chat(notify=False)

    def _busy_action(self) -> tuple[str, str]:
        """(title, action noun) for guards while a background task is running."""
        if self._work_kind == "image":
            return "正在画图", "画图"
        return "正在执行工作区任务", "工作区任务"

    def new_session(self) -> None:
        if self._streaming:
            info(self.window_ref, "正在生成", "请先等待当前回复完成，或点击停止按钮。")
            return
        if self._working:
            title, action = self._busy_action()
            info(self.window_ref, title, f"请先等待{action}完成，再开始新对话。")
            return
        self._enter_new_chat(notify=True)

    def _enter_new_chat(self, notify: bool = True) -> None:
        self._mode = "test"
        self._current_session_id = None
        self._messages = []
        self._wechat_user = None
        self._wechat_data = None
        store.save_ui_settings({"last_session_id": ""})
        self._apply_mode_ui()
        self._render_messages()
        self._update_composer_state()
        if notify:
            self.window_ref.set_recent_active(None, None)
            self.composer_edit.setFocus()

    def open_session(self, session_id: str, notify: bool = True) -> None:
        if self._streaming and notify:
            info(self.window_ref, "正在生成", "请先等待当前回复完成，或点击停止按钮。")
            return
        if self._working and notify:
            title, action = self._busy_action()
            info(self.window_ref, title, f"请先等待{action}完成，再切换对话。")
            return
        session = store.get_session(session_id)
        if not session:
            self.window_ref.show_toast("这个对话已经不存在了", "warning")
            return
        self._mode = "test"
        self._current_session_id = session_id
        self._messages = list(session.get("messages", []))
        self._wechat_user = None
        self._wechat_data = None
        prompt_name = session.get("prompt_name") or self._current_prompt
        if prompt_name and prompt_name in self._prompt_names:
            self._current_prompt = prompt_name
            self.prompt_combo.blockSignals(True)
            idx = self._prompt_names.index(prompt_name)
            self.prompt_combo.setCurrentIndex(idx)
            self.prompt_combo.blockSignals(False)
        store.save_ui_settings({"last_session_id": session_id, "last_prompt": self._current_prompt})
        self._apply_mode_ui()
        self._render_messages()
        self._update_composer_state()
        if notify:
            self.window_ref.set_recent_active("test", session_id)

    def open_wechat(self, user: str, notify: bool = True) -> None:
        if self._streaming and notify:
            info(self.window_ref, "正在生成", "请先等待当前回复完成，或点击停止按钮。")
            return
        if self._working and notify:
            title, action = self._busy_action()
            info(self.window_ref, title, f"请先等待{action}完成，再查看微信会话。")
            return
        self._mode = "wechat"
        self._wechat_user = user
        try:
            self._wechat_chat_type = contexts.get_chat_type(user)
        except Exception:
            self._wechat_chat_type = "friend"
        self._apply_mode_ui()
        self._reload_wechat(notify=notify)

    def _apply_mode_ui(self) -> None:
        is_wechat = self._mode == "wechat"
        self.test_controls.setVisible(not is_wechat)
        self.wechat_controls.setVisible(is_wechat)
        self.composer_wrap.setVisible(not is_wechat)
        self.wechat_bar_wrap.setVisible(is_wechat)
        if is_wechat:
            user = self._wechat_user or ""
            is_group = getattr(self, "_wechat_chat_type", "friend") == "group"
            kind = "群聊" if is_group else "私聊"
            self.workspace_btn.setToolTip("查看该微信聊天的专属工作区（AI 只能读写该文件夹内的文件）")
            self.header_title.setText(user or "微信会话")
            self.header_sub.setText(f"微信{kind} · 来源微信真实记录 · 只读")
            self.delete_session_btn.setVisible(False)
            self.wechat_bar_label.setText(
                f"这是 Bot 与「{user}」的微信{kind}上下文。停止 Bot 后可以编辑或清空。"
            )
        else:
            self.delete_session_btn.setVisible(True)
            self.workspace_btn.setToolTip("查看当前测试对话的专属工作区（AI 只能读写该文件夹内的文件）")
            self.header_title.setText("对话")
            self.header_sub.setText("在本机测试角色与模型，不会发送到微信")
            self.wechat_bar_wrap.setVisible(False)

    # ------------------------------------------------------------------ rendering
    def _clear_messages(self) -> None:
        while self.scroll_layout.count() > 0:
            item = self.scroll_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout() is not None:
                clear_layout(item.layout())

    def _messages_container(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)
        return host

    def _add_row_widget(self, widget: QWidget) -> None:
        self.scroll_layout.addWidget(widget)

    def _render_messages(self) -> None:
        self._clear_messages()
        if self._mode == "wechat":
            self._render_wechat_messages()
        else:
            self._render_test_messages()
        self._update_empty_visibility()
        # Large transcript layouts need an explicit activation when added while
        # the page/scroll area was hidden; otherwise the rows can remain
        # unlaid-out until a later resize.
        self.scroll_layout.activate()
        self.scroll_content.adjustSize()
        self.scroll_content.updateGeometry()
        QTimer.singleShot(0, self._scroll_to_bottom)
        QTimer.singleShot(90, self._scroll_to_bottom)

    def _update_empty_visibility(self) -> None:
        if self._mode == "test":
            has_messages = bool(self._messages)
            self.body_stack.setCurrentIndex(1 if has_messages else 0)
            self.empty_title.setText("有什么可以帮你的？")
            self.empty_desc.setText("先在这里试聊角色和模型，确认效果满意后再开启微信自动回复。")
            self.suggestion_host.setVisible(True)
        else:
            self.body_stack.setCurrentIndex(1)

    def _render_test_messages(self) -> None:
        for message in self._messages:
            role = message.get("role")
            content = str(message.get("content", ""))
            is_error = bool(message.get("error"))
            if role == "user":
                self._add_row_widget(self._make_user_row(content))
            elif role == "assistant":
                self._add_row_widget(
                    self._make_assistant_row(
                        content,
                        is_error=is_error,
                        image=str(message.get("image") or ""),
                        session_id=self._current_session_id,
                    )
                )

    def _make_user_row(self, text: str, time_text: str = "", sender_label: str = "") -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addStretch(1)
        col_wrap = QVBoxLayout()
        col_wrap.setContentsMargins(0, 0, 0, 0)
        col_wrap.setSpacing(3)
        bubble = QFrame()
        bubble.setObjectName("userBubble")
        bubble_layout = QVBoxLayout(bubble)
        bubble_layout.setContentsMargins(16, 10, 16, 10)
        bubble_layout.setSpacing(4)
        label = make_label(text, "bubbleUserText", wrap=True, selectable=True)
        label.setObjectName("bubbleUserText")
        _fit_wrapped_label(label, text, 580, auto_width=True)
        bubble_layout.addWidget(label)
        col_wrap.addWidget(bubble, 0, Qt.AlignmentFlag.AlignRight)
        meta_parts = [part for part in (sender_label.strip(), time_text.strip()) if part]
        if meta_parts:
            meta = make_label(" · ".join(meta_parts), "bubbleMeta")
            meta.setAlignment(Qt.AlignmentFlag.AlignRight)
            meta.setContentsMargins(0, 0, 3, 0)
            col_wrap.addWidget(meta, 0, Qt.AlignmentFlag.AlignRight)
        layout.addLayout(col_wrap)
        return row

    def _make_assistant_row(
        self,
        text: str,
        *,
        is_error: bool = False,
        time_text: str = "",
        streaming: bool = False,
        image: str = "",
        session_id: str | None = None,
    ) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(11)
        avatar = LogoMark(28)
        layout.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        name = make_label("WeChatBot", "cardSubtitle")
        col.addWidget(name)
        if is_error:
            card = QFrame()
            card.setObjectName("dangerCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(13, 10, 13, 10)
            label = make_label(text, "dialogBody", wrap=True, selectable=True)
            label.setObjectName("dialogBody")
            _fit_wrapped_label(label, text, 600, auto_width=True)
            card_layout.addWidget(label)
            col.addWidget(card)
        else:
            label = make_label(text, "bubbleAssistantText", wrap=True, selectable=True)
            label.setObjectName("bubbleAssistantText")
            _fit_wrapped_label(label, text, 680)
            col.addWidget(label)
            image_block = self._make_generated_image_block(image, session_id)
            if image_block is not None:
                col.addSpacing(4)
                col.addWidget(image_block, 0, Qt.AlignmentFlag.AlignLeft)
        if time_text:
            col.addWidget(make_label(time_text, "bubbleMeta"))
        layout.addLayout(col, 1)
        return row

    # ------------------------------------------------------------------ generated images
    def _make_generated_image_block(self, rel_path: str, session_id: str | None) -> QWidget | None:
        """Inline 2K preview + actions for an assistant message's image field."""
        image_rel = str(rel_path or "").strip()
        if not image_rel or not session_id:
            return None
        target: Path | None = None
        try:
            workspace = workspaces.workspace_for_test(session_id)
            candidate = workspaces.resolve_in_workspace(workspace, image_rel)
            if candidate.is_file():
                target = candidate
        except Exception:
            target = None
        if target is None:
            return self._make_missing_image_block(session_id, "图片文件已不在工作区")
        preview = RoundedImagePreview()
        if not preview.set_image_path(target, max_width=520, max_height=360):
            return self._make_missing_image_block(session_id, "图片无法加载：文件可能已损坏")

        block = QWidget()
        layout = QVBoxLayout(block)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(preview, 0, Qt.AlignmentFlag.AlignLeft)
        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(8)
        origin = preview.source_size
        meta_text = f"{origin.width()} × {origin.height()} · 2K PNG"
        meta_row.addWidget(make_label(meta_text, "hint"), 0, Qt.AlignmentFlag.AlignVCenter)
        meta_row.addStretch(1)
        view_btn = AppButton("查看工作区", "secondary", icon_name="folder-open", icon_size=13, height=30)
        view_btn.setToolTip("打开当前对话的工作区，查看这张图片和生成的文件")
        view_btn.clicked.connect(lambda _=False, sid=session_id: self._open_workspace_for_test_session(sid))
        meta_row.addWidget(view_btn)
        open_btn = AppButton("打开 2K 原图", "secondary", icon_name="external-link", icon_size=13, height=30)
        open_btn.setToolTip("用系统默认看图程序打开 2K 原图")
        open_btn.clicked.connect(lambda _=False, sid=session_id, rel=image_rel: self._open_generated_image(sid, rel))
        meta_row.addWidget(open_btn)
        layout.addLayout(meta_row)
        return block

    def _make_missing_image_block(self, session_id: str, message: str) -> QWidget:
        card = QFrame()
        card.setObjectName("sectionCard")
        card.setMaximumWidth(520)
        layout = QHBoxLayout(card)
        layout.setContentsMargins(12, 9, 10, 9)
        layout.setSpacing(8)
        layout.addWidget(IconLabel("image", "tertiary", 16), 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(make_label(message, "hint"), 1, Qt.AlignmentFlag.AlignVCenter)
        view_btn = AppButton("查看工作区", "secondary", icon_name="folder-open", icon_size=13, height=30)
        view_btn.clicked.connect(lambda _=False, sid=session_id: self._open_workspace_for_test_session(sid))
        layout.addWidget(view_btn)
        return card

    def _open_generated_image(self, session_id: str, rel_path: str) -> None:
        """Open a generated 2K original via the workspace-confined resolver."""
        image_rel = str(rel_path or "").strip()
        if not image_rel or not session_id:
            return
        opened = False
        try:
            workspace = workspaces.workspace_for_test(session_id)
            target = workspaces.resolve_in_workspace(workspace, image_rel)
            opened = bool(workspaces.open_file(target))
        except Exception:
            opened = False
        name = Path(image_rel.replace("\\", "/")).name or "图片"
        if opened:
            self.window_ref.show_toast(f"已打开原图：{name}", "success")
        else:
            self.window_ref.show_toast("无法打开图片：文件可能已被移动或删除", "error")

    def _make_auto_divider(self, time_text: str = "") -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.addStretch(1)
        frame = QFrame()
        frame.setObjectName("pillFrame")
        inner = QHBoxLayout(frame)
        inner.setContentsMargins(10, 4, 10, 4)
        inner.setSpacing(5)
        inner.addWidget(IconLabel("sparkles", "tertiary", 12))
        text = "角色主动发起了对话" + (f" · {time_text}" if time_text else "")
        inner.addWidget(make_label(text, "pill"))
        layout.addWidget(frame)
        layout.addStretch(1)
        return row

    def _render_wechat_messages(self) -> None:
        if not self._wechat_user:
            return
        try:
            data = contexts.get_context_display(self._wechat_user)
            self._wechat_data = data
        except Exception as exc:
            self._wechat_data = None
            self._add_row_widget(
                self._make_assistant_row(f"读取上下文失败：{exc}", is_error=True)
            )
            return
        chat_type = data.get("chat_type", getattr(self, "_wechat_chat_type", "friend"))
        if chat_type != getattr(self, "_wechat_chat_type", None):
            self._wechat_chat_type = chat_type
            self._apply_mode_ui()
        is_group = chat_type == "group"
        kind = "群聊" if is_group else "私聊"
        messages = data.get("messages", [])
        if not messages:
            host = QWidget()
            layout = QVBoxLayout(host)
            layout.setContentsMargins(0, 50, 0, 0)
            layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(IconLabel("message-square", "tertiary", 28), 0, Qt.AlignmentFlag.AlignHCenter)
            layout.addWidget(make_label("这段会话还没有聊天记录", "cardTitle", alignment=Qt.AlignmentFlag.AlignHCenter))
            layout.addWidget(make_label("等微信里产生新的对话后，这里会自动出现上下文。", "hint", alignment=Qt.AlignmentFlag.AlignHCenter))
            self._add_row_widget(host)
            return
        # Info banner
        info_row = QWidget()
        info_layout = QHBoxLayout(info_row)
        info_layout.setContentsMargins(0, 0, 0, 0)
        info_layout.addStretch(1)
        banner = QFrame()
        banner.setObjectName("sectionCard")
        banner_layout = QHBoxLayout(banner)
        banner_layout.setContentsMargins(13, 9, 13, 9)
        banner_layout.setSpacing(8)
        banner_layout.addWidget(IconLabel("history", "secondary", 15))
        prompt_name = ""
        try:
            prompt_name = contexts.context_prompt_name(self._wechat_user)
        except Exception:
            pass
        text = f"微信{kind} · 共 {len(messages)} 条消息"
        if prompt_name:
            text += f" · 当前角色：{prompt_name}"
        banner_layout.addWidget(make_label(text, "hint"))
        banner.setMaximumWidth(700)
        info_layout.addWidget(banner, 0, Qt.AlignmentFlag.AlignHCenter)
        info_layout.addStretch(1)
        self._add_row_widget(info_row)
        for message in messages:
            role = message.get("role")
            if role == "system":
                self._add_row_widget(self._make_auto_divider(message.get("time", "")))
            elif role == "user":
                self._add_row_widget(
                    self._make_user_row(
                        str(message.get("text", "")),
                        message.get("time", ""),
                        sender_label=str(message.get("sender") or "") if is_group else "",
                    )
                )
            elif role == "assistant":
                self._add_row_widget(self._make_assistant_row(str(message.get("text", "")), time_text=str(message.get("time", ""))))

    def _scroll_to_bottom(self) -> None:
        try:
            self.scroll_layout.activate()
            self.scroll_content.adjustSize()
            bar = self.scroll.verticalScrollBar()
            bar.setValue(bar.maximum())
        except Exception:
            pass

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        # When returning to the chat page after rows were rendered while the
        # page was hidden, make sure layout and scroll position settle.
        if self._mode == "wechat" or self._messages:
            QTimer.singleShot(0, self._scroll_to_bottom)
            QTimer.singleShot(100, self._scroll_to_bottom)

    # ------------------------------------------------------------------ wechat actions
    def _reload_wechat(self, *, notify: bool = False, keep_scroll: bool = False) -> None:
        if self._mode != "wechat" or not self._wechat_user:
            return
        if self._wechat_user:
            # If context was cleared, the user key might have disappeared.
            exists = any(row["user"] == self._wechat_user for row in contexts.list_contexts())
            if not exists:
                self._clear_messages()
                host = QWidget()
                layout = QVBoxLayout(host)
                layout.setContentsMargins(0, 50, 0, 0)
                layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
                layout.addWidget(IconLabel("message-square", "tertiary", 28), 0, Qt.AlignmentFlag.AlignHCenter)
                layout.addWidget(make_label("上下文已清空", "cardTitle", alignment=Qt.AlignmentFlag.AlignHCenter))
                layout.addWidget(make_label("下一条微信消息会重新开始记录这段会话。", "hint", alignment=Qt.AlignmentFlag.AlignHCenter))
                self._add_row_widget(host)
                self.body_stack.setCurrentIndex(1)
                if notify:
                    self.window_ref.refresh_recent()
                return
        self._render_messages()
        if notify:
            self.window_ref.refresh_recent()

    def _require_bot_stopped(self, action: str) -> bool:
        state = self.window_ref.bot_state().get("state", "stopped")
        if state in ("running", "starting", "stopping"):
            info(self.window_ref, "请先停止 Bot", f"Bot 正在运行，{action}前需要先在工作台停止 Bot，避免聊天记录被同时写入。")
            return False
        return True

    def _edit_context(self) -> None:
        if self._mode != "wechat" or not self._wechat_user:
            return
        if not self._require_bot_stopped("编辑上下文"):
            return
        try:
            entries = contexts.get_context(self._wechat_user)
        except Exception as exc:
            error(self.window_ref, "读取失败", str(exc))
            return
        try:
            is_group = contexts.get_chat_type(self._wechat_user) == "group"
        except Exception:
            is_group = False
        dialog = ContextEditorDialog(self.window_ref, self._wechat_user, entries, is_group=is_group)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            contexts.save_context(self._wechat_user, dialog.result_entries)
        except Exception as exc:
            error(self.window_ref, "保存失败", str(exc))
            return
        self._reload_wechat(notify=False)
        self.window_ref.refresh_recent()
        self.window_ref.show_toast("聊天上下文已更新", "success")

    def _clear_context(self) -> None:
        if self._mode != "wechat" or not self._wechat_user:
            return
        if not self._require_bot_stopped("清空上下文"):
            return
        if not confirm(
            self.window_ref,
            "清空聊天上下文",
            f"确定清空「{self._wechat_user}」的全部上下文吗？\n\n清空后角色会忘记之前的对话，但聊天记录文件不会被删除。",
            confirm_text="清空上下文",
            danger=True,
        ):
            return
        try:
            contexts.clear_context(self._wechat_user)
        except Exception as exc:
            error(self.window_ref, "清空失败", str(exc))
            return
        self._reload_wechat(notify=False)
        self.window_ref.refresh_recent()
        self.window_ref.show_toast("已清空该会话的上下文", "success")

    # ------------------------------------------------------------------ chat sending
    def _use_suggestion(self, text: str) -> None:
        self.composer_edit.setPlainText(text)
        self.composer_edit.moveCursor(self.composer_edit.textCursor().MoveOperation.End)
        self.composer_edit.setFocus()

    def _set_streaming_ui(self, streaming: bool) -> None:
        self._streaming = streaming
        self.composer_edit.setEnabled(bool(self._current_prompt) and not streaming)
        self.prompt_combo.setEnabled(not streaming)
        self.new_chat_btn.setEnabled(not streaming)
        self.test_controls.setEnabled(not streaming)
        self.delete_session_btn.setVisible(not streaming and bool(self._current_session_id) and self._mode == "test")
        if streaming:
            self.send_btn.setEnabled(True)
            self.send_btn.set_theme_icon("square", "onAccent", 15)
            self.send_btn.setToolTip("停止生成")
            self.send_btn.setProperty("variant", "stop")
        else:
            self.send_btn.setProperty("variant", "primary")
            self.send_btn.set_theme_icon("arrow-up", "onAccent", 17)
            self.send_btn.setToolTip("发送 (Enter)")
            self.send_btn.setEnabled(bool(self._current_prompt))
        self.send_btn.style().unpolish(self.send_btn)
        self.send_btn.style().polish(self.send_btn)

    # ------------------------------------------------------------------ workspace
    def _workspace_display_name(self, session: dict[str, Any] | None) -> str:
        if not isinstance(session, dict):
            return self._current_prompt or "测试对话"
        title = str(session.get("title") or "").strip()
        if title and title != "新对话":
            return title
        return str(session.get("prompt_name") or self._current_prompt or "测试对话")

    def _open_workspace(self) -> None:
        """Open the current chat's workspace dialog (test and WeChat modes)."""
        if self._mode == "wechat":
            user = str(self._wechat_user or "").strip()
            if not user:
                self.window_ref.show_toast("当前没有打开的微信会话", "warning")
                return
            self._show_workspace_dialog(workspaces.workspace_key_wechat(user), user, "wechat")
            return
        session_id = self._current_session_id
        session = store.get_session(session_id) if session_id else None
        if not session_id or not session:
            self.window_ref.show_toast("先发送一条消息创建对话后即可使用工作区", "info")
            self.composer_edit.setFocus()
            return
        self._show_workspace_dialog(
            workspaces.workspace_key_test(session_id),
            self._workspace_display_name(session),
            "test",
        )

    def _show_workspace_dialog(self, chat_key: str, display_name: str, kind: str) -> None:
        try:
            workspaces.ensure_workspace(chat_key)
        except Exception as exc:
            error(self.window_ref, "工作区不可用", str(exc) or "无法创建工作区，请检查当前用户目录权限。")
            return
        dialog = WorkspaceDialog(self.window_ref, chat_key=chat_key, display_name=display_name, kind=kind)
        dialog.exec()

    def _open_workspace_for_test_session(self, session_id: str) -> None:
        session = store.get_session(session_id)
        if not session:
            return
        self._show_workspace_dialog(
            workspaces.workspace_key_test(session_id),
            self._workspace_display_name(session),
            "test",
        )

    def _make_workspace_busy_row(self) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(11)
        layout.addWidget(LogoMark(28), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        col.addWidget(make_label("WeChatBot", "cardSubtitle"))
        bubble = QFrame()
        bubble.setObjectName("assistantBubble")
        bubble.setMaximumWidth(640)
        bl = QHBoxLayout(bubble)
        bl.setContentsMargins(14, 10, 16, 10)
        bl.setSpacing(9)
        bl.addWidget(IconLabel("loader-circle", "secondary", 17), 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(2)
        texts.addWidget(make_label("正在工作区执行任务…", "fieldLabel"))
        hint = make_label("AI 正在读写工作区并生成文件，请稍候；完成后会自动打开工作区。", "hint", wrap=True)
        hint.setFixedWidth(430)
        texts.addWidget(hint)
        bl.addLayout(texts, 1)
        col.addWidget(bubble, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addLayout(col, 1)
        return row

    def _dispose_work_row(self) -> None:
        if self._work_row is not None:
            try:
                self._work_row.setParent(None)
                self._work_row.deleteLater()
            except Exception:
                pass
            self._work_row = None

    @staticmethod
    def _collect_workspace_files(result: dict[str, Any]) -> list[str]:
        names: list[str] = []

        def _add(value: Any) -> None:
            text = str(value or "").strip()
            if not text:
                return
            base = Path(text.replace("\\", "/")).name
            if base and base not in names:
                names.append(base)

        for item in result.get("pending_send") or []:
            if isinstance(item, dict):
                _add(item.get("name") or item.get("path"))
            else:
                _add(item)
        for item in result.get("files_created") or []:
            if isinstance(item, dict):
                _add(item.get("path") or item.get("name"))
            else:
                _add(item)
        return names

    def _start_workspace_task(self, text: str, session_id: str) -> None:
        self._work_kind = "work"
        task = workspace_agent.extract_work_task(text)
        if not task:
            self._append_assistant_error(
                session_id,
                "请告诉 AI 要做什么，例如：/工作 帮我做一份周报并发给我；也可以直接说“帮我做一份周报发给我”。",
            )
            self.window_ref.show_toast("请告诉 AI 要做什么", "warning")
            self.composer_edit.setFocus()
            return
        session = store.get_session(session_id) or {}
        chat_title = self._workspace_display_name(session) or "测试对话"
        system_prompt = ai.build_system_prompt(self._current_prompt)
        prior = [
            m
            for m in self._messages[:-1]
            if isinstance(m, dict)
            and m.get("role") in ("user", "assistant")
            and not m.get("error")
            and str(m.get("content", "")).strip()
        ]
        context_messages = [{"role": str(m["role"]), "content": str(m["content"])} for m in prior[-8:]]
        self._work_session_id = session_id
        self._work_row = self._make_workspace_busy_row()
        self._add_row_widget(self._work_row)
        self._set_working_ui(True)
        QTimer.singleShot(0, self._scroll_to_bottom)
        self.window_ref.refresh_recent()

        def worker() -> dict[str, Any]:
            workspace = workspaces.ensure_test_workspace(session_id)
            return workspace_agent.run_workspace_task(
                task,
                workspace,
                chat_name=chat_title,
                system_prompt=system_prompt,
                context_messages=context_messages,
            )

        def done(result: Any) -> None:
            self._on_workspace_done(result, session_id)

        def failed(message: str) -> None:
            self._on_workspace_failed(message, session_id)

        self._work_thread = run_task(self, worker, done, failed)

    def _on_workspace_done(self, result: Any, session_id: str) -> None:
        self._dispose_work_row()
        self._work_thread = None
        self._work_session_id = None
        self._set_working_ui(False)
        data = result if isinstance(result, dict) else {}
        files = self._collect_workspace_files(data)
        reply = str(data.get("reply") or "").strip() or "工作区任务已完成。"
        if files and not all(name in reply for name in files):
            reply = f"{reply}\n\n📎 已生成文件：{'、'.join(files)}"
        try:
            store.append_message(session_id, "assistant", reply)
        except Exception:
            pass
        current = self._mode == "test" and self._current_session_id == session_id
        if current:
            session = store.get_session(session_id) or {}
            self._messages = list(session.get("messages", [])) or (
                self._messages + [{"role": "assistant", "content": reply, "time": store._now(), "error": False}]
            )
            self._render_messages()
            self._update_empty_visibility()
            self._set_recent_active()
            self.window_ref.refresh_recent()
            self.composer_edit.setFocus()
        else:
            self.window_ref.refresh_recent()
        if files:
            self.window_ref.show_toast(f"工作区任务完成，已生成 {len(files)} 个文件", "success")
            if current:
                QTimer.singleShot(0, lambda sid=session_id: self._open_workspace_for_test_session(sid))
        else:
            self.window_ref.show_toast("工作区任务完成", "success")

    def _on_workspace_failed(self, message: str, session_id: str) -> None:
        self._dispose_work_row()
        self._work_thread = None
        self._work_session_id = None
        self._set_working_ui(False)
        detail = str(message or "").strip() or "工作区任务执行失败，请稍后重试。"
        if not detail.startswith("工作区任务执行失败"):
            detail = f"工作区任务执行失败：{detail}"
        current = self._mode == "test" and self._current_session_id == session_id
        if current:
            self._append_assistant_error(session_id, detail)
            self.composer_edit.setFocus()
            QTimer.singleShot(0, self._scroll_to_bottom)
        else:
            try:
                store.append_message(session_id, "assistant", detail, error=True)
            except Exception:
                pass
            self.window_ref.refresh_recent()
        self.window_ref.show_toast(elide_text(detail, 80), "error")

    def _set_working_ui(self, working: bool) -> None:
        self._working = bool(working)
        busy = self._streaming or self._working
        self.composer_edit.setEnabled(bool(self._current_prompt) and not busy)
        self.prompt_combo.setEnabled(not busy)
        self.new_chat_btn.setEnabled(not busy)
        self.test_controls.setEnabled(not busy)
        self.delete_session_btn.setVisible(not busy and bool(self._current_session_id) and self._mode == "test")
        if working:
            self.send_btn.setEnabled(False)
            self.send_btn.setToolTip("正在工作区执行任务…")
            self.composer_hint.setText("正在工作区执行任务，请稍候…")
            self._update_placeholder()
        else:
            if not self._streaming:
                self.send_btn.setProperty("variant", "primary")
                self.send_btn.set_theme_icon("arrow-up", "onAccent", 17)
                self.send_btn.setToolTip("发送 (Enter)")
                self.send_btn.setEnabled(bool(self._current_prompt))
                self.send_btn.style().unpolish(self.send_btn)
                self.send_btn.style().polish(self.send_btn)
                self._reset_composer_hint()
                self.composer_edit.setFocus()
            self._update_placeholder()

    # ------------------------------------------------------------------ image generation
    def _make_image_busy_row(self) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(11)
        layout.addWidget(LogoMark(28), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        col.addWidget(make_label("WeChatBot", "cardSubtitle"))
        bubble = QFrame()
        bubble.setObjectName("assistantBubble")
        bubble.setMaximumWidth(660)
        bl = QHBoxLayout(bubble)
        bl.setContentsMargins(14, 10, 16, 10)
        bl.setSpacing(9)
        bl.addWidget(IconLabel("loader-circle", "secondary", 17), 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(2)
        texts.addWidget(make_label("正在画图…", "fieldLabel"))
        hint_text = "Z-Image-Turbo 生成 720P，SeedVR2 7B 超分到 2K，约需 40–70 秒；完成后直接显示在对话里。"
        hint = make_label(hint_text, "hint", wrap=True)
        hint.setFixedWidth(540)
        hint.ensurePolished()
        hint_height = hint.heightForWidth(540)
        if hint_height <= 0:
            fm = QFontMetrics(hint.font())
            hint_height = fm.boundingRect(QRect(0, 0, 540, 100000), int(Qt.TextFlag.TextWordWrap), hint_text).height()
        hint.setFixedHeight(max(18, hint_height))
        texts.addWidget(hint)
        bl.addLayout(texts, 1)
        col.addWidget(bubble, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addLayout(col, 1)
        return row

    def _dispose_image_row(self) -> None:
        if self._image_row is not None:
            try:
                self._image_row.setParent(None)
                self._image_row.deleteLater()
            except Exception:
                pass
            self._image_row = None

    def _start_image_task(self, text: str, session_id: str) -> None:
        """Handle an explicit/natural image request in the test chat."""
        try:
            parsed = imagegen.extract_image_request(text)
        except Exception:
            parsed = {}
        prompt = str(parsed.get("prompt") or "").strip()
        orientation = str(parsed.get("orientation") or "landscape").strip().lower() or "landscape"
        try:
            enabled = bool(imagegen.image_generation_enabled())
        except Exception:
            enabled = True
        if not enabled:
            self._append_assistant_error(session_id, "图像生成已在设置中关闭，可在「设置 → 模型 → 图像生成」中开启。")
            self.window_ref.show_toast("图像生成已在设置中关闭", "warning")
            self.composer_edit.setFocus()
            return
        if not prompt:
            usage = imagegen.image_command_usage()
            self._append_assistant_error(session_id, f"想画什么？请告诉我画面描述。\n{usage}")
            self.window_ref.show_toast("请告诉 AI 想画什么", "warning")
            self.composer_edit.setFocus()
            return
        prior = [
            m
            for m in self._messages[:-1]
            if isinstance(m, dict)
            and m.get("role") in ("user", "assistant")
            and not m.get("error")
            and str(m.get("content", "")).strip()
        ]
        context_messages = [{"role": str(m["role"]), "content": str(m["content"])} for m in prior[-8:]]
        self._work_kind = "image"
        self._image_session_id = session_id
        self._image_row = self._make_image_busy_row()
        self._add_row_widget(self._image_row)
        self._set_working_ui(True)
        self.send_btn.setToolTip("正在画图…")
        self.composer_hint.setText("正在画图，请稍候…")
        QTimer.singleShot(0, self._scroll_to_bottom)
        self.window_ref.refresh_recent()

        def worker() -> dict[str, Any]:
            workspace = workspaces.ensure_test_workspace(session_id)
            return imagegen.generate_image(
                prompt,
                workspace,
                orientation=orientation,
                context_messages=context_messages,
                request_text=text,
            )

        def done(result: Any) -> None:
            self._on_image_done(result, session_id)

        def failed(message: str) -> None:
            self._on_image_failed(message, session_id)

        self._image_thread = run_task(self, worker, done, failed)

    def _on_image_done(self, result: Any, session_id: str) -> None:
        data = result if isinstance(result, dict) else {}
        rel_path = str(data.get("rel_path") or "").strip()
        if not rel_path:
            self._on_image_failed("图片生成结果缺少文件路径", session_id)
            return
        self._dispose_image_row()
        self._image_thread = None
        self._image_session_id = None
        self._set_working_ui(False)
        try:
            caption = imagegen.describe_result(data, caption="画好了，2K 图片发给你～")
        except Exception:
            caption = "画好了，2K 图片发给你～"
        if not str(caption or "").strip():
            caption = "画好了，2K 图片发给你～"
        try:
            store.append_message(session_id, "assistant", caption, image=rel_path)
        except Exception:
            pass
        current = self._mode == "test" and self._current_session_id == session_id
        if current:
            session = store.get_session(session_id) or {}
            self._messages = list(session.get("messages", [])) or (
                self._messages
                + [
                    {
                        "role": "assistant",
                        "content": caption,
                        "time": store._now(),
                        "error": False,
                        "image": rel_path,
                    }
                ]
            )
            self._render_messages()
            self._update_empty_visibility()
            self._set_recent_active()
            self.window_ref.refresh_recent()
            self.composer_edit.setFocus()
        else:
            self.window_ref.refresh_recent()
        self.window_ref.show_toast("图片已生成（2K），已保存到工作区", "success")

    def _on_image_failed(self, message: str, session_id: str) -> None:
        self._dispose_image_row()
        self._image_thread = None
        self._image_session_id = None
        self._set_working_ui(False)
        detail = str(message or "").strip() or "图片生成失败，请稍后重试。"
        if not detail.startswith("图片生成失败"):
            detail = f"图片生成失败：{detail}"
        current = self._mode == "test" and self._current_session_id == session_id
        if current:
            self._append_assistant_error(session_id, detail)
            self.composer_edit.setFocus()
            QTimer.singleShot(0, self._scroll_to_bottom)
        else:
            try:
                store.append_message(session_id, "assistant", detail, error=True)
            except Exception:
                pass
            self.window_ref.refresh_recent()
        self.window_ref.show_toast(elide_text(detail, 80), "error")

    def _send(self) -> None:
        if self._streaming:
            self._stop_streaming()
            return
        if self._working:
            return
        if self._mode != "test":
            return
        text = self.composer_edit.toPlainText().strip()
        if not text:
            return
        if not self._current_prompt:
            self.window_ref.show_toast("请先选择或创建一个角色", "warning")
            return
        cfg = load_config()
        self.composer_edit.clear()
        # Ensure a persisted session exists before recording the user turn.
        if self._current_session_id is None or not store.get_session(self._current_session_id):
            session = store.create_session(prompt_name=self._current_prompt)
            self._current_session_id = session["id"]
            self._messages = []
            store.save_ui_settings({"last_session_id": self._current_session_id})
        session_id = self._current_session_id
        self._clear_messages()
        store.append_message(session_id, "user", text)
        self._messages.append({"role": "user", "content": text, "time": store._now(), "error": False})
        self._render_test_messages()
        self._update_empty_visibility()
        self.window_ref.refresh_recent()
        self._set_recent_active()
        QTimer.singleShot(0, self._scroll_to_bottom)

        # AI work mode: file/document tasks run the workspace agent instead of a
        # normal streaming chat reply.  Plain chat continues on the streaming path.
        try:
            is_work = bool(workspace_agent.is_work_request(text))
        except Exception:
            is_work = False
        if is_work:
            self._start_workspace_task(text, session_id)
            return

        # Image generation: explicit /画图 /生图 … or natural 「帮我画一张…」.
        # Runs on local ComfyUI (720P → SeedVR2 2K) and shows the image inline;
        # normal chat continues on the streaming path below.
        try:
            is_image = bool(imagegen.is_image_request(text))
        except Exception:
            is_image = False
        if is_image:
            self._start_image_task(text, session_id)
            return

        if not str(cfg.get("DEEPSEEK_API_KEY", "")).strip():
            self._append_assistant_error(
                session_id,
                "还没有配置 DeepSeek API Key。请到左侧「设置 → 模型」填写后再试。",
            )
            return

        self._stream_text = ""
        self._cancel_requested = False
        placeholder = self._make_assistant_row("正在思考…", streaming=True)
        self._stream_row = placeholder
        self._stream_label = placeholder.findChild(QLabel, "bubbleAssistantText")
        self._add_row_widget(placeholder)
        self._set_streaming_ui(True)
        QTimer.singleShot(0, self._scroll_to_bottom)

        settings = ai.get_model_settings("chat")
        system_prompt = ai.build_system_prompt(self._current_prompt)
        history: list[dict[str, str]] = []
        session_data = store.get_session(session_id) or {}
        for message in session_data.get("messages", []):
            if message.get("error"):
                continue
            role = message.get("role")
            content = str(message.get("content", ""))
            if role in ("user", "assistant") and content.strip():
                history.append({"role": role, "content": content})
        # Keep the payload bounded; the configured context rounds also apply.
        try:
            max_rounds = int(cfg.get("MAX_GROUPS", 5))
        except Exception:
            max_rounds = 5
        history = history[-(max_rounds * 2 + 1):]
        messages = [{"role": "system", "content": system_prompt}] + history

        def worker(cancel_event: threading.Event, emit: Any) -> str:
            collected = ""
            for piece in ai.stream_chat(messages, settings, cancel_event=cancel_event):
                collected += piece
                emit(piece)
            return collected

        thread = StreamThread(worker, self)
        self._stream_thread = thread
        thread.delta.connect(self._on_stream_delta)
        thread.completed.connect(lambda final: self._on_stream_completed(final, session_id))
        thread.failed.connect(lambda message: self._on_stream_failed(message, session_id))
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _set_recent_active(self) -> None:
        if self._current_session_id:
            try:
                self.window_ref.set_recent_active("test", self._current_session_id)
            except Exception:
                pass

    def _dispose_stream_row(self) -> None:
        if getattr(self, "_stream_row", None) is not None:
            try:
                self._stream_row.setParent(None)
                self._stream_row.deleteLater()
            except Exception:
                pass
            self._stream_row = None
        self._stream_label = None

    def _append_assistant_error(self, session_id: str, text: str) -> None:
        self._dispose_stream_row()
        self._stream_thread = None
        self._set_streaming_ui(False)
        store.append_message(session_id, "assistant", text, error=True)
        self._messages.append({"role": "assistant", "content": text, "error": True, "time": store._now()})
        self._add_row_widget(self._make_assistant_row(text, is_error=True))
        self._update_empty_visibility()
        self.window_ref.refresh_recent()
        QTimer.singleShot(0, self._scroll_to_bottom)

    def _on_stream_delta(self, piece: str) -> None:
        self._stream_text += piece
        if self._stream_label is not None:
            try:
                _refit_wrapped_label(self._stream_label, self._stream_text, 680)
            except RuntimeError:
                pass
        self._scroll_to_bottom()

    def _reset_composer_hint(self) -> None:
        self.composer_hint.setText("Enter 发送 · Shift+Enter 换行")

    def _on_stream_completed(self, final: str, session_id: str) -> None:
        text = (final or self._stream_text or "").strip()
        canceled = self._cancel_requested
        self._cancel_requested = False
        self._stream_thread = None
        self._dispose_stream_row()
        self._set_streaming_ui(False)
        self._reset_composer_hint()
        if not text:
            if canceled:
                self.window_ref.refresh_recent()
                self.composer_edit.setFocus()
                return
            self._append_assistant_error(session_id, "模型没有返回内容，请检查 API 配置后重试。")
            return
        store.append_message(session_id, "assistant", text)
        self._messages.append({"role": "assistant", "content": text, "time": store._now(), "error": False})
        self._add_row_widget(self._make_assistant_row(text))
        self._update_empty_visibility()
        self.window_ref.refresh_recent()
        QTimer.singleShot(0, self._scroll_to_bottom)
        self.composer_edit.setFocus()

    def _on_stream_failed(self, message: str, session_id: str) -> None:
        self._stream_thread = None
        canceled = self._cancel_requested
        self._cancel_requested = False
        self._set_streaming_ui(False)
        self._reset_composer_hint()
        if canceled:
            self._dispose_stream_row()
            if self._stream_text.strip():
                # Keep whatever partial text arrived before the user stopped.
                self._on_stream_completed(self._stream_text, session_id)
            else:
                self.window_ref.refresh_recent()
            return
        friendly = message if message else "生成失败，请稍后重试。"
        self._append_assistant_error(session_id, friendly)

    def _stop_streaming(self) -> None:
        if self._stream_thread is not None:
            self._cancel_requested = True
            self._stream_thread.cancel()
            self.composer_hint.setText("正在停止生成…")

    # ------------------------------------------------------------------ misc actions
    def _delete_current_session(self) -> None:
        if self._mode != "test":
            return
        if self._streaming:
            info(self.window_ref, "正在生成", "请先停止生成，再删除对话。")
            return
        if self._working:
            title, action = self._busy_action()
            info(self.window_ref, title, f"请先等待{action}完成，再删除对话。")
            return
        if not self._current_session_id:
            return
        session = store.get_session(self._current_session_id)
        if not session:
            return
        if not confirm(
            self.window_ref,
            "删除对话",
            f"确定删除「{session.get('title', '新对话')}」吗？删除后无法恢复。",
            confirm_text="删除",
            danger=True,
        ):
            return
        store.delete_session(self._current_session_id)
        self._current_session_id = None
        self._messages = []
        store.save_ui_settings({"last_session_id": ""})
        self._render_messages()
        self._update_empty_visibility()
        self.window_ref.refresh_recent()
        self.window_ref.show_toast("对话已删除", "success")
