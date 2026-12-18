# -*- coding: utf-8 -*-
"""Live monochrome log viewer for the bot process and desktop runtime."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app import data_ops, paths
from ui.dialogs import error
from ui.icons import IconLabel, icon_pixmap
from ui.theme import theme
from ui.widgets import AppButton, IconButton, PageHeader, ToggleSwitch, make_label

_MAX_LINES = 1500
_STORE_LIMIT = 8000
_RECENT_LIMIT = 1500

# The log panel is always dark, so these accents are tuned for a dark surface
# instead of reusing the light-theme semantic colours.
_LEVEL_COLORS = {
    "ERROR": "#FF7B72",
    "CRITICAL": "#FF7B72",
    "WARNING": "#E5B45E",
    "WARN": "#E5B45E",
    "INFO": "#B9B9BF",
    "DEBUG": "#85858A",
    "NOTICE": "#B9B9BF",
}


def _source_label(source: str) -> str:
    return "Bot" if source == "bot" else "系统"


def _normalize_entry(raw: dict[str, Any], seq: int) -> dict[str, Any]:
    level = str(raw.get("level", "INFO") or "INFO").strip().upper()
    if level == "WARN":
        level = "WARNING"
    elif level == "FATAL":
        level = "CRITICAL"
    source = str(raw.get("source", "system") or "system").strip().lower()
    message = str(raw.get("message", "") or "").replace("\r\n", "\n").replace("\r", "\n")
    message = " ⏎ ".join(part.strip() for part in message.split("\n") if part.strip())
    time_text = str(raw.get("time", "") or "").strip()
    if not time_text:
        time_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return {"seq": seq, "time": time_text, "level": level, "source": source, "message": message}


def _entry_line(entry: dict[str, Any]) -> str:
    level = str(entry.get("level", "INFO"))
    source = _source_label(str(entry.get("source", "system")))
    return f"{entry.get('time', '')}  {level:<7}  {source:<4}  {entry.get('message', '')}"


class _LogSearchEdit(QLineEdit):
    def __init__(self, placeholder: str = "搜索日志", parent: QWidget | None = None) -> None:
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


class LogsPage(QWidget):
    def __init__(self, window: Any) -> None:
        super().__init__()
        self.window_ref = window
        self._entries: dict[int, dict[str, Any]] = {}
        self._displayed: list[dict[str, Any]] = []
        self._fallback_seq = 0
        self._max_seq = 0
        self._cleared_upto = 0
        self._filtered_count = 0
        self._pending_render = False
        self._showing_empty = True
        self._auto_scroll = True
        self._level_filter = ""
        self._source_filter = ""
        self._search = ""
        self._build_ui()
        self._install_shortcuts()
        self._render_all(keep_scroll=False)

    # ------------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header_wrap = QWidget()
        header_layout = QHBoxLayout(header_wrap)
        header_layout.setContentsMargins(32, 20, 28, 12)
        header_layout.setSpacing(10)
        self.header = PageHeader("运行日志", "Bot 与桌面端的实时运行记录，用于排查启动与回复问题")
        self.refresh_btn = IconButton("refresh-cw", "重新加载日志", tone="secondary", size=16, icon_size=16)
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)
        self.header.add_action(self.refresh_btn)
        self.folder_btn = AppButton("打开日志目录", "secondary", icon_name="folder-open", height=34)
        self.folder_btn.setToolTip("在资源管理器中打开日志文件夹（desktop.log / bot.log）")
        self.folder_btn.clicked.connect(self._open_logs_folder)
        self.header.add_action(self.folder_btn)
        self.export_btn = AppButton("导出日志", "secondary", icon_name="download", height=34)
        self.export_btn.setToolTip("将当前筛选出的日志保存为文本文件")
        self.export_btn.clicked.connect(self._export_logs)
        self.header.add_action(self.export_btn)
        header_layout.addWidget(self.header, 1)
        root.addWidget(header_wrap)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(32, 8, 28, 24)
        body_layout.setSpacing(10)
        root.addWidget(body, 1)

        # Toolbar: filters, search, copy, clear view
        toolbar = QFrame()
        toolbar.setObjectName("cardFlat")
        tb = QHBoxLayout(toolbar)
        tb.setContentsMargins(10, 8, 10, 8)
        tb.setSpacing(8)
        self.level_combo = QComboBox()
        self.level_combo.addItem("全部级别", "")
        self.level_combo.addItem("错误 (ERROR)", "ERROR")
        self.level_combo.addItem("警告 (WARNING)", "WARNING")
        self.level_combo.addItem("信息 (INFO)", "INFO")
        self.level_combo.setMinimumWidth(126)
        self.level_combo.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.level_combo.setToolTip("按日志级别筛选；信息包含 INFO / DEBUG 等级别")
        self.level_combo.currentIndexChanged.connect(self._on_level_changed)
        tb.addWidget(self.level_combo)
        self.source_combo = QComboBox()
        self.source_combo.addItem("全部来源", "")
        self.source_combo.addItem("Bot 进程", "bot")
        self.source_combo.addItem("桌面端", "system")
        self.source_combo.setMinimumWidth(112)
        self.source_combo.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.source_combo.setToolTip("按日志来源筛选：Bot 进程或桌面端")
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        tb.addWidget(self.source_combo)
        self.search = _LogSearchEdit("搜索日志内容、级别或时间…")
        self.search.setToolTip("搜索当前日志（Ctrl+F 聚焦搜索框）")
        self.search.textChanged.connect(self._on_search_changed)
        tb.addWidget(self.search, 1)
        self.copy_btn = IconButton("copy", "复制当前可见的日志", tone="secondary", size=16, icon_size=16)
        self.copy_btn.clicked.connect(self._copy_visible)
        tb.addWidget(self.copy_btn)
        self.clear_btn = IconButton("trash-2", "清空当前视图（不会删除磁盘上的日志文件）", tone="secondary", size=16, icon_size=16)
        self.clear_btn.clicked.connect(self._clear_view)
        tb.addWidget(self.clear_btn)
        body_layout.addWidget(toolbar)

        # Meta row: counts + auto-scroll
        meta = QHBoxLayout()
        meta.setContentsMargins(4, 0, 4, 0)
        meta.setSpacing(8)
        self.count_label = make_label("共 0 条日志", "hint")
        meta.addWidget(self.count_label, 1)
        meta.addWidget(IconLabel("arrow-down", "tertiary", 14), 0, Qt.AlignmentFlag.AlignVCenter)
        auto_label = make_label("自动滚动", "hint")
        auto_label.setToolTip("开启后，新日志到达时会自动滚动到底部")
        meta.addWidget(auto_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.auto_toggle = ToggleSwitch(True)
        self.auto_toggle.setToolTip("开启后，新日志到达时会自动滚动到底部")
        self.auto_toggle.toggled.connect(self._on_auto_scroll_toggled)
        meta.addWidget(self.auto_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        body_layout.addLayout(meta)

        # Empty panel + log view
        self.log_stack = QStackedWidget()
        self.empty_panel = QFrame()
        self.empty_panel.setObjectName("logEmpty")
        el = QVBoxLayout(self.empty_panel)
        el.setContentsMargins(24, 40, 24, 40)
        el.setSpacing(9)
        el.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_icon = QLabel()
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_icon.setFixedSize(30, 30)
        el.addWidget(self.empty_icon, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty_title = QLabel("暂无运行日志")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(self.empty_title)
        self.empty_desc = QLabel("")
        self.empty_desc.setWordWrap(True)
        self.empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_desc.setMaximumWidth(460)
        el.addWidget(self.empty_desc, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty_action = AppButton("清除筛选", "ghost", height=32)
        self.empty_action.setStyleSheet(
            "QPushButton { background: rgba(255, 255, 255, 0.08); color: #E7E7E9; border: 1px solid #3A3A3F;"
            " border-radius: 9px; padding: 6px 14px; font-weight: 500; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.15); }"
        )
        self.empty_action.clicked.connect(self._clear_filters)
        self.empty_action.setVisible(False)
        el.addSpacing(4)
        el.addWidget(self.empty_action, 0, Qt.AlignmentFlag.AlignHCenter)
        self.log_stack.addWidget(self.empty_panel)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setUndoRedoEnabled(False)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.log_view.setMaximumBlockCount(_MAX_LINES)
        self.log_view.setFrameShape(QFrame.Shape.NoFrame)
        self.log_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.log_view.setMinimumHeight(220)
        self.log_stack.addWidget(self.log_view)
        body_layout.addWidget(self.log_stack, 1)

        self._style_empty_panel()

    def _install_shortcuts(self) -> None:
        self._find_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self._find_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._find_shortcut.activated.connect(self._focus_search)

    def _focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    # ------------------------------------------------------------------ helpers
    def _toast(self, message: str, kind: str = "success") -> None:
        fn = getattr(self.window_ref, "show_toast", None)
        if callable(fn):
            try:
                fn(message, kind)
            except Exception:
                pass

    def _has_active_filters(self) -> bool:
        return bool(self._level_filter or self._source_filter or self._search.strip())

    def _matches(self, entry: dict[str, Any]) -> bool:
        level = entry.get("level", "INFO")
        if self._level_filter == "ERROR":
            if level not in ("ERROR", "CRITICAL"):
                return False
        elif self._level_filter == "WARNING":
            if level not in ("WARNING", "WARN"):
                return False
        elif self._level_filter == "INFO":
            if level in ("ERROR", "CRITICAL", "WARNING", "WARN"):
                return False
        source = entry.get("source", "system")
        if self._source_filter == "bot" and source != "bot":
            return False
        if self._source_filter == "system" and source == "bot":
            return False
        needle = self._search.strip().lower()
        if needle:
            haystack = " ".join(
                [
                    str(entry.get("time", "")),
                    str(level),
                    _source_label(str(source)),
                    str(source),
                    str(entry.get("message", "")),
                ]
            ).lower()
            if needle not in haystack:
                return False
        return True

    # ------------------------------------------------------------------ store / ingest
    def _store_entries(self, raw_entries: Any, *, use_cutoff: bool = True) -> list[dict[str, Any]]:
        added: list[dict[str, Any]] = []
        if not raw_entries:
            return added
        for raw in raw_entries:
            if not isinstance(raw, dict):
                continue
            seq: int | None
            try:
                seq = int(raw.get("seq"))
            except (TypeError, ValueError):
                seq = None
            if seq is not None:
                if use_cutoff and seq > 0 and seq <= self._cleared_upto:
                    continue
                if seq in self._entries:
                    continue
                if seq > self._max_seq:
                    self._max_seq = seq
            else:
                self._fallback_seq -= 1
                seq = self._fallback_seq
            entry = _normalize_entry(raw, seq)
            self._entries[seq] = entry
            added.append(entry)
        if added and len(self._entries) > _STORE_LIMIT:
            overflow = len(self._entries) - _STORE_LIMIT
            for key in sorted(self._entries.keys())[:overflow]:
                self._entries.pop(key, None)
            self._filtered_count = sum(1 for entry in self._entries.values() if self._matches(entry))
        return added

    def _pull_recent(self) -> None:
        runner = getattr(self.window_ref, "bot_runner", None)
        if runner is None:
            return
        rows: Any = None
        try:
            rows = runner.recent_logs(_RECENT_LIMIT)
        except Exception:
            try:
                rows = runner.get_logs(0, _RECENT_LIMIT)
            except Exception:
                rows = None
        if rows:
            self._store_entries(rows)

    def ingest(self, entries: Any) -> None:
        """Fast entry point called by MainWindow's ~400ms poller."""
        if not entries:
            return
        added = self._store_entries(entries)
        if not added:
            return
        if not self.isVisible():
            self._pending_render = True
            return
        passing = [entry for entry in added if self._matches(entry)]
        if self._pending_render or self._showing_empty:
            if passing or self._pending_render:
                self._render_all(keep_scroll=True)
            else:
                self._update_counts()
            return
        if not passing:
            self._update_counts()
            return
        self._displayed.extend(passing)
        if len(self._displayed) > _MAX_LINES:
            self._displayed = self._displayed[-_MAX_LINES:]
        self._filtered_count += len(passing)
        self._append_entries(passing)
        self._update_counts()
        if self._auto_scroll:
            self._scroll_to_bottom_later()

    # ------------------------------------------------------------------ public API
    def refresh(self) -> None:
        self._pull_recent()
        self._render_all(keep_scroll=True)

    def on_shown(self) -> None:
        self.refresh()

    # ------------------------------------------------------------------ rendering
    def _render_all(self, *, keep_scroll: bool = True) -> None:
        self._pending_render = False
        entries = [self._entries[key] for key in sorted(self._entries.keys())]
        filtered = [entry for entry in entries if self._matches(entry)]
        self._filtered_count = len(filtered)
        displayed = filtered[-_MAX_LINES:]
        self._displayed = displayed

        scroll_value = 0
        if keep_scroll and not self._auto_scroll:
            scroll_value = self.log_view.verticalScrollBar().value()

        self.log_view.clear()
        if displayed:
            self._append_entries(displayed)
            self._showing_empty = False
            self.log_stack.setCurrentWidget(self.log_view)
        else:
            self._showing_empty = True
            self.log_stack.setCurrentWidget(self.empty_panel)

        self._update_empty_state(bool(entries), bool(filtered))
        self._style_empty_panel()
        self._update_counts()

        if displayed:
            if self._auto_scroll:
                self._scroll_to_bottom_later()
            elif keep_scroll and scroll_value > 0:
                QTimer.singleShot(0, lambda value=scroll_value: self.log_view.verticalScrollBar().setValue(value))

    def _append_entries(self, entries: list[dict[str, Any]]) -> None:
        if not entries:
            return
        document = self.log_view.document()
        cursor = QTextCursor(document)
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not document.isEmpty():
            cursor.insertBlock()
        for index, entry in enumerate(entries):
            if index > 0:
                cursor.insertBlock()
            self._insert_entry(cursor, entry)

    def _insert_entry(self, cursor: QTextCursor, entry: dict[str, Any]) -> None:
        tokens = theme.tokens()
        muted = QColor(tokens["log_muted"])
        text_color = QColor(tokens["log_text"])
        time_format = QTextCharFormat()
        time_format.setForeground(muted)
        level = str(entry.get("level", "INFO"))
        level_format = QTextCharFormat()
        level_format.setForeground(QColor(_LEVEL_COLORS.get(level, tokens["log_text"])))
        if level in ("ERROR", "CRITICAL"):
            level_format.setFontWeight(QFont.Weight.DemiBold)
        elif level in ("WARNING", "WARN"):
            level_format.setFontWeight(QFont.Weight.Medium)
        source = str(entry.get("source", "system"))
        source_format = QTextCharFormat()
        source_format.setForeground(QColor("#C2C2C8" if source == "bot" else tokens["log_muted"]))
        message_format = QTextCharFormat()
        message_format.setForeground(text_color)

        cursor.insertText(str(entry.get("time", "")), time_format)
        cursor.insertText("  ", time_format)
        cursor.insertText(level, level_format)
        cursor.insertText(" " * max(0, 7 - len(level)) + "  ", time_format)
        source_label = _source_label(source)
        cursor.insertText(source_label, source_format)
        cursor.insertText(" " * (max(0, 4 - len(source_label)) + 2), time_format)
        cursor.insertText(str(entry.get("message", "")), message_format)

    def _update_empty_state(self, has_entries: bool, has_filtered: bool) -> None:
        if has_filtered:
            return
        if not has_entries:
            self.empty_title.setText("暂无运行日志")
            self.empty_desc.setText("启动 Bot 后，这里会实时显示运行记录；桌面端也会记录启动、停止与异常信息。")
            self.empty_action.setVisible(False)
        else:
            self.empty_title.setText("没有匹配的日志")
            self.empty_desc.setText("当前筛选条件下没有日志。试试调整级别、来源筛选，或更换搜索关键词。")
            self.empty_action.setVisible(True)

    def _style_empty_panel(self) -> None:
        tokens = theme.tokens()
        self.empty_panel.setStyleSheet(
            f"QFrame#logEmpty {{ background: {tokens['log_bg']}; border: 1px solid {tokens['log_border']}; border-radius: 14px; }}"
        )
        self.empty_icon.setPixmap(icon_pixmap("terminal", tokens["log_muted"], 26))
        self.empty_title.setStyleSheet(
            f"color: {tokens['log_text']}; font-size: 15px; font-weight: 600; background: transparent; border: none;"
        )
        self.empty_desc.setStyleSheet(
            f"color: {tokens['log_muted']}; font-size: 12px; background: transparent; border: none;"
        )

    def _update_counts(self) -> None:
        total = len(self._entries)
        shown = len(self._displayed)
        filtered = self._filtered_count
        if self._has_active_filters():
            text = f"共 {total} 条 · 筛选出 {filtered} 条"
            if filtered > shown and shown > 0:
                text += f" · 显示最近 {shown} 条"
        else:
            text = f"共 {total} 条日志"
            if total > shown and shown > 0:
                text += f" · 显示最近 {shown} 条"
        self.count_label.setText(text)

    # ------------------------------------------------------------------ scrolling
    def _scroll_to_bottom(self) -> None:
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _scroll_to_bottom_later(self) -> None:
        QTimer.singleShot(0, self._scroll_to_bottom_if_auto)

    def _scroll_to_bottom_if_auto(self) -> None:
        if self._auto_scroll:
            self._scroll_to_bottom()

    def _on_auto_scroll_toggled(self, checked: bool) -> None:
        self._auto_scroll = bool(checked)
        if self._auto_scroll:
            self._scroll_to_bottom_later()

    # ------------------------------------------------------------------ filters
    def _on_level_changed(self, index: int) -> None:
        self._level_filter = str(self.level_combo.itemData(index) or "")
        self._apply_filters()

    def _on_source_changed(self, index: int) -> None:
        self._source_filter = str(self.source_combo.itemData(index) or "")
        self._apply_filters()

    def _on_search_changed(self, text: str) -> None:
        self._search = text or ""
        self._apply_filters()

    def _apply_filters(self) -> None:
        self._render_all(keep_scroll=True)

    def _clear_filters(self) -> None:
        for combo in (self.level_combo, self.source_combo):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self.level_combo.setCurrentIndex(0)
        self.source_combo.setCurrentIndex(0)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._level_filter = ""
        self._source_filter = ""
        self._search = ""
        self._render_all(keep_scroll=False)

    # ------------------------------------------------------------------ actions
    def _on_refresh_clicked(self) -> None:
        self.refresh()

    def _clear_view(self) -> None:
        if not self._entries and not self._displayed:
            self._toast("当前没有可清空的日志。", "info")
            return
        latest = self._max_seq
        runner = getattr(self.window_ref, "bot_runner", None)
        if runner is not None:
            try:
                latest = max(latest, int(runner.latest_log_seq()))
            except Exception:
                pass
        self._cleared_upto = max(self._cleared_upto, latest)
        self._entries.clear()
        self._displayed = []
        self._filtered_count = 0
        self._render_all(keep_scroll=False)
        self._toast("已清空当前视图（不会删除磁盘上的日志文件）。", "info")

    def _copy_visible(self) -> None:
        lines = [_entry_line(entry) for entry in self._displayed]
        if not lines:
            self._toast("当前没有可复制的日志。", "warning")
            return
        QApplication.clipboard().setText("\n".join(lines))
        self._toast(f"已复制 {len(lines)} 条可见日志。", "success")

    def _export_logs(self) -> None:
        entries = [
            self._entries[key]
            for key in sorted(self._entries.keys())
            if self._matches(self._entries[key])
        ]
        if not entries:
            self._toast("当前没有可导出的日志。", "warning")
            return
        try:
            default_dir = paths.logs_dir()
            default_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            default_dir = Path.home()
        default_path = default_dir / f"wechatbot_logs_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        file_path, _selected = QFileDialog.getSaveFileName(
            self,
            "导出日志",
            str(default_path),
            "文本文件 (*.txt);;日志文件 (*.log);;所有文件 (*.*)",
        )
        if not file_path:
            return
        target = Path(file_path)
        if not target.suffix:
            target = target.with_suffix(".txt")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("\n".join(_entry_line(entry) for entry in entries) + "\n", encoding="utf-8")
        except Exception as exc:
            error(self, "导出失败", f"写入日志文件失败：{exc}")
            return
        self._toast(f"已导出 {len(entries)} 条日志到 {target.name}。", "success")

    def _open_logs_folder(self) -> None:
        try:
            folder = paths.logs_dir()
            folder.mkdir(parents=True, exist_ok=True)
            data_ops.open_in_explorer(folder)
        except Exception as exc:
            error(self, "打开日志目录失败", str(exc))
