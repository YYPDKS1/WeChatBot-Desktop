# -*- coding: utf-8 -*-
"""Frameless monochrome modal dialogs."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ui.icons import IconLabel
from ui.theme import theme
from ui.widgets import AppButton, IconButton, hline, make_label


class BaseDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        *,
        width: int = 480,
        show_close: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)
        self._drag_pos: QPoint | None = None
        self._drag_window = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 28, 28, 28)
        self.frame = QFrame()
        self.frame.setObjectName("dialog")
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(48)
        shadow.setOffset(0, 12)
        shadow.setColor(QColor(0, 0, 0, 110))
        self.frame.setGraphicsEffect(shadow)
        outer.addWidget(self.frame)

        self.layout_main = QVBoxLayout(self.frame)
        self.layout_main.setContentsMargins(24, 20, 24, 22)
        self.layout_main.setSpacing(14)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self.title_label = make_label(title, "dialogTitle")
        header.addWidget(self.title_label, 1)
        self.close_button = IconButton("x", "关闭")
        self.close_button.clicked.connect(self.reject)
        self.close_button.setVisible(show_close)
        header.addWidget(self.close_button)
        self.layout_main.addLayout(header)
        self.header = header

        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(14)
        self.layout_main.addWidget(self.body)

        self.footer = QHBoxLayout()
        self.footer.setContentsMargins(0, 2, 0, 0)
        self.footer.setSpacing(8)
        self.footer.addStretch(1)
        self.layout_main.addLayout(self.footer)
        self.setMinimumWidth(width)

    def add_footer_button(self, button: QWidget) -> None:
        self.footer.addWidget(button)

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        if self.parent() is not None:
            try:
                parent_window = self.parent().window()
                center = parent_window.frameGeometry().center()
                self.adjustSize()
                self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)
            except Exception:
                pass

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    # Allow dragging the dialog by its title area.
    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            local = self.frame.mapFrom(self, event.position().toPoint())
            header_rect = self.header.geometry()
            if header_rect.contains(local):
                self._drag_window = True
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._drag_window and self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        self._drag_window = False
        super().mouseReleaseEvent(event)


class MessageDialog(BaseDialog):
    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        message: str,
        *,
        kind: str = "info",
        button_text: str = "知道了",
        width: int = 420,
    ) -> None:
        super().__init__(parent, title, width=width)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        icon_name = {"info": "info", "success": "circle-check", "warning": "triangle-alert", "error": "circle-alert"}.get(kind, "info")
        tone = {"info": "secondary", "success": "success", "warning": "warning", "error": "danger"}.get(kind, "secondary")
        icon_label = IconLabel(icon_name, tone, 22)
        row.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignTop)
        text = make_label(message, "dialogBody", wrap=True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(text, 1)
        self.body_layout.addLayout(row)
        ok = AppButton(button_text, "primary", height=36)
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        self.add_footer_button(ok)
        self.resize(width + 56, 140)


class ConfirmDialog(BaseDialog):
    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        message: str,
        *,
        confirm_text: str = "确定",
        cancel_text: str = "取消",
        danger: bool = False,
    ) -> None:
        super().__init__(parent, title, width=440)
        text = make_label(message, "dialogBody", wrap=True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body_layout.addWidget(text)
        cancel = AppButton(cancel_text, "secondary", height=36)
        cancel.clicked.connect(self.reject)
        self.add_footer_button(cancel)
        confirm = AppButton(confirm_text, "primary", height=36)
        if danger:
            confirm.setProperty("dangerSolid", True)
            confirm.setStyleSheet(
                f"QPushButton {{ background: {theme.c('danger')}; color: #FFFFFF; border-radius: 10px; padding: 8px 16px; font-weight: 600; }}"
                f"QPushButton:hover {{ background: {theme.c('danger')}; }}"
            )
        confirm.setDefault(True)
        confirm.clicked.connect(self.accept)
        self.add_footer_button(confirm)
        self._confirm = confirm
        self.resize(496, 180)


def confirm(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    confirm_text: str = "确定",
    cancel_text: str = "取消",
    danger: bool = False,
) -> bool:
    dialog = ConfirmDialog(parent, title, message, confirm_text=confirm_text, cancel_text=cancel_text, danger=danger)
    return dialog.exec() == QDialog.DialogCode.Accepted


def alert(parent: QWidget | None, title: str, message: str, *, kind: str = "info", button_text: str = "知道了") -> None:
    dialog = MessageDialog(parent, title, message, kind=kind, button_text=button_text)
    dialog.exec()


def info(parent: QWidget | None, title: str, message: str) -> None:
    alert(parent, title, message, kind="info")


def error(parent: QWidget | None, title: str, message: str) -> None:
    alert(parent, title, message, kind="error")
