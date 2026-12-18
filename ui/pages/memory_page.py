# -*- coding: utf-8 -*-
"""Memory management: core memories (editable while the bot is stopped) and temp logs."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app import memory
from app.config_store import load_config
from ui.dialogs import BaseDialog, confirm, error, info
from ui.icons import IconLabel
from ui.widgets import (
    AppButton,
    ClickableFrame,
    ElidedLabel,
    EmptyState,
    FormField,
    IconButton,
    PageHeader,
    clear_layout,
    make_label,
    repolish,
    set_prop,
)

_LOCKED_STATES = ("running", "starting", "stopping")


def _human_size(size: Any) -> str:
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "—"
    if value < 1024:
        return f"{int(value)} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value / 1024 / 1024:.2f} MB"


def _temp_display(file: dict[str, Any]) -> str:
    """Readable label for a temp log file, dropping the trailing ``log`` token."""
    name = str(file.get("display_name") or file.get("filename") or "")
    for suffix in (" · log", " log"):
        if name.endswith(suffix):
            name = name[: -len(suffix)].rstrip(" ·")
            break
    return name or str(file.get("filename", "临时记忆"))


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


class _AutoGrowTextEdit(QTextEdit):
    """Multiline editor that grows with its content between fixed bounds."""

    def __init__(self, min_height: int = 70, max_height: int = 190, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._min_height = min_height
        self._max_height = max_height
        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(4)
        self.setFixedHeight(min_height)
        self.document().contentsChanged.connect(self.adjust_height)

    def adjust_height(self) -> None:
        doc_height = int(self.document().size().height()) + 22
        height = max(self._min_height, min(self._max_height, doc_height))
        if height != self.height():
            self.setFixedHeight(height)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        QTimer.singleShot(0, self.adjust_height)


class MemoryRow(QFrame):
    """Editor row for one core-memory entry."""

    changed = Signal()
    remove_requested = Signal()

    def __init__(self, entry: dict[str, Any], *, editable: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sectionCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(7)
        top.addWidget(IconLabel("clock", "tertiary", 14), 0, Qt.AlignmentFlag.AlignVCenter)
        self.timestamp_edit = QLineEdit()
        self.timestamp_edit.setPlaceholderText("记忆时间，例如 2026-07-01 14:30")
        self.timestamp_edit.setToolTip("记忆发生的时间；留空时保存会自动填入当前时间")
        self.timestamp_edit.setText(str(entry.get("timestamp", "") or ""))
        top.addWidget(self.timestamp_edit, 1)
        top.addWidget(make_label("重要度", "fieldHint"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.importance = QSpinBox()
        self.importance.setRange(1, 10)
        self.importance.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.importance.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.importance.setFixedWidth(62)
        self.importance.setToolTip("重要度 1-10，数值越高越重要")
        try:
            self.importance.setValue(int(entry.get("importance", 5)))
        except (TypeError, ValueError):
            self.importance.setValue(5)
        top.addWidget(self.importance, 0, Qt.AlignmentFlag.AlignVCenter)
        self.remove_btn = IconButton("trash-2", "删除这条记忆", tone="danger", size=15, icon_size=15)
        top.addWidget(self.remove_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(top)

        self.summary_edit = _AutoGrowTextEdit(70, 190)
        self.summary_edit.setPlaceholderText("用一两句话概括这段记忆，例如：对方提到最近在准备考试，压力有点大。")
        self.summary_edit.setPlainText(str(entry.get("summary", "") or ""))
        layout.addWidget(self.summary_edit)

        self.set_editable(editable)
        self.timestamp_edit.textChanged.connect(self._on_changed)
        self.importance.valueChanged.connect(self._on_changed)
        self.summary_edit.textChanged.connect(self._on_changed)
        self.remove_btn.clicked.connect(self.remove_requested.emit)

    def _on_changed(self, *_args: Any) -> None:
        self.changed.emit()

    def set_editable(self, editable: bool) -> None:
        self.timestamp_edit.setReadOnly(not editable)
        self.summary_edit.setReadOnly(not editable)
        self.importance.setReadOnly(not editable)
        self.remove_btn.setEnabled(editable)

    def adjust_height(self) -> None:
        self.summary_edit.adjust_height()

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp_edit.text().strip(),
            "importance": int(self.importance.value()),
            "summary": self.summary_edit.toPlainText().strip(),
        }


class MemoryFileItem(ClickableFrame):
    """Clickable row in a memory file list (core files or temp logs)."""

    def __init__(
        self,
        title: str,
        meta: str,
        *,
        preview: str = "",
        icon_name: str = "file-text",
        active: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("chatItem")
        self.setProperty("active", bool(active))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(9)
        layout.addWidget(IconLabel(icon_name, "secondary" if active else "tertiary", 16), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        self.title = ElidedLabel(title)
        self.title.setStyleSheet("font-size: 13px; font-weight: 600;")
        self.title.setToolTip(title)
        col.addWidget(self.title)
        self.meta = make_label(meta, "hint")
        self.meta.setStyleSheet("font-size: 11px;")
        col.addWidget(self.meta)
        if preview:
            self.preview = ElidedLabel(preview)
            self.preview.setObjectName("hint")
            self.preview.setStyleSheet("font-size: 11px;")
            col.addWidget(self.preview)
        else:
            self.preview = None
        layout.addLayout(col, 1)
        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_active(self, active: bool) -> None:
        set_prop(self, "active", bool(active))


class CreateMemoryDialog(BaseDialog):
    """Pick a listened WeChat chat to create its core memory file."""

    def __init__(self, parent: QWidget | None, options: list[dict[str, str]]) -> None:
        super().__init__(parent, "新建核心记忆文件", width=460)
        self.result_user = ""
        self.result_filename = ""
        self._options = options
        self.body_layout.addWidget(
            make_label(
                "核心记忆按「微信会话 + 角色提示词」分别保存。选择要创建记忆文件的监听对象：",
                "dialogBody",
                wrap=True,
            )
        )
        self.combo = QComboBox()
        for opt in options:
            self.combo.addItem(f"{opt['user']} · {opt['prompt']}", opt)
        self.body_layout.addWidget(FormField("监听对象", self.combo, "文件名由会话名称与角色名称自动生成。"))
        self.file_hint = make_label("", "fieldHint", wrap=True)
        self.body_layout.addWidget(self.file_hint)
        self.error_label = make_label("", "errorText", wrap=True)
        self.error_label.setVisible(False)
        self.body_layout.addWidget(self.error_label)
        cancel = AppButton("取消", "secondary", height=36)
        cancel.clicked.connect(self.reject)
        self.add_footer_button(cancel)
        create = AppButton("创建", "primary", icon_name="plus", icon_tone="onAccent", height=36)
        create.clicked.connect(self._submit)
        self.add_footer_button(create)
        self.combo.currentIndexChanged.connect(self._update_hint)
        self._update_hint()

    def _update_hint(self) -> None:
        opt = self.combo.currentData()
        if isinstance(opt, dict):
            self.file_hint.setText(f"将创建文件：{opt.get('filename', '')}")
        else:
            self.file_hint.setText("")

    def _submit(self) -> None:
        opt = self.combo.currentData()
        if not isinstance(opt, dict):
            self.error_label.setText("请选择要创建记忆的监听对象。")
            self.error_label.setVisible(True)
            return
        try:
            filename = memory.create_core_memory_file(opt["user"])
        except Exception as exc:
            self.error_label.setText(str(exc) or "创建核心记忆文件失败，请重试。")
            self.error_label.setVisible(True)
            return
        self.result_user = opt["user"]
        self.result_filename = filename
        self.accept()


class MemoryPage(QWidget):
    def __init__(self, window: Any) -> None:
        super().__init__()
        self.window_ref = window
        self._state = "stopped"
        self._locked = False
        self._listen: list[tuple[str, str]] = []
        self._core_files: list[dict[str, Any]] = []
        self._temp_files: list[dict[str, Any]] = []
        self._current_core: str | None = None
        self._current_temp: str | None = None
        self._dirty = False
        self._loading_rows = False
        self._core_rows: list[MemoryRow] = []
        self._core_items: dict[str, MemoryFileItem] = {}
        self._temp_items: dict[str, MemoryFileItem] = {}
        self._tab_index = 0
        self._build_ui()
        self._install_shortcuts()
        self._timer = QTimer(self)
        self._timer.setInterval(800)
        self._timer.timeout.connect(self._poll_state)
        self._timer.start()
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
        self.header = PageHeader("记忆", "查看与编辑角色的核心记忆和临时记忆；Bot 运行时为只读")
        self.refresh_btn = IconButton("refresh-cw", "刷新记忆文件", tone="secondary", size=16, icon_size=16)
        self.refresh_btn.clicked.connect(self.refresh)
        self.header.add_action(self.refresh_btn)
        self.settings_btn = AppButton("记忆设置", "secondary", icon_name="settings", height=34)
        self.settings_btn.setToolTip("启用记忆、临时记忆保留条数、核心记忆上限等选项位于设置中")
        self.settings_btn.clicked.connect(lambda: self._call("show_page", "settings", section="memory"))
        self.header.add_action(self.settings_btn)
        header_layout.addWidget(self.header, 1)
        root.addWidget(header_wrap)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(32, 4, 28, 24)
        body_layout.setSpacing(12)
        root.addWidget(body, 1)

        # Tabs
        tab_row = QHBoxLayout()
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.setSpacing(8)
        pill = QFrame()
        pill.setObjectName("pillFrame")
        pill_layout = QHBoxLayout(pill)
        pill_layout.setContentsMargins(4, 4, 4, 4)
        pill_layout.setSpacing(2)
        self.tab_group = QButtonGroup(self)
        self.tab_group.setExclusive(True)
        self.core_tab = AppButton("核心记忆", "ghost", icon_name="brain", icon_tone="secondary", icon_size=15, height=32, object_name="navButton")
        self.temp_tab = AppButton("临时记忆", "ghost", icon_name="scroll-text", icon_tone="secondary", icon_size=15, height=32, object_name="navButton")
        for index, button in enumerate((self.core_tab, self.temp_tab)):
            button.setCheckable(True)
            button.setMinimumWidth(128)
            self.tab_group.addButton(button, index)
            pill_layout.addWidget(button)
        self.core_tab.setChecked(True)
        self.core_tab.clicked.connect(lambda: self._activate_tab(0))
        self.temp_tab.clicked.connect(lambda: self._activate_tab(1))
        tab_row.addWidget(pill)
        tab_row.addStretch(1)
        self.tab_hint = make_label("", "hint")
        tab_row.addWidget(self.tab_hint, 0, Qt.AlignmentFlag.AlignVCenter)
        body_layout.addLayout(tab_row)

        # Lock / info banner
        self.banner = QFrame()
        self.banner.setObjectName("cardFlat")
        banner_layout = QHBoxLayout(self.banner)
        banner_layout.setContentsMargins(14, 10, 10, 10)
        banner_layout.setSpacing(9)
        self.banner_icon = IconLabel("info", "secondary", 16)
        banner_layout.addWidget(self.banner_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.banner_label = make_label("", "hint", wrap=True)
        banner_layout.addWidget(self.banner_label, 1)
        self.stop_btn = AppButton("停止 Bot", "secondary", icon_name="square", height=32)
        self.stop_btn.clicked.connect(self._stop_bot)
        self.stop_btn.setVisible(False)
        banner_layout.addWidget(self.stop_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        body_layout.addWidget(self.banner)

        # Stacked pages
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_core_page())
        self.stack.addWidget(self._build_temp_page())
        body_layout.addWidget(self.stack, 1)

    def _build_core_page(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        # Left: core memory files
        list_card = QFrame()
        list_card.setObjectName("card")
        list_card.setFixedWidth(296)
        left = QVBoxLayout(list_card)
        left.setContentsMargins(12, 12, 12, 12)
        left.setSpacing(10)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        head.addWidget(IconLabel("file-text", "secondary", 16))
        head.addWidget(make_label("记忆文件", "fieldLabel"))
        self.core_list_count = make_label("0 个", "pill")
        head.addWidget(self.core_list_count, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        self.add_file_btn = AppButton("新建", "secondary", icon_name="plus", height=30)
        self.add_file_btn.setToolTip("为监听对象创建核心记忆文件")
        self.add_file_btn.clicked.connect(self._create_core_file)
        head.addWidget(self.add_file_btn)
        left.addLayout(head)

        self.core_list_scroll = QScrollArea()
        self.core_list_scroll.setObjectName("memoryCoreListScroll")
        self.core_list_scroll.setStyleSheet(
            "QScrollArea#memoryCoreListScroll { background: transparent; border: none; }"
            "QScrollArea#memoryCoreListScroll > QWidget > QWidget { background: transparent; }"
        )
        self.core_list_scroll.setWidgetResizable(True)
        self.core_list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.core_list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.core_list_host = QWidget()
        self.core_list_layout = QVBoxLayout(self.core_list_host)
        self.core_list_layout.setContentsMargins(0, 0, 4, 0)
        self.core_list_layout.setSpacing(3)
        self.core_list_scroll.setWidget(self.core_list_host)
        left.addWidget(self.core_list_scroll, 1)
        layout.addWidget(list_card)

        # Right: empty state / editor
        self.core_right = QStackedWidget()
        self.core_empty_card = QFrame()
        self.core_empty_card.setObjectName("card")
        self.core_empty_layout = QVBoxLayout(self.core_empty_card)
        self.core_empty_layout.setContentsMargins(20, 20, 20, 20)
        self.core_empty_layout.setSpacing(0)
        self.core_right.addWidget(self.core_empty_card)

        self.core_editor_card = QFrame()
        self.core_editor_card.setObjectName("card")
        self.core_editor_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        ev = QVBoxLayout(self.core_editor_card)
        ev.setContentsMargins(18, 16, 18, 16)
        ev.setSpacing(8)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(7)
        top.addWidget(IconLabel("brain", "secondary", 18), 0, Qt.AlignmentFlag.AlignVCenter)
        self.core_name_label = ElidedLabel("")
        self.core_name_label.setStyleSheet("font-size: 15px; font-weight: 600;")
        self.core_name_label.setMinimumWidth(72)
        top.addWidget(self.core_name_label, 1)
        self.core_count_label = make_label("0 条记忆", "pill")
        top.addWidget(self.core_count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.core_dirty_badge = make_label("未保存", "badgeWarning")
        self.core_dirty_badge.setVisible(False)
        top.addWidget(self.core_dirty_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.reset_btn = IconButton("rotate-ccw", "撤销未保存的修改", tone="secondary", size=16, icon_size=16)
        self.reset_btn.setEnabled(False)
        self.reset_btn.clicked.connect(self._discard_core)
        top.addWidget(self.reset_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.delete_file_btn = IconButton("trash-2", "删除这个核心记忆文件", tone="danger", size=16, icon_size=16)
        self.delete_file_btn.clicked.connect(self._delete_core_file)
        top.addWidget(self.delete_file_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        ev.addLayout(top)

        self.core_meta_label = make_label("", "hint", wrap=True)
        ev.addWidget(self.core_meta_label)

        self.core_error = make_label("", "errorText", wrap=True)
        self.core_error.setVisible(False)
        ev.addWidget(self.core_error)

        self.core_rows_scroll = QScrollArea()
        self.core_rows_scroll.setObjectName("memoryRowsScroll")
        self.core_rows_scroll.setStyleSheet(
            "QScrollArea#memoryRowsScroll { background: transparent; border: none; }"
            "QScrollArea#memoryRowsScroll > QWidget > QWidget { background: transparent; }"
        )
        self.core_rows_scroll.setWidgetResizable(True)
        self.core_rows_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.core_rows_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.core_rows_host = QWidget()
        self.core_rows_layout = QVBoxLayout(self.core_rows_host)
        self.core_rows_layout.setContentsMargins(0, 0, 4, 0)
        self.core_rows_layout.setSpacing(8)
        self.core_rows_scroll.setWidget(self.core_rows_host)
        ev.addWidget(self.core_rows_scroll, 1)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 2, 0, 0)
        bottom.setSpacing(8)
        self.add_memory_btn = AppButton("添加记忆", "secondary", icon_name="plus", height=34)
        self.add_memory_btn.clicked.connect(self._add_memory_row)
        bottom.addWidget(self.add_memory_btn)
        self.rows_hint = make_label("每条记忆包含时间、重要度与摘要；保存前会自动校验格式。", "hint")
        bottom.addWidget(self.rows_hint, 0, Qt.AlignmentFlag.AlignVCenter)
        bottom.addStretch(1)
        self.save_btn = AppButton("保存", "primary", icon_name="check", icon_tone="onAccent", height=34)
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._save_core)
        bottom.addWidget(self.save_btn)
        ev.addLayout(bottom)

        self.core_right.addWidget(self.core_editor_card)
        layout.addWidget(self.core_right, 1)
        return page

    def _build_temp_page(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        list_card = QFrame()
        list_card.setObjectName("card")
        list_card.setFixedWidth(296)
        left = QVBoxLayout(list_card)
        left.setContentsMargins(12, 12, 12, 12)
        left.setSpacing(10)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        head.addWidget(IconLabel("scroll-text", "secondary", 16))
        head.addWidget(make_label("临时记忆", "fieldLabel"))
        self.temp_list_count = make_label("0 个", "pill")
        head.addWidget(self.temp_list_count, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        self.clear_temp_btn = AppButton("清空", "danger", icon_name="trash-2", icon_size=14, height=30)
        self.clear_temp_btn.setToolTip("清空全部临时记忆文件（需先停止 Bot）")
        self.clear_temp_btn.clicked.connect(self._clear_temp)
        head.addWidget(self.clear_temp_btn)
        left.addLayout(head)

        self.temp_list_scroll = QScrollArea()
        self.temp_list_scroll.setObjectName("memoryTempListScroll")
        self.temp_list_scroll.setStyleSheet(
            "QScrollArea#memoryTempListScroll { background: transparent; border: none; }"
            "QScrollArea#memoryTempListScroll > QWidget > QWidget { background: transparent; }"
        )
        self.temp_list_scroll.setWidgetResizable(True)
        self.temp_list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.temp_list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.temp_list_host = QWidget()
        self.temp_list_layout = QVBoxLayout(self.temp_list_host)
        self.temp_list_layout.setContentsMargins(0, 0, 4, 0)
        self.temp_list_layout.setSpacing(3)
        self.temp_list_scroll.setWidget(self.temp_list_host)
        left.addWidget(self.temp_list_scroll, 1)
        layout.addWidget(list_card)

        self.temp_right = QStackedWidget()
        self.temp_empty_card = QFrame()
        self.temp_empty_card.setObjectName("card")
        self.temp_empty_layout = QVBoxLayout(self.temp_empty_card)
        self.temp_empty_layout.setContentsMargins(20, 20, 20, 20)
        self.temp_empty_layout.setSpacing(0)
        self.temp_right.addWidget(self.temp_empty_card)

        self.temp_viewer_card = QFrame()
        self.temp_viewer_card.setObjectName("card")
        tv = QVBoxLayout(self.temp_viewer_card)
        tv.setContentsMargins(18, 16, 18, 16)
        tv.setSpacing(8)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(7)
        top.addWidget(IconLabel("scroll-text", "secondary", 18), 0, Qt.AlignmentFlag.AlignVCenter)
        self.temp_name_label = ElidedLabel("")
        self.temp_name_label.setStyleSheet("font-size: 15px; font-weight: 600;")
        self.temp_name_label.setMinimumWidth(72)
        top.addWidget(self.temp_name_label, 1)
        self.delete_temp_btn = IconButton("trash-2", "删除这个临时记忆文件", tone="danger", size=16, icon_size=16)
        self.delete_temp_btn.clicked.connect(self._delete_temp)
        top.addWidget(self.delete_temp_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        tv.addLayout(top)
        self.temp_meta_label = make_label("", "hint", wrap=True)
        tv.addWidget(self.temp_meta_label)
        self.temp_view = QTextEdit()
        self.temp_view.setObjectName("codeEditor")
        self.temp_view.setReadOnly(True)
        self.temp_view.setAcceptRichText(False)
        self.temp_view.setPlaceholderText("这个临时记忆文件是空的。")
        self.temp_view.setMinimumHeight(200)
        self.temp_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        tv.addWidget(self.temp_view, 1)
        self.temp_right.addWidget(self.temp_viewer_card)
        layout.addWidget(self.temp_right, 1)
        return page

    def _install_shortcuts(self) -> None:
        self._save_shortcut = QShortcut(QKeySequence.StandardKey.Save, self)
        self._save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._save_shortcut.activated.connect(self._on_save_shortcut)

    def _on_save_shortcut(self) -> None:
        if self._tab_index == 0:
            self._save_core()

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

    def _bot_state(self) -> str:
        fn = getattr(self.window_ref, "bot_state", None)
        if callable(fn):
            try:
                state = fn() or {}
                return str(state.get("state", "stopped"))
            except Exception:
                return "stopped"
        return "stopped"

    @staticmethod
    def _is_locked(state: str) -> bool:
        return state in _LOCKED_STATES

    def _core_file(self, filename: str | None) -> dict[str, Any] | None:
        for row in self._core_files:
            if row.get("filename") == filename:
                return row
        return None

    def _temp_file(self, filename: str | None) -> dict[str, Any] | None:
        for row in self._temp_files:
            if row.get("filename") == filename:
                return row
        return None

    def _poll_state(self) -> None:
        if not self.isVisible():
            return
        state = self._bot_state()
        if state != self._state:
            self.refresh()

    # ------------------------------------------------------------------ refresh
    def refresh(self) -> None:
        state = self._bot_state()
        self._state = state
        self._locked = self._is_locked(state)

        try:
            cfg = load_config()
            listen = cfg.get("LISTEN_LIST", [])
        except Exception:
            listen = []
        self._listen = [
            (str(item[0]), str(item[1]))
            for item in listen
            if isinstance(item, (list, tuple)) and len(item) >= 2
        ]

        try:
            self._core_files = memory.list_core_memory_files()
        except Exception as exc:
            self._core_files = []
            self._toast(f"读取核心记忆列表失败：{exc}", "error")
        try:
            self._temp_files = memory.list_temp_logs()
        except Exception as exc:
            self._temp_files = []
            self._toast(f"读取临时记忆列表失败：{exc}", "error")

        # Core selection
        core_names = {str(f["filename"]) for f in self._core_files}
        if self._current_core and self._current_core not in core_names:
            self._current_core = None
            self._dirty = False
        if self._current_core is None and self._core_files:
            self._current_core = str(self._core_files[0]["filename"])
            self._dirty = False
        if self._dirty and self._locked and self._current_core:
            self._dirty = False
            self._toast("Bot 正在运行，未保存的记忆修改已放弃。", "warning")

        self._render_core_list()

        # Temp selection
        temp_names = {str(f["filename"]) for f in self._temp_files}
        if self._current_temp and self._current_temp not in temp_names:
            self._current_temp = None
        if self._current_temp is None and self._temp_files:
            self._current_temp = str(self._temp_files[0]["filename"])
        self._render_temp_list()

        # Core content
        if self._current_core:
            if not self._dirty:
                self._load_core(self._current_core)
            else:
                self._update_core_header()
                self._apply_editability()
            self.core_right.setCurrentWidget(self.core_editor_card)
        else:
            self._show_core_empty()

        # Temp content (always viewable)
        self._load_temp(self._current_temp)

        self._update_tab_labels()
        self._update_lock_ui()
        self._update_dirty_ui()

    def on_shown(self) -> None:
        self.refresh()

    # ------------------------------------------------------------------ core list
    def _render_core_list(self) -> None:
        clear_layout(self.core_list_layout)
        self._core_items = {}
        self.core_list_count.setText(f"{len(self._core_files)} 个")
        if not self._core_files:
            hint = make_label(
                "还没有核心记忆文件。\n点击上方「新建」为监听对象创建，Bot 聊天时也会自动生成。",
                "hint",
                wrap=True,
            )
            hint.setContentsMargins(6, 12, 6, 6)
            self.core_list_layout.addWidget(hint)
            self.core_list_layout.addStretch(1)
            return
        for file in self._core_files:
            filename = str(file["filename"])
            meta = f"{int(file.get('memory_count', 0))} 条记忆 · {file.get('last_modified', '—')}"
            item = MemoryFileItem(
                str(file.get("display_name", filename)),
                meta,
                icon_name="file-text",
                active=(filename == self._current_core),
            )
            item.setToolTip(f"{filename}\n{meta}")
            item.clicked.connect(lambda f=filename: self._on_core_clicked(f))
            self._core_items[filename] = item
            self.core_list_layout.addWidget(item)
        self.core_list_layout.addStretch(1)

    def _refresh_core_active(self) -> None:
        for filename, item in self._core_items.items():
            item.set_active(filename == self._current_core)

    def _on_core_clicked(self, filename: str) -> None:
        if filename == self._current_core:
            return
        if self._dirty:
            current = self._core_file(self._current_core)
            name = current.get("display_name") if current else "当前记忆"
            if not confirm(
                self.window_ref,
                "放弃未保存的修改？",
                f"「{name}」有未保存的修改，切换文件后这些修改会丢失。",
                confirm_text="放弃修改并切换",
                cancel_text="继续编辑",
                danger=True,
            ):
                return
        self._dirty = False
        self._current_core = filename
        self._refresh_core_active()
        self._load_core(filename)
        self._clear_core_error()
        self._update_dirty_ui()
        self._update_lock_ui()

    # ------------------------------------------------------------------ core editor
    def _show_core_empty(self) -> None:
        clear_layout(self.core_empty_layout)
        if not self._listen:
            action = AppButton("去添加监听对象", "primary", icon_name="users", icon_tone="onAccent", height=36)
            action.clicked.connect(lambda: self._call("show_page", "users"))
            es = EmptyState(
                "brain",
                "还没有核心记忆",
                "核心记忆让角色跨对话记住重要的事。请先到「监听与用户」添加要自动回复的微信好友或群聊，再为它创建记忆文件。",
                action=action,
            )
        else:
            action = AppButton("为监听对象创建", "primary", icon_name="plus", icon_tone="onAccent", height=36)
            action.clicked.connect(self._create_core_file)
            if self._locked:
                action.setEnabled(False)
                action.setToolTip("请先停止 Bot 再创建记忆文件")
            es = EmptyState(
                "brain",
                "还没有核心记忆",
                "核心记忆让角色跨对话记住重要的事。Bot 在聊天中会自动总结；你也可以在这里为监听对象创建记忆文件并手动编辑。",
                action=action,
            )
        _prepare_empty_state(es)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(0)
        host_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        host_layout.addWidget(es)
        self.core_empty_layout.addWidget(host)
        self.core_right.setCurrentWidget(self.core_empty_card)

    def _show_temp_empty(self) -> None:
        clear_layout(self.temp_empty_layout)
        if not self._temp_files:
            es = EmptyState(
                "scroll-text",
                "还没有临时记忆",
                "Bot 在聊天过程中会把最近的对话记录到临时记忆，用于总结核心记忆。停止 Bot 后可以在这里查看与清理。",
            )
        else:
            es = EmptyState("scroll-text", "选择一个临时记忆", "在左侧列表中选择要查看的聊天记录。")
        _prepare_empty_state(es)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(0)
        host_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        host_layout.addWidget(es)
        self.temp_empty_layout.addWidget(host)
        self.temp_right.setCurrentWidget(self.temp_empty_card)

    def _load_core(self, filename: str) -> None:
        self._clear_core_error()
        try:
            entries = memory.get_core_memory(filename)
        except Exception as exc:
            entries = []
            self._set_core_error(f"读取记忆文件失败：{exc}")
        self._build_core_rows(entries)
        self._dirty = False
        self._update_core_header()
        self._update_dirty_ui()
        self._apply_editability()

    def _build_core_rows(self, entries: list[dict[str, Any]]) -> None:
        self._loading_rows = True
        clear_layout(self.core_rows_layout)
        self._core_rows = []
        for entry in entries:
            row = self._make_memory_row(entry)
            self._core_rows.append(row)
            self.core_rows_layout.addWidget(row)
        if not entries:
            hint_host = QWidget()
            hint_layout = QVBoxLayout(hint_host)
            hint_layout.setContentsMargins(8, 26, 8, 26)
            hint_layout.setSpacing(7)
            hint_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hint_layout.addWidget(IconLabel("brain", "tertiary", 26), 0, Qt.AlignmentFlag.AlignHCenter)
            hint_layout.addWidget(make_label("还没有核心记忆", "cardTitle", alignment=Qt.AlignmentFlag.AlignHCenter))
            desc = make_label(
                "点击下方「添加记忆」手动记录重要的事；Bot 在聊天中也会自动总结并写入这里。",
                "hint",
                wrap=True,
                alignment=Qt.AlignmentFlag.AlignHCenter,
            )
            desc.setMaximumWidth(380)
            hint_layout.addWidget(desc, 0, Qt.AlignmentFlag.AlignHCenter)
            self.core_rows_layout.addWidget(hint_host)
        self.core_rows_layout.addStretch(1)
        self._loading_rows = False
        QTimer.singleShot(0, self._adjust_rows)

    def _make_memory_row(self, entry: dict[str, Any]) -> MemoryRow:
        row = MemoryRow(entry, editable=not self._locked)
        row.changed.connect(self._on_row_changed)
        row.remove_requested.connect(lambda r=row: self._remove_memory_row(r))
        return row

    def _adjust_rows(self) -> None:
        for row in self._core_rows:
            try:
                row.adjust_height()
            except RuntimeError:
                pass

    def _on_row_changed(self) -> None:
        if self._loading_rows:
            return
        self._clear_core_error()
        self._set_dirty(True)

    def _set_dirty(self, value: bool) -> None:
        self._dirty = value
        self._update_dirty_ui()

    def _update_dirty_ui(self) -> None:
        self.core_dirty_badge.setVisible(bool(self._dirty))
        editable = (not self._locked) and bool(self._current_core)
        self.save_btn.setEnabled(editable and self._dirty)
        self.reset_btn.setEnabled(editable and self._dirty)

    def _apply_editability(self) -> None:
        editable = not self._locked
        for row in self._core_rows:
            row.set_editable(editable)
        self.add_memory_btn.setEnabled(editable and bool(self._current_core))
        self.delete_file_btn.setEnabled(editable and bool(self._current_core))
        self.reset_btn.setEnabled(editable and self._dirty)
        self.save_btn.setEnabled(editable and self._dirty)

    def _update_core_header(self) -> None:
        file = self._core_file(self._current_core)
        display = str(file.get("display_name", self._current_core or "")) if file else str(self._current_core or "")
        self.core_name_label.setText(display)
        self.core_name_label.setToolTip(str(self._current_core or ""))
        self.core_count_label.setText(f"{len(self._core_rows)} 条记忆")
        if file:
            self.core_meta_label.setText(
                f"{file.get('filename', '')} · 最后修改 {file.get('last_modified', '—')} · {_human_size(file.get('size', 0))}"
            )
        else:
            self.core_meta_label.setText(str(self._current_core or ""))

    def _show_core_error(self, message: str) -> None:
        self._set_core_error(message)

    def _set_core_error(self, message: str) -> None:
        self.core_error.setText(message)
        self.core_error.setVisible(bool(message))

    def _clear_core_error(self) -> None:
        if self.core_error.isVisible() or self.core_error.text():
            self.core_error.setText("")
            self.core_error.setVisible(False)

    # ------------------------------------------------------------------ core actions
    def _add_memory_row(self) -> None:
        if self._locked:
            self._toast("Bot 正在运行，请先停止 Bot 再编辑记忆。", "warning")
            self._update_lock_ui()
            return
        if not self._current_core:
            return
        entry = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %A %H:%M"),
            "importance": 5,
            "summary": "",
        }
        if not self._core_rows:
            self._build_core_rows([entry])
            self._set_dirty(True)
            QTimer.singleShot(0, self._focus_last_memory)
            return
        row = self._make_memory_row(entry)
        self._core_rows.append(row)
        self.core_rows_layout.insertWidget(self.core_rows_layout.count() - 1, row)
        self._set_dirty(True)
        row.summary_edit.setFocus()
        QTimer.singleShot(0, self._scroll_rows_to_bottom)

    def _focus_last_memory(self) -> None:
        if self._core_rows:
            row = self._core_rows[-1]
            row.summary_edit.setFocus()
            self._scroll_rows_to_bottom()
            self._adjust_rows()

    def _scroll_rows_to_bottom(self) -> None:
        bar = self.core_rows_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _remove_memory_row(self, row: MemoryRow) -> None:
        if self._locked:
            self._toast("Bot 正在运行，请先停止 Bot 再编辑记忆。", "warning")
            return
        if row not in self._core_rows:
            return
        self._core_rows.remove(row)
        self.core_rows_layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        self._clear_core_error()
        if not self._core_rows:
            self._build_core_rows([])
        self._set_dirty(True)
        self._update_core_header()

    def _save_core(self) -> None:
        if not self._current_core:
            return
        if self._locked:
            self._toast("Bot 正在运行，请先停止 Bot 再保存记忆。", "warning")
            self._update_lock_ui()
            return
        self._clear_core_error()
        rows: list[MemoryRow] = list(self._core_rows)
        items: list[dict[str, Any]] = []
        for index, row in enumerate(rows, start=1):
            item = row.to_dict()
            if not item["summary"]:
                message = f"第 {index} 条记忆的摘要不能为空，请填写内容或删除这一条。"
                self._set_core_error(message)
                self._toast(message, "error")
                row.summary_edit.setFocus()
                self._scroll_row_into_view(row)
                return
            items.append(item)
        try:
            clean = memory.save_core_memory(self._current_core, items)
        except Exception as exc:
            message = str(exc) or "保存失败，请重试。"
            self._set_core_error(f"保存失败：{message}")
            self._toast(f"保存失败：{message}", "error")
            return
        self._build_core_rows(clean)
        self._dirty = False
        try:
            self._core_files = memory.list_core_memory_files()
        except Exception:
            pass
        self._update_core_header()
        self._render_core_list()
        self._update_tab_labels()
        self._update_dirty_ui()
        self._update_lock_ui()
        self._call("on_data_changed")
        self._toast("核心记忆已保存。", "success")

    def _scroll_row_into_view(self, row: MemoryRow) -> None:
        try:
            self.core_rows_scroll.ensureWidgetVisible(row, 0, 30)
        except Exception:
            pass

    def _discard_core(self) -> None:
        if not self._dirty or not self._current_core:
            return
        file = self._core_file(self._current_core)
        name = file.get("display_name") if file else "当前记忆"
        if not confirm(
            self.window_ref,
            "放弃未保存的修改",
            f"确定放弃「{name}」未保存的修改，恢复为已保存的内容吗？",
            confirm_text="放弃修改",
            cancel_text="继续编辑",
            danger=True,
        ):
            return
        self._clear_core_error()
        self._load_core(self._current_core)
        self._update_lock_ui()
        self._toast("已恢复为已保存的记忆内容。", "info")

    def _delete_core_file(self) -> None:
        if not self._current_core:
            return
        if self._locked:
            self._toast("Bot 正在运行，请先停止 Bot 再删除记忆文件。", "warning")
            self._update_lock_ui()
            return
        filename = self._current_core
        file = self._core_file(filename)
        name = file.get("display_name") if file else filename
        count = len(self._core_rows)
        if self._dirty:
            message = f"「{name}」有未保存的修改。确定删除这个核心记忆文件（共 {count} 条记忆）吗？\n\n删除后无法恢复。"
        else:
            message = f"确定删除「{name}」的核心记忆文件（共 {count} 条记忆）吗？\n\n删除后无法恢复。"
        if not confirm(
            self.window_ref,
            "删除核心记忆文件",
            message,
            confirm_text="删除文件",
            cancel_text="取消",
            danger=True,
        ):
            return
        try:
            memory.delete_core_memory(filename)
        except Exception as exc:
            error(self.window_ref, "删除失败", str(exc) or "删除核心记忆文件失败，请重试。")
            return
        self._dirty = False
        self._current_core = None
        self._clear_core_error()
        self.refresh()
        self._call("on_data_changed")
        self._toast(f"已删除「{name}」的核心记忆文件。", "success")

    def _create_core_file(self) -> None:
        if self._locked:
            self._toast("Bot 正在运行，请先停止 Bot 再新建记忆文件。", "warning")
            self._update_lock_ui()
            return
        if not self._listen:
            info(
                self.window_ref,
                "还没有监听对象",
                "请先到「监听与用户」添加要自动回复的微信好友或群聊，再为它创建核心记忆文件。",
            )
            return
        if self._dirty:
            if not confirm(
                self.window_ref,
                "有未保存的修改",
                "当前记忆有未保存的修改。新建记忆文件后这些修改会丢失，确定继续吗？",
                confirm_text="放弃修改并新建",
                cancel_text="继续编辑",
                danger=True,
            ):
                return
        existing = {str(f["filename"]) for f in self._core_files}
        options: list[dict[str, str]] = []
        for user, prompt in self._listen:
            filename = f"{memory.sanitize_name(user)}_{memory.sanitize_name(prompt)}_core_memory.json"
            if filename not in existing:
                options.append({"user": user, "prompt": prompt, "filename": filename})
        if not options:
            info(
                self.window_ref,
                "无需新建",
                "所有监听对象都已有核心记忆文件，可直接在左侧列表中选择要查看或编辑的文件。",
            )
            return
        dialog = CreateMemoryDialog(self.window_ref, options)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        existed = dialog.result_filename in existing
        try:
            filename = memory.create_core_memory_file(dialog.result_user)
        except Exception as exc:
            error(self.window_ref, "创建失败", str(exc) or "创建核心记忆文件失败，请重试。")
            return
        self._dirty = False
        self._current_core = filename
        self._clear_core_error()
        self.refresh()
        self._call("on_data_changed")
        if existed:
            self._toast("该会话已有核心记忆文件，已为你打开。", "info")
        else:
            file = self._core_file(filename)
            name = file.get("display_name") if file else filename
            self._toast(f"已创建「{name}」的核心记忆文件。", "success")

    # ------------------------------------------------------------------ temp list / viewer
    def _render_temp_list(self) -> None:
        clear_layout(self.temp_list_layout)
        self._temp_items = {}
        self.temp_list_count.setText(f"{len(self._temp_files)} 个")
        if not self._temp_files:
            hint = make_label(
                "还没有临时记忆。\nBot 聊天时会把最近的对话记录在这里，用于总结核心记忆。",
                "hint",
                wrap=True,
            )
            hint.setContentsMargins(6, 12, 6, 6)
            self.temp_list_layout.addWidget(hint)
            self.temp_list_layout.addStretch(1)
            return
        for file in self._temp_files:
            filename = str(file["filename"])
            meta = f"{int(file.get('lines', 0))} 行 · {_human_size(file.get('size', 0))} · {file.get('last_modified', '—')}"
            preview = str(file.get("preview", "") or "")
            item = MemoryFileItem(
                _temp_display(file),
                meta,
                preview=preview or "（空文件）",
                icon_name="scroll-text",
                active=(filename == self._current_temp),
            )
            item.setToolTip(f"{filename}\n{meta}")
            item.clicked.connect(lambda f=filename: self._on_temp_clicked(f))
            self._temp_items[filename] = item
            self.temp_list_layout.addWidget(item)
        self.temp_list_layout.addStretch(1)

    def _refresh_temp_active(self) -> None:
        for filename, item in self._temp_items.items():
            item.set_active(filename == self._current_temp)

    def _on_temp_clicked(self, filename: str) -> None:
        if filename == self._current_temp:
            return
        self._current_temp = filename
        self._refresh_temp_active()
        self._load_temp(filename)
        self._update_lock_ui()

    def _load_temp(self, filename: str | None) -> None:
        if not filename:
            self._show_temp_empty()
            return
        file = self._temp_file(filename)
        display = _temp_display(file) if file else filename
        try:
            content = memory.get_temp_log(filename)
        except Exception as exc:
            content = ""
            self._toast(f"读取临时记忆失败：{exc}", "error")
        self.temp_view.setPlainText(content)
        self.temp_name_label.setText(display)
        self.temp_name_label.setToolTip(filename)
        if file:
            self.temp_meta_label.setText(
                f"{filename} · {int(file.get('lines', 0))} 行 · {_human_size(file.get('size', 0))} · 最后修改 {file.get('last_modified', '—')}"
            )
        else:
            self.temp_meta_label.setText(filename)
        self.temp_right.setCurrentWidget(self.temp_viewer_card)

    def _delete_temp(self) -> None:
        if not self._current_temp:
            return
        if self._locked:
            self._toast("Bot 正在运行，请先停止 Bot 再删除临时记忆。", "warning")
            self._update_lock_ui()
            return
        filename = self._current_temp
        file = self._temp_file(filename)
        name = _temp_display(file) if file else filename
        if not confirm(
            self.window_ref,
            "删除临时记忆",
            f"确定删除「{name}」的临时记忆文件吗？\n\n删除后无法恢复。",
            confirm_text="删除",
            cancel_text="取消",
            danger=True,
        ):
            return
        try:
            memory.delete_temp_log(filename)
        except Exception as exc:
            error(self.window_ref, "删除失败", str(exc) or "删除临时记忆失败，请重试。")
            return
        self._current_temp = None
        self.refresh()
        self._call("on_data_changed")
        self._toast(f"已删除「{name}」的临时记忆。", "success")

    def _clear_temp(self) -> None:
        if self._locked:
            self._toast("Bot 正在运行，请先停止 Bot 再清空临时记忆。", "warning")
            self._update_lock_ui()
            return
        if not self._temp_files:
            self._toast("没有可清空的临时记忆。", "info")
            return
        count = len(self._temp_files)
        if not confirm(
            self.window_ref,
            "清空全部临时记忆",
            f"确定清空全部 {count} 个临时记忆文件吗？\n\n清空后无法恢复，Bot 需要重新积累最近的聊天记录。",
            confirm_text="全部清空",
            cancel_text="取消",
            danger=True,
        ):
            return
        try:
            removed = memory.clear_temp_logs()
        except Exception as exc:
            error(self.window_ref, "清空失败", str(exc) or "清空临时记忆失败，请重试。")
            return
        self._current_temp = None
        self.refresh()
        self._call("on_data_changed")
        self._toast(f"已清空 {removed} 个临时记忆文件。", "success")

    # ------------------------------------------------------------------ lock / tabs
    def _activate_tab(self, index: int) -> None:
        self._tab_index = index
        self.stack.setCurrentIndex(index)
        self.refresh()

    def _update_tab_labels(self) -> None:
        self.core_tab.setText(f"核心记忆 {len(self._core_files)}")
        self.temp_tab.setText(f"临时记忆 {len(self._temp_files)}")
        self.tab_hint.setText("Bot 运行中 · 当前只读" if self._locked else "Bot 已停止 · 可编辑")

    def _update_lock_ui(self) -> None:
        locked = self._locked
        if locked:
            if self.banner.objectName() != "warningCard":
                self.banner.setObjectName("warningCard")
                repolish(self.banner)
            self.banner_icon.set_icon("ban", "warning")
            self.banner_label.setText(
                "Bot 正在运行。为避免与 Bot 同时写入记忆文件，新增、编辑、保存、删除与清空操作已暂时锁定；查看不受影响。停止 Bot 后即可编辑。"
            )
            self.stop_btn.setVisible(True)
            if self._state == "stopping":
                self.stop_btn.setText("正在停止…")
                self.stop_btn.setEnabled(False)
            else:
                self.stop_btn.setText("停止 Bot")
                self.stop_btn.setEnabled(True)
        else:
            if self.banner.objectName() != "cardFlat":
                self.banner.setObjectName("cardFlat")
                repolish(self.banner)
            self.banner_icon.set_icon("info", "secondary")
            self.banner_label.setText(
                "Bot 已停止，可以编辑核心记忆与清理临时记忆。保存前会自动校验格式；Bot 运行期间这些编辑操作会自动锁定，避免与 Bot 同时写入。"
            )
            self.stop_btn.setVisible(False)

        self.add_file_btn.setEnabled(not locked and bool(self._listen))
        if locked:
            self.add_file_btn.setToolTip("请先停止 Bot 再新建记忆文件")
        elif not self._listen:
            self.add_file_btn.setToolTip("请先在「监听与用户」中添加监听对象")
        else:
            self.add_file_btn.setToolTip("为监听对象创建核心记忆文件")
        self.clear_temp_btn.setEnabled(not locked and bool(self._temp_files))
        self.delete_temp_btn.setEnabled(not locked and bool(self._current_temp))
        self._apply_editability()

    def _stop_bot(self) -> None:
        if self._state not in ("running", "starting"):
            return
        self._call("stop_bot")
        self._toast("正在停止 Bot，停止后即可编辑记忆…", "info")
        self._state = "stopping"
        self._update_lock_ui()
