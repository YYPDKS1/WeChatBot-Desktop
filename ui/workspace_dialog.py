# -*- coding: utf-8 -*-
"""Native monochrome dialog showing one chat's safe workspace.

Every conversation has its own folder under the current user's home directory
(``%USERPROFILE%\\WeChatBot\\Workspaces\\...`` by default).  The AI can only read
and write files inside that folder; this dialog lists the files, opens them, and
lets the user import copies of their own files into ``uploads/`` so the AI can
work on them without ever touching paths outside the workspace.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app import workspaces
from ui.dialogs import BaseDialog
from ui.icons import IconLabel
from ui.theme import theme
from ui.widgets import (
    AppButton,
    ElidedLabel,
    IconButton,
    clear_layout,
    make_label,
    repolish,
)

SAFETY_NOTE = "AI 仅能读写这个文件夹内的文件（位于当前用户目录）；工作区外的文件不会被访问。"
WECHAT_HINT = "让 AI 干活时会把生成的文件自动发到微信；也可以发送 /发文件 文件名 手动发送。"
TEST_HINT = "测试对话生成的文件会出现在这里，可直接打开。"
IMPORT_HINT = "「导入文件」会把选中的文件复制到 uploads/ 子目录供 AI 读取，原文件不会被修改。"
EMPTY_TITLE = "工作区里还没有文件"
EMPTY_DESC = "在聊天里发 /工作 帮我做一份周报 试试。"

# Import limits (tests monkeypatch these module-level constants).  Per-file
# safety (empty/reparse/executable rejection, safe name + dedupe) is enforced by
# ``workspaces.import_external_file`` as well.
MAX_IMPORT_FILES = 20
MAX_IMPORT_FILE_BYTES = 25 * 1024 * 1024
MAX_IMPORT_TOTAL_BYTES = 200 * 1024 * 1024
UPLOADS_DIRNAME = "uploads"
LIST_LIMIT = 100


def _human_size(size: Any) -> str:
    try:
        value = float(size or 0)
    except (TypeError, ValueError):
        return "—"
    if value < 1024:
        return f"{int(value)} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value / 1024 / 1024:.1f} MB"


def _file_icon_name(name: str) -> str:
    suffix = Path(str(name or "")).suffix.lower()
    if suffix == ".zip":
        return "archive"
    if suffix in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"):
        return "image"
    if suffix in (".mp4", ".mov", ".avi", ".mkv", ".mp3", ".wav"):
        return "play"
    if suffix in (".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".pdf"):
        return "file-text"
    return "file-text"


class WorkspaceDialog(BaseDialog):
    """Shows one chat's workspace files; lets the user open/import files."""

    def __init__(
        self,
        parent: QWidget | None,
        *,
        chat_key: str = "",
        display_name: str = "",
        kind: str = "test",
        workspace: Path | str | None = None,
    ) -> None:
        self.chat_key = str(chat_key or "")
        self.display_name = str(display_name or "").strip() or "当前聊天"
        self.kind = "wechat" if str(kind).lower() in ("wechat", "weixin", "wechat_chat") else "test"
        title = f"工作区 · {self.display_name}"
        super().__init__(parent, title, width=720)
        self.resize(780, 660)

        self.files: list[dict[str, Any]] = []
        self.workspace_path: Path | None = None
        self._init_error = ""
        self._load_error = ""
        self._last_import_dir = str(Path.home())
        self.last_import_result: dict[str, list[str]] = {"imported": [], "skipped": []}

        if workspace is not None:
            self.workspace_path = Path(workspace)
        elif self.chat_key:
            try:
                self.workspace_path = workspaces.ensure_workspace(self.chat_key)
            except Exception as exc:
                self._init_error = str(exc) or "无法创建工作区"
        else:
            self._init_error = "缺少工作区标识"

        self._build_ui()
        self._refresh()
        try:
            theme.changed.connect(self._refresh_theme)
        except Exception:
            pass

    # ------------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        # Info card: safety note, path, mode hints.
        info = QFrame()
        info.setObjectName("sectionCard")
        info_layout = QVBoxLayout(info)
        info_layout.setContentsMargins(14, 12, 14, 12)
        info_layout.setSpacing(8)

        safety_row = QHBoxLayout()
        safety_row.setContentsMargins(0, 0, 0, 0)
        safety_row.setSpacing(8)
        safety_row.addWidget(IconLabel("shield-check", "secondary", 16), 0, Qt.AlignmentFlag.AlignTop)
        self.safety_label = make_label(SAFETY_NOTE, "dialogBody", wrap=True)
        safety_row.addWidget(self.safety_label, 1)
        info_layout.addLayout(safety_row)

        path_row = QHBoxLayout()
        path_row.setContentsMargins(0, 0, 0, 0)
        path_row.setSpacing(8)
        path_row.addWidget(IconLabel("folder-open", "secondary", 15), 0, Qt.AlignmentFlag.AlignTop)
        self.path_label = make_label(str(self.workspace_path or "—"), "dialogBody", wrap=True, selectable=True)
        self.path_label.setToolTip(str(self.workspace_path or ""))
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        path_row.addWidget(self.path_label, 1)
        self.copy_path_btn = IconButton("copy", "复制工作区路径", tone="secondary", size=15, icon_size=15)
        self.copy_path_btn.clicked.connect(self._copy_workspace_path)
        path_row.addWidget(self.copy_path_btn, 0, Qt.AlignmentFlag.AlignTop)
        info_layout.addLayout(path_row)

        hint_row = QHBoxLayout()
        hint_row.setContentsMargins(0, 0, 0, 0)
        hint_row.setSpacing(8)
        hint_row.addWidget(IconLabel("info", "tertiary", 14), 0, Qt.AlignmentFlag.AlignTop)
        hint_text = WECHAT_HINT if self.kind == "wechat" else TEST_HINT
        self.mode_hint = make_label(hint_text, "hint", wrap=True)
        hint_row.addWidget(self.mode_hint, 1)
        info_layout.addLayout(hint_row)

        import_row = QHBoxLayout()
        import_row.setContentsMargins(0, 0, 0, 0)
        import_row.setSpacing(8)
        import_row.addWidget(IconLabel("upload", "tertiary", 14), 0, Qt.AlignmentFlag.AlignTop)
        self.import_hint = make_label(IMPORT_HINT, "fieldHint", wrap=True)
        import_row.addWidget(self.import_hint, 1)
        info_layout.addLayout(import_row)
        self.body_layout.addWidget(info)

        # Toolbar: count + actions.
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(8)
        self.count_label = make_label("0 个文件", "hint")
        toolbar.addWidget(self.count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        toolbar.addStretch(1)
        self.import_btn = AppButton("导入文件", "secondary", icon_name="upload", height=34)
        self.import_btn.setToolTip("从电脑中选择文件，复制到工作区的 uploads/ 子目录供 AI 读取（原文件不会被修改）")
        self.import_btn.clicked.connect(self._import_files)
        toolbar.addWidget(self.import_btn)
        self.open_folder_btn = AppButton("打开文件夹", "secondary", icon_name="folder-open", height=34)
        self.open_folder_btn.clicked.connect(self._open_folder)
        toolbar.addWidget(self.open_folder_btn)
        self.refresh_btn = AppButton("刷新", "secondary", icon_name="refresh-cw", height=34)
        self.refresh_btn.clicked.connect(self.refresh)
        toolbar.addWidget(self.refresh_btn)
        self.body_layout.addLayout(toolbar)

        self.status_label = make_label("", "hint", wrap=True)
        self.status_label.setVisible(False)
        self.body_layout.addWidget(self.status_label)

        # File list (scroll viewport painted with the dialog surface, matching
        # ContextEditorDialog so the translucent frameless dialog looks right in
        # both light and dark themes).
        self.scroll = QScrollArea()
        self.scroll.setObjectName("workspaceFileScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setMinimumHeight(260)
        self.scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._apply_scroll_palette()
        self.rows_host = QWidget()
        self.rows_host.setObjectName("workspaceRowsHost")
        self.rows_host.setStyleSheet("QWidget#workspaceRowsHost { background: transparent; }")
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(2, 2, 8, 2)
        self.rows_layout.setSpacing(8)
        self.scroll.setWidget(self.rows_host)
        self.body_layout.addWidget(self.scroll, 1)

        close_btn = AppButton("关闭", "secondary", height=36)
        close_btn.clicked.connect(self.reject)
        self.add_footer_button(close_btn)

    def _apply_scroll_palette(self) -> None:
        palette = self.scroll.viewport().palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(theme.c("bg_elevated")))
        palette.setColor(QPalette.ColorRole.Base, QColor(theme.c("bg_elevated")))
        self.scroll.viewport().setPalette(palette)
        self.scroll.viewport().setAutoFillBackground(True)

    def _refresh_theme(self) -> None:
        self._apply_scroll_palette()
        self._refresh()

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        # Polishing the frameless dialog's stylesheet can reset the viewport
        # palette; re-apply it once the dialog is shown so the scroll surface
        # matches the dialog background in both light and dark themes.
        self._apply_scroll_palette()

    # ------------------------------------------------------------------ status
    def _set_status(self, text: str, kind: str = "hint") -> None:
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))
        object_name = "errorText" if kind == "error" else "hint"
        if self.status_label.objectName() != object_name:
            self.status_label.setObjectName(object_name)
            repolish(self.status_label)

    def _clear_status(self) -> None:
        self._set_status("")

    # ------------------------------------------------------------------ list
    def refresh(self) -> None:
        self._refresh()

    def _refresh(self) -> list[dict[str, Any]]:
        self._load_error = ""
        rows: list[dict[str, Any]] = []
        if self.workspace_path is None:
            self._load_error = self._init_error or "工作区不可用"
        else:
            try:
                rows = workspaces.list_all_files(self.workspace_path, limit=LIST_LIMIT)
            except Exception as exc:
                rows = []
                self._load_error = str(exc) or "读取工作区失败"
        clean: list[dict[str, Any]] = []
        for row in rows or []:
            if isinstance(row, dict) and row.get("type") != "dir" and str(row.get("path") or "").strip():
                clean.append(row)
        try:
            clean.sort(key=lambda r: str(r.get("modified") or ""), reverse=True)
        except Exception:
            pass
        self.files = clean
        self._render_files()
        return clean

    def _render_files(self) -> None:
        clear_layout(self.rows_layout)
        count = len(self.files)
        if count >= LIST_LIMIT:
            self.count_label.setText(f"已显示 {count} 个文件（最多显示 {LIST_LIMIT} 个）")
        else:
            self.count_label.setText(f"{count} 个文件")
        if self._load_error:
            self.count_label.setText("0 个文件")
            self._add_placeholder("circle-alert", "danger", "无法读取工作区", self._load_error)
            return
        if not self.files:
            self._add_placeholder("folder-open", "tertiary", EMPTY_TITLE, EMPTY_DESC)
            return
        for row in self.files:
            self.rows_layout.addWidget(self._make_file_row(row))
        self.rows_layout.addStretch(1)

    def _add_placeholder(self, icon_name: str, tone: str, title: str, desc: str) -> None:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(24, 44, 24, 44)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(IconLabel(icon_name, tone, 28), 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(make_label(title, "cardTitle", alignment=Qt.AlignmentFlag.AlignHCenter))
        desc_label = make_label(desc, "hint", alignment=Qt.AlignmentFlag.AlignHCenter)
        if len(desc) > 44:
            # Long error text wraps; pin its size so the last line is never clipped
            # (a word-wrapped QLabel in a centre-aligned layout can be squeezed).
            desc_label.setWordWrap(True)
            desc_label.setFixedWidth(460)
            desc_label.ensurePolished()
            height = desc_label.heightForWidth(460)
            if height > 0:
                desc_label.setFixedHeight(height)
        layout.addWidget(desc_label, 0, Qt.AlignmentFlag.AlignHCenter)
        self.rows_layout.addWidget(host)
        self.rows_layout.addStretch(1)

    def _make_file_row(self, row: dict[str, Any]) -> QFrame:
        path = str(row.get("path") or "")
        name = str(row.get("name") or Path(path).name or "文件")
        frame = QFrame()
        frame.setObjectName("sectionCard")
        frame.setToolTip(str(self.workspace_path / path) if self.workspace_path is not None else path)
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 9, 10, 9)
        layout.setSpacing(10)
        layout.addWidget(IconLabel(_file_icon_name(name), "secondary", 17), 0, Qt.AlignmentFlag.AlignVCenter)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        name_label = ElidedLabel(name)
        name_label.setStyleSheet("font-size: 13px; font-weight: 600;")
        name_label.setToolTip(name)
        top.addWidget(name_label, 1)
        size_label = make_label(_human_size(row.get("size")), "fieldHint")
        size_label.setStyleSheet("font-size: 11px;")
        top.addWidget(size_label, 0, Qt.AlignmentFlag.AlignVCenter)
        modified = str(row.get("modified") or "").strip()
        if modified:
            modified_label = make_label(modified, "fieldHint")
            modified_label.setStyleSheet("font-size: 11px;")
            top.addWidget(modified_label, 0, Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(top)
        path_label = ElidedLabel(f"工作区 / {path}")
        path_label.setObjectName("hint")
        path_label.setStyleSheet("font-size: 11px;")
        path_label.setToolTip(str(self.workspace_path / path) if self.workspace_path is not None else path)
        col.addWidget(path_label)
        layout.addLayout(col, 1)

        open_btn = AppButton("打开", "secondary", icon_name="external-link", icon_size=13, height=30)
        open_btn.setToolTip(f"打开文件：{name}")
        open_btn.clicked.connect(lambda _=False, r=dict(row): self._open_file(r))
        layout.addWidget(open_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        copy_btn = IconButton("copy", "复制工作区相对路径（可用于 /发文件）", tone="secondary", size=15, icon_size=15)
        copy_btn.clicked.connect(lambda _=False, r=dict(row): self._copy_path(r))
        layout.addWidget(copy_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return frame

    # ------------------------------------------------------------------ actions
    def _copy_workspace_path(self) -> None:
        if self.workspace_path is None:
            self._set_status("工作区不可用", "error")
            return
        try:
            QApplication.clipboard().setText(str(self.workspace_path))
        except Exception as exc:
            self._set_status(f"复制路径失败：{exc}", "error")
            return
        self._set_status(f"已复制工作区路径：{self.workspace_path}")

    def _copy_path(self, row: dict[str, Any]) -> None:
        path = str(row.get("path") or "").strip()
        if not path:
            self._set_status("没有可复制的路径", "error")
            return
        try:
            QApplication.clipboard().setText(path)
        except Exception as exc:
            self._set_status(f"复制路径失败：{exc}", "error")
            return
        self._set_status(f"已复制相对路径：{path}（可用于 /发文件）")

    def _open_folder(self) -> None:
        if self.workspace_path is None:
            self._set_status(self._init_error or "工作区不可用", "error")
            return
        try:
            opened = bool(workspaces.open_in_explorer(self.workspace_path))
        except Exception:
            opened = False
        if opened:
            self._set_status("已打开工作区文件夹")
        else:
            self._set_status("无法打开工作区文件夹，请检查资源管理器是否可用", "error")
        self._refresh()

    def _open_file(self, row: dict[str, Any]) -> None:
        path = str(row.get("path") or "").strip()
        name = str(row.get("name") or Path(path).name or path)
        if not path or self.workspace_path is None:
            self._set_status("找不到这个文件", "error")
            return
        try:
            target = workspaces.resolve_in_workspace(self.workspace_path, path)
            opened = bool(workspaces.open_file(target))
        except Exception:
            opened = False
        if opened:
            self._set_status(f"已打开：{name}")
        else:
            self._set_status(f"无法打开文件：{name}（文件可能已被移动，或系统没有关联程序）", "error")
        self._refresh()

    # ------------------------------------------------------------------ import
    def _import_files(self) -> None:
        paths, _selected_filter = QFileDialog.getOpenFileNames(
            self,
            "导入文件到工作区",
            self._last_import_dir,
            "所有文件 (*.*)",
        )
        if not paths:
            return
        try:
            self._last_import_dir = str(Path(paths[0]).parent)
        except Exception:
            pass
        self._import_from_paths(list(paths))

    def _import_from_paths(self, source_paths: list[str]) -> list[str]:
        """Copy user-selected files into ``<workspace>/uploads/``; returns imported names."""
        self.last_import_result = {"imported": [], "skipped": []}
        if self.workspace_path is None:
            self._set_status(self._init_error or "工作区不可用，无法导入文件", "error")
            return []
        imported: list[str] = []
        skipped: list[str] = []
        total_bytes = 0
        for raw in source_paths or []:
            source = Path(str(raw))
            name = source.name or str(raw)
            if not source.is_file():
                skipped.append(f"{name}（文件不存在）")
                continue
            if len(imported) >= MAX_IMPORT_FILES:
                skipped.append(f"{name}（一次最多导入 {MAX_IMPORT_FILES} 个文件）")
                continue
            try:
                size = source.stat().st_size
            except OSError as exc:
                skipped.append(f"{name}（无法读取：{exc}）")
                continue
            # Dialog-level limits are checked before reading so oversized files
            # never get loaded into memory.
            if size > MAX_IMPORT_FILE_BYTES:
                skipped.append(f"{name}（超过单文件 {_human_size(MAX_IMPORT_FILE_BYTES)} 上限）")
                continue
            if total_bytes + size > MAX_IMPORT_TOTAL_BYTES:
                skipped.append(f"{name}（超过总大小 {_human_size(MAX_IMPORT_TOTAL_BYTES)} 上限）")
                continue
            try:
                # The backend performs the only read outside the workspace: safe
                # name cleanup, reparse/executable/empty-file rejection, dedupe
                # and an atomic copy inside uploads/.
                result = workspaces.import_external_file(
                    self.workspace_path,
                    source,
                    subdir=UPLOADS_DIRNAME,
                    max_bytes=int(MAX_IMPORT_FILE_BYTES),
                )
            except Exception as exc:
                skipped.append(f"{name}（{exc}）")
                continue
            imported.append(str(result.get("name") or name))
            try:
                total_bytes += int(result.get("size") or size)
            except (TypeError, ValueError):
                total_bytes += size

        self.last_import_result = {"imported": list(imported), "skipped": list(skipped)}
        self._refresh()
        if imported and not skipped:
            shown = "、".join(imported[:4]) + ("…" if len(imported) > 4 else "")
            self._set_status(f"已导入 {len(imported)} 个文件到 {UPLOADS_DIRNAME}/：{shown}")
        elif imported and skipped:
            shown = "、".join(imported[:3]) + ("…" if len(imported) > 3 else "")
            self._set_status(
                f"已导入 {len(imported)} 个文件到 {UPLOADS_DIRNAME}/：{shown}；跳过 {len(skipped)} 个：{'；'.join(skipped[:3])}",
                "error",
            )
        elif skipped:
            self._set_status("导入失败：" + "；".join(skipped[:3]), "error")
        else:
            self._set_status("没有选择可导入的文件", "error")
        return imported


__all__ = [
    "EMPTY_DESC",
    "EMPTY_TITLE",
    "IMPORT_HINT",
    "MAX_IMPORT_FILES",
    "MAX_IMPORT_FILE_BYTES",
    "MAX_IMPORT_TOTAL_BYTES",
    "SAFETY_NOTE",
    "TEST_HINT",
    "UPLOADS_DIRNAME",
    "WECHAT_HINT",
    "WorkspaceDialog",
]
