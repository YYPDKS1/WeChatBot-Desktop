# -*- coding: utf-8 -*-
"""Prompt (character persona) management: browse, edit, AI generate, rename."""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QDialog,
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

from app import ai, prompts
from ui.dialogs import BaseDialog, confirm, error, info
from ui.icons import IconLabel
from ui.theme import theme
from ui.widgets import (
    AppButton,
    ClickableFrame,
    ElidedLabel,
    EmptyState,
    FormField,
    IconButton,
    PageHeader,
    clear_layout,
    elide_text,
    make_label,
    repolish,
    set_prop,
)
from ui.workers import run_task


# --------------------------------------------------------------------------- shared bits
def _prepare_empty_state(empty_state: EmptyState, width: int = 340) -> EmptyState:
    """Pin the wrapped description size so EmptyState never clips its last line."""
    empty_state.ensurePolished()
    for label in empty_state.findChildren(QLabel):
        if label.objectName() == "emptyDesc":
            label.ensurePolished()
            label.setFixedWidth(width)
            height = label.heightForWidth(width)
            if height > 0:
                label.setFixedHeight(height)
            break
    return empty_state


class IconSearchEdit(QLineEdit):
    """Search input with a leading themed icon."""

    def __init__(self, placeholder: str = "搜索", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(True)
        self.setFixedHeight(36)
        self.setTextMargins(22, 0, 0, 0)
        self._icon = IconLabel("search", "tertiary", 15, self)
        self._icon.move(11, 10)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._icon.move(11, max(0, (self.height() - 15) // 2))


class PromptListItem(ClickableFrame):
    """Compact prompt row in the left list column."""

    def __init__(self, row: dict[str, Any], *, active: bool = False, dirty: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("chatItem")
        self.setProperty("active", bool(active))
        self.setFixedHeight(62)
        self._name = str(row.get("name", ""))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 8, 10, 8)
        layout.setSpacing(3)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(5)
        self.dirty_dot = QLabel("●")
        self.dirty_dot.setStyleSheet(f"color: {theme.c('warning')}; font-size: 9px;")
        self.dirty_dot.setVisible(bool(dirty))
        top.addWidget(self.dirty_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.title = ElidedLabel(self._name)
        self.title.setStyleSheet("font-size: 13px; font-weight: 600;")
        self.title.setToolTip(self._name)
        top.addWidget(self.title, 1)
        assigned = [str(u) for u in (row.get("assigned_users") or [])]
        if assigned:
            text = assigned[0] if len(assigned) == 1 else f"{len(assigned)} 个会话"
            self.badge = make_label(elide_text(text, 8), "pill")
            self.badge.setToolTip("已分配给：" + "、".join(assigned))
            top.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self.badge = None
        layout.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(8)
        raw = " ".join(str(row.get("content", "")).split())
        self.preview = ElidedLabel(raw[:400] if raw else "（空提示词）")
        self.preview.setObjectName("hint")
        self.preview.setStyleSheet("font-size: 11px;")
        bottom.addWidget(self.preview, 1)
        self.meta = make_label(f"{int(row.get('char_count', 0) or 0):,} 字", "hint")
        self.meta.setStyleSheet("font-size: 10px;")
        bottom.addWidget(self.meta, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(bottom)

        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_active(self, active: bool) -> None:
        set_prop(self, "active", bool(active))

    def set_dirty(self, dirty: bool) -> None:
        self.dirty_dot.setStyleSheet(f"color: {theme.c('warning')}; font-size: 9px;")
        self.dirty_dot.setVisible(bool(dirty))


# --------------------------------------------------------------------------- AI generator dialog
class AIGenerateDialog(BaseDialog):
    """Generate a prompt with AI, preview it, then append or replace editor content."""

    def __init__(
        self,
        parent: QWidget | None,
        *,
        allow_append: bool = False,
        has_content: bool = False,
    ) -> None:
        super().__init__(parent, "AI 生成提示词", width=700)
        self.result_text = ""
        self.apply_mode = "replace"
        self._allow_append = bool(allow_append)
        self._has_content = bool(has_content)
        self._busy = False
        self._has_result = False
        self._thread: Any = None
        self.resize(740, 520)

        self.body_layout.addWidget(
            make_label(
                "描述你想要的角色，AI 会按照本应用的角色提示词格式生成人设草稿。生成结果会先显示在下方，你可以继续修改，再决定追加还是替换编辑器内容。",
                "dialogBody",
                wrap=True,
            )
        )

        self.request_edit = QTextEdit()
        self.request_edit.setAcceptRichText(False)
        self.request_edit.setTabChangesFocus(True)
        self.request_edit.setPlaceholderText(
            "例如：一个嘴硬心软的猫娘，喜欢吐槽但很关心人，说话简短，偶尔用「哼」开头，喜欢喝奶茶和打游戏。"
        )
        self.request_edit.setMinimumHeight(96)
        self.request_edit.setMaximumHeight(140)
        self.body_layout.addWidget(
            FormField(
                "角色描述",
                self.request_edit,
                "描述身份、性格、说话风格或背景故事，越具体越贴近预期。",
            )
        )

        self.status_row = QWidget()
        status_layout = QHBoxLayout(self.status_row)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(7)
        self.status_icon = IconLabel("sparkles", "tertiary", 15)
        status_layout.addWidget(self.status_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.status_label = make_label("", "hint", wrap=True)
        status_layout.addWidget(self.status_label, 1)
        self.status_row.setVisible(False)
        self.body_layout.addWidget(self.status_row)

        self.result_wrap = QWidget()
        result_layout = QVBoxLayout(self.result_wrap)
        result_layout.setContentsMargins(0, 0, 0, 0)
        result_layout.setSpacing(6)
        result_head = QHBoxLayout()
        result_head.setContentsMargins(0, 0, 0, 0)
        result_head.setSpacing(8)
        result_head.addWidget(make_label("生成结果（可继续修改）", "fieldLabel"), 1)
        self.result_count = make_label("0 字符", "fieldHint")
        result_head.addWidget(self.result_count, 0, Qt.AlignmentFlag.AlignVCenter)
        result_layout.addLayout(result_head)
        self.result_edit = QTextEdit()
        self.result_edit.setObjectName("codeEditor")
        self.result_edit.setAcceptRichText(False)
        self.result_edit.setTabChangesFocus(True)
        self.result_edit.setMinimumHeight(240)
        self.result_edit.setMaximumHeight(320)
        self.result_edit.setPlaceholderText("生成结果会显示在这里…")
        self.result_edit.textChanged.connect(self._on_result_changed)
        result_layout.addWidget(self.result_edit)
        self.result_wrap.setVisible(False)
        self.body_layout.addWidget(self.result_wrap)

        cancel = AppButton("取消", "secondary", height=36)
        cancel.clicked.connect(self.reject)
        self.cancel_btn = cancel
        self.add_footer_button(cancel)

        self.generate_btn = AppButton("生成提示词", "primary", icon_name="sparkles", icon_tone="onAccent", height=36)
        self.generate_btn.clicked.connect(self._start_generate)
        self.add_footer_button(self.generate_btn)

        self.append_btn = AppButton("追加到编辑器", "secondary", height=36)
        self.append_btn.clicked.connect(lambda: self._apply("append"))
        self.append_btn.setVisible(False)
        self.add_footer_button(self.append_btn)

        self.replace_btn = AppButton("替换编辑器内容", "primary", icon_name="check", icon_tone="onAccent", height=36)
        self.replace_btn.clicked.connect(lambda: self._apply("replace"))
        self.replace_btn.setVisible(False)
        self.add_footer_button(self.replace_btn)

    # ------------------------------------------------------------------ helpers
    def reject(self) -> None:  # noqa: D401
        if self._busy:
            return
        super().reject()

    def _set_status(self, text: str, kind: str = "info") -> None:
        self.status_row.setVisible(bool(text))
        if not text:
            return
        icon_name, tone, object_name = {
            "info": ("sparkles", "tertiary", "hint"),
            "busy": ("loader-circle", "secondary", "hint"),
            "ok": ("circle-check", "success", "hint"),
            "error": ("circle-alert", "danger", "errorText"),
        }.get(kind, ("sparkles", "tertiary", "hint"))
        self.status_icon.set_icon(icon_name, tone)
        self.status_label.setText(text)
        if self.status_label.objectName() != object_name:
            self.status_label.setObjectName(object_name)
            repolish(self.status_label)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.request_edit.setReadOnly(busy)
        self.cancel_btn.setEnabled(not busy)
        self.generate_btn.setEnabled(not busy)
        self.append_btn.setEnabled(not busy and self._has_result)
        self.replace_btn.setEnabled(not busy and self._has_result)

    def _on_result_changed(self) -> None:
        text = self.result_edit.toPlainText()
        self.result_count.setText(f"{len(text):,} 字符")

    def _fit(self) -> None:
        self.adjustSize()
        parent = self.parent()
        if parent is not None:
            try:
                top = parent.window()
                center = top.frameGeometry().center()
                self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)
            except Exception:
                pass

    # ------------------------------------------------------------------ generation
    def _start_generate(self) -> None:
        if self._busy:
            return
        request = self.request_edit.toPlainText().strip()
        if not request:
            self._set_status("请先描述你想要的角色，例如：一个嘴硬心软的猫娘，喜欢吐槽但很关心人。", "error")
            self.request_edit.setFocus()
            return
        if len(request) > 1500:
            self._set_status("角色描述太长了，请精简到 1500 字以内。", "error")
            self.request_edit.setFocus()
            return

        self._set_busy(True)
        self.append_btn.setVisible(False)
        self.replace_btn.setVisible(False)
        self.result_wrap.setVisible(self._has_result)
        self._set_status("正在生成提示词，通常需要 10–30 秒，请稍候…", "busy")

        def done(result: Any) -> None:
            self._busy = False
            self._thread = None
            self.cancel_btn.setEnabled(True)
            self.generate_btn.setEnabled(True)
            self.request_edit.setReadOnly(False)
            text = str(result or "").strip()
            if not text:
                self._set_status("模型没有返回内容，请稍后重试，或换一种描述方式。", "error")
                self.append_btn.setVisible(False)
                self.replace_btn.setVisible(False)
                if self._has_result:
                    self._set_result_actions()
                return
            self._has_result = True
            self.result_text = text
            self.result_edit.setPlainText(text)
            self.result_wrap.setVisible(True)
            self.generate_btn.setText("重新生成")
            self.generate_btn.setProperty("variant", "secondary")
            self.generate_btn.set_theme_icon("refresh-cw", "secondary", 16)
            repolish(self.generate_btn)
            self._set_status("生成完成。可以先修改结果，再选择追加到编辑器或替换当前内容。", "ok")
            self._set_result_actions()
            QTimer.singleShot(0, self._fit)

        def failed(message: str) -> None:
            self._busy = False
            self._thread = None
            self.cancel_btn.setEnabled(True)
            self.generate_btn.setEnabled(True)
            self.request_edit.setReadOnly(False)
            detail = message or "请稍后重试。"
            if self._has_result:
                self._set_status(f"重新生成失败：{detail} 已保留上一次的生成结果。", "error")
                self._set_result_actions()
            else:
                self._set_status(f"生成失败：{detail}", "error")
                self.append_btn.setVisible(False)
                self.replace_btn.setVisible(False)

        self._thread = run_task(self, lambda: ai.generate_prompt(request), done, failed)

    def _set_result_actions(self) -> None:
        self.append_btn.setVisible(self._allow_append and self._has_result)
        self.replace_btn.setVisible(self._has_result)
        label = "替换编辑器内容" if self._has_content else "填入编辑器"
        self.replace_btn.setText(label)
        self.append_btn.setEnabled(self._has_result and not self._busy)
        self.replace_btn.setEnabled(self._has_result and not self._busy)

    def _apply(self, mode: str) -> None:
        if self._busy:
            return
        text = self.result_edit.toPlainText().strip()
        if not text:
            self._set_status("生成结果为空，请重新生成或填写内容后再使用。", "error")
            return
        self.result_text = text
        self.apply_mode = mode
        self.accept()


# --------------------------------------------------------------------------- create / rename dialog
class PromptFormDialog(BaseDialog):
    """Create a prompt (name + content + optional AI) or rename an existing one."""

    def __init__(
        self,
        parent: QWidget | None,
        *,
        title: str = "新建提示词",
        name: str = "",
        content: str = "",
        show_content: bool = True,
        submit: Callable[[str, str], Any] | None = None,
        submit_label: str = "创建提示词",
        intro: str = "",
        name_hint: str = "",
        confirm_message: str = "",
    ) -> None:
        super().__init__(parent, title, width=640)
        self.result_name = ""
        self.result_content = content
        self._submit = submit
        self._show_content = show_content
        self._confirm_message = confirm_message
        self.resize(700, 580 if show_content else 280)

        if intro:
            self.body_layout.addWidget(make_label(intro, "dialogBody", wrap=True))

        self.name_edit = QLineEdit()
        self.name_edit.setText(name)
        self.name_edit.setPlaceholderText("例如：温柔学姐、毒舌猫娘、群聊助手")
        self.name_edit.setMaxLength(60)
        self.body_layout.addWidget(
            FormField(
                "提示词名称",
                self.name_edit,
                name_hint or '名称不能包含 / \\ : * ? " < > | 等字符，最多 60 个字符。',
            )
        )

        self.error_label = make_label("", "errorText", wrap=True)
        self.error_label.setVisible(False)

        self.content_edit: QTextEdit | None = None
        self.ai_btn: AppButton | None = None
        self.content_count = None
        if show_content:
            head = QHBoxLayout()
            head.setContentsMargins(0, 0, 0, 0)
            head.setSpacing(8)
            head.addWidget(make_label("提示词内容", "fieldLabel"), 1)
            self.ai_btn = AppButton("AI 生成", "secondary", icon_name="sparkles", icon_tone="secondary", icon_size=15, height=30)
            self.ai_btn.setToolTip("描述你想要的角色，让 AI 按提示词格式生成内容，再填入或追加到编辑器")
            self.ai_btn.clicked.connect(self._open_ai)
            head.addWidget(self.ai_btn)
            self.body_layout.addLayout(head)

            self.content_edit = QTextEdit()
            self.content_edit.setObjectName("codeEditor")
            self.content_edit.setAcceptRichText(False)
            self.content_edit.setTabChangesFocus(True)
            self.content_edit.setPlaceholderText("在这里编写角色人设、说话风格、输出示例…")
            self.content_edit.setPlainText(content)
            self.content_edit.setMinimumHeight(250)
            self.content_edit.setMaximumHeight(340)
            self.content_edit.textChanged.connect(self._on_content_changed)
            self.body_layout.addWidget(self.content_edit)

            foot = QHBoxLayout()
            foot.setContentsMargins(0, 0, 0, 0)
            foot.setSpacing(8)
            foot.addWidget(make_label("支持 Markdown 与多行文本；AI 生成的内容会填入或追加到这里。", "fieldHint", wrap=True), 1)
            self.content_count = make_label("0 字符", "fieldHint")
            foot.addWidget(self.content_count, 0, Qt.AlignmentFlag.AlignVCenter)
            self.body_layout.addLayout(foot)
            self._on_content_changed()

        self.body_layout.addWidget(self.error_label)

        cancel = AppButton("取消", "secondary", height=36)
        cancel.clicked.connect(self.reject)
        self.add_footer_button(cancel)
        self.submit_btn = AppButton(submit_label, "primary", icon_name="check", icon_tone="onAccent", height=36)
        self.submit_btn.clicked.connect(self._submit_clicked)
        self.add_footer_button(self.submit_btn)
        self.name_edit.textChanged.connect(lambda _t: self._clear_error())
        self.name_edit.returnPressed.connect(self._submit_clicked)

    # ------------------------------------------------------------------ helpers
    def _on_content_changed(self) -> None:
        if self.content_edit is None or self.content_count is None:
            return
        self.content_count.setText(f"{len(self.content_edit.toPlainText()):,} 字符")
        self._clear_error()

    def _clear_error(self) -> None:
        if self.error_label.isVisible() or self.error_label.text():
            self.error_label.setText("")
            self.error_label.setVisible(False)

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(True)

    def _open_ai(self) -> None:
        if self.content_edit is None:
            return
        current = self.content_edit.toPlainText()
        has_content = bool(current.strip())
        dialog = AIGenerateDialog(self, allow_append=has_content, has_content=has_content)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        text = dialog.result_text.strip()
        if not text:
            return
        if dialog.apply_mode == "append" and has_content:
            new_text = current.rstrip() + "\n\n" + text
        else:
            new_text = text
        self.content_edit.setPlainText(new_text)
        cursor = self.content_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.content_edit.setTextCursor(cursor)
        self.content_edit.setFocus()
        self._on_content_changed()

    def _submit_clicked(self) -> None:
        self._clear_error()
        name = self.name_edit.text().strip()
        if not name:
            self._show_error("请填写提示词名称。")
            self.name_edit.setFocus()
            return
        raw_content = ""
        if self._show_content and self.content_edit is not None:
            raw_content = self.content_edit.toPlainText()
            if not raw_content.strip():
                self._show_error("提示词内容不能为空，可以手动填写，或点击「AI 生成」让模型帮你起草。")
                self.content_edit.setFocus()
                return
        if self._confirm_message:
            if not confirm(self, "重命名提示词", self._confirm_message, confirm_text="重命名", cancel_text="取消"):
                return
        if self._submit is not None:
            try:
                result = self._submit(name, raw_content)
            except Exception as exc:
                message = str(exc) or "操作失败，请重试。"
                self._show_error(message)
                return
            if isinstance(result, str) and result:
                name = result
        self.result_name = name
        self.result_content = raw_content
        self.accept()


# --------------------------------------------------------------------------- page
class PromptsPage(QWidget):
    def __init__(self, window: Any) -> None:
        super().__init__()
        self.window_ref = window
        self._rows: list[dict[str, Any]] = []
        self._names: list[str] = []
        self._current: str | None = None
        self._loaded_content = ""
        self._dirty = False
        self._loading = False
        self._search_text = ""
        self._items: dict[str, PromptListItem] = {}
        self._build_ui()
        self._install_shortcuts()
        self.refresh()

    # ------------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header_wrap = QWidget()
        header_layout = QHBoxLayout(header_wrap)
        header_layout.setContentsMargins(32, 20, 28, 12)
        header_layout.setSpacing(10)
        self.header = PageHeader("提示词", "创建与编辑角色人设。每个监听会话都会绑定一个提示词角色")
        self.new_btn = AppButton("新建提示词", "primary", icon_name="plus", icon_tone="onAccent", height=34)
        self.new_btn.clicked.connect(self._new_prompt)
        self.header.add_action(self.new_btn)
        header_layout.addWidget(self.header, 1)
        root.addWidget(header_wrap)

        body = QWidget()
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(32, 8, 28, 24)
        body_layout.setSpacing(14)
        root.addWidget(body, 1)

        # --- left: searchable prompt list
        self.list_card = QFrame()
        self.list_card.setObjectName("card")
        self.list_card.setFixedWidth(286)
        left = QVBoxLayout(self.list_card)
        left.setContentsMargins(12, 12, 12, 12)
        left.setSpacing(10)
        self.search = IconSearchEdit("搜索提示词名称或内容…")
        self.search.textChanged.connect(self._on_search_changed)
        left.addWidget(self.search)
        list_head = QHBoxLayout()
        list_head.setContentsMargins(2, 0, 2, 0)
        list_head.setSpacing(6)
        list_head.addWidget(make_label("全部提示词", "fieldLabel"), 1)
        self.list_count = make_label("0 个", "pill")
        list_head.addWidget(self.list_count, 0, Qt.AlignmentFlag.AlignVCenter)
        left.addLayout(list_head)
        self.list_scroll = QScrollArea()
        self.list_scroll.setObjectName("promptListScroll")
        self.list_scroll.setStyleSheet(
            "QScrollArea#promptListScroll { background: transparent; border: none; }"
            "QScrollArea#promptListScroll > QWidget > QWidget { background: transparent; }"
        )
        self.list_scroll.setWidgetResizable(True)
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_host = QWidget()
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 4, 0)
        self.list_layout.setSpacing(3)
        self.list_scroll.setWidget(self.list_host)
        left.addWidget(self.list_scroll, 1)
        body_layout.addWidget(self.list_card)

        # --- right: editor / empty state
        self.right_stack = QStackedWidget()
        self.empty_card = QFrame()
        self.empty_card.setObjectName("card")
        self.empty_layout = QVBoxLayout(self.empty_card)
        self.empty_layout.setContentsMargins(20, 20, 20, 20)
        self.empty_layout.setSpacing(0)
        self.right_stack.addWidget(self.empty_card)

        self.editor_card = QFrame()
        self.editor_card.setObjectName("card")
        self.editor_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        ev = QVBoxLayout(self.editor_card)
        ev.setContentsMargins(18, 16, 18, 16)
        ev.setSpacing(9)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(7)
        top.addWidget(IconLabel("file-text", "secondary", 18), 0, Qt.AlignmentFlag.AlignVCenter)
        self.name_label = ElidedLabel("")
        self.name_label.setStyleSheet("font-size: 15px; font-weight: 600;")
        self.name_label.setMinimumWidth(72)
        top.addWidget(self.name_label, 1)
        self.assigned_badge = make_label("", "pillOutline")
        self.assigned_badge.setVisible(False)
        top.addWidget(self.assigned_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.dirty_badge = make_label("未保存", "badgeWarning")
        self.dirty_badge.setVisible(False)
        top.addWidget(self.dirty_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.rename_btn = IconButton("pencil", "重命名提示词", tone="secondary", size=16, icon_size=16)
        self.rename_btn.clicked.connect(self._rename_prompt)
        top.addWidget(self.rename_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.duplicate_btn = IconButton("copy", "复制提示词", tone="secondary", size=16, icon_size=16)
        self.duplicate_btn.clicked.connect(self._duplicate_prompt)
        top.addWidget(self.duplicate_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.delete_btn = IconButton("trash-2", "删除提示词", tone="danger", size=16, icon_size=16)
        self.delete_btn.clicked.connect(self._delete_prompt)
        top.addWidget(self.delete_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        ev.addLayout(top)

        self.meta_label = make_label("", "hint", wrap=True)
        ev.addWidget(self.meta_label)

        self.editor = QTextEdit()
        self.editor.setObjectName("codeEditor")
        self.editor.setAcceptRichText(False)
        self.editor.setTabChangesFocus(True)
        self.editor.setPlaceholderText("在这里编写角色人设、说话风格、输出示例…")
        self.editor.setMinimumHeight(240)
        self.editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.editor.document().contentsChanged.connect(self._on_editor_changed)
        ev.addWidget(self.editor, 1)

        self.editor_error = make_label("", "errorText", wrap=True)
        self.editor_error.setVisible(False)
        ev.addWidget(self.editor_error)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 2, 0, 0)
        bottom.setSpacing(8)
        self.char_label = make_label("0 字符", "hint")
        bottom.addWidget(self.char_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.shortcut_hint = make_label("· Ctrl+S 保存", "hint")
        bottom.addWidget(self.shortcut_hint, 0, Qt.AlignmentFlag.AlignVCenter)
        bottom.addStretch(1)
        self.ai_btn = AppButton("AI 生成", "secondary", icon_name="sparkles", icon_tone="secondary", icon_size=15, height=34)
        self.ai_btn.setToolTip("描述你想要的角色，让 AI 生成提示词草稿，再追加或替换当前内容")
        self.ai_btn.clicked.connect(self._ai_generate)
        bottom.addWidget(self.ai_btn)
        self.save_btn = AppButton("保存", "primary", icon_name="check", icon_tone="onAccent", height=34)
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._save)
        bottom.addWidget(self.save_btn)
        ev.addLayout(bottom)

        self.right_stack.addWidget(self.editor_card)
        body_layout.addWidget(self.right_stack, 1)

    def _install_shortcuts(self) -> None:
        self._save_shortcut = QShortcut(QKeySequence.StandardKey.Save, self)
        self._save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._save_shortcut.activated.connect(self._save)
        self._find_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self._find_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._find_shortcut.activated.connect(self._focus_search)

    def _focus_search(self) -> None:
        if self.right_stack.currentWidget() is self.editor_card:
            self.search.setFocus()
            self.search.selectAll()

    # ------------------------------------------------------------------ helpers
    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        fn = getattr(self.window_ref, name, None)
        if callable(fn):
            try:
                return fn(*args, **kwargs)
            except Exception:
                return None
        return None

    def _toast(self, message: str, kind: str = "success") -> None:
        fn = getattr(self.window_ref, "show_toast", None)
        if callable(fn):
            try:
                fn(message, kind)
            except Exception:
                pass

    def _current_row(self) -> dict[str, Any] | None:
        for row in self._rows:
            if row.get("name") == self._current:
                return row
        return None

    # ------------------------------------------------------------------ refresh
    def refresh(self) -> None:
        try:
            rows = prompts.list_prompts()
        except Exception as exc:
            rows = []
            self._toast(f"读取提示词失败：{exc}", "error")
        self._rows = rows
        self._names = [str(row["name"]) for row in rows]
        current = self._current
        if current and current not in self._names:
            if self._dirty:
                self._toast(f"提示词「{current}」已被移除，未保存的修改已放弃。", "warning")
            current = None
            self._dirty = False
        if current is None and self._names:
            current = self._names[0]
            self._dirty = False
        self._current = current

        self._render_list()
        if current is None:
            self._loaded_content = ""
            self._dirty = False
            self._show_empty_editor()
            return

        row = self._current_row()
        if row is None:
            self._show_empty_editor()
            return
        if not self._dirty:
            content = str(row.get("content", ""))
            self._loaded_content = content
            if self.editor.toPlainText() != content:
                self._loading = True
                self.editor.setPlainText(content)
                self._loading = False
            self._update_char_count(content)
        self._update_editor_meta()
        self._update_dirty_ui()
        self._refresh_item_active()
        self.right_stack.setCurrentWidget(self.editor_card)

    def on_shown(self) -> None:
        self.refresh()

    # ------------------------------------------------------------------ list
    def _on_search_changed(self, text: str) -> None:
        self._search_text = text or ""
        self._render_list()
        self._refresh_item_active()

    def _filtered_rows(self) -> list[dict[str, Any]]:
        query = self._search_text.strip().lower()
        if not query:
            return list(self._rows)
        result: list[dict[str, Any]] = []
        for row in self._rows:
            haystack = " ".join(
                [
                    str(row.get("name", "")),
                    str(row.get("content", "")),
                    " ".join(str(u) for u in (row.get("assigned_users") or [])),
                ]
            ).lower()
            if query in haystack:
                result.append(row)
        return result

    def _render_list(self) -> None:
        clear_layout(self.list_layout)
        self._items = {}
        filtered = self._filtered_rows()
        if self._search_text.strip():
            self.list_count.setText(f"{len(filtered)} / {len(self._rows)}")
        else:
            self.list_count.setText(f"{len(self._rows)} 个")
        if not self._rows:
            hint = make_label(
                "还没有提示词。\n点击右上角「新建提示词」，或使用 AI 生成一个角色人设。",
                "hint",
                wrap=True,
            )
            hint.setContentsMargins(6, 12, 6, 6)
            self.list_layout.addWidget(hint)
            self.list_layout.addStretch(1)
            return
        if not filtered:
            hint = make_label(f"没有找到包含「{self._search_text.strip()}」的提示词，换个关键词试试。", "hint", wrap=True)
            hint.setContentsMargins(6, 12, 6, 6)
            self.list_layout.addWidget(hint)
            self.list_layout.addStretch(1)
            return
        for row in filtered:
            name = str(row["name"])
            item = PromptListItem(row, active=(name == self._current), dirty=(name == self._current and self._dirty))
            item.clicked.connect(lambda n=name: self._on_item_clicked(n))
            self._items[name] = item
            self.list_layout.addWidget(item)
        self.list_layout.addStretch(1)

    def _refresh_item_active(self) -> None:
        for name, item in self._items.items():
            item.set_active(name == self._current)
            if name == self._current:
                item.set_dirty(self._dirty)

    def _on_item_clicked(self, name: str) -> None:
        if name == self._current:
            return
        if self._dirty:
            if not confirm(
                self.window_ref,
                "放弃未保存的修改？",
                f"「{self._current}」有未保存的修改，切换到其他提示词后这些修改会丢失。",
                confirm_text="放弃修改并切换",
                cancel_text="继续编辑",
                danger=True,
            ):
                return
        self._select(name)

    def _select(self, name: str) -> None:
        row = next((r for r in self._rows if r.get("name") == name), None)
        if row is None:
            self.refresh()
            return
        self._current = name
        self._loaded_content = str(row.get("content", ""))
        self._dirty = False
        self._loading = True
        self.editor.setPlainText(self._loaded_content)
        self._loading = False
        self._clear_editor_error()
        self._update_char_count(self._loaded_content)
        self._update_editor_meta()
        self._update_dirty_ui()
        self._refresh_item_active()
        self.right_stack.setCurrentWidget(self.editor_card)
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.editor.setTextCursor(cursor)

    # ------------------------------------------------------------------ editor state
    def _show_empty_editor(self) -> None:
        clear_layout(self.empty_layout)
        if not self._rows:
            action = AppButton("新建提示词", "primary", icon_name="plus", icon_tone="onAccent", height=36)
            action.clicked.connect(self._new_prompt)
            es = EmptyState(
                "file-text",
                "还没有提示词",
                "提示词决定角色的性格与说话方式。创建角色人设后，就能在「监听与用户」中把微信会话绑定给它。",
                action=action,
            )
        else:
            es = EmptyState("file-text", "选择一个提示词", "在左侧列表中选择要编辑的提示词角色。")
        _prepare_empty_state(es)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(0)
        host_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        host_layout.addWidget(es)
        self.empty_layout.addWidget(host)
        self.right_stack.setCurrentWidget(self.empty_card)

    def _update_char_count(self, text: str) -> None:
        self.char_label.setText(f"{len(text):,} 字符")

    def _update_editor_meta(self) -> None:
        row = self._current_row()
        if row is None:
            return
        name = str(row.get("name", ""))
        self.name_label.setText(name)
        self.name_label.setToolTip(name)
        assigned = [str(u) for u in (row.get("assigned_users") or [])]
        if assigned:
            self.assigned_badge.setText(f"已分配 {len(assigned)}")
            self.assigned_badge.setToolTip("已分配给：" + "、".join(assigned))
            self.assigned_badge.setVisible(True)
        else:
            self.assigned_badge.setVisible(False)
        parts = [str(row.get("filename", f"{name}.md")), f"最后修改 {row.get('mtime', '—')}"]
        parts.append("已分配给：" + "、".join(assigned) if assigned else "未分配给任何会话")
        self.meta_label.setText(" · ".join(parts))

    def _update_dirty_ui(self) -> None:
        self.dirty_badge.setVisible(self._dirty)
        self.save_btn.setEnabled(self._dirty)
        item = self._items.get(self._current or "")
        if item is not None:
            item.set_dirty(self._dirty)

    def _on_editor_changed(self) -> None:
        if self._loading:
            return
        text = self.editor.toPlainText()
        self._update_char_count(text)
        dirty = text != self._loaded_content
        if dirty:
            self._clear_editor_error()
        if dirty != self._dirty:
            self._dirty = dirty
            self._update_dirty_ui()

    def _show_editor_error(self, message: str) -> None:
        self.editor_error.setText(message)
        self.editor_error.setVisible(bool(message))

    def _clear_editor_error(self) -> None:
        if self.editor_error.isVisible() or self.editor_error.text():
            self.editor_error.setText("")
            self.editor_error.setVisible(False)

    # ------------------------------------------------------------------ actions
    def _notify_changed(self) -> None:
        self._call("refresh_prompts")
        self._call("on_data_changed")
        self._call("refresh_recent")

    def _save(self) -> None:
        if not self._current:
            return
        self._clear_editor_error()
        text = self.editor.toPlainText()
        if not text.strip():
            message = "提示词内容不能为空，至少写一句角色设定。"
            self._show_editor_error(message)
            self._toast(message, "error")
            self.editor.setFocus()
            return
        try:
            prompts.save_prompt(self._current, text)
        except Exception as exc:
            message = str(exc) or "保存失败，请重试。"
            self._show_editor_error(f"保存失败：{message}")
            self._toast(f"保存失败：{message}", "error")
            return
        self._loaded_content = text
        self._dirty = False
        self.refresh()
        self._notify_changed()
        self._toast("提示词已保存。", "success")

    def _new_prompt(self) -> None:
        if self._dirty:
            if not confirm(
                self.window_ref,
                "有未保存的修改",
                f"「{self._current}」有未保存的修改。创建新提示词后当前修改会丢失，确定继续吗？",
                confirm_text="放弃修改并新建",
                cancel_text="继续编辑",
                danger=True,
            ):
                return

        def submit(name: str, content: str) -> str:
            return prompts.create_prompt(name, content)

        dialog = PromptFormDialog(
            self.window_ref,
            title="新建提示词",
            submit=submit,
            submit_label="创建提示词",
            intro="为角色起个名字并写下人设。创建后可以在「监听与用户」中把微信会话绑定到这个角色，也可以随时回来继续调整。",
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_name = dialog.result_name
        self._dirty = False
        self._current = new_name or None
        self.search.clear()
        self.refresh()
        self._notify_changed()
        self._toast(f"提示词「{new_name}」已创建。", "success")
        self.editor.setFocus()

    def _ai_generate(self) -> None:
        if not self._current:
            return
        content = self.editor.toPlainText()
        has_content = bool(content.strip())
        dialog = AIGenerateDialog(self.window_ref, allow_append=has_content, has_content=has_content)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        text = dialog.result_text.strip()
        if not text:
            return
        if dialog.apply_mode == "append" and has_content:
            new_text = content.rstrip() + "\n\n" + text
            action = "追加"
        else:
            new_text = text
            action = "替换"
        self._loading = True
        self.editor.setPlainText(new_text)
        self._loading = False
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.editor.setTextCursor(cursor)
        self.editor.setFocus()
        self._update_char_count(new_text)
        self._on_editor_changed()
        self._toast(f"已将 AI 生成的内容{action}到编辑器，确认后请点击保存。", "success")

    def _duplicate_prompt(self) -> None:
        if not self._current:
            return
        if self._dirty:
            info(self.window_ref, "请先保存修改", "当前提示词有未保存的修改。请先保存或撤销修改，再复制提示词。")
            return
        try:
            new_name = prompts.duplicate_prompt(self._current)
        except Exception as exc:
            error(self.window_ref, "复制失败", str(exc) or "复制提示词失败，请重试。")
            return
        self._current = new_name
        self.search.clear()
        self.refresh()
        self._notify_changed()
        self._toast(f"已复制为「{new_name}」。", "success")

    def _rename_prompt(self) -> None:
        if not self._current:
            return
        if self._dirty:
            info(self.window_ref, "请先保存修改", "当前提示词有未保存的修改。请先保存或撤销修改，再重命名。")
            return
        old_name = self._current
        confirm_message = (
            f"确定将「{old_name}」重命名为新名称吗？\n\n"
            "重命名会同步更新监听列表里的绑定、核心记忆文件名与角色论坛数据，无法自动撤销。"
        )

        def submit(name: str, _content: str) -> str:
            return prompts.rename_prompt(old_name, name)

        dialog = PromptFormDialog(
            self.window_ref,
            title="重命名提示词",
            name=old_name,
            show_content=False,
            submit=submit,
            submit_label="重命名",
            intro="重命名会同步迁移监听绑定、核心记忆文件名与角色论坛数据。",
            name_hint="请输入新的角色名称；不能与已有提示词重名，也不能包含非法字符。",
            confirm_message=confirm_message,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new_name = dialog.result_name
        if not new_name or new_name == old_name:
            self._toast("名称没有变化，提示词保持不变。", "info")
            return
        self._current = new_name
        self.refresh()
        self._notify_changed()
        self._toast(f"已重命名为「{new_name}」，监听绑定已同步更新。", "success")

    def _delete_prompt(self) -> None:
        if not self._current:
            return
        name = self._current
        try:
            assigned = [str(u) for u in (prompts.assignments().get(name) or [])]
        except Exception:
            row = self._current_row() or {}
            assigned = [str(u) for u in (row.get("assigned_users") or [])]
        if assigned:
            users = "、".join(assigned)
            error(
                self.window_ref,
                "无法删除提示词",
                f"「{name}」正在被监听对象 {users} 使用，不能删除。\n\n"
                "请先到「监听与用户」为这些会话更换角色或移除监听，再回来删除。",
            )
            return
        if self._dirty:
            message = f"「{name}」有未保存的修改。确定连同这些修改一起删除该提示词吗？\n\n删除后无法恢复。"
        else:
            message = f"确定删除提示词「{name}」吗？\n\n删除后无法恢复，监听列表中不会有会话再绑定它。"
        if not confirm(
            self.window_ref,
            "删除提示词",
            message,
            confirm_text="删除",
            cancel_text="取消",
            danger=True,
        ):
            return
        try:
            prompts.delete_prompt(name)
        except Exception as exc:
            error(self.window_ref, "删除失败", str(exc) or "删除提示词失败，请重试。")
            return
        self._dirty = False
        self._current = None
        self._clear_editor_error()
        self.refresh()
        self._notify_changed()
        self._toast(f"提示词「{name}」已删除。", "success")
